# -*- coding: utf-8 -*-
"""出网请求闸门：让"探测类"请求（群列表 / 账号探测）给采集任务让路。

为什么需要它：`fetch_groups_from_api()` 是裸 `requests.get`，不接采集节流；
前端一轮轮询就能把它打成"每 16 秒一次"，账号被按在 1059 限流区。

设计约束（都是硬要求，改之前先读）：

1. **只管"最小间隔"，不把采集的长休眠算进来。**
   采集每 200 次请求会休眠 5~10 分钟；如果把长休眠也算成"占用闸门"，
   概览页一次探测就要排在它后面，直接超过前端 `timeoutMs: 12_000` 被 abort。
2. **等待必须有上限**（`gate_wait_timeout`）。超时不是错误，而是**降级放行**：
   这一次不做节流，直接出网——宁可少一次礼貌，也不能让页面卡死或报错。
3. **用户触发的动作不过闸门**（`via_user=True`）：点「同步账号信息」是事件性触发，
   用户就在那儿等着，排队 3 秒毫无意义。
4. 默认关闭（`[runtime] share_request_gate = false`），打开才会与采集共享节奏。

采集侧只需要在每次请求后调一次 `note_request()`（见 `CrawlPacer.next_delay`），
不必感知闸门是否存在。
"""

from __future__ import annotations

import threading
import time

_lock = threading.Lock()
_last_request_at: float = 0.0


def note_request(now: float | None = None) -> None:
    """登记"刚刚有一次出网请求"。采集与探测都调它。"""
    global _last_request_at
    with _lock:
        _last_request_at = time.monotonic() if now is None else now


def last_request_at() -> float:
    with _lock:
        return _last_request_at


def reset() -> None:
    """测试用：清空闸门状态。"""
    global _last_request_at
    with _lock:
        _last_request_at = 0.0


def wait_for_turn(min_interval: float, timeout: float) -> bool:
    """等到距上次请求满 `min_interval` 秒；最多等 `timeout` 秒。

    返回 True 表示"已按最小间隔通过"；False 表示等待超时、**调用方应直接放行**
    （降级，不报错）。小于等于 0 的间隔或超时都按"立即通过"处理。
    """
    global _last_request_at
    try:
        min_interval = float(min_interval)
        timeout = float(timeout)
    except (TypeError, ValueError):
        return True
    if min_interval <= 0 or timeout <= 0:
        note_request()
        return True

    deadline = time.monotonic() + timeout
    while True:
        with _lock:
            now = time.monotonic()
            wait_seconds = _last_request_at + min_interval - now
            if wait_seconds <= 0:
                _last_request_at = now
                return True
            if now + wait_seconds > deadline:
                # 等不到就放弃节流：宽限期内让它走，绝不阻塞调用方
                _last_request_at = now
                return False
        time.sleep(min(wait_seconds, 0.2))