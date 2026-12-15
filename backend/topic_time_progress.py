"""采集「话题时间是否推进」的判定与告警。

三个消费者都通过 `configure()` 注入拿到它们（采集域/定时域/任务框架），本模块本身
只依赖独立模块，**零注入**、不 import `backend.main`：

- `_open_local_topics_db`（`crawl_helpers`）：只读打开本地话题库，不写库；
- `current_tasks`（`runtime_state`）：任务表唯一真值，基线写在 `topic_time_before`；
- `add_task_log`（`task_runtime`）：告警要落到任务日志面板。

为什么要单独成模块：这三件事（打基线、检查推进、判断是否进入当前时段）是「采集有没有
真的采到新内容」的唯一口径，分散在 main 里时既没人能一眼看全，也容易被新域重复实现。
"""

from datetime import datetime
from typing import Optional

from .crawl_helpers import _open_local_topics_db
from .runtime_state import current_tasks
from .task_runtime import add_task_log


def _get_latest_topic_time(group_id: str) -> Optional[str]:
    """读取本地话题库中的最新话题时间。"""
    db = _open_local_topics_db(str(group_id))
    try:
        row = db.conn.execute(
            "SELECT MAX(create_time) FROM topics WHERE group_id = ?",
            (str(group_id),),
        ).fetchone()
        return str(row[0]) if row and row[0] else None
    except Exception:
        return None
    finally:
        db.close()


def capture_topic_time_baseline(task_id: str, group_id: str) -> None:
    """采集开始前记录本地最新话题时间。"""
    if task_id in current_tasks:
        current_tasks[task_id]["topic_time_before"] = _get_latest_topic_time(group_id)


def check_topic_time_progress(task_id: str, group_id: str) -> Optional[str]:
    """采集完成后检查最新话题时间是否推进，未推进则返回警告文案。"""
    task = current_tasks.get(task_id, {})
    before = task.get("topic_time_before")
    after = _get_latest_topic_time(group_id)
    task["topic_time_after"] = after

    if not before:
        return None
    if after and after > before:
        return None

    if after == before:
        warning = f"⚠️ 本次采集完成，但本地最新话题时间未推进（仍为 {before}）；可能未获取到新话题或时间戳异常，请检查。"
    elif after and after < before:
        warning = f"⚠️ 本次采集完成后本地最新话题时间回退（{before} → {after}）；请检查是否读取了旧数据库或导入了旧数据。"
    else:
        warning = f"⚠️ 本次采集完成后本地数据库未发现话题；采集前最新话题时间为 {before}。"

    add_task_log(task_id, warning)
    return warning


def topic_time_reached_window(topic_time: str, window: str) -> bool:
    """最新话题时间是否进入当前时段，区分“采到本时段新话题”与“只补到历史话题”。"""
    if not topic_time or not window:
        return False
    start = str(window).split("-")[0].strip()
    if ":" not in start:
        return True
    threshold = f"{datetime.now().date().isoformat()}T{start.zfill(5)}:00"
    return topic_time[:19] >= threshold