# -*- coding: utf-8 -*-
"""后台出网任务的并发闸：同账号同时最多跑 N 个（默认 1）。

为什么需要它
------------
采集、下载列表、图片入库、专栏/精华/收藏补采各自都有节流，但**互相不知道对方存在**。
四路一起跑时，单路看都是"礼貌的"，合起来正好把账号压进 1059 限流区。

设计约束
--------
1. **只串行化后台任务**：用户在页面上手动点的动作（同步账号信息、刷新群列表）不排队，
   否则点一下要等几分钟。
2. **排队可被停止**：等待期间每 0.5 秒检查停止标志，用户点「停止」立刻释放。
3. **数量来自 `[runtime] max_platform_tasks`**，默认 1；调大会退回并发（不推荐）。
4. 排队不是错误：任务在排队期间状态是 pending、消息写明「等待其他任务释放平台资源」。

与 ``rate_limit_guard`` 的分工：本模块管"同时几个"，``rate_limit_guard`` 管"现在能不能发"。
"""

from __future__ import annotations

import threading
from typing import Callable, Dict, Optional, Set

_cond = threading.Condition(threading.RLock())
_held: Set[str] = set()
_labels: Dict[str, str] = {}


def held_count() -> int:
    with _cond:
        return len(_held)


def held_labels() -> Dict[str, str]:
    with _cond:
        return dict(_labels)


def acquire(
    task_id: str,
    label: str = "",
    limit: int = 1,
    should_stop: Optional[Callable[[], bool]] = None,
) -> bool:
    """占用一个出网名额；返回 False 表示排队期间被停止。

    名额已满时阻塞等待（不超时），每 0.5 秒检查一次 ``should_stop``。
    """
    try:
        limit = max(1, int(limit))
    except (TypeError, ValueError):
        limit = 1

    with _cond:
        while len(_held) >= limit:
            if should_stop is not None and should_stop():
                return False
            _cond.wait(0.5)
        _held.add(task_id)
        _labels[task_id] = str(label or "")
        return True


def release(task_id: str) -> None:
    """释放名额（幂等：没占用过也不会报错）。"""
    with _cond:
        if task_id in _held:
            _held.discard(task_id)
            _labels.pop(task_id, None)
            _cond.notify_all()


def reset() -> None:
    """测试用：清空占用状态。"""
    with _cond:
        _held.clear()
        _labels.clear()
        _cond.notify_all()