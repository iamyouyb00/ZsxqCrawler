"""话题级图片任务状态：唯一一份 dict，供页面与任务域只读。

为什么单独成模块：这四个容器与 `active_topic_image_jobs()` 被**多个路由域**读取——
`topic_routes` 用它给话题列表打「保存中」标记，`image_routes` 自己是写入方。原先它们
住在 `image_routes` 里，于是「路由域反向依赖路由域」，任何一个域想读状态都得 import
整个图片域（连带 secure proxy / BLOB 回填全部实现）。

这里只放状态与只读访问器，不放业务逻辑：`image_routes` 仍持有写入权（`set_topic_image_save`
/ 关闭删除 / 代数递增），只是改为 `from .topic_image_state import ...` 拿**同一批对象**。
硬约束：任何模块都不得自己再建一份 dict，否则 `topic_routes` 读到的会是空集合。
"""

import threading
from typing import Any, Dict, Tuple

from .runtime_state import current_tasks

# 话题级图片保存：按 (群组, 话题) 防重，并与关闭删除共用锁。
_topic_image_jobs_lock = threading.RLock()
_topic_image_jobs: Dict[Tuple[str, int], str] = {}
_topic_image_locks: Dict[Tuple[str, int], threading.Lock] = {}
_topic_image_generations: Dict[Tuple[str, int], int] = {}


def active_topic_image_jobs(group_id: Any) -> Dict[int, str]:
    """该群当前仍在跑（pending/running/paused/stopping）的话题级图片任务。

    `topic_routes` 的群话题列表用它给每个话题打「保存中」标记；读的是本模块唯一那份
    `_topic_image_jobs`，与 `image_routes.set_topic_image_save` 写入的是同一个 dict。
    """
    prefix = str(group_id)
    active: Dict[int, str] = {}
    with _topic_image_jobs_lock:
        for (job_group, topic_id), task_id in _topic_image_jobs.items():
            if job_group != prefix:
                continue
            task = current_tasks.get(task_id) or {}
            if task.get("status") in {"pending", "running", "paused", "stopping"}:
                active[topic_id] = task_id
    return active