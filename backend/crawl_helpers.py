"""通用出网 / 缓存 / 打开数据库工具（专栏域与图片域共用）。

从 `main.py` 抽出：这些函数只依赖独立模块（config / runtime_settings / request_gate /
rate_limit_guard / db_path_manager / zsxq_*_database），不依赖 main 的任何能力，
因此不需要 configure() 注入，导入即可用。

页面出网缓存（`_page_outbound_cache`）的唯一真值在本模块：main 与各路由域都 import 同一批
函数，命中与失效看的是同一份内存缓存，不会出现「清了一边、另一边仍命中旧值」。
"""
from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
import random
import threading
import time
from typing import Any, Dict, Optional, Tuple

import requests
from fastapi import HTTPException
from fastapi.responses import FileResponse

from . import rate_limit_guard
from . import request_gate
from .db_path_manager import get_db_path_manager
from .logger_config import log_warning
from .runtime_settings import load_runtime_settings
from .zsxq_database import ZSXQDatabase
from .zsxq_file_database import ZSXQFileDatabase
from .zsxq_interactive_crawler import load_config
from .zsxq_markdown_exporter import safe_filename, write_temp_markdown_file

from urllib.parse import urljoin, urlparse



async def async_requests_get(url, headers=None, timeout=30, **kwargs):
    """在线程池执行同步 requests.get，避免阻塞 FastAPI 事件循环（兼容 Python 3.8）。"""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None,
        lambda: requests.get(url, headers=headers, timeout=timeout, **kwargs),
    )


def build_stealth_headers(cookie: str) -> Dict[str, str]:
    """构造更接近官网的请求头，提升成功率"""
    user_agents = [
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    ]
    headers = {
        "Accept": "application/json, text/plain, */*",
        "Accept-Encoding": "gzip, deflate, br, zstd",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8,zh-TW;q=0.7",
        "Cache-Control": "no-cache",
        "Cookie": cookie,
        "Origin": "https://wx.zsxq.com",
        "Pragma": "no-cache",
        "Priority": "u=1, i",
        "Referer": "https://wx.zsxq.com/",
        "Sec-Ch-Ua": "\"Google Chrome\";v=\"137\", \"Chromium\";v=\"137\", \"Not/A)Brand\";v=\"24\"",
        "Sec-Ch-Ua-Mobile": "?0",
        "Sec-Ch-Ua-Platform": "\"Windows\"",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-site",
        "User-Agent": random.choice(user_agents),
        "X-Aduid": "a3be07cd6-dd67-3912-0093-862d844e7fe",
        "X-Request-Id": f"dcc5cb6ab-1bc3-8273-cc26-{random.randint(100000000000, 999999999999)}",
        "X-Signature": "733fd672ddf6d4e367730d9622cdd1e28a4b6203",
        "X-Timestamp": str(int(time.time())),
        "X-Version": "2.77.0",
    }
    return headers


def _open_local_topics_db(group_id: str, readonly: bool = False) -> ZSXQDatabase:
    path_manager = get_db_path_manager()
    db_path = path_manager.get_topics_db_path(str(group_id))
    if not os.path.exists(db_path):
        raise HTTPException(status_code=404, detail=f"群组 {group_id} 本地话题数据库不存在")
    # 页面侧只读接口（详情/统计/列表）走 mode=ro 连接：不建表、不迁移，
    # 不会在 1.4 GB 的库上拿写事务，避免把采集写入顶成 database is locked。
    return ZSXQDatabase(db_path, readonly=readonly)


def _open_local_files_db(group_id: str) -> ZSXQFileDatabase:
    path_manager = get_db_path_manager()
    db_path = path_manager.get_files_db_path(str(group_id))
    if not os.path.exists(db_path):
        raise HTTPException(status_code=404, detail=f"群组 {group_id} 本地文件数据库不存在")
    return ZSXQFileDatabase(db_path)


_page_outbound_cache: Dict[str, Dict[str, Any]] = {}
_page_outbound_cache_lock = threading.Lock()


def _page_cache_get(kind: str, key: str, ttl: float) -> Optional[Dict[str, Any]]:
    """取页面出网缓存；过期或不存在返回 None。"""
    with _page_outbound_cache_lock:
        entry = _page_outbound_cache.get(f"{kind}:{key}")
        if not entry:
            return None
        if time.time() - float(entry.get("at", 0.0)) >= ttl:
            return None
        return entry.get("value")


def _page_cache_put(kind: str, key: str, value: Dict[str, Any]) -> None:
    with _page_outbound_cache_lock:
        _page_outbound_cache[f"{kind}:{key}"] = {"value": value, "at": time.time()}


def clear_page_outbound_cache() -> None:
    """测试/重新登录后清空页面出网缓存。"""
    with _page_outbound_cache_lock:
        _page_outbound_cache.clear()


def _runtime_settings() -> Dict[str, Any]:
    """读取 [runtime] 后台刷新参数（带 2 秒缓存，页面轮询也不会反复读盘）。"""
    return load_runtime_settings(load_config)


def _note_rate_limit(source: str) -> None:
    """登记一次 1059 并写一条可追溯的日志（哪个入口触发了冷却）。"""
    seconds = rate_limit_guard.mark_1059(source)
    log_warning(
        f"平台风控 code=1059（来源 {source}）：进入 {int(seconds)} 秒账号级冷却，"
        f"后台探测与页面请求在冷却期内让路"
    )


def _apply_probe_gate(via_user: bool = False) -> None:
    """后台探测出网前的闸门（`[runtime] share_request_gate`，默认关闭）。

    - 用户手动触发（`via_user=True`）直接放行；
    - 等待有上限，超时由 `request_gate` 降级放行，绝不把请求卡成超时错误。
    """
    if via_user:
        return
    try:
        settings = _runtime_settings()
        if not settings.get("share_request_gate"):
            return
        request_gate.wait_for_turn(
            float(settings.get("gate_min_interval") or 0.0),
            float(settings.get("gate_wait_timeout") or 0.0),
        )
    except Exception:
        # 闸门是优化项，任何异常都不该影响真正的请求
        return


def _validate_public_https_url(url: str) -> str:
    """校验任意公网 HTTPS 地址；文章外站抓取不能访问本机、内网或元数据服务。"""
    if not isinstance(url, str) or not url.strip() or len(url) > 8192:
        raise ValueError("外部文章 URL 无效")
    if any(ord(character) < 32 or ord(character) == 127 for character in url):
        raise ValueError("外部文章 URL 包含非法控制字符")
    parsed = urlparse(url)
    try:
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError as exc:
        raise ValueError("外部文章 URL 格式无效") from exc
    if parsed.scheme != "https" or not host or parsed.username is not None or parsed.password is not None:
        raise ValueError("外部文章 URL 必须是不含凭据的 HTTPS 地址")
    if port not in (None, 443):
        raise ValueError("外部文章 URL 仅允许默认 HTTPS 端口")
    try:
        addresses = socket.getaddrinfo(host, port or 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError("外部文章域名解析失败") from exc
    if not addresses:
        raise ValueError("外部文章域名解析失败")
    for address in addresses:
        try:
            resolved_ip = ipaddress.ip_address(address[4][0].split("%", 1)[0])
        except ValueError as exc:
            raise ValueError("外部文章域名解析结果无效") from exc
        if not resolved_ip.is_global:
            raise ValueError("外部文章域名解析到非公网地址")
    return url


async def _async_get_public_https(url: str, headers: Optional[Dict[str, str]] = None, **kwargs):
    """手动跟随公网 HTTPS 重定向；跨站时剥离凭据和敏感请求头。"""
    kwargs["allow_redirects"] = False
    current_url = _validate_public_https_url(url)
    request_headers = dict(headers or {})
    initial_parsed = urlparse(current_url)
    previous_origin: Optional[Tuple[str, str, int]] = (
        initial_parsed.scheme.lower(), (initial_parsed.hostname or "").lower(), initial_parsed.port or 443,
    )
    for _ in range(6):
        response = await async_requests_get(current_url, headers=request_headers, **kwargs)
        if response.status_code not in (301, 302, 303, 307, 308):
            return response
        location = response.headers.get("Location", "")
        response.close()
        if not location:
            raise ValueError("文件下载重定向缺少 Location")
        current_url = _validate_public_https_url(urljoin(current_url, location))
        parsed = urlparse(current_url)
        origin = (parsed.scheme.lower(), (parsed.hostname or "").lower(), parsed.port or 443)
        if previous_origin is not None and origin != previous_origin:
            request_headers = {
                name: value for name, value in request_headers.items()
                if name.lower() not in {
                    "cookie", "authorization", "x-api-token", "x-signature",
                    "origin", "referer", "host",
                }
            }
        previous_origin = origin
    raise ValueError("文件下载重定向次数过多")


def _download_markdown_response(markdown: str, filename_stem: str):
    """Build a Markdown file download response."""
    file_path = write_temp_markdown_file(markdown, filename_stem)
    filename = f"{safe_filename(filename_stem)}.md"
    return FileResponse(
        file_path,
        media_type="text/markdown; charset=utf-8",
        filename=filename,
    )
