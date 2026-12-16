# -*- coding: utf-8 -*-
"""账号级平台风控（code=1059）冷却闸门。

为什么需要它
------------
1059 是「整个账号被平台限流」，不是某一次请求失败。此前只有图片回填内部有熔断
（``IMAGE_REFRESH_BLOCK_LIMIT``），采集、下载、收藏同步、页面探测全都看不到这层
状态——回填刚被拦住，探测线程照样发请求，账号被按在限流区出不来。

设计约束（改之前先读）
----------------------
1. **与 ``request_gate`` 分开，不能合并。**
   ``request_gate.wait_for_turn()`` 的语义是「等不到就放行」，而风控冷却必须能拦住请求，
   两者冲突。``request_gate`` 继续只管最小间隔，本模块只管 1059 冷却。
2. **冷却只拦后台自动请求，不拦用户动作。**
   用户点「同步账号信息」时人就等在页面上，把他挂在 10 分钟冷却里毫无意义，
   调用方用 ``via_user=True`` 跳过 ``should_defer()``。
3. **倍数递增，成功衰减。**
   60 → 120 → 300 → 600 秒封顶；连续 3 次成功衰减一档，避免一次抖动把冷却长期钉死。
4. **等待必须可中断。**
   ``sleep_until_ready(should_stop=...)`` 每 0.5 秒检查停止标志，用户点「停止」立即返回。

回归测试：``tests/backend/test_rate_limit_and_partial_failure.py``、
``tests/backend/test_favorites_sync_rate_limit.py``。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, Optional

# 冷却档位（秒）：命中次数越多停得越久
COOLDOWN_STEPS = (60, 120, 300, 600)
# 连续成功多少次衰减一档
SUCCESS_DECAY_STREAK = 3

_lock = threading.Lock()
_cooldown_until: float = 0.0  # monotonic 时间戳
_strikes: int = 0  # 当前冷却档位索引（单调递增到 len-1 封顶）
_success_streak: int = 0
_last_source: str = ""
_last_hit_at: float = 0.0
_total_hits: int = 0


class RateLimitExceeded(RuntimeError):
    """用户动作命中 1059 时立即向上层返回的专用限流异常。

    用户手动操作不等待长冷却（避免页面被挂住），但也不能在冷却期内继续重试反复
    冲击平台；调用方捕获后应把剩余冷却秒数如实返回给用户。后台任务仍走
    ``sleep_until_ready`` 等待，不使用本异常。
    """

    def __init__(self, source: str = "", message: str = "平台限流（1059），请稍后重试",
                 remaining_seconds: Optional[float] = None):
        self.source = source
        self.remaining_seconds = (
            float(remaining_seconds) if remaining_seconds is not None else float(wait_seconds())
        )
        super().__init__(message)


def mark_1059(source: str) -> float:
    """记录一次平台风控，返回本轮生效的冷却秒数。"""
    global _cooldown_until, _strikes, _success_streak, _last_source, _last_hit_at, _total_hits
    with _lock:
        seconds = COOLDOWN_STEPS[min(_strikes, len(COOLDOWN_STEPS) - 1)]
        if _strikes < len(COOLDOWN_STEPS) - 1:
            _strikes += 1
        _success_streak = 0
        _cooldown_until = time.monotonic() + seconds
        _last_source = str(source or "")
        _last_hit_at = time.time()
        _total_hits += 1
        return float(seconds)


def mark_success() -> None:
    """记录一次成功请求；连续成功到阈值后衰减一档冷却。"""
    global _strikes, _success_streak, _cooldown_until
    with _lock:
        if _strikes <= 0:
            _success_streak = 0
            return
        _success_streak += 1
        if _success_streak >= SUCCESS_DECAY_STREAK:
            _strikes -= 1
            _success_streak = 0
            if _strikes <= 0:
                _cooldown_until = 0.0


def wait_seconds() -> float:
    """距冷却结束还剩多少秒；0 表示当前未被限流。"""
    with _lock:
        remaining = _cooldown_until - time.monotonic()
        return remaining if remaining > 0 else 0.0


def should_defer(via_user: bool = False) -> bool:
    """后台自动请求是否应让路（用户动作永不推迟）。"""
    if via_user:
        return False
    return wait_seconds() > 0


def state() -> Dict[str, Any]:
    """给日志/接口用的快照。"""
    with _lock:
        remaining = _cooldown_until - time.monotonic()
        return {
            "cooling": remaining > 0,
            "remaining_seconds": round(remaining, 1) if remaining > 0 else 0.0,
            "strikes": _strikes,
            "success_streak": _success_streak,
            "last_source": _last_source,
            "last_hit_at": _last_hit_at,
            "total_hits": _total_hits,
        }


def sleep_until_ready(
    should_stop: Optional[Callable[[], bool]] = None,
    max_wait: Optional[float] = None,
) -> bool:
    """可中断地等到冷却结束。

    返回 False 表示被 ``should_stop`` 打断（调用方应停止本轮）；
    返回 True 表示冷却已过（或本来就没在冷却）。
    """
    deadline_remaining = max_wait
    while True:
        # 停止检查必须先于 remaining<=0：任务已停止时即使当前没有冷却，
        # 也必须返回 False，不能因为冷却恰好过期就继续向下发请求。
        if should_stop is not None and should_stop():
            return False
        remaining = wait_seconds()
        if remaining <= 0:
            return True
        if deadline_remaining is not None and deadline_remaining <= 0:
            return True
        step = min(0.5, remaining)
        if deadline_remaining is not None:
            step = min(step, deadline_remaining)
            deadline_remaining -= step
        time.sleep(step)


def reset() -> None:
    """测试用：清空冷却状态。"""
    global _cooldown_until, _strikes, _success_streak, _last_source, _last_hit_at, _total_hits
    with _lock:
        _cooldown_until = 0.0
        _strikes = 0
        _success_streak = 0
        _last_source = ""
        _last_hit_at = 0.0
        _total_hits = 0