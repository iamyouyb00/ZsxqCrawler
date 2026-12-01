# -*- coding: utf-8 -*-
"""图片代理下载的专用执行器与短期失败缓存。

为什么需要它
------------
FastAPI 的同步端点与 ``asyncio.to_thread`` 共用 AnyIO 默认线程池（默认 40 线程）。
远程图片代理 ``/api/proxy-image`` 要等对方站点响应，单请求最长 30s；一页里几十张
网络图同时发起时，默认线程池会被占满，同进程其它同步端点（包括本地 BLOB 图片
``/api/groups/{gid}/images/blob/{image_id}``）全部排队，表现为「本地图片迟迟不加载」。

这里做两件事：

1. 代理下载走独立执行器，名额更少，永远抢不到通用线程池；
2. 失败的 URL 在短时间内负缓存，避免同一张坏图在每次渲染时重新占用一个名额去等超时。
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, Optional, Tuple

# 代理下载并发上限：和浏览器的同源连接数（6）保持同一量级，
# 既不会把远端站点打爆，也不会挤占本地 BLOB 的通道。
IMAGE_PROXY_MAX_WORKERS = 8

# 单次远端下载超时（秒）。默认 30s 会让一个坏 URL 占住名额过久。
IMAGE_PROXY_DOWNLOAD_TIMEOUT = 20

# 失败负缓存的存活时间（秒）。足够挡住「每次渲染都重试」，又不会长期钉死可恢复的图。
IMAGE_PROXY_FAILURE_TTL_SECONDS = 60.0

_proxy_executor = ThreadPoolExecutor(
    max_workers=IMAGE_PROXY_MAX_WORKERS,
    thread_name_prefix="img-proxy",
)

_failure_lock = threading.Lock()
_failures: Dict[str, Tuple[float, str]] = {}


def get_proxy_executor() -> ThreadPoolExecutor:
    """返回代理下载专用执行器（供 ``loop.run_in_executor`` 使用）。"""
    return _proxy_executor


def proxy_failure_key(group_id: Optional[str], url: str) -> str:
    """失败缓存键：同一 URL 在不同群组的 Cookie 下结果可能不同，必须带上群组。"""
    return f"{group_id or ''}\n{url}"


def proxy_failure_message(key: str, now: Optional[float] = None) -> Optional[str]:
    """返回仍在有效期内的失败信息；过期条目会被顺手清理。"""
    current = time.monotonic() if now is None else now
    with _failure_lock:
        entry = _failures.get(key)
        if entry is None:
            return None
        recorded_at, message = entry
        if current - recorded_at >= IMAGE_PROXY_FAILURE_TTL_SECONDS:
            _failures.pop(key, None)
            return None
        return message


def remember_proxy_failure(key: str, message: str, now: Optional[float] = None) -> None:
    """记录一次失败，短时间内不再为同一 URL 重新排队。"""
    recorded_at = time.monotonic() if now is None else now
    with _failure_lock:
        _failures[key] = (recorded_at, message)


def forget_proxy_failure(key: str) -> None:
    """下载成功后清除负缓存。"""
    with _failure_lock:
        _failures.pop(key, None)


def clear_proxy_failures() -> None:
    """测试与运维入口：清空全部负缓存。"""
    with _failure_lock:
        _failures.clear()
