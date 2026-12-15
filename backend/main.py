"""
知识星球数据采集器 - FastAPI 后端服务
提供RESTful API接口来操作现有的爬虫功能
"""

import os
import sys
import asyncio
import base64
import gc
import ipaddress
import shutil
import io
import posixpath
import socket
import sqlite3
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import zipfile
from typing import Dict, Any, Iterable, Optional, List, Literal, NamedTuple, Tuple, Callable
from datetime import datetime
from contextlib import asynccontextmanager
import json
import re
import requests

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, Response, FileResponse
from pydantic import BaseModel, Field, field_validator
from starlette.background import BackgroundTask
import uvicorn
import mimetypes
import random
import secrets
import time
from urllib.parse import parse_qs, urljoin, urlparse


async def async_requests_get(url, headers=None, timeout=30, **kwargs):
    """在线程池执行同步 requests.get，避免阻塞 FastAPI 事件循环（兼容 Python 3.8）。"""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None,
        lambda: requests.get(url, headers=headers, timeout=timeout, **kwargs),
    )


# 添加项目根目录到 Python 路径（后端代码位于 backend 包内）
try:
    from .packaged_path import ensure_ca_bundle, get_data_dir, get_project_root
    project_root = get_project_root()
    data_dir = get_data_dir()
    # 启动即固定 CA 证书位置：打包临时目录被清理后 requests 会整体失效
    ensure_ca_bundle()
except ImportError:
    project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
    data_dir = project_root
if project_root not in sys.path:
    sys.path.append(project_root)

# 导入现有的业务逻辑模块
from .zsxq_interactive_crawler import ZSXQInteractiveCrawler, load_config
from .crawl_pacing import (
    CRAWL_SETTING_DEFAULTS,
    CRAWL_SETTING_LIMITS,
    CrawlPacer,
    load_crawl_settings,
    parse_crawl_settings,
    parse_bool_setting,
)
from . import request_gate
from .runtime_settings import (
    RUNTIME_SETTING_DEFAULTS,
    RUNTIME_SETTING_LIMITS,
    invalidate_runtime_settings_cache,
    load_runtime_settings,
    parse_runtime_settings,
)
from .zsxq_database import ZSXQDatabase
from .zsxq_file_database import ZSXQFileDatabase
from .db_path_manager import get_db_path_manager
from .task_params_store import (
    delete_task_params,
    get_task_params,
    save_task_params,
)
from . import accounts_sql_manager as accounts_sql_module
from . import account_info_db as account_info_module
from . import image_cache_manager as image_cache_module
from .image_cache_manager import get_image_cache_manager
from . import image_blob_store as image_blob_module
from . import image_request_pool as image_request_pool
from . import image_backfill_progress as image_backfill_progress
from . import secret_store
from .runtime_state import (
    MAX_RETAINED_FINISHED_TASKS,
    RESTORED_TASK_LOG_LIMIT,
    TASK_LOG_MEMORY_LIMIT,
    _GROUP_EXCLUSIVE_TASK_TYPES,
    _active_group_tasks,
    _background_asyncio_task_ids,
    _background_asyncio_tasks,
    _background_threads,
    _background_threads_lock,
    _group_mutations_in_progress,
    _shutdown_event,
    _task_worker_events,
    current_tasks,
    export_state,
    export_state_lock,
    file_downloader_instances,
    import_progress,
    import_progress_lock,
    sse_connections,
    task_log_metadata,
    task_log_offsets,
    task_log_sequences,
    task_logs,
    task_pause_events,
    task_state_lock,
    task_stop_flags,
)

# 兼容旧调用名：进度更新函数集中定义在 runtime_state，main 里保留别名。
from .runtime_state import (  # noqa: E402
    bump_data_revision,
    get_data_revision,
    set_export_state as _set_export_state,
    set_import_progress as _set_import_progress,
)
# 使用SQL账号管理器
from .accounts_sql_manager import get_accounts_sql_manager
from .account_info_db import get_account_info_db
from .zsxq_columns_database import ZSXQColumnsDatabase
from . import import_merge as import_merge_module
from .logger_config import (
    bind_context,
    ensure_configured,
    log_debug,
    log_error,
    log_exception,
    list_task_log_files,
    log_info,
    log_task_event,
    redact_sensitive,
    log_warning,
    read_task_log_file,
)
from .zsxq_retry import (
    GLOBAL_API_MAX_RETRIES,
    is_global_retry_code,
    normalize_error_code,
    retry_wait_seconds,
    should_retry_api_code,
)
from . import rate_limit_guard
from . import outbound_queue
from .zsxq_request_profiles import (
    build_zsxq_file_stream_headers,
    build_zsxq_mobile_headers,
    is_mobile_only_error,
)
from .zsxq_markdown_exporter import (
    article_html_to_markdown,
    column_topic_detail_to_markdown,
    safe_filename,
    topic_detail_to_markdown,
    write_temp_markdown_file,
    write_temp_topic_archive,
)
from .download_paths import download_path_candidates, resolve_download_path
from .zsxq_pdf_exporter import build_topics_pdf
from .zsxq_docx_exporter import build_topics_docx
from .license_manager import check_feature_access
from .schedule_manager import (
    ScheduleManager,
    ScheduleSettings,
    ScheduleStatus,
    TimeWindow,
    load_schedule_settings,
    save_schedule_settings,
)

# 初始化日志系统
ensure_configured()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理：启动时扫描本地群"""
    # 启动时执行
    ca_bundle = os.environ.get("REQUESTS_CA_BUNDLE") or ""
    if ca_bundle and os.path.isfile(ca_bundle):
        log_info(f"应用启动: CA 证书={ca_bundle}")
    else:
        log_warning("应用启动: 未找到可用的 CA 证书，HTTPS 请求可能失败")
    try:
        log_info("应用启动: 开始扫描本地群")
        await asyncio.to_thread(scan_local_groups)
        log_info("应用启动: 本地群扫描完成")
    except Exception as e:
        log_error(f"应用启动: 本地群扫描失败: {e}", exception=e)

    # 配置里的 Cookie 坏了（半截 token / 已 401）而账号库里有可用登录态时，
    # 启动就把它修好，否则首屏「平台群同步」每次都要白打一次必然 401 的请求。
    try:
        heal_result = await asyncio.to_thread(_heal_config_cookie)
        if heal_result == "healed":
            log_info("应用启动: 已用账号管理中的有效 Cookie 修复 config.toml")
    except Exception as e:
        log_warning(f"应用启动: 检查 config.toml Cookie 失败（不影响启动）: {e}")

    # 启动定时采集+下载调度器
    global _schedule_manager
    try:
        _schedule_manager = ScheduleManager(
            trigger=trigger_scheduled_cycle,
            logger=lambda message: log_info(message),
        )
        _schedule_manager.start()
        log_info("应用启动: 定时调度器已启动")
    except Exception as e:
        log_error(f"应用启动: 定时调度器启动失败: {e}", exception=e)

    # 续跑上次没跑完的图片入库：进程被重启时剩余图片需要自动接着入库
    try:
        await asyncio.to_thread(resume_incomplete_image_backfills)
    except Exception as e:
        log_error(f"应用启动: 图片入库续跑失败: {e}", exception=e)

    try:
        yield
    finally:
        await _shutdown_runtime()
        log_info("应用关闭: lifespan 退出")


app = FastAPI(
    title="知识星球数据采集器 API",
    description="为知识星球数据采集器提供RESTful API接口",
    version="1.0.0",
    lifespan=lifespan
)

from .license_routes import router as license_router  # noqa: E402

app.include_router(license_router)

# Electron 启动时通过环境变量注入随机令牌；直接运行后端未设置令牌时保持兼容。
API_TOKEN = os.getenv("ZSXQ_API_TOKEN", "").strip()


@app.middleware("http")
async def require_api_token(request: Request, call_next):
    """为桌面端本机 API 增加令牌校验，阻止局域网页面和恶意网站调用。"""
    if not API_TOKEN or request.method == "OPTIONS" or request.url.path == "/api/health":
        return await call_next(request)

    supplied_token = request.headers.get("X-API-Token") or request.query_params.get("access_token", "")
    if not supplied_token or not secrets.compare_digest(supplied_token.encode("utf-8"), API_TOKEN.encode("utf-8")):
        return Response(
            status_code=401,
            content='{"detail":"Unauthorized"}',
            media_type="application/json",
        )
    return await call_next(request)


# 配置CORS；鉴权使用 X-API-Token，不依赖 Cookie，因此关闭凭据模式。
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # 令牌鉴权下允许任意源，无令牌请求仍会被拒绝
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def log_http_requests(request: Request, call_next):
    """记录每个 HTTP 请求的关键诊断信息。"""
    request_id = request.headers.get("X-Request-ID") or f"req_{int(time.time() * 1000)}_{random.randint(1000, 9999)}"
    request_logger = bind_context(request_id=request_id)
    started_at = time.perf_counter()
    client_host = request.client.host if request.client else "-"
    method = request.method
    path = request.url.path

    request_logger.debug(
        "HTTP request started: method={} path={} client={}",
        method,
        path,
        client_host,
    )

    try:
        response = await call_next(request)
    except Exception as exc:
        duration_ms = (time.perf_counter() - started_at) * 1000
        request_logger.opt(exception=exc).error(
            "HTTP request failed: method={} path={} duration_ms={:.2f} client={}",
            method,
            path,
            duration_ms,
            client_host,
        )
        raise

    duration_ms = (time.perf_counter() - started_at) * 1000
    response.headers["X-Request-ID"] = request_id
    level = "ERROR" if response.status_code >= 500 else "WARNING" if response.status_code >= 400 else "INFO"
    request_logger.log(
        level,
        "HTTP request finished: method={} path={} status={} duration_ms={:.2f} client={}",
        method,
        path,
        response.status_code,
        duration_ms,
        client_host,
    )
    return response


def require_export_license() -> None:
    """导出类接口的授权闸门。

    试用到期或授权无效时返回 403。是否真的拦截由
    `license_manager.enforcement_enabled()` 决定（打包版开启、源码运行关闭），
    这样开发与自动化测试不受授权状态影响。
    """
    decision = check_feature_access("export")
    if not decision["allowed"]:
        raise HTTPException(status_code=403, detail=decision["reason"])


# 全局变量存储爬虫实例和任务状态
crawler_instance: Optional[ZSXQInteractiveCrawler] = None
task_counter = 0

# 任务/日志/SSE 等进程内共享状态集中在 backend/runtime_state.py：
# 新路由从这里 import，不要再往 main.py 里加模块级容器。

# 定时采集+下载调度器（在 lifespan 中启动）
_schedule_manager: Optional[ScheduleManager] = None

# =========================
# 本地群扫描（output 目录）
# =========================

# 可配置：默认 <数据目录>/output；可通过环境变量 OUTPUT_DIR 覆盖
LOCAL_OUTPUT_DIR = os.environ.get("OUTPUT_DIR", "output")
if not os.path.isabs(LOCAL_OUTPUT_DIR):
    # 打包/绿色版下不能落到只读的程序目录，必须跟随 ZSXQ_DATA_DIR
    LOCAL_OUTPUT_DIR = os.path.join(data_dir, LOCAL_OUTPUT_DIR)
# 处理上限保护，默认 10000；可通过 LOCAL_GROUPS_SCAN_LIMIT 覆盖
try:
    LOCAL_SCAN_LIMIT = int(os.environ.get("LOCAL_GROUPS_SCAN_LIMIT", "10000"))
except Exception:
    LOCAL_SCAN_LIMIT = 10000

# 本地群缓存
_local_groups_cache = {
    "ids": set(),     # set[int]
    "scanned_at": 0.0 # epoch 秒
}
# 目录扫描 TTL：首页刷新不必每次都列目录
try:
    LOCAL_GROUPS_CACHE_TTL_SECONDS = float(os.environ.get("LOCAL_GROUPS_CACHE_TTL", "15"))
except Exception:
    LOCAL_GROUPS_CACHE_TTL_SECONDS = 15.0
# 群目录占用统计缓存（os.walk 代价高，写入类操作会主动失效）
try:
    GROUP_STORAGE_CACHE_TTL_SECONDS = float(os.environ.get("GROUP_STORAGE_CACHE_TTL", "60"))
except Exception:
    GROUP_STORAGE_CACHE_TTL_SECONDS = 60.0
_group_storage_cache: Dict[str, Any] = {"built_at": 0.0, "sizes": {}}
_group_storage_cache_lock = threading.Lock()


def _safe_listdir(path: str):
    """安全列目录，异常不抛出，返回空列表并告警"""
    try:
        return os.listdir(path)
    except Exception as e:
        print(f"⚠️ 无法读取目录 {path}: {e}")
        return []


def _collect_numeric_dirs(base: str, limit: int) -> set:
    """
    扫描 base 的一级子目录，收集纯数字目录名（^\\d+$）作为群ID。
    忽略：非目录、软链接、隐藏目录（以 . 开头）。
    """
    ids = set()
    if not base:
        return ids

    base_abs = os.path.abspath(base)
    if not (os.path.exists(base_abs) and os.path.isdir(base_abs)):
        # 视为空集合，不报错
        print(f"⚠️ 目录不存在或不可读: {base_abs}，视为空集合")
        return ids

    processed = 0
    for name in _safe_listdir(base_abs):
        # 隐藏目录
        if not name or name.startswith('.'):
            continue

        path = os.path.join(base_abs, name)
        try:
            # 软链接/非目录忽略
            if os.path.islink(path) or not os.path.isdir(path):
                continue

            # 仅纯数字目录名
            if name.isdigit():
                ids.add(int(name))
                processed += 1
                if processed >= limit:
                    print(f"⚠️ 子目录数量超过上限 {limit}，已截断")
                    break
        except Exception:
            # 单项失败安全降级
            continue

    return ids


def scan_local_groups(output_dir: str = None, limit: int = None) -> set:
    """
    扫描本地 output 的一级子目录，获取群ID集合。
    同时兼容 output/databases 结构（如存在）。
    同步执行（用于手动刷新或强制刷新），异常安全降级。
    """
    try:
        odir = output_dir or LOCAL_OUTPUT_DIR
        lim = int(limit or LOCAL_SCAN_LIMIT)

        # 主路径：仅扫描 output 的一级子目录
        ids_primary = _collect_numeric_dirs(odir, lim)

        # 兼容路径：output/databases 的一级子目录（若存在）
        ids_secondary = _collect_numeric_dirs(os.path.join(odir, "databases"), lim)

        ids = set(ids_primary) | set(ids_secondary)

        # 更新缓存（写入新集合对象，避免与正在遍历的读者共享同一个 set）
        _local_groups_cache["ids"] = set(ids)
        _local_groups_cache["scanned_at"] = time.time()

        return ids
    except Exception as e:
        print(f"⚠️ 本地群扫描异常: {e}")
        # 安全降级为旧缓存
        return set(_local_groups_cache.get("ids", set()))


def get_cached_local_group_ids(force_refresh: bool = False) -> set:
    """
    获取缓存中的本地群ID集合；可选强制刷新。
    未扫描过、要求强更，或缓存超过 TTL 时触发同步扫描。
    """
    scanned_at = float(_local_groups_cache.get("scanned_at") or 0.0)
    stale = (time.time() - scanned_at) > LOCAL_GROUPS_CACHE_TTL_SECONDS
    if force_refresh or stale or not _local_groups_cache.get("ids"):
        return scan_local_groups()
    return set(_local_groups_cache.get("ids", set()))


def _group_storage_sizes_for(local_ids: Iterable, allow_walk: bool = True) -> Dict[int, int]:
    """按 TTL 缓存每个群的磁盘占用，避免首页每次刷新都整目录遍历。

    体积统计需要 `os.walk` 整棵群目录（图片 BLOB、视频、下载文件），代价随数据量线性增长。
    采集/下载会改变占用，因此写入类操作调用 `_invalidate_group_storage_cache()` 主动失效。

    allow_walk=False 时只用已有缓存、缺失的记 0：用于「本地优先」的冷启动快照，
    先把界面画出来，具体占用等后台完整刷新补上。
    """
    now = time.time()
    with _group_storage_cache_lock:
        if now - float(_group_storage_cache.get("built_at") or 0.0) <= GROUP_STORAGE_CACHE_TTL_SECONDS:
            cached: Dict[int, int] = dict(_group_storage_cache.get("sizes") or {})
            missing = [int(gid) for gid in local_ids if int(gid) not in cached]
            if not missing:
                return cached
            if not allow_walk:
                return {**{int(gid): 0 for gid in local_ids}, **cached}
        else:
            if not allow_walk:
                return {int(gid): 0 for gid in local_ids}
            cached = {}
            missing = [int(gid) for gid in local_ids]

        sizes = dict(cached)
        for gid in missing:
            sizes[gid] = _get_group_storage_size(str(gid))
        _group_storage_cache["sizes"] = sizes
        _group_storage_cache["built_at"] = time.time()
        return sizes


def _invalidate_group_storage_cache() -> None:
    """群组目录内容发生变化后，让占用统计在下一次请求时重算。"""
    with _group_storage_cache_lock:
        _group_storage_cache["built_at"] = 0.0
        _group_storage_cache["sizes"] = {}


# Pydantic模型定义
class ConfigModel(BaseModel):
    cookie: Optional[str] = Field(default=None, description="知识星球Cookie；留空表示不修改")
    group_id: Optional[str] = Field(default=None, description="命令行模式群组ID；留空表示不修改")
    download_dir: Optional[str] = Field(default=None, description="下载目录")
    database_path: Optional[str] = Field(default=None, description="自定义数据库路径；空字符串表示恢复自动管理")


def _toml_literal(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


def _upsert_toml_value(
    text: str,
    section: str,
    key: str,
    value: Any,
    *,
    comment_if_empty: bool = False,
) -> str:
    """在保留其它配置与注释的前提下更新一个 TOML 标量字段。"""
    lines = text.splitlines()
    section_re = re.compile(r"^\s*\[\s*" + re.escape(section) + r"\s*\]\s*(?:#.*)?$")
    key_re = re.compile(r"^\s*" + re.escape(key) + r"\s*=")
    commented_key_re = re.compile(r"^\s*#\s*" + re.escape(key) + r"\s*=")
    literal = _toml_literal(value)
    empty_value = value == "" or value is None
    replacement = f"# {key} = {literal}" if comment_if_empty and empty_value else f"{key} = {literal}"

    section_start = -1
    for index, line in enumerate(lines):
        if section_re.match(line):
            section_start = index
            break

    if section_start >= 0:
        section_end = len(lines)
        for index in range(section_start + 1, len(lines)):
            if re.match(r"^\s*\[", lines[index]):
                section_end = index
                break

        for index in range(section_start + 1, section_end):
            if key_re.match(lines[index]):
                lines[index] = replacement
                return "\n".join(lines) + ("\n" if text.endswith("\n") else "")

        for index in range(section_start + 1, section_end):
            if commented_key_re.match(lines[index]):
                lines[index] = replacement
                return "\n".join(lines) + ("\n" if text.endswith("\n") else "")

        insert_at = section_end
        while insert_at > section_start + 1 and not lines[insert_at - 1].strip():
            insert_at -= 1
        lines.insert(insert_at, replacement)
        return "\n".join(lines) + ("\n" if text.endswith("\n") else "")

    if lines and lines[-1].strip():
        lines.append("")
    lines.append(f"[{section}]")
    lines.append(replacement)
    return "\n".join(lines) + "\n"


def _get_writable_config_path() -> str:
    try:
        from .packaged_path import get_config_path
        return get_config_path()
    except ImportError:
        return os.path.join(project_root, "config.toml")


def _read_config_text(config_path: str) -> str:
    if not os.path.exists(config_path):
        return "[auth]\n[download]\n[database]\n[crawl]\n"
    with open(config_path, "r", encoding="utf-8") as f:
        return f.read()


class CrawlHistoricalRequest(BaseModel):
    pages: int = Field(default=10, ge=1, le=1000, description="爬取页数")
    per_page: int = Field(default=20, ge=1, le=100, description="每页数量")
    crawlIntervalMin: Optional[float] = Field(default=None, ge=1.0, le=60.0, description="爬取间隔最小值(秒)")
    crawlIntervalMax: Optional[float] = Field(default=None, ge=1.0, le=60.0, description="爬取间隔最大值(秒)")
    longSleepIntervalMin: Optional[float] = Field(default=None, ge=60.0, le=3600.0, description="长休眠间隔最小值(秒)")
    longSleepIntervalMax: Optional[float] = Field(default=None, ge=60.0, le=3600.0, description="长休眠间隔最大值(秒)")
    pagesPerBatch: Optional[int] = Field(default=None, ge=5, le=50, description="每批次页面数")

class CrawlSettingsRequest(BaseModel):
    crawlIntervalMin: Optional[float] = Field(default=None, ge=1.0, le=60.0, description="爬取间隔最小值(秒)")
    crawlIntervalMax: Optional[float] = Field(default=None, ge=1.0, le=60.0, description="爬取间隔最大值(秒)")
    longSleepIntervalMin: Optional[float] = Field(default=None, ge=60.0, le=3600.0, description="长休眠间隔最小值(秒)")
    longSleepIntervalMax: Optional[float] = Field(default=None, ge=60.0, le=3600.0, description="长休眠间隔最大值(秒)")
    pagesPerBatch: Optional[int] = Field(default=None, ge=5, le=50, description="每批次页面数")

class FileDownloadRequest(BaseModel):
    max_files: Optional[int] = Field(default=None, description="最大下载文件数")
    sort_by: str = Field(default="download_count", description="排序方式: download_count 或 create_time")
    status_filter: str = Field(default="pending", min_length=1, max_length=32, pattern=r"^[a-z_]+$", description="数据库下载状态筛选")
    file_ids: Optional[List[str]] = Field(default=None, description="仅下载指定文件ID，ID按字符串传递以避免精度丢失")
    collect_mode: Optional[Literal["latest", "range", "none"]] = Field(default=None, description="下载前的文件列表刷新模式，none 表示跳过收集")
    start_time: Optional[str] = Field(default=None, description="按时间下载的开始时间，支持 YYYY-MM-DD 或 ISO8601")
    end_time: Optional[str] = Field(default=None, description="按时间下载的结束时间，默认当前时间")
    last_days: Optional[int] = Field(default=None, ge=1, le=3650, description="按时间下载最近N天")
    download_interval: Optional[float] = Field(default=None, ge=0.1, le=300.0, description="单次下载间隔（秒）；留空则跟随系统设置")
    long_sleep_interval: Optional[float] = Field(default=None, ge=10.0, le=3600.0, description="长休眠间隔（秒）；留空则跟随系统设置")
    files_per_batch: Optional[int] = Field(default=None, ge=1, le=100, description="下载多少文件后触发长休眠；留空则跟随系统设置")
    # 随机间隔范围参数（可选）
    download_interval_min: Optional[float] = Field(default=None, ge=1.0, le=300.0, description="随机下载间隔最小值（秒）")
    download_interval_max: Optional[float] = Field(default=None, ge=1.0, le=300.0, description="随机下载间隔最大值（秒）")
    long_sleep_interval_min: Optional[float] = Field(default=None, ge=10.0, le=3600.0, description="随机长休眠间隔最小值（秒）")
    long_sleep_interval_max: Optional[float] = Field(default=None, ge=10.0, le=3600.0, description="随机长休眠间隔最大值（秒）")

    @field_validator("file_ids")
    @classmethod
    def normalize_file_ids(cls, value: Optional[List[str]]) -> Optional[List[str]]:
        if value is None:
            return None
        normalized = [file_id.strip() for file_id in value]
        if any(not file_id for file_id in normalized):
            raise ValueError("file_ids 不能包含空ID")
        return normalized

class ScheduleWindowModel(BaseModel):
    start: str = Field(default="08:00", description="时间段开始 HH:MM")
    end: str = Field(default="22:00", description="时间段结束 HH:MM")


class ScheduleSettingsRequest(BaseModel):
    enabled: bool = Field(default=False, description="是否启用定时采集+下载")
    windows: List[ScheduleWindowModel] = Field(default_factory=list, description="每天的时间段列表")
    interval_min: int = Field(default=5, ge=1, le=1440, description="随机间隔最小值(分钟)")
    interval_max: int = Field(default=15, ge=1, le=1440, description="随机间隔最大值(分钟)")
    group_ids: List[str] = Field(default_factory=list, description="要定时的群组ID，空表示全部本地群")
    run_crawl: bool = Field(default=True, description="是否采集")
    run_download: bool = Field(default=True, description="是否下载")
    keep_logs: bool = Field(default=True, description="是否保留每次采集的日志")
    runs_per_window: int = Field(default=1, ge=1, le=100, description="每个时段采集次数")
    catch_up_missed_windows: bool = Field(
        default=True,
        description="启动时补跑当天已错过且未执行过的时段",
    )


class ColumnsSettingsRequest(BaseModel):
    """专栏采集设置请求"""
    crawlIntervalMin: Optional[float] = Field(default=2.0, ge=1.0, le=60.0, description="采集间隔最小值(秒)")
    crawlIntervalMax: Optional[float] = Field(default=5.0, ge=1.0, le=60.0, description="采集间隔最大值(秒)")
    longSleepIntervalMin: Optional[float] = Field(default=30.0, ge=10.0, le=600.0, description="长休眠间隔最小值(秒)")
    longSleepIntervalMax: Optional[float] = Field(default=60.0, ge=10.0, le=600.0, description="长休眠间隔最大值(秒)")
    itemsPerBatch: Optional[int] = Field(default=10, ge=3, le=50, description="每批次处理数量")
    downloadFiles: Optional[bool] = Field(default=True, description="是否下载文件")
    downloadVideos: Optional[bool] = Field(default=False, description="已停用：视频不下载、不入库，仅缓存封面")
    downloadImages: Optional[bool] = Field(default=None, description="是否下载图片")
    cacheImages: Optional[bool] = Field(default=None, description="兼容旧字段，语义同 downloadImages")
    incrementalMode: Optional[bool] = Field(default=False, description="增量模式：跳过已存在的文章详情")

class DigestFetchRequest(BaseModel):
    """精华主题采集设置。

    精华主题由平台侧标记（topic.digested=true），只能通过 ``scope=digests``
    读取；这里只需要节奏参数，复用与专栏采集一致的范围校验。
    """
    crawlIntervalMin: Optional[float] = Field(default=2.0, ge=1.0, le=60.0, description="采集间隔最小值(秒)")
    crawlIntervalMax: Optional[float] = Field(default=5.0, ge=1.0, le=60.0, description="采集间隔最大值(秒)")
    longSleepIntervalMin: Optional[float] = Field(default=30.0, ge=10.0, le=600.0, description="长休眠间隔最小值(秒)")
    longSleepIntervalMax: Optional[float] = Field(default=60.0, ge=10.0, le=600.0, description="长休眠间隔最大值(秒)")
    itemsPerBatch: Optional[int] = Field(default=10, ge=3, le=50, description="每批次处理数量")


class FavoritesFetchRequest(BaseModel):
    """补采缺失收藏：一次补多少条（每条一次详情请求，走采集节流）。"""
    limit: Optional[int] = Field(default=50, ge=1, le=500, description="单轮最多补采条数")


class MustReadColumnsRequest(BaseModel):
    """必看专栏清单更新请求。

    平台 ``columns`` 接口不支持按「必看」过滤，实测未知 scope 会被忽略并返回
    全部专栏（用 ``scope=__nonsense__`` 对照确认），因此「必看」只能作为本地
    标记保存：这里只提交被选中的 column_id 列表。
    """
    column_ids: List[str] = Field(default_factory=list, max_length=200, description="被标记为必看的专栏ID列表")


class AccountCreateRequest(BaseModel):
    cookie: str = Field(..., description="账号Cookie")
    name: Optional[str] = Field(default=None, description="账号名称")

class AssignGroupAccountRequest(BaseModel):
    account_id: str = Field(..., description="账号ID")

class TopicsPdfExportRequest(BaseModel):
    group_id: str = Field(..., description="群组ID")
    mode: Literal["selected", "first", "all"] = Field(default="selected", description="打印范围")
    topic_ids: List[str] = Field(default_factory=list, max_length=5000, description="选中话题ID列表")
    count: Optional[int] = Field(default=None, ge=1, le=5000, description="打印最新前N个话题")
    search: Optional[str] = Field(default=None, description="按当前搜索词筛选打印范围")
    tag_id: Optional[int] = Field(default=None, description="按当前标签筛选打印范围")
    include_comments: bool = Field(default=True, description="是否包含话题下的回答/评论")
    format: Literal["pdf", "docx"] = Field(default="pdf", description="导出格式：pdf 或 docx")
    include_images: bool = Field(default=False, description="是否把话题图片嵌入文档（仅 docx 支持）")

    @field_validator("group_id", mode="before")
    @classmethod
    def _normalize_group_id(cls, value: Any) -> Any:
        """前端可能以 JSON 数字传入社群 ID，统一转成字符串（Pydantic v2 不再隐式 int→str）。"""
        if value is None:
            return value
        return str(value).strip()

class GroupInfo(BaseModel):
    group_id: int
    name: str
    type: str
    background_url: Optional[str] = None
    owner: Optional[dict] = None
    statistics: Optional[dict] = None

class TaskResponse(BaseModel):
    task_id: str
    status: str  # pending, running, completed, failed
    message: str
    result: Optional[Dict[str, Any]] = None
    created_at: datetime
    updated_at: datetime

# 辅助函数
def get_crawler(log_callback=None) -> ZSXQInteractiveCrawler:
    """获取爬虫实例"""
    global crawler_instance
    if crawler_instance is None:
        config = load_config()
        if not config:
            raise HTTPException(status_code=500, detail="配置文件加载失败")

        auth_config = config.get('auth', {})

        # 与首页/同步共用同一套 Cookie 解析：config.toml 里的值坏了要能回退账号库
        cookie = get_primary_cookie() or ''
        group_id = auth_config.get('group_id', '')

        if cookie == "your_cookie_here" or group_id == "your_group_id_here" or not cookie or not group_id:
            raise HTTPException(status_code=400, detail="请先在config.toml中配置Cookie和群组ID")

        # 使用路径管理器获取数据库路径
        path_manager = get_db_path_manager()
        db_path = path_manager.get_topics_db_path(group_id)

        crawler_instance = ZSXQInteractiveCrawler(cookie, group_id, db_path, log_callback)

    return crawler_instance

def get_crawler_for_group(group_id: str, log_callback=None) -> ZSXQInteractiveCrawler:
    """为指定群组获取爬虫实例"""
    config = load_config()
    if not config:
        raise HTTPException(status_code=500, detail="配置文件加载失败")

    # 自动匹配该群组所属账号，获取对应Cookie
    cookie = get_cookie_for_group(group_id)

    if not cookie or cookie == "your_cookie_here":
        raise HTTPException(status_code=400, detail="未找到可用Cookie，请先在账号管理或config.toml中配置")

    # 使用路径管理器获取指定群组的数据库路径
    path_manager = get_db_path_manager()
    db_path = path_manager.get_topics_db_path(group_id)

    return ZSXQInteractiveCrawler(cookie, group_id, db_path, log_callback)

def get_crawler_safe() -> Optional[ZSXQInteractiveCrawler]:
    """安全获取爬虫实例，配置未设置时返回None"""
    try:
        return get_crawler()
    except HTTPException:
        return None

def _cookie_looks_valid(cookie: Optional[str]) -> bool:
    """粗判一段文本是否像「真 Cookie」。

    真实知识星球 Cookie 至少形如 ``abtest_env=product; zsxq_access_token=xxx``，
    必然含 ``=``。历史上出现过 config.toml 里存的是半截 token / 用户 id
    （16 个字符、没有 ``=``），这种值拿去当 Cookie 只会换来 401，
    还会让「平台群同步」每次白跑一趟并写进错误日志。
    """
    value = (cookie or "").strip()
    if not value or value in ("your_cookie_here", "***", "未配置"):
        return False
    if "=" not in value or len(value) < 20:
        return False
    return bool(re.search(r"[A-Za-z0-9_\-]+\s*=\s*[^;\s]+", value))


def get_primary_cookie() -> Optional[str]:
    """
    获取当前优先使用的Cookie：
    1. 若 config.toml 中存在**看起来有效**且未被判定 401 的登录 Cookie，则优先使用它
    2. 否则回退到账号管理中的账号 Cookie（优先最近探测成功的）
    """
    # 1. config.toml 中的当前登录 Cookie
    try:
        config = load_config()
        if config:
            auth_config = config.get("auth", {}) or {}
            cookie = (auth_config.get("cookie") or "").strip()
            if _cookie_looks_valid(cookie) and not _cookie_is_known_invalid(cookie):
                return cookie
    except Exception:
        pass

    # 2. 账号探测里最近确认可用的登录态
    healthy = _healthy_cookie_from_accounts()
    if healthy:
        return healthy

    # 3. 第一个账号
    try:
        sql_mgr = get_accounts_sql_manager()
        first_acc = sql_mgr.get_first_account(mask_cookie=False)
        if first_acc:
            cookie = (first_acc.get("cookie") or "").strip()
            if _cookie_looks_valid(cookie):
                return cookie
    except Exception:
        pass

    return None


def is_configured() -> bool:
    """检查是否已配置至少一个可用的认证Cookie（账号管理或config.toml 均可）"""
    return get_primary_cookie() is not None

def validate_group_id(group_id: str) -> str:
    """统一校验群组 ID，避免路径穿越和无效数据库请求。"""
    normalized = str(group_id)
    if not normalized or not normalized.isascii() or not normalized.isdigit():
        raise HTTPException(status_code=400, detail="社群 ID 格式不正确")
    return normalized


def validate_pagination(page: int, per_page: int, max_per_page: int = 200) -> Tuple[int, int]:
    if page < 1 or page > 1_000_000:
        raise HTTPException(status_code=400, detail="页码超出有效范围")
    if per_page < 1 or per_page > max_per_page:
        raise HTTPException(status_code=400, detail=f"每页数量必须在 1 到 {max_per_page} 之间")
    return page, per_page


def create_task(
    task_type: str,
    description: str,
    group_id: Optional[str] = None,
    group_ids: Optional[List[str]] = None,
    reserve_groups: bool = True,
    params: Optional[Dict[str, Any]] = None,
) -> str:
    """创建新任务；同群采集/下载任务原子互斥，返回 409 而非静默并发。

    `params` 为该任务的完整请求参数（可传 Pydantic 模型或 dict）。它会被写入
    配置库的 `task_params` 表，使重启后仍能回答「上次用的什么参数」。
    """
    global task_counter
    normalized_group_id: Optional[str] = None
    if group_id is not None:
        raw_group_id = str(group_id)
        # 定时多群任务使用显示文案；真实群组 ID 必须通过 group_ids 校验并登记。
        if task_type == "scheduled_cycle" and re.fullmatch(r"\d+ 个群组", raw_group_id):
            normalized_group_id = raw_group_id
        else:
            normalized_group_id = validate_group_id(raw_group_id)

    normalized_group_ids: List[str] = []
    if group_ids is not None:
        normalized_group_ids = list(dict.fromkeys(validate_group_id(item) for item in group_ids))

    exclusive_group_ids = normalized_group_ids or (
        [normalized_group_id]
        if task_type in _GROUP_EXCLUSIVE_TASK_TYPES
        and normalized_group_id
        and normalized_group_id.isascii()
        and normalized_group_id.isdigit()
        else []
    )

    all_group_ids = list(dict.fromkeys(normalized_group_ids + exclusive_group_ids))
    if not reserve_groups:
        exclusive_group_ids = []

    with task_state_lock:
        if _shutdown_event.is_set():
            raise HTTPException(status_code=503, detail="服务正在关闭，无法创建新任务")
        if (
            normalized_group_id in _group_mutations_in_progress
            or "*" in _group_mutations_in_progress
            or any(group in _group_mutations_in_progress for group in all_group_ids)
        ):
            raise HTTPException(status_code=409, detail="本地数据正在删除或重置，请稍后重试")
        for exclusive_group_id in exclusive_group_ids:
            active_task_id = _active_group_tasks.get(exclusive_group_id)
            if active_task_id:
                active_task = current_tasks.get(active_task_id) or {}
                if active_task.get("status") in {"pending", "running", "paused", "stopping"}:
                    raise HTTPException(
                        status_code=409,
                        detail=f"群组 {exclusive_group_id} 已有正在执行的任务: {active_task_id}",
                    )
                _active_group_tasks.pop(exclusive_group_id, None)

        task_counter += 1
        task_id = f"task_{task_counter}_{int(datetime.now().timestamp())}"
        current_tasks[task_id] = {
            "task_id": task_id,
            "type": task_type,
            "status": "pending",
            "message": description,
            "group_id": normalized_group_id,
            "result": None,
            "progress": None,
            "created_at": datetime.now(),
            "updated_at": datetime.now(),
            "started_at": None,
        }
        if all_group_ids:
            current_tasks[task_id]["group_ids"] = all_group_ids
        # 参数同时进内存与数据库：内存供本次运行查询，数据库供重启后追溯
        if params is not None:
            current_tasks[task_id]["params"] = params
        task_logs[task_id] = []
        task_log_sequences[task_id] = 0
        task_stop_flags[task_id] = False
        pause_event = threading.Event()
        pause_event.set()  # set=运行中；clear=已暂停
        task_pause_events[task_id] = pause_event
        if reserve_groups:
            for exclusive_group_id in exclusive_group_ids:
                _active_group_tasks[exclusive_group_id] = task_id
        else:
            # 采集完成后自动入库复用父任务的群租约，避免父任务退出后出现并发空窗。
            for group in all_group_ids:
                owner_id = _active_group_tasks.get(group)
                owner = current_tasks.get(owner_id, {})
                if owner_id and owner.get("status") in {"pending", "running", "paused", "stopping"}:
                    if group in {str(item) for item in (owner.get("group_ids") or [])}:
                        _active_group_tasks[group] = task_id

    # 参数落库放在锁外：SQLite 写入不应延长任务状态锁的持有时间
    if params is not None:
        try:
            save_task_params(
                task_id,
                task_type,
                params=params,
                group_id=normalized_group_id,
                group_ids=all_group_ids,
            )
        except Exception as exc:
            log_warning(f"写入任务参数失败: task_id={task_id}, error={exc}")

    add_task_log(task_id, f"任务创建: {description}")
    return task_id

# 采集/下载日志中的进度特征：页面 3/10、检查页面 3、下载器 【3/10】/【第3个文件】
_PROGRESS_PAGE_RE = re.compile(r"页面\s*(\d+)\s*/\s*(\d+)")
_PROGRESS_DOWNLOAD_RE = re.compile(r"【\s*(\d+)\s*/\s*(\d+)\s*】")
_PROGRESS_DOWNLOAD_SEQUENTIAL_RE = re.compile(r"【第\s*(\d+)\s*个文件】")
_PROGRESS_PAGE_ONLY_RE = re.compile(r"(?:检查)?页面\s*(\d+)")


def set_task_progress(
    task_id: str,
    *,
    percent: Optional[float] = None,
    current: Optional[int] = None,
    total: Optional[int] = None,
    unit: str = "",
) -> None:
    """显式设置任务进度（用于按阶段/群组分摊进度的任务，如多群定时任务）。"""
    task = current_tasks.get(task_id)
    if not task:
        return
    task["progress"] = {
        "percent": percent,
        "current": current,
        "total": total,
        "unit": unit,
    }


def _update_task_progress_from_log(task_id: str, log_message: str) -> None:
    """从任务日志中解析进度并写入 current_tasks，供前端渲染真实进度条。

    爬虫按 `页面 3/10`、`检查页面 3`（无限爬取无总量）输出，
    下载器按 `【3/10】`、`【第3个文件】` 输出；无法确定总量时 percent 为 None。
    多群定时任务有自己的按群进度，跳过页面级解析以免进度倒退。
    """
    task = current_tasks.get(task_id)
    if not task or task.get("status") in ("completed", "failed", "cancelled"):
        return
    # 多群定时任务由 run_scheduled_cycle_task 按“已完成群组数”上报，避免每群从页面 1 重新计数
    if task.get("type") == "scheduled_cycle":
        return

    message = str(log_message)
    current: Optional[int] = None
    total: Optional[int] = None
    unit = ""

    match = _PROGRESS_PAGE_RE.search(message)
    if match:
        current, total, unit = int(match.group(1)), int(match.group(2)), "页"
    else:
        match = _PROGRESS_DOWNLOAD_RE.search(message)
        if match:
            current, total, unit = int(match.group(1)), int(match.group(2)), "个文件"
        else:
            match = _PROGRESS_DOWNLOAD_SEQUENTIAL_RE.search(message)
            if match:
                current, unit = int(match.group(1)), "个文件"
            else:
                match = _PROGRESS_PAGE_ONLY_RE.search(message)
                if match:
                    current, unit = int(match.group(1)), "页"

    if current is None or current <= 0:
        return

    previous = task.get("progress") or {}
    # 重试/无限爬取日志不带总量时沿用已知总量，避免进度条回退成不确定态
    if total is None and previous.get("total") and previous.get("unit") == unit:
        total = int(previous["total"])

    # 同一阶段内进度只允许前进；单位变化（如采集页→下载文件）视为新阶段，允许重新计数
    previous_current = previous.get("current")
    if previous_current is not None and previous.get("unit") == unit and current < int(previous_current):
        return

    percent = round(min(100.0, current * 100.0 / total), 1) if total and total > 0 else None
    task["progress"] = {
        "percent": percent,
        "current": current,
        "total": total,
        "unit": unit,
    }


def add_task_log(task_id: str, log_message: str, group_id: Optional[str] = None):
    """添加任务日志；group_id 用于覆盖落盘归属（多群任务按当前处理的群记录）。"""
    log_message = redact_sensitive(log_message)
    timestamp = datetime.now().strftime("%H:%M:%S")
    formatted_log = f"[{timestamp}] {log_message}"
    with task_state_lock:
        logs = task_logs.setdefault(task_id, [])
        logs.append(formatted_log)
        # 绝对序号 = 该任务累计写入条数（内存可能已被裁剪，不能用 len(logs) 推算）
        task_log_sequences[task_id] = task_log_sequences.get(task_id, 0) + 1
        task_info = current_tasks.get(task_id, {})
        _update_task_progress_from_log(task_id, log_message)
        _trim_task_log_memory_locked(task_id)

    log_level = _infer_task_log_level(log_message)
    try:
        log_task_event(
            task_id,
            log_message,
            level=log_level,
            group_id=group_id if group_id is not None else task_info.get("group_id"),
            task_type=task_info.get("type"),
        )
    except Exception as exc:
        # 任务日志落盘失败不能影响任务本身，错误仍尽量写入全局日志。
        log_error(f"写入任务日志失败: task_id={task_id}, error={exc}", exception=exc)

    # SSE 当前采用有界轮询，保留扩展点供后续主动广播。
    broadcast_log(task_id, formatted_log)


def _restore_task_logs_from_disk(days: int = 7, limit: int = 500) -> None:
    """启动时从磁盘恢复最近任务日志，避免重启后历史日志与历史入口全部为空。

    每个任务只载入最后 `RESTORED_TASK_LOG_LIMIT` 条，避免历史日志把内存撑满；
    `task_log_sequences` 记录该任务的真实总条数，SSE 仍按绝对序号续传。
    """
    restored = 0
    try:
        for task_id, _path, mtime in list_task_log_files(days=days, limit=limit):
            if task_logs.get(task_id):
                continue
            entries = read_task_log_file(task_id, days=days)
            if not entries:
                continue

            task_logs[task_id] = []
            task_log_sequences[task_id] = 0
            for entry in entries[-RESTORED_TASK_LOG_LIMIT:]:
                ts = entry.get("timestamp", "")
                short_ts = ts[11:19] if len(ts) >= 19 else datetime.fromtimestamp(mtime).strftime("%H:%M:%S")
                task_logs[task_id].append(f"[{short_ts}] {entry['message']}")
            task_log_sequences[task_id] = len(entries)

            metadata = next(
                (entry for entry in entries if entry.get("group_id") not in (None, "", "-")),
                None,
            ) or entries[0]
            created_at = datetime.fromtimestamp(mtime)
            for entry in entries:
                raw_ts = entry.get("timestamp", "")
                if len(raw_ts) >= 19:
                    try:
                        created_at = datetime.strptime(raw_ts[:19], "%Y-%m-%d %H:%M:%S")
                        break
                    except ValueError:
                        continue
            task_log_metadata[task_id] = {
                "task_id": task_id,
                "type": metadata.get("task_type") if metadata.get("task_type") != "-" else None,
                "group_id": metadata.get("group_id") if metadata.get("group_id") != "-" else None,
                "status": "unknown",
                "created_at": created_at,
                "message": f"历史任务日志（{len(entries)} 条）",
            }
            restored += 1
    except Exception as exc:
        log_warning(f"恢复历史任务日志失败: {exc}")
    if restored:
        log_info(f"已从磁盘恢复 {restored} 个任务的历史日志")


_restore_task_logs_from_disk()


_COUNTED_FAILURE_PATTERN = re.compile(
    r"(?:失败|错误|failed)\s*[:：='\"]{0,3}\s*(\d+)", re.IGNORECASE
)


def _infer_task_log_level(log_message: str) -> str:
    """根据任务日志内容推断日志级别，便于错误文件聚合。

    两类「看着像错误、其实是正常收尾」的行必须放行：

    - 统计行里的 0：``已处理 50，入库 50，失败 0``、``{'failed': 0, ...}``
      这类完成汇总含 ``失败/错误/failed`` 字样，只有计数 > 0 才算错误；
    - 「本轮没采到新话题」：``采集完成，但本地最新话题时间未推进……请检查``
      含「异常」二字，但平台本来就可能没有新帖，记为 WARNING 即可。

    否则正常跑完的任务会把错误日志刷满，真故障反而被淹没。
    """
    message = str(log_message)
    lowered = message.lower()
    counted_failures = [int(count) for count in _COUNTED_FAILURE_PATTERN.findall(message)]
    only_zero_counts = bool(counted_failures) and all(count == 0 for count in counted_failures)

    has_error = any(marker in message for marker in ("❌", "traceback"))
    soft_error = any(marker in message for marker in ("异常", "失败", "错误")) or any(
        marker in lowered for marker in ("failed", "error")
    )
    if not has_error and soft_error:
        has_error = not only_zero_counts
    if has_error and any(marker in message for marker in ("未推进", "未获取到新话题")):
        has_error = False
    if has_error:
        return "ERROR"
    if any(marker in message for marker in ("⚠️", "警告", "重试")) or any(
        marker in lowered for marker in ("warning", "retry")
    ):
        return "WARNING"
    return "INFO"

def broadcast_log(task_id: str, log_message: str):
    """广播日志到SSE连接"""
    # 这个函数现在主要用于存储日志，实际的SSE广播在stream端点中实现
    pass

def _trim_task_log_memory_locked(task_id: str) -> None:
    """把单任务的内存日志裁剪到尾部窗口（调用方需持有 task_state_lock）。

    完整日志仍由 `log_task_event` 落到磁盘（`output/logs/tasks/<task_id>.log`）。
    裁剪掉的前缀条数记录在 `task_log_offsets` 里，SSE 用「偏移 + 下标」还原绝对序号，
    因此裁剪不会造成重复或跳号。
    """
    logs = task_logs.get(task_id)
    if logs is None or len(logs) <= TASK_LOG_MEMORY_LIMIT:
        return
    overflow = len(logs) - TASK_LOG_MEMORY_LIMIT
    del logs[:overflow]
    task_log_offsets[task_id] = task_log_offsets.get(task_id, 0) + overflow


def _log_absolute_range(task_id: str) -> Tuple[List[str], int]:
    """返回 (内存中的日志窗口, 窗口首条的绝对序号-1)。调用方需持有 task_state_lock。"""
    logs = list(task_logs.get(task_id, []))
    return logs, task_log_offsets.get(task_id, 0)


def _retire_finished_tasks_locked() -> None:
    """终态任务太多时，把最老的从内存移出（历史日志仍可从磁盘恢复）。调用方需持有 task_state_lock。"""
    if len(current_tasks) <= MAX_RETAINED_FINISHED_TASKS:
        return
    finished = [
        (str(task.get("updated_at") or task.get("created_at") or ""), task_id)
        for task_id, task in current_tasks.items()
        if task.get("status") in {"completed", "failed", "cancelled"}
    ]
    overflow = len(current_tasks) - MAX_RETAINED_FINISHED_TASKS
    for _stamp, task_id in sorted(finished)[:max(overflow, 0)]:
        current_tasks.pop(task_id, None)
        # 保留 task_logs/task_log_metadata，历史日志入口仍可列出并查看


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

# 区分“未传 result”与“显式传 None”：状态变更不应清空已产出结果
_TASK_RESULT_UNSET = object()


def update_task(
    task_id: str,
    status: str,
    message: str,
    result: Any = _TASK_RESULT_UNSET,
):
    """更新任务状态；stopping 只能收敛为 cancelled，避免停止后僵尸复活。"""
    with task_state_lock:
        task = current_tasks.get(task_id)
        if not task:
            return
        # 任何状态更新都是回收终态任务的时机，避免 current_tasks 长期只增不减
        _retire_finished_tasks_locked()
        previous_status = task.get("status")
        if previous_status in {"completed", "failed", "cancelled"}:
            return
        if previous_status == "stopping" and status in {"completed", "failed"}:
            status = "cancelled"
            message = "任务已被用户停止"
        if previous_status == "stopping" and status not in {"cancelled", "stopping"}:
            return

        now = datetime.now()
        updates: Dict[str, Any] = {
            "status": status,
            "message": message,
            "updated_at": now,
        }
        if result is not _TASK_RESULT_UNSET:
            updates["result"] = result
        if status == "running" and not task.get("started_at"):
            updates["started_at"] = now
        task.update(updates)

        if status == "completed":
            progress = dict(task.get("progress") or {})
            progress["percent"] = 100.0
            if progress.get("total"):
                progress["current"] = progress["total"]
            task["progress"] = progress

        if status in {"completed", "failed", "cancelled"}:
            # 终态任务只保留最近若干个，避免长跑后 current_tasks 无限增长
            _retire_finished_tasks_locked()

    if status in {"completed", "failed", "cancelled"}:
        # 任务收尾意味着数据可能已写入（采集/下载/入库/导入的分批提交都会留下数据），
        # 推进修订号让概览页"变了才刷"，空闲时不再周期性拉统计。
        bump_data_revision()

    add_task_log(task_id, f"状态更新: {message}")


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


def complete_crawl_task(
    task_id: str,
    group_id: str,
    message: str,
    result: Optional[Dict[str, Any]] = None,
) -> None:
    """统一收口采集任务完成状态，并把最新话题时间检查结果写入任务结果。

    有话题整体回滚（``errors > 0``）时不能只说「完成」：调用方以前无条件标记
    completed，用户看到「采集完成」，实际有话题没入库，属于观测缺口。这里把
    失败条数写进任务结果与消息，前端据此提示「可重试」。
    """
    warning = check_topic_time_progress(task_id, group_id)
    task = current_tasks.get(task_id, {})
    merged_result = dict(result or {})
    merged_result["latest_topic_time_before"] = task.get("topic_time_before")
    merged_result["latest_topic_time_after"] = task.get("topic_time_after")
    errors = 0
    try:
        errors = int(merged_result.get("errors") or 0)
    except (TypeError, ValueError):
        errors = 0
    if errors > 0:
        merged_result["partial"] = True
        merged_result["errors"] = errors
        message = f"{message}（⚠️ {errors} 条未入库，可重试）"
    if warning:
        merged_result["latest_topic_warning"] = warning
        message = f"{message}（⚠️ 最新话题时间未推进）"
    update_task(task_id, "completed", message, merged_result)


def stop_task(task_id: str) -> bool:
    """请求停止任务；工作线程退出或宽限期结束后才标记 cancelled。"""
    with task_state_lock:
        task = current_tasks.get(task_id)
        if not task:
            return False
        if task.get("status") == "stopping":
            return True
        if task.get("status") not in {"pending", "running", "paused"}:
            return False
        task_stop_flags[task_id] = True
        task["status"] = "stopping"
        task["message"] = "任务正在停止"
        task["updated_at"] = datetime.now()
        pause_event = task_pause_events.get(task_id)
        if pause_event is not None:
            pause_event.set()
        crawler = crawler_instance
        downloader = file_downloader_instances.get(task_id)

    add_task_log(task_id, "🛑 收到停止请求，正在停止任务...")
    if crawler:
        try:
            crawler.set_stop_flag()
        except Exception as exc:
            log_warning(f"停止任务 {task_id} 爬虫失败: {exc}")
    if downloader:
        try:
            downloader.set_stop_flag()
        except Exception as exc:
            log_warning(f"停止任务 {task_id} 下载器失败: {exc}")

    threading.Thread(
        target=_finalize_stopped_task_after_grace,
        args=(task_id,),
        daemon=True,
        name=f"task-stop-{task_id}",
    ).start()
    return True


def _finalize_stopped_task_after_grace(task_id: str, grace_seconds: float = 15.0) -> None:
    """停止宽限期兜底；正常路径由工作线程的终态更新提前收敛。"""
    deadline = time.monotonic() + grace_seconds
    while time.monotonic() < deadline and not _shutdown_event.is_set():
        with task_state_lock:
            task = current_tasks.get(task_id)
            if not task or task.get("status") != "stopping":
                return
        time.sleep(0.2)
    update_task(task_id, "cancelled", "任务已被用户停止")

def is_task_stopped(task_id: str) -> bool:
    """检查停止状态；暂停时阻塞等待继续或停止。"""
    with task_state_lock:
        task = current_tasks.get(task_id)
        if task and task.get("status") in {"stopping", "cancelled"}:
            return True
        if task_stop_flags.get(task_id, False):
            return True
        event = task_pause_events.get(task_id)

    if event is not None:
        while not event.is_set():
            with task_state_lock:
                task = current_tasks.get(task_id)
                if task_stop_flags.get(task_id, False):
                    return True
                if task and task.get("status") in {"stopping", "cancelled"}:
                    return True
            event.wait(timeout=0.3)
    return False


def pause_task(task_id: str) -> bool:
    """暂停运行中的任务（在下一个检查点生效）。"""
    with task_state_lock:
        task = current_tasks.get(task_id)
        if not task or task.get("status") not in ("pending", "running"):
            return False
        event = task_pause_events.get(task_id)
        if event is None:
            event = threading.Event()
            event.set()
            task_pause_events[task_id] = event
        event.clear()
    update_task(task_id, "paused", "任务已暂停")
    add_task_log(task_id, "⏸️ 任务已暂停，将在检查点等待继续")
    return True


def resume_task(task_id: str) -> bool:
    """继续已暂停的任务；与停止请求在同一把锁内完成状态判断。"""
    with task_state_lock:
        task = current_tasks.get(task_id)
        if not task or task.get("status") != "paused" or task_stop_flags.get(task_id, False):
            return False
        event = task_pause_events.get(task_id)
        if event is None:
            event = threading.Event()
            task_pause_events[task_id] = event
        event.set()
        task["status"] = "running"
        task["message"] = "任务已继续"
        task["updated_at"] = datetime.now()
    add_task_log(task_id, "▶️ 任务已继续")
    return True

def get_active_task_ids() -> List[str]:
    with task_state_lock:
        return [
            task_id
            for task_id, task in current_tasks.items()
            if task.get("status") in {"pending", "running", "paused", "stopping"}
        ]

def remove_sqlite_file(db_path: str) -> bool:
    removed = False
    for path in (db_path, f"{db_path}-wal", f"{db_path}-shm"):
        if os.path.exists(path):
            os.remove(path)
            removed = True
    return removed

def close_runtime_handles() -> None:
    global crawler_instance

    if crawler_instance:
        try:
            if hasattr(crawler_instance, "file_downloader") and crawler_instance.file_downloader:
                if hasattr(crawler_instance.file_downloader, "file_db") and crawler_instance.file_downloader.file_db:
                    crawler_instance.file_downloader.file_db.close()
        except Exception as e:
            print(f"⚠️ 关闭全局文件数据库连接失败: {e}")
        try:
            if hasattr(crawler_instance, "db") and crawler_instance.db:
                crawler_instance.db.close()
        except Exception as e:
            print(f"⚠️ 关闭全局话题数据库连接失败: {e}")
        crawler_instance = None

    for task_id, downloader in list(file_downloader_instances.items()):
        try:
            if hasattr(downloader, "file_db") and downloader.file_db:
                downloader.file_db.close()
        except Exception as e:
            print(f"⚠️ 关闭任务 {task_id} 文件数据库连接失败: {e}")
    file_downloader_instances.clear()

    try:
        sql_singleton = getattr(accounts_sql_module, "_sql_manager_singleton", None)
        if sql_singleton:
            sql_singleton.close()
        accounts_sql_module._sql_manager_singleton = None
    except Exception as e:
        print(f"⚠️ 关闭账号数据库连接失败: {e}")

    try:
        info_singleton = getattr(account_info_module, "_db_singleton", None)
        if info_singleton:
            info_singleton.close()
        account_info_module._db_singleton = None
    except Exception as e:
        print(f"⚠️ 关闭账号信息数据库连接失败: {e}")

    try:
        image_cache_module._cache_managers.clear()
    except Exception as e:
        print(f"⚠️ 清理图片缓存管理器失败: {e}")


def _release_group_task(task_id: str) -> None:
    with task_state_lock:
        task = current_tasks.get(task_id, {})
        group_ids = {str(item) for item in (task.get("group_ids") or [])}
        group_id = task.get("group_id")
        if group_id and str(group_id).isascii() and str(group_id).isdigit():
            group_ids.add(str(group_id))
        for exclusive_group_id in group_ids:
            if _active_group_tasks.get(exclusive_group_id) == task_id:
                _active_group_tasks.pop(exclusive_group_id, None)
    # 采集/下载/入库任务结束往往改变了群目录内容，让其占用统计下次重新计算
    _invalidate_group_storage_cache()


def _background_task_done(task: asyncio.Task) -> None:
    _background_asyncio_tasks.discard(task)
    task_id = _background_asyncio_task_ids.pop(task, None)
    if task_id:
        _release_group_task(task_id)
        if task.cancelled():
            update_task(task_id, "cancelled", "后台任务已取消")
            return
        error = task.exception()
        if error is not None:
            log_error(f"后台协程异常: {error}", exception=error)
            update_task(task_id, "failed", f"后台任务执行失败: {error}")


def _spawn_background_task(coroutine, task_id: Optional[str] = None) -> bool:
    """登记后台协程；返回是否成功启动，关闭或启动失败时不留残留状态。"""
    if _shutdown_event.is_set():
        coroutine.close()
        if task_id:
            update_task(task_id, "cancelled", "服务正在关闭，任务未启动")
            _release_group_task(task_id)
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        def runner():
            if _shutdown_event.is_set():
                coroutine.close()
                if task_id:
                    update_task(task_id, "cancelled", "服务正在关闭，任务未启动")
                return
            try:
                asyncio.run(coroutine)
            except asyncio.CancelledError:
                if task_id:
                    update_task(task_id, "cancelled", "后台任务已取消")
            except Exception as exc:
                log_error(f"后台任务异常: {exc}", exception=exc)
                if task_id:
                    update_task(task_id, "failed", f"后台任务执行失败: {exc}")
            finally:
                with _background_threads_lock:
                    _background_threads.discard(threading.current_thread())
                if task_id:
                    _release_group_task(task_id)

        thread = threading.Thread(target=runner, daemon=True, name="zsxq-background")
        with _background_threads_lock:
            _background_threads.add(thread)
        try:
            thread.start()
        except Exception:
            coroutine.close()
            with _background_threads_lock:
                _background_threads.discard(thread)
            if task_id:
                update_task(task_id, "failed", "后台任务线程启动失败")
                _release_group_task(task_id)
            raise
        return True

    try:
        task = loop.create_task(coroutine)
    except Exception:
        coroutine.close()
        if task_id:
            update_task(task_id, "failed", "后台任务创建失败")
            _release_group_task(task_id)
        raise
    _background_asyncio_tasks.add(task)
    if task_id:
        _background_asyncio_task_ids[task] = task_id
    task.add_done_callback(_background_task_done)
    return True


# 需要串行化的后台出网任务类型：这些任务都会持续打平台 API，
# 同时跑多路最容易触发 1059。导出（pdf_export）与单文件下载不出网 API，不在此列。
_OUTBOUND_TASK_TYPES = frozenset({
    "crawl_all",
    "crawl_historical",
    "crawl_incremental",
    "crawl_latest_until_complete",
    "crawl_time_range",
    "columns_fetch",
    "digest_fetch",
    "collect_files",
    "image_backfill",
    "image_repair",
    "favorites_fetch",
    "topic_image_save",
})


def _spawn_task_worker(task_id: str, target, *args) -> None:
    """将同步业务任务登记为可等待、可停止的守护线程。

    出网类后台任务在真正开跑前先取「平台并发名额」（`[runtime] max_platform_tasks`，
    默认 1）：采集 + 下载 + 图片入库 + 收藏补采同时跑时，单路都礼貌、合起来正好把
    账号压进 1059。排队期间任务状态是 pending，消息写明在等什么，用户可随时停止。
    """
    if _shutdown_event.is_set():
        update_task(task_id, "cancelled", "服务正在关闭，任务未启动")
        _release_group_task(task_id)
        raise HTTPException(status_code=503, detail="服务正在关闭，无法创建新任务")
    done = threading.Event()
    _task_worker_events[task_id] = done

    def runner() -> None:
        acquired_slot = False
        try:
            task_type = str((current_tasks.get(task_id) or {}).get("type") or "")
            if task_type in _OUTBOUND_TASK_TYPES:
                limit = int(_runtime_settings().get("max_platform_tasks") or 1)
                if outbound_queue.held_count() >= limit:
                    update_task(
                        task_id,
                        "pending",
                        f"等待其他任务释放平台资源（同时最多 {limit} 个出网任务，避免并发触发限流）",
                    )
                acquired_slot = outbound_queue.acquire(
                    task_id,
                    task_type,
                    limit,
                    should_stop=lambda: is_task_stopped(task_id),
                )
                if not acquired_slot:
                    update_task(task_id, "cancelled", "排队等待平台资源期间被停止")
                    return
            target(*args)
        except Exception as exc:
            log_error(f"任务工作线程异常: task_id={task_id}, error={exc}", exception=exc)
            update_task(task_id, "failed", f"任务执行失败: {exc}")
        finally:
            if acquired_slot:
                outbound_queue.release(task_id)
            with task_state_lock:
                task = current_tasks.get(task_id, {})
                if task.get("status") in {"pending", "running", "paused", "stopping"}:
                    task["status"] = "cancelled"
                    task["message"] = "任务工作线程已退出"
                    task["updated_at"] = datetime.now()
            _release_group_task(task_id)
            with _background_threads_lock:
                _background_threads.discard(threading.current_thread())
            _task_worker_events.pop(task_id, None)
            done.set()

    thread = None
    try:
        thread = threading.Thread(target=runner, daemon=True, name=f"zsxq-{task_id}")
        with _background_threads_lock:
            _background_threads.add(thread)
        thread.start()
    except Exception:
        done.set()
        _task_worker_events.pop(task_id, None)
        if thread is not None:
            with _background_threads_lock:
                _background_threads.discard(thread)
        update_task(task_id, "failed", "任务线程启动失败")
        _release_group_task(task_id)
        raise


def _ensure_no_active_group_task(group_id: str) -> None:
    """删除数据前拒绝活跃任务，并预留删除期，防止检查后立刻启动新任务。"""
    global _group_mutations_in_progress
    normalized = validate_group_id(group_id)
    with task_state_lock:
        if _shutdown_event.is_set():
            raise HTTPException(status_code=503, detail="服务正在关闭")
        blocking = [
            task_id for task_id, task in current_tasks.items()
            if (
                str(task.get("group_id")) == normalized
                or normalized in {str(item) for item in (task.get("group_ids") or [])}
            )
            and task.get("status") in {"pending", "running", "paused", "stopping"}
        ]
        if blocking:
            raise HTTPException(status_code=409, detail=f"群组 {normalized} 有正在执行的任务，请先停止并等待任务退出")
        _group_mutations_in_progress.add(normalized)


async def _shutdown_runtime() -> None:
    """停止调度器与业务任务，取消登记协程并释放数据库/会话资源。"""
    _shutdown_event.set()

    if _schedule_manager:
        try:
            await _schedule_manager.stop()
        except Exception as exc:
            log_error(f"应用关闭: 定时调度器停止失败: {exc}", exception=exc)

    for task_id in get_active_task_ids():
        try:
            stop_task(task_id)
        except Exception as exc:
            log_warning(f"应用关闭: 停止任务 {task_id} 失败: {exc}")

    deadline = time.monotonic() + 15.0
    worker_events = list(_task_worker_events.values())
    while worker_events and not all(event.is_set() for event in worker_events) and time.monotonic() < deadline:
        await asyncio.sleep(0.2)
    for task_id in get_active_task_ids():
        update_task(task_id, "cancelled", "应用关闭，任务已取消")

    pending = [task for task in list(_background_asyncio_tasks) if not task.done()]
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)

    await asyncio.to_thread(close_runtime_handles)
    for thread in list(_background_threads):
        if thread.is_alive():
            await asyncio.to_thread(thread.join, 1.0)
    _background_threads.clear()
    _task_worker_events.clear()
    _group_mutations_in_progress.clear()
    _background_asyncio_task_ids.clear()


def _get_output_dir() -> str:
    if os.path.isabs(LOCAL_OUTPUT_DIR):
        return LOCAL_OUTPUT_DIR
    # 使用打包路径适配器获取输出目录
    try:
        from .packaged_path import get_output_dir
        return get_output_dir()
    except ImportError:
        return os.path.join(project_root, LOCAL_OUTPUT_DIR)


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


def _is_safe_zip_path(path: str) -> bool:
    normalized = path.replace("\\", "/")
    if not normalized or normalized.startswith("/"):
        return False
    drive, _ = os.path.splitdrive(normalized)
    if drive:
        return False
    parts = [part for part in normalized.split("/") if part]
    return bool(parts) and all(part not in {".", ".."} for part in parts)


def _safe_zip_join(base_dir: str, archive_path: str) -> str:
    if not _is_safe_zip_path(archive_path):
        raise HTTPException(status_code=400, detail=f"压缩包包含非法路径: {archive_path}")
    target = os.path.abspath(os.path.join(base_dir, *archive_path.replace("\\", "/").split("/")))
    base_abs = os.path.abspath(base_dir)
    if target != base_abs and not target.startswith(base_abs + os.sep):
        raise HTTPException(status_code=400, detail=f"压缩包路径越界: {archive_path}")
    return target


def _is_ignored_export_import_path(path: str) -> bool:
    normalized = path.replace("\\", "/").strip("/")
    filename = posixpath.basename(normalized)
    if not filename:
        return False
    if filename.endswith(("-wal", "-shm")):
        return True
    if filename in {"zsxq_config.db", "zsxq_config.db-wal", "zsxq_config.db-shm"}:
        return True
    return False


def _get_directory_size(path: str) -> int:
    total = 0
    if not os.path.exists(path):
        return total
    for root, _, files in os.walk(path):
        for filename in files:
            file_path = os.path.join(root, filename)
            rel_path = os.path.relpath(file_path, path).replace("\\", "/")
            if _is_ignored_export_import_path(rel_path):
                continue
            try:
                if os.path.isfile(file_path):
                    total += os.path.getsize(file_path)
            except OSError:
                continue
    return total


def _get_existing_group_dirs(group_id: str) -> List[str]:
    """获取社群已存在的本地数据目录，不创建新目录。"""
    path_manager = get_db_path_manager()
    output_dir = _get_output_dir()
    candidates = [
        os.path.join(path_manager.base_dir, str(group_id)),
        os.path.join(output_dir, str(group_id)),
        os.path.join(output_dir, "databases", str(group_id)),
    ]

    existing: List[str] = []
    seen = set()
    for path in candidates:
        abs_path = os.path.abspath(path)
        if abs_path in seen or not os.path.isdir(abs_path):
            continue
        seen.add(abs_path)
        existing.append(abs_path)
    return existing


def _get_group_storage_size(group_id: str) -> int:
    """统计单个社群本地占用大小，包含数据库、下载文件、图片缓存与专栏资源。"""
    return sum(_get_directory_size(path) for path in _get_existing_group_dirs(group_id))


def _load_group_meta_from_file(group_dir: str) -> Dict[str, Any]:
    meta_path = os.path.join(group_dir, "group_meta.json")
    if not os.path.exists(meta_path):
        return {}
    try:
        with open(meta_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _safe_int_value(value: Any) -> int:
    try:
        return int(value or 0)
    except Exception:
        return 0


def _normalize_group_statistics(statistics: Any, *, topics_count: Optional[int] = None,
                                users_count: Optional[int] = None,
                                files_count: Optional[int] = None) -> Dict[str, Any]:
    normalized: Dict[str, Any] = dict(statistics) if isinstance(statistics, dict) else {}
    members = normalized.get("members") if isinstance(normalized.get("members"), dict) else {}
    topics = normalized.get("topics") if isinstance(normalized.get("topics"), dict) else {}
    files = normalized.get("files") if isinstance(normalized.get("files"), dict) else {}

    member_count = members.get("count", normalized.get("members_count"))
    topic_count = topics.get("topics_count", normalized.get("topics_count"))
    answer_count = topics.get("answers_count", normalized.get("answers_count"))
    digest_count = topics.get("digests_count", normalized.get("digests_count"))
    file_count = files.get("count", normalized.get("files_count"))

    if topics_count is not None and not topic_count:
        topic_count = topics_count
    if users_count is not None and not member_count:
        member_count = users_count
    if files_count is not None and not file_count:
        file_count = files_count

    normalized["members"] = {
        **members,
        "count": _safe_int_value(member_count),
    }
    normalized["topics"] = {
        **topics,
        "topics_count": _safe_int_value(topic_count),
        "answers_count": _safe_int_value(answer_count),
        "digests_count": _safe_int_value(digest_count),
    }
    normalized["files"] = {
        **files,
        "count": _safe_int_value(file_count),
    }
    normalized["members_count"] = normalized["members"]["count"]
    normalized["topics_count"] = normalized["topics"]["topics_count"]
    normalized["files_count"] = normalized["files"]["count"]
    return normalized


def _merge_group_statistics(*statistics_sources: Any) -> Dict[str, Any]:
    """合并多来源统计，保留每个字段里可信的最大非零值。"""
    merged = _normalize_group_statistics({})
    for source in statistics_sources:
        if not isinstance(source, dict):
            continue
        normalized = _normalize_group_statistics(source)
        merged["members"]["count"] = max(
            _safe_int_value(merged.get("members", {}).get("count")),
            _safe_int_value(normalized.get("members", {}).get("count")),
        )
        merged["topics"]["topics_count"] = max(
            _safe_int_value(merged.get("topics", {}).get("topics_count")),
            _safe_int_value(normalized.get("topics", {}).get("topics_count")),
        )
        merged["topics"]["answers_count"] = max(
            _safe_int_value(merged.get("topics", {}).get("answers_count")),
            _safe_int_value(normalized.get("topics", {}).get("answers_count")),
        )
        merged["topics"]["digests_count"] = max(
            _safe_int_value(merged.get("topics", {}).get("digests_count")),
            _safe_int_value(normalized.get("topics", {}).get("digests_count")),
        )
        merged["files"]["count"] = max(
            _safe_int_value(merged.get("files", {}).get("count")),
            _safe_int_value(normalized.get("files", {}).get("count")),
        )

    merged["members_count"] = merged["members"]["count"]
    merged["topics_count"] = merged["topics"]["topics_count"]
    merged["files_count"] = merged["files"]["count"]
    return merged


def _apply_local_package_counts(statistics: Any, local_statistics: Any) -> Dict[str, Any]:
    """
    导入/导出包中的话题数、文件数应代表包内本地数据库的真实数据量；
    成员数仍优先使用官方/元数据中的社群成员数，本地库仅作为兜底。
    """
    combined = _merge_group_statistics(statistics)
    local = _normalize_group_statistics(local_statistics or {})
    local_topics_count = _safe_int_value(local.get("topics", {}).get("topics_count"))
    local_files_count = _safe_int_value(local.get("files", {}).get("count"))
    local_members_count = _safe_int_value(local.get("members", {}).get("count"))

    if local_topics_count > 0:
        combined["topics"]["topics_count"] = local_topics_count
    if local_files_count > 0:
        combined["files"]["count"] = local_files_count
    if not _safe_int_value(combined.get("members", {}).get("count")) and local_members_count > 0:
        combined["members"]["count"] = local_members_count

    combined["members_count"] = combined["members"]["count"]
    combined["topics_count"] = combined["topics"]["topics_count"]
    combined["files_count"] = combined["files"]["count"]
    return combined


def _sqlite_count(cursor: sqlite3.Cursor, query: str, params: tuple = ()) -> int:
    try:
        cursor.execute(query, params)
        row = cursor.fetchone()
        return _safe_int_value(row[0] if row else 0)
    except Exception:
        return 0


def _merge_group_meta(base: Dict[str, Any], extra: Dict[str, Any], *, override: bool = False) -> Dict[str, Any]:
    if not isinstance(extra, dict):
        return base
    for key, value in extra.items():
        if value in (None, "", {}, []):
            continue
        if override or base.get(key) in (None, "", {}, []):
            base[key] = value
    return base


def _load_group_meta_from_db(group_id: str, group_dir: str) -> Dict[str, Any]:
    topics_db = os.path.join(group_dir, f"zsxq_topics_{group_id}.db")
    files_db = os.path.join(group_dir, f"zsxq_files_{group_id}.db")
    meta: Dict[str, Any] = {}
    topics_count = 0
    users_count = 0
    files_count = 0
    topic_files_count = 0
    answers_count = 0
    digests_count = 0
    conn = None
    if os.path.exists(topics_db):
        try:
            conn = sqlite3.connect(topics_db)
            cursor = conn.cursor()
            try:
                cursor.execute("SELECT name, type, background_url FROM groups WHERE CAST(group_id AS TEXT) = ? LIMIT 1", (str(group_id),))
                row = cursor.fetchone()
                if row:
                    meta.update({
                        "name": row[0],
                        "type": row[1],
                        "background_url": row[2],
                    })
            except Exception:
                pass

            topics_count = _sqlite_count(
                cursor,
                "SELECT COUNT(*) FROM topics WHERE CAST(group_id AS TEXT) = ?",
                (str(group_id),),
            )
            if topics_count == 0:
                topics_count = _sqlite_count(cursor, "SELECT COUNT(*) FROM topics")

            users_count = _sqlite_count(
                cursor,
                """
                SELECT COUNT(DISTINCT t.owner_user_id)
                FROM talks t
                JOIN topics tp ON t.topic_id = tp.topic_id
                WHERE CAST(tp.group_id AS TEXT) = ?
                """,
                (str(group_id),),
            )
            if users_count == 0:
                users_count = _sqlite_count(cursor, "SELECT COUNT(DISTINCT owner_user_id) FROM talks")

            answers_count = _sqlite_count(
                cursor,
                "SELECT COUNT(*) FROM topics WHERE CAST(group_id AS TEXT) = ? AND answered = 1",
                (str(group_id),),
            )
            digests_count = _sqlite_count(
                cursor,
                "SELECT COUNT(*) FROM topics WHERE CAST(group_id AS TEXT) = ? AND digested = 1",
                (str(group_id),),
            )
            topic_files_count = _sqlite_count(cursor, "SELECT COUNT(*) FROM topic_files")
        except Exception:
            pass
        finally:
            if conn:
                conn.close()
    if os.path.exists(files_db):
        fconn = None
        try:
            fconn = sqlite3.connect(files_db)
            fcursor = fconn.cursor()
            fcursor.execute("SELECT COUNT(*) FROM files")
            files_count = fcursor.fetchone()[0] or 0
        except Exception:
            files_count = 0
        finally:
            if fconn:
                fconn.close()
    if files_count == 0 and topic_files_count > 0:
        files_count = topic_files_count
    meta["statistics"] = _normalize_group_statistics(
        {
            "topics": {
                "topics_count": topics_count,
                "answers_count": answers_count,
                "digests_count": digests_count,
            }
        },
        topics_count=topics_count,
        users_count=users_count,
        files_count=files_count,
    )
    return meta


def _account_group_to_meta(group: Dict[str, Any]) -> Dict[str, Any]:
    user_specific = group.get("user_specific", {}) or {}
    validity = user_specific.get("validity", {}) or {}
    trial = user_specific.get("trial", {}) or {}
    actual_expiry_time = trial.get("end_time") or validity.get("end_time")
    return {
        "group_id": group.get("group_id"),
        "name": group.get("name", ""),
        "type": group.get("type", ""),
        "background_url": group.get("background_url", ""),
        "owner": group.get("owner", {}) or {},
        "statistics": _normalize_group_statistics(group.get("statistics", {}) or {}),
        "description": group.get("description", ""),
        "create_time": group.get("create_time"),
        "subscription_time": validity.get("begin_time"),
        "expiry_time": actual_expiry_time,
        "join_time": user_specific.get("join_time"),
        "last_active_time": user_specific.get("last_active_time"),
        "status": group.get("status"),
        "is_trial": bool(trial.get("end_time")),
        "trial_end_time": trial.get("end_time"),
        "membership_end_time": validity.get("end_time"),
    }


def _load_account_groups_meta_map() -> Dict[str, Dict[str, Any]]:
    cookies: List[str] = []
    primary_cookie = get_primary_cookie()
    if primary_cookie:
        cookies.append(primary_cookie)
    try:
        sql_mgr = get_accounts_sql_manager()
        for account in sql_mgr.get_accounts(mask_cookie=False) or []:
            cookie = (account.get("cookie") or "").strip()
            if cookie and cookie != "your_cookie_here":
                cookies.append(cookie)
    except Exception:
        pass

    result: Dict[str, Dict[str, Any]] = {}
    seen_cookies = set()
    for cookie in cookies:
        if cookie in seen_cookies:
            continue
        seen_cookies.add(cookie)
        try:
            for group in fetch_groups_from_api(cookie) or []:
                gid = str(group.get("group_id") or "")
                if gid and gid not in result:
                    result[gid] = _account_group_to_meta(group)
        except Exception:
            continue
    return result


def _build_image_data_url(image_path: str) -> str:
    try:
        if not image_path or not os.path.exists(image_path):
            return ""
        if os.path.getsize(image_path) > 3 * 1024 * 1024:
            return ""
        content_type = mimetypes.guess_type(image_path)[0] or "image/jpeg"
        with open(image_path, "rb") as f:
            encoded = base64.b64encode(f.read()).decode("ascii")
        return f"data:{content_type};base64,{encoded}"
    except Exception:
        return ""


def _get_group_cover_image_data_url(group_dir: str, cover_url: str) -> str:
    if not cover_url:
        return ""
    try:
        cache_manager = image_cache_module.ImageCacheManager(os.path.join(group_dir, "images"))
        success, path, _ = cache_manager.download_and_cache(cover_url, timeout=8)
        if success and path:
            return _build_image_data_url(str(path))
    except Exception:
        return ""
    return ""


def _build_group_manifest_entry(group_id: str, group_dir: str,
                                account_meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    db_meta = _load_group_meta_from_db(group_id, group_dir)
    file_meta = _load_group_meta_from_file(group_dir)
    meta: Dict[str, Any] = {}
    _merge_group_meta(meta, db_meta, override=True)
    _merge_group_meta(meta, file_meta, override=True)
    _merge_group_meta(meta, account_meta or {}, override=False)

    meta_statistics = _merge_group_statistics(
        file_meta.get("statistics") if isinstance(file_meta, dict) else {},
        account_meta.get("statistics") if isinstance(account_meta, dict) else {},
    )
    statistics = _apply_local_package_counts(meta_statistics, db_meta.get("statistics") or {})
    background_url = meta.get("background_url") or meta.get("cover_url") or ""
    owner = meta.get("owner") or {}
    topics_count = statistics.get("topics", {}).get("topics_count", 0)
    members_count = statistics.get("members", {}).get("count", 0)
    files_count = statistics.get("files", {}).get("count", 0)
    return {
        "group_id": str(group_id),
        "name": meta.get("name") or f"本地群（{group_id}）",
        "type": meta.get("type") or "local",
        "background_url": background_url,
        "cover_url": background_url,
        "cover_image_data_url": _get_group_cover_image_data_url(group_dir, background_url),
        "owner": owner,
        "statistics": statistics,
        "members_count": members_count,
        "topics_count": topics_count,
        "files_count": files_count,
        "description": meta.get("description") or "",
        "create_time": meta.get("create_time"),
        "subscription_time": meta.get("subscription_time"),
        "join_time": meta.get("join_time"),
        "expiry_time": meta.get("expiry_time"),
        "last_active_time": meta.get("last_active_time"),
        "status": meta.get("status"),
        "is_trial": meta.get("is_trial", False),
        "trial_end_time": meta.get("trial_end_time"),
        "membership_end_time": meta.get("membership_end_time"),
        "directory": os.path.basename(group_dir),
        "size_bytes": _get_directory_size(group_dir),
    }


def _find_group_dirs_under_output(output_dir: str) -> List[Dict[str, str]]:
    results: List[Dict[str, str]] = []
    candidates = [
        output_dir,
        os.path.join(output_dir, "databases"),
    ]
    seen = set()
    for base in candidates:
        if not os.path.isdir(base):
            continue
        for item in os.listdir(base):
            item_path = os.path.join(base, item)
            if item.isdigit() and os.path.isdir(item_path):
                abs_path = os.path.abspath(item_path)
                if abs_path in seen:
                    continue
                seen.add(abs_path)
                results.append({"group_id": item, "path": item_path})
    return results


def _build_export_manifest(export_type: str, source_path: str, archive_root: str,
                           groups: List[Dict[str, str]],
                           data_size_bytes: Optional[int] = None) -> Dict[str, Any]:
    exported_at = datetime.now().astimezone().isoformat(timespec="seconds")
    account_meta_map = _load_account_groups_meta_map()
    group_entries = [
        _build_group_manifest_entry(item["group_id"], item["path"], account_meta_map.get(str(item["group_id"])))
        for item in sorted(groups, key=lambda x: x["group_id"])
    ]
    return {
        "manifest_version": 1,
        "schema_version": import_merge_module.CURRENT_SCHEMA_VERSION,
        "app": "ZsxqCrawler",
        "export_type": export_type,
        "exported_at": exported_at,
        "source_root": archive_root,
        "compression": "internal:zipfile:ZIP_DEFLATED",
        "data_size_bytes": (
            int(data_size_bytes) if data_size_bytes is not None else _get_directory_size(source_path)
        ),
        "groups_count": len(group_entries),
        "groups": group_entries,
    }


def _zip_directory_with_manifest(
    source_path: str,
    archive_root: str,
    manifest: Dict[str, Any],
    progress_callback=None,
    allowed_dirs: Optional[List[str]] = None,
) -> str:
    temp = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    temp_path = temp.name
    temp.close()
    source_abs = os.path.abspath(source_path)
    allowed_abs = [os.path.abspath(item) for item in (allowed_dirs or [])]

    def is_allowed(path: str, allow_ancestors: bool = False) -> bool:
        if not allowed_abs:
            return True
        candidate = os.path.abspath(path)
        if any(
            candidate == item or candidate.startswith(item + os.path.sep)
            for item in allowed_abs
        ):
            return True
        # 目录剪枝时需要保留目标目录的祖先，否则 os.walk 无法递归进入目标目录。
        if allow_ancestors:
            return any(
                item == candidate or item.startswith(candidate + os.path.sep)
                for item in allowed_abs
            )
        return False

    total_files = 0
    for root, _dirs, files in os.walk(source_abs):
        for filename in files:
            file_path = os.path.join(root, filename)
            if not is_allowed(file_path):
                continue
            rel_file = os.path.relpath(file_path, source_abs).replace("\\", "/")
            if not _is_ignored_export_import_path(posixpath.join(archive_root, rel_file)):
                total_files += 1

    processed = 0
    with zipfile.ZipFile(temp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for root, dirs, files in os.walk(source_abs):
            if allowed_abs:
                dirs[:] = [item for item in dirs if is_allowed(os.path.join(root, item), allow_ancestors=True)]
            dirs.sort()
            files.sort()
            rel_dir = os.path.relpath(root, source_abs)
            zip_dir = archive_root if rel_dir == "." else posixpath.join(archive_root, rel_dir.replace("\\", "/"))
            visible_files = [item for item in files if is_allowed(os.path.join(root, item))]
            if not visible_files and not dirs and (not allowed_abs or is_allowed(root)):
                zf.writestr(zip_dir.rstrip("/") + "/", "")
            for filename in visible_files:
                file_path = os.path.join(root, filename)
                rel_file = os.path.relpath(file_path, source_abs).replace("\\", "/")
                zip_name = posixpath.join(archive_root, rel_file)
                if _is_ignored_export_import_path(zip_name):
                    continue
                zf.write(file_path, zip_name)
                processed += 1
                if progress_callback and processed % 5 == 0:
                    progress_callback(processed, total_files)
    if progress_callback:
        progress_callback(processed, total_files)
    return temp_path


def _find_group_db_entry(zip_entries: List[str], group_id: str, db_kind: str) -> Optional[str]:
    """在导入包中查找指定社群的 topics/files 数据库。"""
    expected_name = f"zsxq_{db_kind}_{group_id}.db"
    matches = [
        name for name in zip_entries
        if name
        and not name.endswith("/")
        and posixpath.basename(name.rstrip("/")) == expected_name
        and not _is_ignored_export_import_path(name)
    ]
    if not matches:
        return None

    group_segment = f"/{group_id}/"
    preferred = [name for name in matches if group_segment in f"/{name}"]
    return sorted(preferred or matches, key=len)[0]


def _load_group_statistics_from_zip(zf: zipfile.ZipFile, zip_entries: List[str], group_id: str) -> Dict[str, Any]:
    """
    旧导出包的 manifest 可能没有正确写入本地话题/文件数量；
    预览时直接读取包内 SQLite 数据库兜底，避免有数据却显示 0。
    """
    topics_entry = _find_group_db_entry(zip_entries, group_id, "topics")
    files_entry = _find_group_db_entry(zip_entries, group_id, "files")
    if not topics_entry and not files_entry:
        return {}

    with tempfile.TemporaryDirectory(prefix="zsxq_import_preview_") as temp_dir:
        group_dir = os.path.join(temp_dir, str(group_id))
        os.makedirs(group_dir, exist_ok=True)
        for db_kind, entry in (("topics", topics_entry), ("files", files_entry)):
            if not entry:
                continue
            target = os.path.join(group_dir, f"zsxq_{db_kind}_{group_id}.db")
            try:
                with zf.open(entry) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
            except Exception:
                continue
        return _load_group_meta_from_db(str(group_id), group_dir).get("statistics", {})


def _sync_group_count_fields(group: Dict[str, Any], statistics: Dict[str, Any]) -> Dict[str, Any]:
    normalized = _normalize_group_statistics(statistics)
    group["statistics"] = normalized
    group["members_count"] = normalized["members"]["count"]
    group["topics_count"] = normalized["topics"]["topics_count"]
    group["files_count"] = normalized["files"]["count"]
    return group


def _enrich_import_manifest_with_archive_counts(archive_bytes: bytes, manifest: Dict[str, Any]) -> Dict[str, Any]:
    groups = manifest.get("groups")
    if not isinstance(groups, list):
        return manifest

    enriched_manifest = dict(manifest)
    enriched_groups: List[Dict[str, Any]] = []
    try:
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
            zip_entries = zf.namelist()
            for group in groups:
                if not isinstance(group, dict):
                    enriched_groups.append(group)
                    continue
                enriched_group = dict(group)
                group_id = str(enriched_group.get("group_id") or "")
                local_statistics = _load_group_statistics_from_zip(zf, zip_entries, group_id)
                statistics = _merge_group_statistics(enriched_group.get("statistics") or {}, local_statistics)
                statistics = _apply_local_package_counts(statistics, local_statistics)
                enriched_groups.append(_sync_group_count_fields(enriched_group, statistics))
    except Exception:
        return manifest

    enriched_manifest["groups"] = enriched_groups
    return enriched_manifest


def _parse_import_archive(archive_bytes: bytes) -> Dict[str, Any]:
    try:
        zip_buffer = io.BytesIO(archive_bytes)
        with zipfile.ZipFile(zip_buffer) as zf:
            names = zf.namelist()
            if "manifest.json" not in names:
                raise HTTPException(status_code=400, detail="压缩包缺少根目录 manifest.json")
            for name in names:
                if not _is_safe_zip_path(name.rstrip("/")):
                    raise HTTPException(status_code=400, detail=f"压缩包包含非法路径: {name}")
            try:
                manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            except Exception:
                raise HTTPException(status_code=400, detail="manifest.json 不是有效的 JSON")
    except zipfile.BadZipFile:
        raise HTTPException(status_code=400, detail="上传文件不是有效的 zip 压缩包")

    if not isinstance(manifest, dict):
        raise HTTPException(status_code=400, detail="manifest.json 格式不正确")
    if manifest.get("app") != "ZsxqCrawler":
        raise HTTPException(status_code=400, detail="manifest.json 不是 ZsxqCrawler 导出包")
    groups = manifest.get("groups")
    if not isinstance(groups, list):
        raise HTTPException(status_code=400, detail="manifest.json 缺少社群信息")

    group_ids = []
    for group in groups:
        if not isinstance(group, dict):
            raise HTTPException(status_code=400, detail="manifest.json 社群信息格式不正确")
        gid = str(group.get("group_id") or "")
        if not gid.isdigit():
            raise HTTPException(status_code=400, detail=f"manifest.json 包含非法社群 ID: {gid}")
        group_ids.append(gid)

    data_entries = [name.rstrip("/") for name in names if name and name != "manifest.json"]
    root_entries = {name.split("/", 1)[0] for name in data_entries if name}
    if manifest.get("export_type") == "all_output":
        if "output" not in root_entries:
            raise HTTPException(status_code=400, detail="全部导出包缺少 output 根目录")
    elif manifest.get("export_type") == "single_group":
        if not group_ids:
            raise HTTPException(status_code=400, detail="单社群导出包缺少社群信息")
        expected_root = str(manifest.get("source_root") or "").strip().replace("\\", "/").strip("/")
        if not expected_root or not _is_safe_zip_path(expected_root):
            raise HTTPException(status_code=400, detail="单社群导出包 manifest.json 缺少有效目录信息")
        if not any(entry == expected_root or entry.startswith(expected_root + "/") for entry in data_entries):
            raise HTTPException(status_code=400, detail="单社群导出包内容与 manifest.json 目录信息不一致")
    elif manifest.get("export_type") == "selected_groups":
        if not group_ids:
            raise HTTPException(status_code=400, detail="多选社群导出包缺少社群信息")
        if not data_entries:
            raise HTTPException(status_code=400, detail="多选社群导出包缺少数据文件")
        if not any(entry.startswith("output/") for entry in data_entries):
            raise HTTPException(status_code=400, detail="多选社群导出包缺少 output 数据目录")
    else:
        raise HTTPException(status_code=400, detail="manifest.json 包含未知导出类型")

    return {
        "manifest": manifest,
        "group_ids": group_ids,
        "zip_entries": names,
    }


def _get_import_conflicts(group_ids: List[str]) -> List[Dict[str, Any]]:
    output_dir = _get_output_dir()
    path_manager = get_db_path_manager()
    conflicts: List[Dict[str, Any]] = []
    for group_id in group_ids:
        candidate_paths = [
            os.path.join(output_dir, group_id),
            os.path.join(output_dir, "databases", group_id),
            os.path.join(path_manager.base_dir, group_id),
        ]
        existing = []
        for path in candidate_paths:
            abs_path = os.path.abspath(path)
            if abs_path not in existing and os.path.exists(abs_path):
                existing.append(abs_path)
        if existing:
            conflicts.append({"group_id": group_id, "paths": existing})
    return conflicts


IMPORT_STRATEGIES = ("skip", "replace", "merge")


def _get_local_group_statistics(group_id: str) -> Dict[str, int]:
    """只读取本地统计，不创建目录。"""
    path_manager = get_db_path_manager()
    group_dir = os.path.join(path_manager.base_dir, str(group_id))
    stats = {"topics": 0, "files": 0, "comments": 0}
    topics_db = os.path.join(group_dir, f"zsxq_topics_{group_id}.db")
    files_db = os.path.join(group_dir, f"zsxq_files_{group_id}.db")
    if os.path.exists(topics_db):
        try:
            conn = sqlite3.connect(f"file:{topics_db}?mode=ro", uri=True)
            stats["topics"] = int(conn.execute("SELECT COUNT(*) FROM topics").fetchone()[0])
            if _table_exists(conn, "comments"):
                stats["comments"] = int(conn.execute("SELECT COUNT(*) FROM comments").fetchone()[0])
            conn.close()
        except Exception:
            pass
    if os.path.exists(files_db):
        try:
            conn = sqlite3.connect(f"file:{files_db}?mode=ro", uri=True)
            if _table_exists(conn, "files"):
                stats["files"] = int(conn.execute("SELECT COUNT(*) FROM files").fetchone()[0])
            conn.close()
        except Exception:
            pass
    return stats


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


MAX_IMPORT_ARCHIVE_BYTES = 512 * 1024 * 1024
MAX_IMPORT_ENTRIES = 20_000
MAX_IMPORT_FILE_BYTES = 512 * 1024 * 1024
MAX_IMPORT_TOTAL_BYTES = 5 * 1024 * 1024 * 1024
MAX_IMPORT_COMPRESSION_RATIO = 200


def _validate_import_archive(archive_bytes: bytes) -> None:
    if not archive_bytes:
        raise HTTPException(status_code=400, detail="请上传 zip 文件")
    if len(archive_bytes) > MAX_IMPORT_ARCHIVE_BYTES:
        raise HTTPException(status_code=413, detail="导入包超过 512MB 大小限制")
    try:
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_IMPORT_ENTRIES:
                raise HTTPException(status_code=413, detail="导入包条目超过 20000 个限制")
            total = sum(item.file_size for item in infos if not item.is_dir())
            if total > MAX_IMPORT_TOTAL_BYTES:
                raise HTTPException(status_code=413, detail="导入包解压后超过 5GB 限制")
            for item in infos:
                if item.is_dir():
                    continue
                if item.file_size > MAX_IMPORT_FILE_BYTES:
                    raise HTTPException(status_code=413, detail=f"导入包单文件超过 512MB 限制: {item.filename}")
                if item.compress_size and item.file_size / item.compress_size > MAX_IMPORT_COMPRESSION_RATIO:
                    raise HTTPException(status_code=413, detail=f"导入包压缩率异常: {item.filename}")
    except zipfile.BadZipFile as exc:
        raise HTTPException(status_code=400, detail="无效的 zip 导入包") from exc


async def _read_import_archive(request: Request) -> bytes:
    content_length = request.headers.get("Content-Length")
    if content_length:
        try:
            if int(content_length) > MAX_IMPORT_ARCHIVE_BYTES:
                raise HTTPException(status_code=413, detail="导入包超过 512MB 大小限制")
        except ValueError:
            raise HTTPException(status_code=400, detail="无效的 Content-Length")
    chunks = bytearray()
    async for chunk in request.stream():
        if len(chunks) + len(chunk) > MAX_IMPORT_ARCHIVE_BYTES:
            raise HTTPException(status_code=413, detail="导入包超过 512MB 大小限制")
        chunks.extend(chunk)
    archive_bytes = bytes(chunks)
    _validate_import_archive(archive_bytes)
    return archive_bytes


def _read_import_archive_path(file_path: str) -> bytes:
    if os.path.getsize(file_path) > MAX_IMPORT_ARCHIVE_BYTES:
        raise HTTPException(status_code=413, detail="导入包超过 512MB 大小限制")
    with open(file_path, "rb") as f:
        archive_bytes = f.read(MAX_IMPORT_ARCHIVE_BYTES + 1)
    _validate_import_archive(archive_bytes)
    return archive_bytes


def _build_import_preview(archive_bytes: bytes) -> Dict[str, Any]:
    _validate_import_archive(archive_bytes)
    parsed = _parse_import_archive(archive_bytes)
    manifest = _enrich_import_manifest_with_archive_counts(archive_bytes, parsed["manifest"])
    conflicts = _get_import_conflicts(parsed["group_ids"])
    conflict_ids = {str(item.get("group_id")) for item in conflicts}

    groups: List[Dict[str, Any]] = []
    for raw_group in manifest.get("groups", []):
        group = dict(raw_group)
        group_id = str(group.get("group_id") or "")
        conflicted = group_id in conflict_ids
        incoming = {
            "topics": int(group.get("topics_count") or 0),
            "files": int(group.get("files_count") or 0),
        }
        local = _get_local_group_statistics(group_id)
        strategies = ["skip", "replace", "merge"] if conflicted else ["replace", "merge"]
        group["import_info"] = {
            "local": local,
            "incoming": incoming,
            "conflict": conflicted,
            "available_strategies": strategies,
            "recommended_strategy": "merge" if conflicted else "replace",
        }
        groups.append(group)

    compatibility = import_merge_module.check_schema_compatibility(manifest)
    return {
        "success": True,
        "manifest": manifest,
        "groups": groups,
        "conflicts": conflicts,
        "compatibility": compatibility,
        "can_import": len(groups) > 0 and compatibility["compatible"],
    }


def _extract_archive_to_temp(archive_bytes: bytes) -> str:
    _validate_import_archive(archive_bytes)
    temp_root = tempfile.mkdtemp(prefix="zsxq_import_", dir=data_dir)
    try:
        extracted = 0
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
            for member in zf.infolist():
                name = member.filename
                if name == "manifest.json" or _is_ignored_export_import_path(name):
                    continue
                target = _safe_zip_join(temp_root, name)
                if member.is_dir():
                    os.makedirs(target, exist_ok=True)
                    continue
                if os.path.isdir(target):
                    raise HTTPException(status_code=400, detail=f"导入路径冲突，目标是目录: {name}")
                os.makedirs(os.path.dirname(target), exist_ok=True)
                remaining = MAX_IMPORT_TOTAL_BYTES - extracted
                with zf.open(member) as src, open(target, "wb") as dst:
                    while True:
                        chunk = src.read(min(1024 * 1024, remaining + 1))
                        if not chunk:
                            break
                        extracted += len(chunk)
                        if extracted > MAX_IMPORT_TOTAL_BYTES:
                            raise HTTPException(status_code=413, detail="导入包解压后超过 5GB 限制")
                        dst.write(chunk)
        return temp_root
    except Exception:
        shutil.rmtree(temp_root, ignore_errors=True)
        raise


def _find_extracted_group_dir(temp_root: str, group_id: str) -> Optional[str]:
    candidates = [
        os.path.join(temp_root, "output", "databases", group_id),
        os.path.join(temp_root, "output", group_id),
        os.path.join(temp_root, group_id),
    ]
    for path in candidates:
        if os.path.isdir(path):
            return path
    for root, dirs, _files in os.walk(temp_root):
        if group_id in dirs:
            return os.path.join(root, group_id)
    return None


def _conflict_paths_for(conflicts: List[Dict[str, Any]], group_id: str) -> List[str]:
    for item in conflicts:
        if str(item.get("group_id")) == group_id:
            return list(item.get("paths") or [])
    return []


def _backup_group_dir(group_dir: str, group_id: str, stamp: str) -> Optional[str]:
    if not os.path.isdir(group_dir):
        return None
    backup_root = os.path.join(data_dir, "output", "import_backups", group_id, stamp)
    os.makedirs(os.path.dirname(backup_root), exist_ok=True)
    shutil.copytree(group_dir, backup_root, dirs_exist_ok=True)
    return backup_root


def _restore_group_dir(group_dir: str, backup_dir: Optional[str]) -> None:
    if not backup_dir or not os.path.isdir(backup_dir):
        return
    if os.path.isdir(group_dir):
        shutil.rmtree(group_dir)
    shutil.copytree(backup_dir, group_dir)


def _write_import_report(report: Dict[str, Any]) -> str:
    reports_dir = os.path.join(data_dir, "output", "logs", "imports")
    os.makedirs(reports_dir, exist_ok=True)
    report_id = report["report_id"]
    path = os.path.join(reports_dir, f"{report_id}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2, default=str)
    return path


def _persist_imported_group_meta(group_id: str, group: Dict[str, Any]) -> None:
    meta = dict(group)
    meta.pop("cover_image_data_url", None)
    meta.pop("import_info", None)
    if meta.get("cover_url") and not meta.get("background_url"):
        meta["background_url"] = meta.get("cover_url")
    path_manager = get_db_path_manager()
    group_dir = os.path.join(path_manager.base_dir, str(group_id))
    local_meta = _load_group_meta_from_db(str(group_id), group_dir)
    if local_meta:
        merged = dict(meta)
        merged.update(local_meta)
        meta = merged
    try:
        _persist_group_meta_local(int(group_id), meta)
    except Exception:
        pass


def _extract_import_archive(archive_bytes: bytes, strategy: str = "skip") -> Dict[str, Any]:
    _set_import_progress(2, "读取导入包", message="正在解析数据包清单")
    try:
        if strategy not in IMPORT_STRATEGIES:
            raise HTTPException(status_code=400, detail=f"未知的导入策略: {strategy}")

        preview = _build_import_preview(archive_bytes)
        _set_import_progress(8, "校验导入包", message="正在检查 schema 与本地冲突")
        compatibility = preview.get("compatibility") or {}
        if not compatibility.get("compatible", True):
            raise HTTPException(status_code=400, detail=compatibility.get("note", "导入包版本不兼容"))
        conflict_ids = {str(item.get("group_id")) for item in preview["conflicts"]}
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        report: Dict[str, Any] = {
            "report_id": f"{stamp}-{os.getpid():04x}",
            "started_at": datetime.now().isoformat(timespec="seconds"),
            "strategy": strategy,
            "archive": {
                "groups_count": len(preview["groups"]),
                "exported_at": (preview.get("manifest") or {}).get("exported_at"),
            },
            "groups": [],
            "errors": [],
        }

        temp_root = _extract_archive_to_temp(archive_bytes)
        _set_import_progress(15, "解压数据包", message="正在解压到临时目录")
        try:
            path_manager = get_db_path_manager()
            action_counts = {"imported": 0, "merged": 0, "replaced": 0, "skipped": 0, "failed": 0}
            total = len(preview["groups"]) or 1

            for index, group in enumerate(preview["groups"]):
                group_id = str(group.get("group_id") or "")
                group_name = str(group.get("name") or group_id)
                _set_import_progress(
                    15 + int(75 * index / total),
                    "处理社群",
                    index,
                    total,
                    f"正在处理：{group_name}",
                )
                group_report: Dict[str, Any] = {
                    "group_id": group_id,
                    "name": group_name,
                    "action": "skipped",
                }
                try:
                    src_group_dir = _find_extracted_group_dir(temp_root, group_id)
                    if not src_group_dir:
                        raise RuntimeError("导入包中缺少该社群目录")

                    target_group_dir = os.path.join(path_manager.base_dir, group_id)
                    conflicted = group_id in conflict_ids
                    backup_dir = None

                    if not conflicted:
                        if os.path.isdir(target_group_dir):
                            shutil.rmtree(target_group_dir)
                        shutil.copytree(src_group_dir, target_group_dir, dirs_exist_ok=True)
                        group_report["action"] = "imported"
                    elif strategy == "skip":
                        group_report["action"] = "skipped"
                        group_report["reason"] = "local_group_exists"
                    else:
                        backup_dir = _backup_group_dir(target_group_dir, group_id, stamp)
                        group_report["backup_path"] = backup_dir

                        if strategy == "replace":
                            for path in _conflict_paths_for(preview["conflicts"], group_id):
                                if os.path.isdir(path):
                                    shutil.rmtree(path)
                            shutil.copytree(src_group_dir, target_group_dir, dirs_exist_ok=True)
                            group_report["action"] = "replaced"
                        else:
                            merge_report = import_merge_module.merge_group(
                                src_group_dir, target_group_dir, group_id
                            )
                            group_report.update(merge_report)
                            if merge_report.get("errors"):
                                _restore_group_dir(target_group_dir, backup_dir)
                                group_report["action"] = "failed"
                                group_report["error"] = "; ".join(merge_report["errors"])
                            else:
                                group_report["action"] = "merged"

                    if group_report["action"] != "skipped":
                        _persist_imported_group_meta(group_id, group)
                except Exception as exc:
                    group_report["action"] = "failed"
                    group_report["error"] = str(exc)
                    report["errors"].append(f"{group_id}: {exc}")

                action_counts[group_report["action"]] = action_counts.get(group_report["action"], 0) + 1
                report["groups"].append(group_report)
                _set_import_progress(
                    15 + int(75 * (index + 1) / total),
                    "社群处理完成",
                    index + 1,
                    total,
                    f"{group_name}：{group_report['action']}",
                )

            _set_import_progress(96, "刷新群组缓存", total, total)
            scan_local_groups()
            report["finished_at"] = datetime.now().isoformat(timespec="seconds")
            report["summary"] = action_counts
            report["success"] = action_counts["failed"] == 0
            report["message"] = (
                f"导入完成：新增 {action_counts['imported']} 个，合并 {action_counts['merged']} 个，"
                f"替换 {action_counts['replaced']} 个，跳过 {action_counts['skipped']} 个"
            )
            report_path = _write_import_report(report)
            _set_import_progress(100, "导入完成", total, total, report["message"], status="success")
            return {
                "success": bool(report["success"]),
                "message": report["message"],
                "report_id": report["report_id"],
                "report_path": os.path.relpath(report_path, data_dir),
                "manifest": preview["manifest"],
                "groups": preview["groups"],
                "summary": action_counts,
            }
        finally:
            shutil.rmtree(temp_root, ignore_errors=True)
    except Exception as exc:
        with import_progress_lock:
            percent = import_progress["percent"]
            current = import_progress["current"]
            total = import_progress["total"]
        _set_import_progress(percent, "导入失败", current, total, str(exc), status="error")
        raise


# API路由定义
@app.get("/")
def root():
    """根路径"""
    return {"message": "知识星球数据采集器 API 服务", "version": "1.0.0"}

@app.get("/api/health")
def health_check():
    """健康检查"""
    return {"status": "healthy", "timestamp": datetime.now()}


@app.post("/api/shutdown")
async def shutdown_api(request: Request):
    """供 Electron 请求优雅退出；鉴权由统一中间件执行。"""
    server = getattr(request.app.state, "uvicorn_server", None)
    if server is None:
        return {"success": True, "shutdown": "unavailable"}

    async def trigger_shutdown() -> None:
        await asyncio.sleep(0.15)
        server.should_exit = True

    _spawn_background_task(trigger_shutdown())
    return {"success": True, "shutdown": "requested"}


def _find_default_mcp_database_path() -> Optional[str]:
    """为 MCP 选择默认项目输出数据库，不再默认读取项目根目录 zsxq.db。"""
    topics_candidates: List[str] = []
    all_output_candidates: List[str] = []
    # 使用打包路径适配器获取数据库目录
    try:
        from .packaged_path import get_output_dir
        output_dir = get_output_dir()
    except ImportError:
        output_dir = os.path.join(project_root, "output")
    databases_dir = os.path.join(output_dir, "databases")
    if os.path.isdir(databases_dir):
        for dirpath, _, filenames in os.walk(databases_dir):
            for filename in filenames:
                lower_name = filename.lower()
                full_path = os.path.join(dirpath, filename)
                if (
                    lower_name.endswith(".db")
                    and (
                        lower_name.startswith("zsxq_topics_")
                        or lower_name.startswith("zsxq_files_")
                        or lower_name.startswith("zsxq_columns_")
                    )
                ):
                    all_output_candidates.append(full_path)
                if lower_name.startswith("zsxq_topics_") and lower_name.endswith(".db"):
                    topics_candidates.append(full_path)

    if topics_candidates:
        topics_candidates.sort(key=lambda path: os.path.getmtime(path), reverse=True)
        for candidate in topics_candidates:
            try:
                with sqlite3.connect(candidate) as conn:
                    count = conn.execute("SELECT COUNT(*) FROM topics").fetchone()[0]
                if count > 0:
                    return candidate
            except Exception:
                continue

    if all_output_candidates:
        all_output_candidates.sort(key=lambda path: os.path.getmtime(path), reverse=True)
        return all_output_candidates[0]

    return None


def _build_mcp_install_prompt(script_path: str, database_path: Optional[str], python_command: str,
                              data_dir: Optional[str] = None) -> str:
    """生成可复制给 AI 的 MCP 配置提示词。"""
    args = [script_path]
    if data_dir:
        args.extend(["--data-dir", data_dir])
    toml_args = ",\n  ".join(json.dumps(item, ensure_ascii=False) for item in args)
    json_config = json.dumps(
        {
            "mcpServers": {
                "zsxq-data": {
                    "command": python_command,
                    "args": args,
                }
            }
        },
        ensure_ascii=False,
        indent=2,
    )
    db_note = (
        f"- 已发现项目输出数据库示例：{database_path}（配置时通常不需要写入 --db，脚本会自动从数据目录的 output/databases 发现全部群组）"
        if database_path
        else "- 当前未发现项目输出数据库；请先确认数据目录的 output/databases 下存在 zsxq_topics_*.db、zsxq_files_*.db 或 zsxq_columns_*.db。"
    )
    data_note = f"- 数据目录：{data_dir}" if data_dir else "- 数据目录：脚本所在项目目录"

    return f"""你是我的本地开发助手。请帮我配置并启用一个独立的知识星球数据库 MCP。

已知文件路径：
- MCP 脚本：{script_path}
{data_note}
{db_note}
- 推荐 Python 命令：{python_command}

目标：
把 zsxq_mcp.py 配置为本地 stdio MCP 服务，服务名统一使用 zsxq-data，让当前 AI 客户端可以通过 MCP 只读分析知识星球 SQLite 数据库。默认不要绑定项目根目录 zsxq.db，也不要固定某一个群组库；让脚本自动从数据目录的 output/databases 发现全部群组。

请按以下步骤执行：

1. 检查 MCP 脚本是否存在：{script_path}
2. 检查 Python 是否可用。优先使用上面的推荐 Python 命令；如果不可用，再尝试 python 或 python3。
3. 找到当前 AI 客户端的 MCP 配置文件，例如：
   - Codex: 用户主目录下的 .codex/config.toml
   - Claude Desktop: claude_desktop_config.json
   - Cursor / Windsurf / 其他客户端：按当前客户端 MCP 配置规则处理
4. 新增或更新名为 zsxq-data 的 MCP 服务；如果已存在，请更新原配置，不要重复添加。

如果客户端使用 TOML 配置，配置应等价于：

[mcp_servers.zsxq-data]
type = "stdio"
command = {json.dumps(python_command, ensure_ascii=False)}
args = [
  {toml_args}
]

如果客户端使用 JSON 配置，配置应等价于：

{json_config}

5. 保存配置后，检查配置语法是否有效，不要破坏已有 MCP 服务。
6. 提醒我重启或重新加载 AI 客户端，让 zsxq-data MCP 生效。
7. 重启后，请优先调用 zsxq-data 的 list_groups、list_databases、group_database_stats、compare_project_schema、database_stats 验证连接。

使用规则：
- 默认只读分析。
- 多群组分析优先使用 list_groups、group_database_stats、search_topics_all_groups、get_topic_detail_any_group。
- 单库分析再使用 list_databases、compare_project_schema、schema_summary、database_stats、search_topics、get_topic_detail。
- 只有必要时才使用 query_sql。
- query_sql 只能执行 SELECT、WITH、EXPLAIN、安全 PRAGMA。
- 禁止 INSERT、UPDATE、DELETE、DROP、ALTER、CREATE 等写入或结构变更操作。

如果 MCP 工具没有出现，请不要编造结果，请排查脚本路径、数据库路径、Python 命令、配置语法和客户端重启状态。"""


@app.get("/api/assets/mcp.svg")
def get_mcp_icon():
    """读取项目根目录下的 MCP 图标。"""
    icon_path = os.path.join(project_root, "mcp.svg")
    if not os.path.isfile(icon_path):
        raise HTTPException(status_code=404, detail="MCP icon not found")
    return FileResponse(icon_path, media_type="image/svg+xml")


@app.get("/api/mcp/prompt")
def get_mcp_prompt():
    """生成用于接入 MCP 的复制提示词。"""
    script_path = os.path.join(project_root, "zsxq_mcp.py")
    database_path = _find_default_mcp_database_path()
    # 打包后 sys.executable 是后端 exe，不能作为 Python 解释器启动 MCP 脚本
    if getattr(sys, "frozen", False):
        python_command = shutil.which("python") or shutil.which("python3") or "python"
    else:
        python_command = sys.executable or "python"
    return {
        "project_root": project_root,
        "script_path": script_path,
        "database_path": database_path,
        "data_dir": data_dir,
        "python_command": python_command,
        "prompt": _build_mcp_install_prompt(script_path, database_path, python_command, data_dir),
    }


@app.get("/api/groups/{group_id}/export", dependencies=[Depends(require_export_license)])
async def export_group_folder(group_id: str):
    try:
        if not group_id.isdigit():
            raise HTTPException(status_code=400, detail="社群 ID 格式不正确")

        path_manager = get_db_path_manager()
        candidate_dirs = [
            os.path.join(path_manager.base_dir, group_id),
            os.path.join(_get_output_dir(), group_id),
        ]
        group_dir = next((path for path in candidate_dirs if os.path.isdir(path)), None)
        if not group_dir:
            raise HTTPException(status_code=404, detail=f"社群 {group_id} 本地文件夹不存在")

        archive_root = os.path.relpath(group_dir, data_dir).replace("\\", "/")
        if not _is_safe_zip_path(archive_root):
            archive_root = posixpath.join("output", "databases", group_id)
        manifest = _build_export_manifest(
            "single_group",
            group_dir,
            archive_root,
            [{"group_id": group_id, "path": group_dir}],
        )
        zip_path = await asyncio.to_thread(_zip_directory_with_manifest, group_dir, archive_root, manifest)
        filename = f"zsxq_group_{group_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
        return FileResponse(
            zip_path,
            media_type="application/zip",
            filename=filename,
            background=BackgroundTask(lambda: os.path.exists(zip_path) and os.remove(zip_path)),
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"导出社群文件夹失败: {str(e)}")


@app.get("/api/export/all", dependencies=[Depends(require_export_license)])
async def export_all_output_folder():
    try:
        output_dir = _get_output_dir()
        if not os.path.isdir(output_dir):
            raise HTTPException(status_code=404, detail="output 文件夹不存在")

        archive_root = os.path.relpath(output_dir, data_dir).replace("\\", "/")
        if not _is_safe_zip_path(archive_root) or archive_root.startswith(".."):
            archive_root = "output"
        groups = _find_group_dirs_under_output(output_dir)
        manifest = _build_export_manifest("all_output", output_dir, archive_root, groups)
        zip_path = await asyncio.to_thread(_zip_directory_with_manifest, output_dir, archive_root, manifest)
        filename = f"zsxq_output_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
        return FileResponse(
            zip_path,
            media_type="application/zip",
            filename=filename,
            background=BackgroundTask(lambda: os.path.exists(zip_path) and os.remove(zip_path)),
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"导出全部 output 失败: {str(e)}")


async def _run_export_task(group_ids: Optional[List[str]] = None, mode: str = "all_output") -> None:
    def report(processed: int, total: int) -> None:
        percent = 5 + int(90 * processed / max(total, 1))
        _set_export_state(
            status="running",
            percent=percent,
            phase="压缩文件",
            current=processed,
            total=total,
            message=f"已压缩 {processed}/{total} 个文件",
        )

    try:
        _set_export_state(
            status="running", percent=2, phase="准备导出", current=0, total=0,
            message="正在生成导出清单", error=None, zip_path=None, mode=mode,
        )
        output_dir = _get_output_dir()
        if not os.path.isdir(output_dir):
            raise RuntimeError("output 文件夹不存在")
        archive_root = os.path.relpath(output_dir, data_dir).replace("\\", "/")
        if not _is_safe_zip_path(archive_root) or archive_root.startswith(".."):
            archive_root = "output"

        all_groups = _find_group_dirs_under_output(output_dir)
        if group_ids is None:
            groups = all_groups
            allowed_dirs = None
        else:
            requested = {str(item) for item in group_ids}
            groups = [item for item in all_groups if str(item["group_id"]) in requested]
            allowed_dirs = [item["path"] for item in groups]
            selected_size = sum(_get_directory_size(item["path"]) for item in groups)
        if not groups:
            raise RuntimeError("所选社群没有可导出的本地数据")

        data_size = None if group_ids is None else selected_size
        manifest = _build_export_manifest(mode, output_dir, archive_root, groups, data_size)
        _set_export_state(percent=5, phase="生成清单", message=f"共 {len(groups)} 个社群")
        zip_path = await asyncio.to_thread(
            _zip_directory_with_manifest,
            output_dir,
            archive_root,
            manifest,
            report,
            allowed_dirs,
        )
        prefix = "zsxq_groups" if group_ids is not None else "zsxq_output"
        filename = f"{prefix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
        _set_export_state(
            status="ready",
            percent=100,
            phase="导出完成",
            current=0,
            total=0,
            message="导出包已生成，正在下载",
            filename=filename,
            zip_path=zip_path,
            error=None,
        )
    except Exception as exc:
        _set_export_state(
            status="error",
            phase="导出失败",
            message=str(exc),
            error=str(exc),
            zip_path=None,
        )


def _reserve_export(mode: str, total: int = 0) -> bool:
    """原子预留导出任务；False 表示已有运行中或待下载任务。"""
    with export_state_lock:
        if _shutdown_event.is_set():
            raise HTTPException(status_code=503, detail="服务正在关闭，无法启动导出")
        if export_state["status"] == "running" or (
            export_state["status"] == "ready" and export_state.get("zip_path")
        ):
            return False
        export_state.update({
            "status": "running", "mode": mode, "percent": 0, "phase": "准备导出",
            "current": 0, "total": total, "message": "任务已启动", "error": None, "zip_path": None,
        })
        return True


def _start_export_background(coroutine) -> bool:
    """启动导出协程；失败时回滚预留状态，避免永久停留在 running。"""
    try:
        if _spawn_background_task(coroutine):
            return True
    except Exception as exc:
        log_error(f"导出任务启动失败: {exc}", exception=exc)
    _set_export_state(
        status="error", phase="导出失败", message="导出任务启动失败",
        error="导出任务启动失败", zip_path=None,
    )
    return False


@app.post("/api/export/all/start", dependencies=[Depends(require_export_license)])
def start_all_export():
    """启动后台全量导出任务，立即返回。"""
    if not _reserve_export("all_output"):
        with export_state_lock:
            return {"started": False, "status": export_state["status"], "filename": export_state.get("filename")}
    if not _start_export_background(_run_export_task(None, "all_output")):
        raise HTTPException(status_code=503, detail="导出任务启动失败")
    return {"started": True, "status": "running"}


@app.post("/api/export/groups/start", dependencies=[Depends(require_export_license)])
async def start_groups_export(request: Request):
    """启动所选社群导出任务，立即返回。"""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="请求体必须是 JSON")
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
    group_ids = body.get("group_ids")
    if not isinstance(group_ids, list) or not group_ids:
        raise HTTPException(status_code=400, detail="请至少选择一个社群")
    try:
        normalized = [validate_group_id(item) for item in group_ids]
    except HTTPException:
        raise HTTPException(status_code=400, detail="社群 ID 格式不正确")
    normalized = list(dict.fromkeys(normalized))
    if not _reserve_export("selected_groups", len(normalized)):
        with export_state_lock:
            return {"started": False, "status": export_state["status"], "filename": export_state.get("filename")}
    if not _start_export_background(_run_export_task(normalized, "selected_groups")):
        raise HTTPException(status_code=503, detail="导出任务启动失败")
    return {"started": True, "status": "running", "groups_count": len(normalized)}


@app.get("/api/export/progress")
def get_export_progress():
    with export_state_lock:
        data = dict(export_state)
    data.pop("zip_path", None)
    return data


@app.get("/api/export/all/progress")
def get_all_export_progress():
    with export_state_lock:
        data = dict(export_state)
    data.pop("zip_path", None)
    return data


@app.get("/api/export/download", dependencies=[Depends(require_export_license)])
@app.get("/api/export/all/download", dependencies=[Depends(require_export_license)])
def download_all_export():
    with export_state_lock:
        zip_path = export_state.get("zip_path")
        filename = export_state.get("filename") or "zsxq_output.zip"
    if not zip_path or not os.path.exists(zip_path):
        raise HTTPException(status_code=404, detail="导出包尚未生成或已失效")

    def cleanup() -> None:
        should_remove = False
        with export_state_lock:
            if export_state.get("zip_path") == zip_path:
                export_state.update({
                    "status": "idle", "mode": "", "percent": 0, "phase": "", "message": "",
                    "filename": "", "zip_path": None, "error": None,
                })
                should_remove = True
        if should_remove:
            try:
                os.remove(zip_path)
            except OSError:
                pass

    return FileResponse(
        zip_path,
        media_type="application/zip",
        filename=filename,
        background=BackgroundTask(cleanup),
    )


@app.post("/api/import/preview")
async def preview_import_archive(request: Request):
    try:
        archive_bytes = await _read_import_archive(request)
        return await asyncio.to_thread(_build_import_preview, archive_bytes)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"读取导入清单失败: {str(e)}")


def _resolve_import_local_path(raw_path: str) -> str:
    """校验并解析桌面端传入的本地 zip 路径，避免任意路径读取。"""
    candidate = os.path.abspath(os.path.expanduser(raw_path.strip()))
    if not os.path.isfile(candidate):
        raise HTTPException(status_code=400, detail="文件不存在或不是有效路径")
    if not candidate.lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="请选择 zip 文件")
    return candidate


@app.post("/api/import/preview-path")
async def preview_import_local_path(request: Request):
    """桌面端专用：后端直接读取本地 zip 路径生成预览，避免大文件经 HTTP 上传。"""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="请求体必须是 JSON")
    raw_path = body.get("path") if isinstance(body, dict) else None
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise HTTPException(status_code=400, detail="缺少文件路径")
    file_path = _resolve_import_local_path(raw_path)
    try:
        archive_bytes = _read_import_archive_path(file_path)
        return await asyncio.to_thread(_build_import_preview, archive_bytes)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"读取导入清单失败: {str(e)}")


@app.post("/api/import/confirm-path")
async def confirm_import_local_path(request: Request):
    """桌面端专用：后端直接读取本地 zip 路径执行导入。"""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="请求体必须是 JSON")
    raw_path = body.get("path") if isinstance(body, dict) else None
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise HTTPException(status_code=400, detail="缺少文件路径")
    strategy = body.get("strategy", "skip")
    strategy = str(strategy).strip().lower()
    if strategy not in IMPORT_STRATEGIES:
        raise HTTPException(status_code=400, detail=f"未知的导入策略: {strategy}")
    active_task_ids = get_active_task_ids()
    if active_task_ids:
        raise HTTPException(
            status_code=409,
            detail=f"存在正在运行的任务，请先停止后再导入: {', '.join(active_task_ids)}"
        )
    file_path = _resolve_import_local_path(raw_path)
    try:
        archive_bytes = _read_import_archive_path(file_path)
        result = await asyncio.to_thread(_extract_import_archive, archive_bytes, strategy)
        bump_data_revision()
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"导入数据失败: {str(e)}")


@app.post("/api/import/confirm")
async def confirm_import_archive(request: Request):
    try:
        active_task_ids = get_active_task_ids()
        if active_task_ids:
            raise HTTPException(
                status_code=409,
                detail=f"存在正在运行的任务，请先停止后再导入: {', '.join(active_task_ids)}"
            )
        archive_bytes = await _read_import_archive(request)
        strategy = request.headers.get("X-Import-Strategy", "skip").strip().lower()
        if strategy not in IMPORT_STRATEGIES:
            raise HTTPException(status_code=400, detail=f"未知的导入策略: {strategy}")
        result = await asyncio.to_thread(_extract_import_archive, archive_bytes, strategy)
        bump_data_revision()
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"导入数据失败: {str(e)}")


@app.get("/api/import/progress")
def get_import_progress():
    """返回最近一次导入的进度快照。"""
    with import_progress_lock:
        return dict(import_progress)


@app.get("/api/import/reports")
def list_import_reports():
    """列出最近的导入报告摘要。"""
    reports_dir = os.path.join(data_dir, "output", "logs", "imports")
    if not os.path.isdir(reports_dir):
        return {"reports": []}
    reports = []
    for name in sorted(os.listdir(reports_dir), reverse=True):
        if not name.endswith(".json"):
            continue
        path = os.path.join(reports_dir, name)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            reports.append({
                "report_id": data.get("report_id", name[:-5]),
                "started_at": data.get("started_at"),
                "strategy": data.get("strategy"),
                "success": data.get("success"),
                "message": data.get("message"),
                "summary": data.get("summary"),
            })
        except Exception:
            continue
        if len(reports) >= 50:
            break
    return {"reports": reports}


@app.get("/api/import/reports/{report_id}")
def get_import_report(report_id: str):
    """读取单个导入报告。"""
    if os.path.sep in report_id or os.path.altsep and os.path.altsep in report_id:
        raise HTTPException(status_code=400, detail="非法的报告 ID")
    path = os.path.join(data_dir, "output", "logs", "imports", f"{report_id}.json")
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="导入报告不存在")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"读取导入报告失败: {str(e)}")


@app.get("/api/config")
def get_config():
    """获取当前配置"""
    try:
        config = load_config() or {}
        auth_config = config.get('auth', {}) or {}
        download_config = config.get('download', {}) or {}
        database_config = config.get('database', {}) or {}
        cookie = str(auth_config.get('cookie') or '')
        group_id = str(auth_config.get('group_id') or '')

        configured = is_configured()

        # Cookie 保持脱敏；其它可编辑字段返回真实值供设置界面回显。
        return {
            "configured": configured,
            "auth": {
                "cookie": "***" if cookie and cookie != "your_cookie_here" else "未配置",
                "group_id": "" if group_id == "your_group_id_here" else group_id,
            },
            "database": {"path": str(database_config.get('path') or '')},
            "download": {"dir": str(download_config.get('dir') or 'downloads')}
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取配置失败: {str(e)}")

@app.post("/api/config")
def update_config(config: ConfigModel):
    """更新配置（字段级合并，避免覆盖未提交的隐藏配置）"""
    global crawler_instance
    try:
        config_path = _get_writable_config_path()
        config_content = _read_config_text(config_path)

        if config.cookie is not None:
            cookie = config.cookie.strip()
            if cookie and cookie not in ("***", "未配置", "your_cookie_here"):
                # 落盘前用 DPAPI 加密：Cookie 等价于账号完全控制权，
                # 不能以明文躺在用户目录里（见 backend/secret_store.py）。
                config_content = _upsert_toml_value(
                    config_content, "auth", "cookie", secret_store.seal(cookie)
                )

        if config.group_id is not None:
            group_id = config.group_id.strip()
            config_content = _upsert_toml_value(config_content, "auth", "group_id", group_id)

        if config.download_dir is not None:
            download_dir = config.download_dir.strip() or "downloads"
            config_content = _upsert_toml_value(config_content, "download", "dir", download_dir)

        if config.database_path is not None:
            database_path = config.database_path.strip()
            config_content = _upsert_toml_value(
                config_content,
                "database",
                "path",
                database_path,
                comment_if_empty=True,
            )

        with open(config_path, 'w', encoding='utf-8') as f:
            f.write(config_content)

        # 重置爬虫实例，强制重新加载配置
        crawler_instance = None
        clear_account_detect_cache()

        return {"message": "配置更新成功", "success": True}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"更新配置失败: {str(e)}")


@app.get("/api/settings/schedule")
def get_schedule_settings():
    """获取定时采集+下载配置与运行状态"""
    try:
        if _schedule_manager is None:
            settings = load_schedule_settings()
            return {"settings": settings.to_dict(), "status": ScheduleStatus().to_dict()}
        return {
            "settings": _schedule_manager.settings().to_dict(),
            "status": _schedule_manager.status().to_dict(),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取定时配置失败: {str(e)}")


@app.post("/api/settings/schedule")
def update_schedule_settings(request: ScheduleSettingsRequest):
    """保存定时采集+下载配置（独立文件，立即生效）"""
    try:
        settings = ScheduleSettings(
            enabled=request.enabled,
            windows=[TimeWindow(start=w.start, end=w.end) for w in request.windows],
            interval_min=request.interval_min,
            interval_max=request.interval_max,
            group_ids=[str(gid).strip() for gid in request.group_ids if str(gid).strip()],
            run_crawl=request.run_crawl,
            run_download=request.run_download,
            keep_logs=request.keep_logs,
            runs_per_window=request.runs_per_window,
            catch_up_missed_windows=request.catch_up_missed_windows,
        )
        if _schedule_manager:
            saved = _schedule_manager.update_settings(settings)
        else:
            save_schedule_settings(settings)
            saved = settings.to_dict()
        return {"message": "定时配置已保存", "success": True, "settings": saved}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"保存定时配置失败: {str(e)}")


@app.post("/api/schedule/run-now")
def run_schedule_now():
    """立即执行一次定时采集+下载（用于测试/手动触发）"""
    active = get_active_task_ids()
    if active:
        raise HTTPException(status_code=409, detail=f"存在正在运行的任务，请先停止: {', '.join(active)}")
    settings = _schedule_manager.settings() if _schedule_manager else load_schedule_settings()
    group_ids = _scheduled_target_groups(settings)
    if not group_ids:
        raise HTTPException(status_code=400, detail="没有可处理的本地群组")
    task_id = create_task(
        "scheduled_cycle", "手动触发生成定时采集+下载",
        str(group_ids[0]) if len(group_ids) == 1 else f"{len(group_ids)} 个群组",
        group_ids=[str(gid) for gid in group_ids],
    )
    _spawn_task_worker(
        task_id, run_scheduled_cycle_task, task_id, group_ids, settings.run_crawl,
        settings.run_download, "手动触发", False,
    )
    return {"task_id": task_id, "message": "定时任务已创建", "success": True}


@app.post("/api/schedule/skip-current")
def skip_current_schedule_session():
    """停止当日当前时段的定时采集（下一时段自动恢复）。"""
    try:
        if _schedule_manager is None:
            raise HTTPException(status_code=400, detail="定时调度器未启动")
        skipped = _schedule_manager.skip_current_session()
        if not skipped:
            raise HTTPException(status_code=400, detail="当前不在定时时段内")
        return {"success": True, "window": skipped, "message": f"已停止本时段采集（{skipped}，当日有效）"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"停止本时段采集失败: {str(e)}")


def _ensure_no_active_tasks() -> None:
    with task_state_lock:
        active = [
            task_id for task_id, task in current_tasks.items()
            if task.get("status") in {"pending", "running", "paused", "stopping"}
        ]
        if active:
            raise HTTPException(status_code=409, detail=f"存在正在运行的任务，请先停止后再重置: {', '.join(active)}")
        _group_mutations_in_progress.add("*")


@app.delete("/api/local-data/reset")
def reset_all_local_data():
    _ensure_no_active_tasks()
    try:
        details = {
            "output_dir_removed": False,
            "database_dir_removed": False,
            "cache_dir_removed": False,
            "downloads_dir_removed": False,
            "config_removed": False,
            "env_files_removed": [],
            "accounts_json_reset": False,
            "accounts_json_backup_removed": False,
            "task_state_cleared": False,
        }
        errors = []

        close_runtime_handles()
        gc.collect()
        time.sleep(0.3)

        def remove_dir(key: str, path: str) -> None:
            if not os.path.exists(path):
                return
            try:
                shutil.rmtree(path, ignore_errors=False)
                details[key] = True
            except Exception as exc:
                errors.append({"path": path, "error": str(exc)})

        def remove_file(key: str, path: str) -> None:
            if not os.path.exists(path):
                return
            try:
                os.remove(path)
                details[key] = True
            except Exception as exc:
                errors.append({"path": path, "error": str(exc)})

        path_manager = get_db_path_manager()
        # 使用打包路径适配器获取输出目录
        try:
            from .packaged_path import get_output_dir
            output_dir = get_output_dir()
        except ImportError:
            output_dir = LOCAL_OUTPUT_DIR if os.path.isabs(LOCAL_OUTPUT_DIR) else os.path.join(project_root, LOCAL_OUTPUT_DIR)
        database_root = (
            os.path.dirname(path_manager.base_dir)
            if os.path.basename(path_manager.base_dir) == "databases"
            else path_manager.base_dir
        )

        remove_dir("output_dir_removed", output_dir)
        if os.path.abspath(database_root) != os.path.abspath(output_dir):
            remove_dir("database_dir_removed", database_root)

        try:
            from .packaged_path import get_data_dir
            data_dir = get_data_dir()
        except ImportError:
            data_dir = project_root
        remove_dir("cache_dir_removed", os.path.join(data_dir, "cache"))
        remove_dir("downloads_dir_removed", os.path.join(data_dir, "downloads"))
        remove_file("config_removed", os.path.join(data_dir, "config.toml"))

        for env_path in (
            os.path.join(project_root, ".env"),
            os.path.join(project_root, ".env.local"),
            os.path.join(project_root, "frontend", ".env"),
            os.path.join(project_root, "frontend", ".env.local"),
            os.path.join(project_root, "frontend", ".env.development.local"),
            os.path.join(project_root, "frontend", ".env.production.local"),
        ):
            if not os.path.exists(env_path):
                continue
            try:
                os.remove(env_path)
                details["env_files_removed"].append(env_path)
            except Exception as exc:
                errors.append({"path": env_path, "error": str(exc)})

        accounts_path = os.path.join(data_dir, "accounts.json")
        try:
            with open(accounts_path, "w", encoding="utf-8") as f:
                json.dump({"accounts": [], "group_account_map": {}}, f, ensure_ascii=False, indent=2)
            details["accounts_json_reset"] = True
        except Exception as exc:
            errors.append({"path": accounts_path, "error": str(exc)})

        remove_file("accounts_json_backup_removed", accounts_path + ".backup")

        _local_groups_cache["ids"] = set()
        _local_groups_cache["scanned_at"] = time.time()
        _invalidate_group_storage_cache()
        clear_account_detect_cache()

        global task_counter
        current_tasks.clear()
        task_logs.clear()
        task_log_sequences.clear()
        task_log_offsets.clear()
        task_log_metadata.clear()
        task_stop_flags.clear()
        task_pause_events.clear()
        sse_connections.clear()
        _active_group_tasks.clear()
        with task_state_lock:
            task_counter = 0
        details["task_state_cleared"] = True

        success = len(errors) == 0
        return {
            "success": success,
            "message": "已重置为初始状态" if success else "重置部分完成，部分文件删除失败",
            "details": details,
            "errors": errors,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"重置全部本地数据失败: {str(e)}")
    finally:
        with task_state_lock:
            _group_mutations_in_progress.discard("*")
        # 数据目录被清空：推进修订号，前端下一次轮询一定刷新
        bump_data_revision()

# 账号管理 API
@app.get("/api/accounts")
def list_accounts():
    """获取所有账号列表"""
    try:
        sql_mgr = get_accounts_sql_manager()
        accounts = sql_mgr.get_accounts(mask_cookie=True)
        return {"accounts": accounts}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to retrieve account list: {str(e)}")

@app.post("/api/accounts")
def create_account(request: AccountCreateRequest):
    """创建新账号"""
    try:
        sql_mgr = get_accounts_sql_manager()
        acc = sql_mgr.add_account(request.cookie, request.name)
        new_id = acc.get("id")
        safe_acc = sql_mgr.get_account_by_id(new_id, mask_cookie=True)
        # 清除账号群组检测缓存，使新账号的群组立即可见
        clear_account_detect_cache()

        # 后台异步抓取该账号的 self 信息并落库（不阻塞响应）
        if new_id and request.cookie:
            _spawn_background_task(asyncio.to_thread(_fetch_and_store_account_self, new_id, request.cookie))

        return {"account": safe_acc}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to create account: {str(e)}")

@app.delete("/api/accounts/{account_id}")
def remove_account(account_id: str):
    """删除账号"""
    try:
        sql_mgr = get_accounts_sql_manager()
        ok = sql_mgr.delete_account(account_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Account does not exist")
        # 清除账号群组检测缓存
        clear_account_detect_cache()
        return {"success": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to delete account: {str(e)}")

@app.post("/api/groups/{group_id}/assign-account")
def assign_account_to_group(group_id: str, request: AssignGroupAccountRequest):
    """兼容旧接口：社群账号绑定已废弃，统一改为运行时自动匹配。"""
    try:
        return {
            "success": True,
            "message": "社群与账号的静态绑定已废弃；系统会根据当前登录 Cookie 和可用账号自动匹配可访问该社群的账号。"
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to assign account: {str(e)}")

@app.get("/api/groups/{group_id}/account")
def get_group_account(group_id: str):
    """获取群组当前自动匹配到的账号（同步 def，避免账号探测阻塞事件循环）。"""
    try:
        summary = get_account_summary_for_group_auto(group_id)
        return {"account": summary}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取群组账号失败: {str(e)}")

# 账号"自我信息"持久化 (/v3/users/self)
def _fetch_and_store_account_self(account_id: str, cookie: str) -> Optional[Dict[str, Any]]:
    """同步抓取 /v3/users/self 并写入数据库；失败时返回 None。供后台线程或 to_thread 调用。"""
    try:
        if not cookie:
            return None
        headers = build_stealth_headers(cookie)
        resp = requests.get('https://api.zsxq.com/v3/users/self', headers=headers, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        if not data.get('succeeded'):
            if normalize_error_code(data.get('code')) == 1059:
                _note_rate_limit("account_self")
            return None
        rate_limit_guard.mark_success()

        rd = data.get('resp_data', {}) or {}
        user = rd.get('user', {}) or {}
        wechat = (rd.get('accounts', {}) or {}).get('wechat', {}) or {}

        self_info = {
            "uid": user.get("uid"),
            "name": user.get("name") or wechat.get("name"),
            "avatar_url": user.get("avatar_url") or wechat.get("avatar_url"),
            "location": user.get("location"),
            "user_sid": user.get("user_sid"),
            "grade": user.get("grade"),
        }
        db = get_account_info_db()
        db.upsert_self_info(account_id, self_info, raw_json=data)
        return db.get_self_info(account_id)
    except Exception as e:
        print(f"⚠️ 抓取账号 {account_id} self 信息失败: {e}")
        return None


@app.get("/api/accounts/{account_id}/self")
def get_account_self(account_id: str):
    """仅返回数据库中已持久化的账号自我信息；若无则返回 None（请前端调用 refresh 主动刷新）。

    注意：此端点必须保持只读且快速，否则会阻塞 FastAPI 事件循环并拖慢账号管理页切换。
    """
    try:
        db = get_account_info_db()
        info = db.get_self_info(account_id)
        return {"self": info}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to retrieve account info: {str(e)}")

@app.post("/api/accounts/{account_id}/self/refresh")
async def refresh_account_self(account_id: str):
    """强制抓取 /v3/users/self 并更新持久化（在线程池执行，不阻塞事件循环）"""
    try:
        sql_mgr = get_accounts_sql_manager()
        acc = sql_mgr.get_account_by_id(account_id, mask_cookie=False)
        if not acc:
            raise HTTPException(status_code=404, detail="Account does not exist")

        cookie = acc.get("cookie", "")
        if not cookie:
            raise HTTPException(status_code=400, detail="Account has no configured Cookie")

        info = await asyncio.to_thread(_fetch_and_store_account_self, account_id, cookie)
        if info is None:
            raise HTTPException(status_code=502, detail="抓取或解析 /v3/users/self 失败")
        return {"self": info}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to refresh account info: {str(e)}")

@app.get("/api/groups/{group_id}/self")
def get_group_account_self(group_id: str):
    """仅返回群组当前使用账号的已持久化自我信息；若无则返回 None。

    注意：此端点只读，不会主动抓取 zsxq API，避免阻塞事件循环。
    """
    try:
        summary = get_account_summary_for_group_auto(group_id)
        account_id = (summary or {}).get('id', 'default')
        db = get_account_info_db()
        info = db.get_self_info(account_id)
        return {"self": info}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取群组账号信息失败: {str(e)}")

@app.post("/api/groups/{group_id}/self/refresh")
async def refresh_group_account_self(group_id: str):
    """强制抓取群组当前使用账号的自我信息并持久化（在线程池执行，不阻塞事件循环）"""
    try:
        # 账号探测与 Cookie 解析都是同步 IO，放到线程池里，避免冻结事件循环
        summary, cookie = await asyncio.to_thread(
            lambda: (get_account_summary_for_group_auto(group_id),
                     get_cookie_for_group(group_id))
        )
        account_id = (summary or {}).get('id', 'default')

        if not cookie:
            raise HTTPException(status_code=400, detail="未找到可用Cookie，请先配置账号或默认Cookie")

        info = await asyncio.to_thread(_fetch_and_store_account_self, account_id, cookie)
        if info is None:
            raise HTTPException(status_code=502, detail="抓取或解析 /v3/users/self 失败")
        return {"self": info}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"刷新群组账号信息失败: {str(e)}")

@app.get("/api/overview/revision")
def get_overview_revision():
    """概览页指纹：数据修订号 + 活跃任务数。

    前端每轮先打这个"不碰数据库"的微秒级接口：`revision` 没变说明本地数据没动，
    就不必再拉 `/api/database/stats` 和逐群统计——这是治"空闲也整夜空转"的关键。
    """
    with task_state_lock:
        active = sum(
            1
            for task in current_tasks.values()
            if task.get("status") in {"pending", "running", "paused", "stopping"}
        )
    return {"revision": get_data_revision(), "active_tasks": active}


@app.get("/api/database/stats")
def get_database_stats():
    """获取数据库统计信息"""
    try:
        configured = is_configured()
        path_manager = get_db_path_manager()
        groups_info = path_manager.list_all_groups()
        has_local_data = bool(groups_info)
        if not configured and not has_local_data:
            return {
                "configured": False,
                "has_local_data": False,
                "topic_database": {
                    "stats": {},
                    "timestamp_info": {
                        "total_topics": 0,
                        "oldest_timestamp": "",
                        "newest_timestamp": "",
                        "has_data": False,
                    },
                },
                "file_database": {
                    "stats": {},
                },
            }

        # 聚合所有本地群组的数据库统计信息

        if not groups_info:
            # 已配置但尚未产生本地数据
            return {
                "configured": True,
                "has_local_data": False,
                "topic_database": {
                    "stats": {},
                    "timestamp_info": {
                        "total_topics": 0,
                        "oldest_timestamp": "",
                        "newest_timestamp": "",
                        "has_data": False,
                    },
                },
                "file_database": {
                    "stats": {},
                },
            }

        aggregated_topic_stats: Dict[str, int] = {}
        aggregated_file_stats: Dict[str, int] = {}

        oldest_ts: Optional[str] = None
        newest_ts: Optional[str] = None
        total_topics = 0
        has_data = False

        for gi in groups_info:
            group_id = gi.get("group_id")
            topics_db_path = gi.get("topics_db")
            if not topics_db_path:
                continue

            # 话题数据库统计
            db = ZSXQDatabase(topics_db_path)
            try:
                topic_stats = db.get_database_stats()
                ts_info = db.get_timestamp_range_info()
            finally:
                db.close()

            for table, count in (topic_stats or {}).items():
                aggregated_topic_stats[table] = aggregated_topic_stats.get(table, 0) + int(count or 0)

            if ts_info.get("has_data"):
                has_data = True
                ot = ts_info.get("oldest_timestamp")
                nt = ts_info.get("newest_timestamp")
                if ot:
                    if oldest_ts is None or ot < oldest_ts:
                        oldest_ts = ot
                if nt:
                    if newest_ts is None or nt > newest_ts:
                        newest_ts = nt
                total_topics += int(ts_info.get("total_topics") or 0)

            # 文件数据库统计（如存在）
            db_paths = path_manager.list_group_databases(str(group_id))
            files_db_path = db_paths.get("files")
            if files_db_path:
                fdb = ZSXQFileDatabase(files_db_path)
                try:
                    file_stats = fdb.get_database_stats()
                finally:
                    fdb.close()

                for table, count in (file_stats or {}).items():
                    aggregated_file_stats[table] = aggregated_file_stats.get(table, 0) + int(count or 0)

        timestamp_info = {
            "total_topics": total_topics,
            "oldest_timestamp": oldest_ts or "",
            "newest_timestamp": newest_ts or "",
            "has_data": has_data,
        }

        return {
            "configured": configured,
            "has_local_data": True,
            "topic_database": {
                "stats": aggregated_topic_stats,
                "timestamp_info": timestamp_info,
            },
            "file_database": {
                "stats": aggregated_file_stats,
            },
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取数据库统计失败: {str(e)}")

@app.get("/api/tasks")
def get_tasks():
    """获取所有任务状态"""
    return list(current_tasks.values())


@app.get("/api/tasks/{task_id}")
def get_task(task_id: str):
    """获取特定任务状态；重启后从 task_params 表恢复参数，状态由日志元数据兜底。"""
    task = current_tasks.get(task_id)
    if task is None:
        # 重启后内存里没有该任务：用磁盘恢复的元数据 + 参数表拼一份只读结果
        meta = task_log_metadata.get(task_id)
        params_record = get_task_params(task_id)
        if not meta and not params_record:
            raise HTTPException(status_code=404, detail="任务不存在")
        task = dict(meta or {})
        task.setdefault("task_id", task_id)
        task.setdefault("status", "unknown")
        task.setdefault("result", None)
        task.setdefault("progress", None)
        if params_record:
            task.setdefault("type", params_record.get("task_type"))
            task.setdefault("group_id", params_record.get("group_id"))
            task["params"] = params_record.get("params") or {}
            task["params_created_at"] = params_record.get("created_at")
        return task

    # 运行中的任务若内存里没有 params（例如由旧代码创建），回落到数据库
    if not task.get("params"):
        params_record = get_task_params(task_id)
        if params_record:
            task["params"] = params_record.get("params") or {}
    return task

def mark_image_backfill_stopped(task_id: str) -> Optional[str]:
    """用户主动停止图片入库时写 stopped，返回群组 ID（非图片任务返回 None）。

    和异常中断区分开：崩溃/关窗保留 running，下次启动自动续跑；用户点了「停止」
    就该真的停下来，否则下次开软件又自己继续请求那几千张图。
    """
    task = current_tasks.get(task_id) or {}
    if task.get("type") != "image_backfill":
        return None
    group_id = str(task.get("group_id") or "")
    if not group_id.isdigit():
        return None
    if image_backfill_progress.mark_stopped(group_id):
        add_task_log(
            task_id,
            "⏹️ 已记录为手动停止：下次启动不会自动续跑，需要时再点一次「图片入库」",
        )
        return group_id
    return None


@app.post("/api/tasks/{task_id}/stop")
def stop_task_api(task_id: str):
    """停止任务"""
    if stop_task(task_id):
        mark_image_backfill_stopped(task_id)
        return {"message": "任务停止请求已发送", "task_id": task_id}
    else:
        raise HTTPException(status_code=404, detail="任务不存在或无法停止")


@app.post("/api/tasks/{task_id}/pause")
def pause_task_api(task_id: str):
    """暂停任务（在下一个检查点生效）"""
    if pause_task(task_id):
        return {"message": "任务暂停请求已发送", "task_id": task_id}
    raise HTTPException(status_code=400, detail="任务不存在或当前状态不可暂停")


@app.post("/api/tasks/{task_id}/resume")
def resume_task_api(task_id: str):
    """继续已暂停的任务"""
    if resume_task(task_id):
        return {"message": "任务已继续", "task_id": task_id}
    raise HTTPException(status_code=400, detail="任务不存在或当前状态不可继续")

# 后台任务执行函数
def run_crawl_historical_task(task_id: str, group_id: str, pages: int, per_page: int, crawl_settings: CrawlHistoricalRequest = None):
    """后台执行历史数据爬取任务"""
    try:
        # 检查任务是否被停止
        if is_task_stopped(task_id):
            return

        update_task(task_id, "running", f"开始爬取历史数据 {pages} 页...")
        add_task_log(task_id, f"🚀 开始获取历史数据，{pages} 页，每页 {per_page} 条")

        # 检查任务是否被停止
        if is_task_stopped(task_id):
            return

        # 设置日志回调函数
        def log_callback(message: str):
            add_task_log(task_id, message)

        # 设置停止检查函数
        def stop_check():
            return is_task_stopped(task_id)

        # 为每个任务创建独立的爬虫实例，使用传入的group_id
        # 自动匹配该群组所属账号，获取对应Cookie
        cookie = get_cookie_for_group(group_id)
        # 使用传入的group_id而不是配置文件中的固定值
        path_manager = get_db_path_manager()
        db_path = path_manager.get_topics_db_path(group_id)

        crawler = ZSXQInteractiveCrawler(cookie, group_id, db_path, log_callback)
        # 设置停止检查函数
        crawler.stop_check_func = stop_check

        # 设置自定义间隔参数
        if crawl_settings:
            crawler.set_custom_intervals(
                crawl_interval_min=crawl_settings.crawlIntervalMin,
                crawl_interval_max=crawl_settings.crawlIntervalMax,
                long_sleep_interval_min=crawl_settings.longSleepIntervalMin,
                long_sleep_interval_max=crawl_settings.longSleepIntervalMax,
                pages_per_batch=crawl_settings.pagesPerBatch
            )

        # 检查任务是否在设置过程中被停止
        if is_task_stopped(task_id):
            add_task_log(task_id, "🛑 任务在初始化过程中被停止")
            return

        add_task_log(task_id, "📡 连接到知识星球API...")
        add_task_log(task_id, "🔍 检查数据库状态...")

        # 检查任务是否被停止
        if is_task_stopped(task_id):
            return

        result = crawler.crawl_incremental(pages, per_page)

        # 检查任务是否被停止
        if is_task_stopped(task_id):
            return

        # 检查是否是会员过期错误
        if result and result.get('expired'):
            add_task_log(task_id, f"❌ 会员已过期: {result.get('message', '成员体验已到期')}")
            update_task(task_id, "failed", "会员已过期", {"expired": True, "code": result.get('code'), "message": result.get('message')})
            return

        add_task_log(task_id, f"✅ 获取完成！新增话题: {result.get('new_topics', 0)}, 更新话题: {result.get('updated_topics', 0)}")
        trigger_crawl_image_backfill(group_id, source_task_id=task_id)
        complete_crawl_task(task_id, group_id, "历史数据爬取完成", result)
    except Exception as e:
        if not is_task_stopped(task_id):
            add_task_log(task_id, f"❌ 获取失败: {str(e)}")
            update_task(task_id, "failed", f"爬取失败: {str(e)}")

def run_file_download_task(task_id: str, group_id: str, max_files: Optional[int], sort_by: str,
                          download_interval: Optional[float] = None, long_sleep_interval: Optional[float] = None,
                          files_per_batch: Optional[int] = None, download_interval_min: Optional[float] = None,
                          download_interval_max: Optional[float] = None,
                          long_sleep_interval_min: Optional[float] = None,
                          long_sleep_interval_max: Optional[float] = None,
                          collect_mode: Optional[str] = None,
                          start_time: Optional[str] = None, end_time: Optional[str] = None,
                          last_days: Optional[int] = None,
                          status_filter: str = 'pending',
                          file_ids: Optional[List[str]] = None):
    """后台执行文件下载任务"""
    try:
        update_task(task_id, "running", "开始文件下载...")

        def log_callback(message: str):
            add_task_log(task_id, message)

        # 设置停止检查函数
        def stop_check():
            return is_task_stopped(task_id)

        # 为每个任务创建独立的文件下载器实例，使用传入的group_id
        # 自动匹配该群组所属账号，获取对应Cookie
        cookie = get_cookie_for_group(group_id)

        # 使用传入的group_id而不是配置文件中的固定值
        from .zsxq_file_downloader import ZSXQFileDownloader
        from .db_path_manager import get_db_path_manager

        path_manager = get_db_path_manager()
        db_path = path_manager.get_files_db_path(group_id)

        downloader = ZSXQFileDownloader(
            cookie=cookie,
            group_id=group_id,
            db_path=db_path,
            download_interval=download_interval,
            long_sleep_interval=long_sleep_interval,
            files_per_batch=files_per_batch,
            download_interval_min=download_interval_min,
            download_interval_max=download_interval_max,
            long_sleep_interval_min=long_sleep_interval_min,
            long_sleep_interval_max=long_sleep_interval_max
        )
        # 设置日志回调和停止检查函数
        downloader.log_callback = log_callback
        downloader.stop_check_func = stop_check

        add_task_log(task_id, "⚙️ 下载配置:")
        add_task_log(
            task_id,
            f"   ⏱️ 单次下载间隔: {download_interval if download_interval is not None else f'{download_interval_min}~{download_interval_max}（系统设置）'}秒",
        )
        add_task_log(
            task_id,
            f"   😴 长休眠间隔: {long_sleep_interval if long_sleep_interval is not None else f'{long_sleep_interval_min}~{long_sleep_interval_max}（系统设置）'}秒",
        )
        add_task_log(
            task_id,
            f"   📦 批次大小: {files_per_batch if files_per_batch is not None else '跟随系统设置'}个文件",
        )
        if collect_mode:
            add_task_log(task_id, f"   🔄 文件列表刷新模式: {collect_mode}")
        add_task_log(task_id, f"   🔍 状态筛选: {status_filter}")
        if file_ids is not None:
            add_task_log(task_id, f"   🎯 指定文件数: {len(file_ids)}")
        if sort_by == "create_time" and collect_mode == "range":
            add_task_log(
                task_id,
                f"   🗓️ 文件时间范围: start={start_time or 'auto'}, end={end_time or 'now'}, last_days={last_days or 'none'}"
            )

        # 将下载器实例存储到全局字典中
        global file_downloader_instances
        file_downloader_instances[task_id] = downloader

        # 检查任务是否在设置过程中被停止
        if is_task_stopped(task_id):
            add_task_log(task_id, "🛑 任务在初始化过程中被停止")
            return

        if collect_mode != "none":
            add_task_log(task_id, "📡 连接到知识星球API...")
            add_task_log(task_id, "🔍 开始收集文件列表...")

            # 未指定模式时保持旧的增量收集行为；none 模式完全跳过列表收集。
            if sort_by == "create_time" and collect_mode == "range":
                collect_result = downloader.collect_files_by_time(
                    sort="by_create_time",
                    range_start_time=start_time,
                    range_end_time=end_time,
                    last_days=last_days
                )
            elif sort_by == "create_time" and collect_mode == "latest":
                collect_result = downloader.collect_files_by_time(sort="by_create_time")
            else:
                collect_result = downloader.collect_incremental_files()

            # 检查任务是否被停止
            if is_task_stopped(task_id):
                return

            add_task_log(task_id, f"📊 文件收集完成: {collect_result}")
        else:
            add_task_log(task_id, "⏭️ 已跳过文件列表收集，直接使用数据库记录")
        add_task_log(task_id, "🚀 开始下载文件...")

        # 根据排序方式下载文件
        if sort_by == "download_count":
            result = downloader.download_files_from_database(
                max_files=max_files, status_filter=status_filter, file_ids=file_ids,
                order_by='download_count DESC'
            )
        else:
            result = downloader.download_files_from_database(
                max_files=max_files,
                status_filter=status_filter,
                file_ids=file_ids,
                order_by='create_time DESC',
                start_time=start_time if collect_mode == "range" else None,
                end_time=end_time if collect_mode == "range" else None,
                last_days=last_days if collect_mode == "range" else None
            )

        # 检查任务是否被停止
        if is_task_stopped(task_id):
            return

        add_task_log(task_id, "✅ 文件下载完成！")
        update_task(task_id, "completed", "文件下载完成", {"downloaded_files": result})
    except Exception as e:
        if not is_task_stopped(task_id):
            add_task_log(task_id, f"❌ 文件下载失败: {str(e)}")
            update_task(task_id, "failed", f"文件下载失败: {str(e)}")
    finally:
        # 清理下载器实例
        if task_id in file_downloader_instances:
            del file_downloader_instances[task_id]


def _scheduled_target_groups(settings: ScheduleSettings) -> List[str]:
    """解析定时任务要处理的群组：优先用配置列表，否则用全部本地群。"""
    if settings.group_ids:
        return list(settings.group_ids)
    return [str(gid) for gid in scan_local_groups()]


def _topic_time_reached_window(topic_time: str, window: str) -> bool:
    """最新话题时间是否进入当前时段，区分“采到本时段新话题”与“只补到历史话题”。"""
    if not topic_time or not window:
        return False
    start = str(window).split("-")[0].strip()
    if ":" not in start:
        return True
    threshold = f"{datetime.now().date().isoformat()}T{start.zfill(5)}:00"
    return topic_time[:19] >= threshold


def run_scheduled_cycle_task(task_id: str, group_ids: List[str], run_crawl: bool, run_download: bool,
                             window: str = "手动触发", report_to_schedule: bool = True,
                             session_key: str = "") -> None:
    """定时一轮：按顺序对每个群组执行采集与下载（复用现成任务执行体）。

    report_to_schedule=False 用于手动触发，避免污染定时时段的成功次数与排期。
    session_key 非空时，任务完成后回报调度器该时段实例已执行，防止启动补跑重复触发。
    """
    run_lines: List[str] = []
    current_group: Optional[str] = None
    crawl_attempted = False
    crawl_advanced = False

    def emit(message: str) -> None:
        run_lines.append(message)
        # 多群任务共用 task_id，日志按当前处理的群组落盘，便于社群任务日志按群筛选
        add_task_log(task_id, message, group_id=current_group)

    completed_groups = 0
    failed_items = 0
    try:
        update_task(task_id, "running", "定时任务开始执行")
        set_task_progress(task_id, percent=0.0, current=0, total=len(group_ids), unit="个群组")
        emit(f"⏰ 定时任务开始（{window}），共 {len(group_ids)} 个群组")
        for group_id in group_ids:
            current_group = str(group_id)
            if is_task_stopped(task_id):
                emit("🛑 定时任务已停止")
                return
            emit(f"⏰ 定时处理群组 {group_id}")

            if run_crawl:
                if is_task_stopped(task_id):
                    return
                emit(f"  ├ 采集最新记录 (群组 {group_id})")
                capture_topic_time_baseline(task_id, group_id)
                try:
                    # 定时任务触发时强制刷新账号检测，避免使用启动时 DNS 故障留下的失效 Cookie 映射
                    cookie = get_cookie_for_group(group_id, force_refresh=True)
                    if not cookie or cookie == "your_cookie_here":
                        raise ValueError("未找到可用 Cookie，请在账号中心或调试测试页更新")
                    path_manager = get_db_path_manager()
                    db_path = path_manager.get_topics_db_path(group_id)
                    crawler = ZSXQInteractiveCrawler(
                        cookie, group_id, db_path,
                        lambda message: emit(f"  [采集] {message}"),
                    )
                    crawler.stop_check_func = lambda: is_task_stopped(task_id)
                    result = crawler.crawl_latest_until_complete()
                    if getattr(crawler, "auth_failed", False):
                        # 认证失败：清掉失效映射缓存，让本时段下一次触发重新检测账号
                        clear_account_detect_cache()
                        failed_items += 1
                        emit(f"  └ ❌ {crawler.auth_error or 'Cookie 认证失败'}，本轮采集中止")
                    elif (result or {}).get("errors", 0):
                        failed_items += 1
                        emit(f"  └ ❌ 采集出现 {result['errors']} 项错误，本轮视为失败")
                    else:
                        crawl_attempted = True
                        new_topics = (result or {}).get("new_topics", 0)
                        emit(
                            f"  └ 采集完成：新增 {new_topics}，更新 {result.get('updated_topics', 0)}"
                        )
                        progress_warning = check_topic_time_progress(task_id, group_id)
                        trigger_crawl_image_backfill(group_id, source_task_id=task_id, log_callback=emit)
                        topic_time_after = (current_tasks.get(task_id) or {}).get("topic_time_after") or ""
                        if (new_topics > 0 or not progress_warning) and _topic_time_reached_window(
                            topic_time_after, window
                        ):
                            crawl_advanced = True
                        elif new_topics > 0:
                            emit("  ⏳ 新增话题仍早于当前时段（补到的是历史话题），本时段继续重试")
                except Exception as exc:
                    failed_items += 1
                    emit(f"  └ ❌ 采集失败: {exc}")

            if run_download:
                if is_task_stopped(task_id):
                    return
                emit(f"  ├ 收集并下载文件 (群组 {group_id})")
                try:
                    # 先增量收集文件列表，再下载待下载文件
                    cookie = get_cookie_for_group(group_id)
                    from .zsxq_file_downloader import ZSXQFileDownloader

                    path_manager = get_db_path_manager()
                    db_path = path_manager.get_files_db_path(group_id)
                    downloader = ZSXQFileDownloader(cookie, group_id, db_path)
                    downloader.log_callback = lambda message: emit(f"  [下载] {message}")
                    downloader.stop_check_func = lambda: is_task_stopped(task_id)
                    file_downloader_instances[task_id] = downloader
                    try:
                        downloader.collect_incremental_files()
                        if not is_task_stopped(task_id):
                            result = downloader.download_files_from_database(status_filter='pending')
                            emit(f"  └ 下载完成：{result}")
                    finally:
                        if task_id in file_downloader_instances:
                            del file_downloader_instances[task_id]
                except Exception as exc:
                    failed_items += 1
                    emit(f"  └ ❌ 下载失败: {exc}")

            completed_groups += 1
            set_task_progress(
                task_id,
                percent=round(completed_groups * 100.0 / max(len(group_ids), 1), 1),
                current=completed_groups,
                total=len(group_ids),
                unit="个群组",
            )

        result_summary = f"完成 {completed_groups}/{len(group_ids)} 个群组"
        if failed_items:
            result_summary += f"，{failed_items} 项失败"
            emit(f"❌ 定时任务失败：{result_summary}")
            if _schedule_manager and report_to_schedule:
                _schedule_manager.report_run_result(False, window, result_summary, run_lines, session_key=session_key)
            update_task(task_id, "failed", f"定时任务失败：{result_summary}")
        else:
            emit(f"✅ 定时任务完成：{result_summary}")
            empty_run = bool(run_crawl and crawl_attempted and not crawl_advanced)
            if empty_run:
                emit("↻ 本轮未采集到新话题，本时段不消耗采集次数，将在随机间隔后重试")
            if _schedule_manager and report_to_schedule:
                _schedule_manager.report_run_result(True, window, result_summary, run_lines,
                                                    empty_run=empty_run, session_key=session_key)
            update_task(task_id, "completed", "定时任务完成")
    except Exception as e:
        if not is_task_stopped(task_id):
            add_task_log(task_id, f"❌ 定时任务失败: {e}")
            update_task(task_id, "failed", f"定时任务失败: {e}")
            if _schedule_manager and report_to_schedule:
                _schedule_manager.report_run_result(
                    False, window, f"失败: {e}", run_lines + [f"❌ 定时任务失败: {e}"],
                    session_key=session_key,
                )


def trigger_scheduled_cycle(settings: ScheduleSettings, window_key: str, session_key: str = "") -> str:
    """调度器回调：创建后台任务执行一轮定时采集+下载。

    返回空字符串表示已启动；返回非空字符串表示本次未能启动的原因（供调度器
    记录到采集日志并按短间隔重试，而不是静默跳过整段窗口）。
    session_key 用于把「该时段实例已执行」回报给调度器，避免启动补跑重复触发。
    """
    active = get_active_task_ids()
    if active:
        reason = f"已有活跃任务（{', '.join(active)}）"
        log_warning(f"定时任务跳过：{reason}")
        return reason
    group_ids = _scheduled_target_groups(settings)
    if not group_ids:
        reason = "没有可处理的本地群组"
        log_warning(f"定时任务跳过：{reason}")
        return reason
    if not settings.run_crawl and not settings.run_download:
        reason = "采集与下载均未启用"
        log_warning(f"定时任务跳过：{reason}")
        return reason
    task_id = create_task(
        "scheduled_cycle",
        f"定时采集+下载（{window_key}，{len(group_ids)} 个群组）",
        str(group_ids[0]) if len(group_ids) == 1 else f"{len(group_ids)} 个群组",
        group_ids=[str(gid) for gid in group_ids],
    )
    log_info(f"⏰ 创建定时任务 {task_id}：采集={settings.run_crawl} 下载={settings.run_download}")
    try:
        _spawn_task_worker(
            task_id, run_scheduled_cycle_task, task_id, group_ids, settings.run_crawl,
            settings.run_download, window_key, True, session_key,
        )
    except Exception as exc:
        log_error(f"定时任务启动失败: {exc}", exception=exc)
        return f"定时任务启动失败: {exc}"
    return ""


def run_single_file_download_task(task_id: str, group_id: str, file_id: int):
    """运行单个文件下载任务"""
    try:
        update_task(task_id, "running", f"开始下载文件 (ID: {file_id})...")

        def log_callback(message: str):
            add_task_log(task_id, message)

        # 设置停止检查函数
        def stop_check():
            return is_task_stopped(task_id)

        # 创建文件下载器实例
        # 自动匹配该群组所属账号，获取对应Cookie
        cookie = get_cookie_for_group(group_id)

        from .zsxq_file_downloader import ZSXQFileDownloader
        from .db_path_manager import get_db_path_manager

        path_manager = get_db_path_manager()
        db_path = path_manager.get_files_db_path(group_id)

        downloader = ZSXQFileDownloader(
            cookie=cookie,
            group_id=group_id,
            db_path=db_path
        )
        # 设置日志回调和停止检查函数
        downloader.log_callback = log_callback
        downloader.stop_check_func = stop_check

        # 将下载器实例存储到全局字典中
        global file_downloader_instances
        file_downloader_instances[task_id] = downloader

        # 检查任务是否在设置过程中被停止
        if is_task_stopped(task_id):
            add_task_log(task_id, "🛑 任务在初始化过程中被停止")
            return

        # 尝试从数据库获取文件信息
        downloader.file_db.cursor.execute('''
            SELECT file_id, name, size, download_count
            FROM files
            WHERE file_id = ?
        ''', (file_id,))

        result = downloader.file_db.cursor.fetchone()

        if result:
            # 如果数据库中有文件信息，使用数据库信息
            file_id_db, file_name, file_size, download_count = result
            add_task_log(task_id, f"📄 从数据库获取文件信息: {file_name} ({file_size} bytes)")

            # 构造文件信息结构
            file_info = {
                'file': {
                    'id': file_id,
                    'name': file_name,
                    'size': file_size,
                    'download_count': download_count
                }
            }
        else:
            # 如果数据库中没有文件信息，直接尝试下载
            add_task_log(task_id, f"📄 数据库中无文件信息，尝试直接下载文件 ID: {file_id}")

            # 构造最小文件信息结构
            file_info = {
                'file': {
                    'id': file_id,
                    'name': f'file_{file_id}',  # 使用默认文件名
                    'size': 0,  # 未知大小
                    'download_count': 0
                }
            }

        # 下载文件
        result = downloader.download_file(file_info)

        if result == "skipped":
            add_task_log(task_id, "✅ 文件已存在，跳过下载")
            actual_file_info = file_info['file']
            actual_file_name = actual_file_info.get('name', f'file_{file_id}')
            actual_file_size = actual_file_info.get('size', 0)

            local_path = downloader._resolve_download_target(file_id, actual_file_name, actual_file_size)

            if os.path.exists(local_path):
                actual_file_size = os.path.getsize(local_path)

            downloader.file_db.cursor.execute('''
                INSERT OR IGNORE INTO files
                (file_id, name, size, download_status, local_path, download_time, download_count)
                VALUES (?, ?, ?, 'completed', ?, CURRENT_TIMESTAMP, ?)
            ''', (file_id, actual_file_name, actual_file_size, local_path,
                  actual_file_info.get('download_count', 0)))
            downloader.file_db.cursor.execute('''
                UPDATE files
                SET name = ?,
                    size = ?,
                    download_status = 'completed',
                    local_path = ?,
                    download_time = CURRENT_TIMESTAMP,
                    download_count = ?
                WHERE file_id = ?
            ''', (actual_file_name, actual_file_size, local_path,
                  actual_file_info.get('download_count', 0), file_id))
            downloader.file_db.conn.commit()
            update_task(task_id, "completed", "文件已存在")
        elif result:
            add_task_log(task_id, "✅ 文件下载成功")

            # 获取实际下载的文件信息
            actual_file_info = file_info['file']
            actual_file_name = actual_file_info.get('name', f'file_{file_id}')
            actual_file_size = actual_file_info.get('size', 0)

            # 检查本地文件获取实际大小
            local_path = downloader._resolve_download_target(file_id, actual_file_name, actual_file_size)

            if os.path.exists(local_path):
                actual_file_size = os.path.getsize(local_path)

            # 更新或插入文件状态
            downloader.file_db.cursor.execute('''
                INSERT OR IGNORE INTO files
                (file_id, name, size, download_status, local_path, download_time, download_count)
                VALUES (?, ?, ?, 'completed', ?, CURRENT_TIMESTAMP, ?)
            ''', (file_id, actual_file_name, actual_file_size, local_path,
                  actual_file_info.get('download_count', 0)))
            downloader.file_db.cursor.execute('''
                UPDATE files
                SET name = ?,
                    size = ?,
                    download_status = 'completed',
                    local_path = ?,
                    download_time = CURRENT_TIMESTAMP,
                    download_count = ?
                WHERE file_id = ?
            ''', (actual_file_name, actual_file_size, local_path,
                  actual_file_info.get('download_count', 0), file_id))
            downloader.file_db.conn.commit()

            update_task(task_id, "completed", "下载成功")
        else:
            add_task_log(task_id, "❌ 文件下载失败")
            update_task(task_id, "failed", "下载失败")

    except Exception as e:
        if not is_task_stopped(task_id):
            add_task_log(task_id, f"❌ 任务执行失败: {str(e)}")
            update_task(task_id, "failed", f"任务失败: {str(e)}")
    finally:
        # 清理下载器实例
        if task_id in file_downloader_instances:
            del file_downloader_instances[task_id]

def run_single_file_download_task_with_info(task_id: str, group_id: str, file_id: int,
                                           file_name: Optional[str] = None, file_size: Optional[int] = None):
    """运行单个文件下载任务（带文件信息）"""
    try:
        update_task(task_id, "running", f"开始下载文件 (ID: {file_id})...")

        def log_callback(message: str):
            add_task_log(task_id, message)

        # 设置停止检查函数
        def stop_check():
            return is_task_stopped(task_id)

        # 创建文件下载器实例
        # 自动匹配该群组所属账号，获取对应Cookie
        cookie = get_cookie_for_group(group_id)

        from .zsxq_file_downloader import ZSXQFileDownloader
        from .db_path_manager import get_db_path_manager

        path_manager = get_db_path_manager()
        db_path = path_manager.get_files_db_path(group_id)

        downloader = ZSXQFileDownloader(
            cookie=cookie,
            group_id=group_id,
            db_path=db_path
        )
        # 设置日志回调和停止检查函数
        downloader.log_callback = log_callback
        downloader.stop_check_func = stop_check

        # 将下载器实例存储到全局字典中
        global file_downloader_instances
        file_downloader_instances[task_id] = downloader

        # 检查任务是否在设置过程中被停止
        if is_task_stopped(task_id):
            add_task_log(task_id, "🛑 任务在初始化过程中被停止")
            return

        # 构造文件信息结构
        if file_name and file_size:
            add_task_log(task_id, f"📄 使用提供的文件信息: {file_name} ({file_size} bytes)")
            file_info = {
                'file': {
                    'id': file_id,
                    'name': file_name,
                    'size': file_size,
                    'download_count': 0
                }
            }
        else:
            # 尝试从数据库获取文件信息
            downloader.file_db.cursor.execute('''
                SELECT file_id, name, size, download_count
                FROM files
                WHERE file_id = ?
            ''', (file_id,))

            result = downloader.file_db.cursor.fetchone()

            if result:
                file_id_db, db_file_name, db_file_size, download_count = result
                add_task_log(task_id, f"📄 从数据库获取文件信息: {db_file_name} ({db_file_size} bytes)")
                file_info = {
                    'file': {
                        'id': file_id,
                        'name': db_file_name,
                        'size': db_file_size,
                        'download_count': download_count
                    }
                }
            else:
                add_task_log(task_id, f"📄 直接下载文件 ID: {file_id}")
                file_info = {
                    'file': {
                        'id': file_id,
                        'name': f'file_{file_id}',
                        'size': 0,
                        'download_count': 0
                    }
                }

        # 下载文件
        result = downloader.download_file(file_info)

        if result == "skipped":
            add_task_log(task_id, "✅ 文件已存在，跳过下载")
            actual_file_info = file_info['file']
            actual_file_name = actual_file_info.get('name', f'file_{file_id}')
            actual_file_size = actual_file_info.get('size', 0)

            local_path = downloader._resolve_download_target(file_id, actual_file_name, actual_file_size)

            if os.path.exists(local_path):
                actual_file_size = os.path.getsize(local_path)

            downloader.file_db.cursor.execute('''
                INSERT OR IGNORE INTO files
                (file_id, name, size, download_status, local_path, download_time, download_count)
                VALUES (?, ?, ?, 'completed', ?, CURRENT_TIMESTAMP, ?)
            ''', (file_id, actual_file_name, actual_file_size, local_path,
                  actual_file_info.get('download_count', 0)))
            downloader.file_db.cursor.execute('''
                UPDATE files
                SET name = ?,
                    size = ?,
                    download_status = 'completed',
                    local_path = ?,
                    download_time = CURRENT_TIMESTAMP,
                    download_count = ?
                WHERE file_id = ?
            ''', (actual_file_name, actual_file_size, local_path,
                  actual_file_info.get('download_count', 0), file_id))
            downloader.file_db.conn.commit()
            update_task(task_id, "completed", "文件已存在")
        elif result:
            add_task_log(task_id, "✅ 文件下载成功")

            # 获取实际下载的文件信息
            actual_file_info = file_info['file']
            actual_file_name = actual_file_info.get('name', f'file_{file_id}')
            actual_file_size = actual_file_info.get('size', 0)

            # 检查本地文件获取实际大小
            local_path = downloader._resolve_download_target(file_id, actual_file_name, actual_file_size)

            if os.path.exists(local_path):
                actual_file_size = os.path.getsize(local_path)

            # 更新或插入文件状态
            downloader.file_db.cursor.execute('''
                INSERT OR IGNORE INTO files
                (file_id, name, size, download_status, local_path, download_time, download_count)
                VALUES (?, ?, ?, 'completed', ?, CURRENT_TIMESTAMP, ?)
            ''', (file_id, actual_file_name, actual_file_size, local_path,
                  actual_file_info.get('download_count', 0)))
            downloader.file_db.cursor.execute('''
                UPDATE files
                SET name = ?,
                    size = ?,
                    download_status = 'completed',
                    local_path = ?,
                    download_time = CURRENT_TIMESTAMP,
                    download_count = ?
                WHERE file_id = ?
            ''', (actual_file_name, actual_file_size, local_path,
                  actual_file_info.get('download_count', 0), file_id))
            downloader.file_db.conn.commit()

            update_task(task_id, "completed", "下载成功")
        else:
            add_task_log(task_id, "❌ 文件下载失败")
            update_task(task_id, "failed", "下载失败")

    except Exception as e:
        if not is_task_stopped(task_id):
            add_task_log(task_id, f"❌ 任务执行失败: {str(e)}")
            update_task(task_id, "failed", f"任务失败: {str(e)}")
    finally:
        # 清理下载器实例
        if task_id in file_downloader_instances:
            del file_downloader_instances[task_id]

# 群组相关辅助函数
def fetch_groups_from_api(cookie: str) -> List[dict]:
    """从知识星球API获取群组列表"""
    import requests

    # 如果是测试Cookie，返回模拟数据
    if cookie == "test_cookie":
        return [
            {
                "group_id": 123456,
                "name": "测试知识星球群组",
                "type": "public",
                "background_url": "https://via.placeholder.com/400x200/4f46e5/ffffff?text=Test+Group",
                "description": "这是一个用于测试的知识星球群组，包含各种技术讨论和学习资源分享。",
                "create_time": "2023-01-15T10:30:00+08:00",
                "subscription_time": "2024-01-01T00:00:00+08:00",
                "expiry_time": "2024-12-31T23:59:59+08:00",
                "status": "active",
                "owner": {
                    "user_id": 1001,
                    "name": "测试群主",
                    "avatar_url": "https://via.placeholder.com/64x64/10b981/ffffff?text=Owner"
                },
                "statistics": {
                    "members_count": 1250,
                    "topics_count": 89,
                    "files_count": 156
                }
            },
            {
                "group_id": 789012,
                "name": "技术交流群",
                "type": "private",
                "background_url": "https://via.placeholder.com/400x200/059669/ffffff?text=Tech+Group",
                "description": "专注于前端、后端、移动开发等技术领域的深度交流与实践分享。",
                "create_time": "2023-03-20T14:15:00+08:00",
                "subscription_time": "2024-02-15T00:00:00+08:00",
                "expiry_time": "2025-02-14T23:59:59+08:00",
                "status": "active",
                "owner": {
                    "user_id": 1002,
                    "name": "技术专家",
                    "avatar_url": "https://via.placeholder.com/64x64/dc2626/ffffff?text=Tech"
                },
                "statistics": {
                    "members_count": 856,
                    "topics_count": 234,
                    "files_count": 67
                }
            },
            {
                "group_id": 345678,
                "name": "产品设计讨论",
                "type": "public",
                "background_url": "https://via.placeholder.com/400x200/7c3aed/ffffff?text=Design+Group",
                "description": "UI/UX设计、产品思维、用户体验等设计相关话题的专业讨论社区。",
                "create_time": "2023-06-10T09:45:00+08:00",
                "subscription_time": "2024-03-01T00:00:00+08:00",
                "expiry_time": "2024-08-31T23:59:59+08:00",
                "status": "active",
                "owner": {
                    "user_id": 1003,
                    "name": "设计师",
                    "avatar_url": "https://via.placeholder.com/64x64/ea580c/ffffff?text=Design"
                },
                "statistics": {
                    "members_count": 432,
                    "topics_count": 156,
                    "files_count": 89
                }
            },
            {
                "group_id": 456789,
                "name": "创业投资圈",
                "type": "private",
                "background_url": "https://via.placeholder.com/400x200/dc2626/ffffff?text=Startup",
                "description": "创业者、投资人、行业专家的交流平台，分享创业经验和投资见解。",
                "create_time": "2023-08-05T16:20:00+08:00",
                "subscription_time": "2024-01-10T00:00:00+08:00",
                "expiry_time": "2024-07-09T23:59:59+08:00",
                "status": "expiring_soon",
                "owner": {
                    "user_id": 1004,
                    "name": "投资人",
                    "avatar_url": "https://via.placeholder.com/64x64/f59e0b/ffffff?text=VC"
                },
                "statistics": {
                    "members_count": 298,
                    "topics_count": 78,
                    "files_count": 45
                }
            },
            {
                "group_id": 567890,
                "name": "AI人工智能研究",
                "type": "public",
                "background_url": "https://via.placeholder.com/400x200/06b6d4/ffffff?text=AI+Research",
                "description": "人工智能、机器学习、深度学习等前沿技术的研究与应用讨论。",
                "create_time": "2023-09-12T11:30:00+08:00",
                "subscription_time": "2024-04-01T00:00:00+08:00",
                "expiry_time": "2025-03-31T23:59:59+08:00",
                "status": "active",
                "owner": {
                    "user_id": 1005,
                    "name": "AI研究员",
                    "avatar_url": "https://via.placeholder.com/64x64/8b5cf6/ffffff?text=AI"
                },
                "statistics": {
                    "members_count": 1876,
                    "topics_count": 345,
                    "files_count": 234
                }
            }
        ]

    headers = build_stealth_headers(cookie)

    try:
        response = requests.get('https://api.zsxq.com/v2/groups', headers=headers, timeout=30)
    except requests.RequestException as e:
        raise Exception(f"网络请求失败: {str(e)}")

    # 官方在 401/403 等情况下会带 JSON 说明（code/error）；先解析响应体再判断状态码，
    # 这样「Cookie 失效」能明确写进错误信息，而不是只留一句 "401 Client Error"。
    try:
        data = response.json()
    except ValueError:
        data = None

    if response.status_code >= 400 and not isinstance(data, dict):
        raise Exception(f"网络请求失败: {response.status_code} Client Error")

    if not isinstance(data, dict):
        raise Exception("响应格式异常: 顶层不是对象")

    if data.get('succeeded'):
        resp_data = data.get('resp_data') or {}
        if not isinstance(resp_data, dict):
            raise Exception("响应格式异常: resp_data 不是对象")
        groups = resp_data.get('groups')
        rate_limit_guard.mark_success()
        return groups if isinstance(groups, list) else []

    # 失败分支：官方在不同错误下返回的字段并不一致（如 401 只给 code/error），
    # 之前只读 error_message，导致一律显示「未知错误」，无法判断是 Cookie 失效
    # 还是风控 / 服务端异常。这里按优先级把 code 与可用的描述一起带出来。
    error_code = data.get('code') or data.get('error_code') or response.status_code
    if normalize_error_code(error_code) == 1059:
        # 账号级风控：登记冷却，让后台探测/页面请求一起让路
        _note_rate_limit("groups")
    error_text = (
        data.get('error_message')
        or data.get('error')
        or data.get('message')
        or ((data.get('info') or {}).get('message') if isinstance(data.get('info'), dict) else None)
        or '接口未返回错误描述'
    )
    raise Exception(f"API返回失败: code={error_code if error_code is not None else '-'}, {error_text}")

# 爬取相关API路由
@app.post("/api/crawl/historical/{group_id}")
async def crawl_historical(group_id: str, request: CrawlHistoricalRequest):
    """爬取历史数据"""
    try:
        task_id = create_task("crawl_historical", f"爬取历史数据 {request.pages} 页 (群组: {group_id})", group_id,
                              params=request.model_dump())
        await asyncio.to_thread(capture_topic_time_baseline, task_id, group_id)
        _spawn_task_worker(task_id, run_crawl_historical_task, task_id, group_id, request.pages, request.per_page, request)

        return {"task_id": task_id, "message": "任务已创建，正在后台执行"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"创建爬取任务失败: {str(e)}")

@app.post("/api/crawl/all/{group_id}")
async def crawl_all(group_id: str, request: CrawlSettingsRequest):
    """全量爬取所有历史数据"""
    try:
        task_id = create_task("crawl_all", f"全量爬取所有历史数据 (群组: {group_id})", group_id,
                              params=request.model_dump())
        await asyncio.to_thread(capture_topic_time_baseline, task_id, group_id)

        def run_crawl_all_task(task_id: str, group_id: str, crawl_settings: CrawlSettingsRequest = None):
            try:
                update_task(task_id, "running", "开始全量爬取...")
                add_task_log(task_id, "🚀 开始全量爬取...")
                add_task_log(task_id, "⚠️ 警告：此模式将持续爬取直到没有数据，可能需要很长时间")

                # 创建日志回调函数
                def log_callback(message):
                    add_task_log(task_id, message)

                # 设置停止检查函数
                def stop_check():
                    return is_task_stopped(task_id)

                # 为这个任务创建新的爬虫实例（带日志回调），使用传入的group_id
                cookie = get_cookie_for_group(group_id)
                # 使用传入的group_id而不是配置文件中的固定值
                path_manager = get_db_path_manager()
                db_path = path_manager.get_topics_db_path(group_id)

                crawler = ZSXQInteractiveCrawler(cookie, group_id, db_path, log_callback)
                # 设置停止检查函数
                crawler.stop_check_func = stop_check

                # 设置自定义间隔参数
                if crawl_settings:
                    crawler.set_custom_intervals(
                        crawl_interval_min=crawl_settings.crawlIntervalMin,
                        crawl_interval_max=crawl_settings.crawlIntervalMax,
                        long_sleep_interval_min=crawl_settings.longSleepIntervalMin,
                        long_sleep_interval_max=crawl_settings.longSleepIntervalMax,
                        pages_per_batch=crawl_settings.pagesPerBatch
                    )

                # 检查任务是否在设置过程中被停止
                if is_task_stopped(task_id):
                    add_task_log(task_id, "🛑 任务在初始化过程中被停止")
                    return

                add_task_log(task_id, "📡 连接到知识星球API...")
                add_task_log(task_id, "🔍 检查数据库状态...")

                # 检查任务是否被停止
                if is_task_stopped(task_id):
                    return

                # 获取数据库状态
                db_stats = crawler.db.get_database_stats()
                add_task_log(task_id, f"📊 当前数据库状态: 话题: {db_stats.get('topics', 0)}, 用户: {db_stats.get('users', 0)}")

                # 检查任务是否被停止
                if is_task_stopped(task_id):
                    return

                add_task_log(task_id, "🌊 开始无限历史爬取...")
                result = crawler.crawl_all_historical(per_page=20, auto_confirm=True)

                # 检查任务是否被停止
                if is_task_stopped(task_id):
                    return

                # 检查是否是会员过期错误
                if result and result.get('expired'):
                    add_task_log(task_id, f"❌ 会员已过期: {result.get('message', '成员体验已到期')}")
                    update_task(task_id, "failed", "会员已过期", {"expired": True, "code": result.get('code'), "message": result.get('message')})
                    return

                add_task_log(task_id, "🎉 全量爬取完成！")
                add_task_log(task_id, f"📊 最终统计: 新增话题: {result.get('new_topics', 0)}, 更新话题: {result.get('updated_topics', 0)}, 总页数: {result.get('pages', 0)}")
                trigger_crawl_image_backfill(group_id, source_task_id=task_id)
                complete_crawl_task(task_id, group_id, "全量爬取完成", result)
            except Exception as e:
                add_task_log(task_id, f"❌ 全量爬取失败: {str(e)}")
                update_task(task_id, "failed", f"全量爬取失败: {str(e)}")

        # 添加后台任务
        _spawn_task_worker(task_id, run_crawl_all_task, task_id, group_id, request)

        return {"task_id": task_id, "message": "任务已创建，正在后台执行"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"创建全量爬取任务失败: {str(e)}")

@app.post("/api/crawl/incremental/{group_id}")
async def crawl_incremental(group_id: str, request: CrawlHistoricalRequest):
    """增量爬取历史数据"""
    try:
        task_id = create_task("crawl_incremental", f"增量爬取历史数据 {request.pages} 页 (群组: {group_id})", group_id,
                              params=request.model_dump())
        await asyncio.to_thread(capture_topic_time_baseline, task_id, group_id)

        def run_crawl_incremental_task(task_id: str, group_id: str, pages: int, per_page: int, crawl_settings: CrawlHistoricalRequest = None):
            try:
                update_task(task_id, "running", "开始增量爬取...")

                def log_callback(message: str):
                    add_task_log(task_id, message)

                # 设置停止检查函数
                def stop_check():
                    return is_task_stopped(task_id)

                # 为每个任务创建独立的爬虫实例
                cookie = get_cookie_for_group(group_id)
                # 使用传入的group_id而不是配置文件中的固定值
                path_manager = get_db_path_manager()
                db_path = path_manager.get_topics_db_path(group_id)

                crawler = ZSXQInteractiveCrawler(cookie, group_id, db_path, log_callback)
                # 设置停止检查函数
                crawler.stop_check_func = stop_check

                # 设置自定义间隔参数
                if crawl_settings:
                    crawler.set_custom_intervals(
                        crawl_interval_min=crawl_settings.crawlIntervalMin,
                        crawl_interval_max=crawl_settings.crawlIntervalMax,
                        long_sleep_interval_min=crawl_settings.longSleepIntervalMin,
                        long_sleep_interval_max=crawl_settings.longSleepIntervalMax,
                        pages_per_batch=crawl_settings.pagesPerBatch
                    )

                # 检查任务是否在设置过程中被停止
                if is_task_stopped(task_id):
                    add_task_log(task_id, "🛑 任务在初始化过程中被停止")
                    return

                add_task_log(task_id, "📡 连接到知识星球API...")
                add_task_log(task_id, "🔍 检查数据库状态...")

                result = crawler.crawl_incremental(pages, per_page)

                # 检查任务是否被停止
                if is_task_stopped(task_id):
                    return

                add_task_log(task_id, f"✅ 增量爬取完成！新增话题: {result.get('new_topics', 0)}, 更新话题: {result.get('updated_topics', 0)}")
                trigger_crawl_image_backfill(group_id, source_task_id=task_id)
                complete_crawl_task(task_id, group_id, "增量爬取完成", result)
            except Exception as e:
                if not is_task_stopped(task_id):
                    add_task_log(task_id, f"❌ 增量爬取失败: {str(e)}")
                    update_task(task_id, "failed", f"增量爬取失败: {str(e)}")

        # 添加后台任务
        _spawn_task_worker(task_id, run_crawl_incremental_task, task_id, group_id, request.pages, request.per_page, request)

        return {"task_id": task_id, "message": "任务已创建，正在后台执行"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"创建增量爬取任务失败: {str(e)}")

@app.post("/api/crawl/latest-until-complete/{group_id}")
async def crawl_latest_until_complete(group_id: str, request: CrawlSettingsRequest):
    """获取最新记录：智能增量更新"""
    try:
        task_id = create_task("crawl_latest_until_complete", f"获取最新记录 (群组: {group_id})", group_id,
                              params=request.model_dump())
        await asyncio.to_thread(capture_topic_time_baseline, task_id, group_id)

        def run_crawl_latest_task(task_id: str, group_id: str, crawl_settings: CrawlSettingsRequest = None):
            try:
                update_task(task_id, "running", "开始获取最新记录...")

                def log_callback(message: str):
                    add_task_log(task_id, message)

                # 设置停止检查函数
                def stop_check():
                    return is_task_stopped(task_id)

                # 为每个任务创建独立的爬虫实例，使用传入的group_id
                cookie = get_cookie_for_group(group_id)
                # 使用传入的group_id而不是配置文件中的固定值
                path_manager = get_db_path_manager()
                db_path = path_manager.get_topics_db_path(group_id)

                crawler = ZSXQInteractiveCrawler(cookie, group_id, db_path, log_callback)
                # 设置停止检查函数
                crawler.stop_check_func = stop_check

                # 设置自定义间隔参数
                if crawl_settings:
                    crawler.set_custom_intervals(
                        crawl_interval_min=crawl_settings.crawlIntervalMin,
                        crawl_interval_max=crawl_settings.crawlIntervalMax,
                        long_sleep_interval_min=crawl_settings.longSleepIntervalMin,
                        long_sleep_interval_max=crawl_settings.longSleepIntervalMax,
                        pages_per_batch=crawl_settings.pagesPerBatch
                    )

                # 检查任务是否在设置过程中被停止
                if is_task_stopped(task_id):
                    add_task_log(task_id, "🛑 任务在初始化过程中被停止")
                    return

                add_task_log(task_id, "📡 连接到知识星球API...")
                add_task_log(task_id, "🔍 检查数据库状态...")

                result = crawler.crawl_latest_until_complete()

                # 检查任务是否被停止
                if is_task_stopped(task_id):
                    return

                # 检查是否是会员过期错误
                if result and result.get('expired'):
                    add_task_log(task_id, f"❌ 会员已过期: {result.get('message', '成员体验已到期')}")
                    update_task(task_id, "failed", "会员已过期", {"expired": True, "code": result.get('code'), "message": result.get('message')})
                    return

                add_task_log(task_id, f"✅ 获取最新记录完成！新增话题: {result.get('new_topics', 0)}, 更新话题: {result.get('updated_topics', 0)}")
                trigger_crawl_image_backfill(group_id, source_task_id=task_id)
                complete_crawl_task(task_id, group_id, "获取最新记录完成", result)
            except Exception as e:
                if not is_task_stopped(task_id):
                    add_task_log(task_id, f"❌ 获取最新记录失败: {str(e)}")
                    update_task(task_id, "failed", f"获取最新记录失败: {str(e)}")

        # 添加后台任务
        _spawn_task_worker(task_id, run_crawl_latest_task, task_id, group_id, request)

        return {"task_id": task_id, "message": "任务已创建，正在后台执行"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"创建获取最新记录任务失败: {str(e)}")

# 文件相关API路由
@app.post("/api/files/collect/{group_id}")
def collect_files(group_id: str, mode: Literal["latest", "incremental"] = "incremental"):
    """收集文件列表"""
    try:
        task_id = create_task("collect_files", "收集文件列表", group_id,
                              params={"mode": mode})

        def run_collect_files_task(task_id: str, group_id: str, mode: str):
            try:
                update_task(task_id, "running", "开始收集文件列表...")

                def log_callback(message: str):
                    add_task_log(task_id, message)

                # 设置停止检查函数
                def stop_check():
                    return is_task_stopped(task_id)

                # 为每个任务创建独立的文件下载器实例
                cookie = get_cookie_for_group(group_id)

                from .zsxq_file_downloader import ZSXQFileDownloader
                from .db_path_manager import get_db_path_manager

                path_manager = get_db_path_manager()
                db_path = path_manager.get_files_db_path(group_id)

                downloader = ZSXQFileDownloader(cookie, group_id, db_path)
                downloader.log_callback = log_callback
                downloader.stop_check_func = stop_check

                # 将下载器实例存储到全局字典中
                global file_downloader_instances
                file_downloader_instances[task_id] = downloader

                # 检查任务是否在设置过程中被停止
                if is_task_stopped(task_id):
                    add_task_log(task_id, "🛑 任务在初始化过程中被停止")
                    return

                add_task_log(task_id, "📡 连接到知识星球API...")
                if mode == "latest":
                    result = downloader.collect_files_by_time(sort="by_create_time")
                else:
                    result = downloader.collect_incremental_files()

                # 检查任务是否被停止
                if is_task_stopped(task_id):
                    return

                add_task_log(task_id, "✅ 文件列表收集完成！")
                update_task(task_id, "completed", "文件列表收集完成", result)
            except Exception as e:
                if not is_task_stopped(task_id):
                    add_task_log(task_id, f"❌ 文件列表收集失败: {str(e)}")
                    update_task(task_id, "failed", f"文件列表收集失败: {str(e)}")
            finally:
                # 清理下载器实例
                if task_id in file_downloader_instances:
                    del file_downloader_instances[task_id]

        # 添加后台任务
        _spawn_task_worker(task_id, run_collect_files_task, task_id, group_id, mode)

        return {"task_id": task_id, "message": "任务已创建，正在后台执行"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"创建文件收集任务失败: {str(e)}")

@app.post("/api/files/download/{group_id}")
def download_files(group_id: str, request: FileDownloadRequest):
    """下载文件"""
    try:
        task_id = create_task(
            "download_files",
            f"下载文件 (排序: {request.sort_by})",
            group_id,
            params=request.model_dump(),
        )

        # 添加后台任务
        _spawn_task_worker(
            task_id, run_file_download_task, task_id, group_id, request.max_files, request.sort_by,
            request.download_interval, request.long_sleep_interval, request.files_per_batch,
            request.download_interval_min, request.download_interval_max,
            request.long_sleep_interval_min, request.long_sleep_interval_max, request.collect_mode,
            request.start_time, request.end_time, request.last_days,
            request.status_filter, request.file_ids,
        )

        return {"task_id": task_id, "message": "任务已创建，正在后台执行"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"创建文件下载任务失败: {str(e)}")

@app.post("/api/files/download-single/{group_id}/{file_id}")
def download_single_file(group_id: str, file_id: int,
                              file_name: Optional[str] = None, file_size: Optional[int] = None):
    """下载单个文件"""
    try:
        task_id = create_task("download_single_file", f"下载单个文件 (ID: {file_id})", group_id,
                              params={"file_id": str(file_id), "file_name": file_name, "file_size": file_size})

        # 添加后台任务
        _spawn_task_worker(
            task_id, run_single_file_download_task_with_info,
            task_id, group_id, file_id, file_name, file_size,
        )

        return {"task_id": task_id, "message": "单个文件下载任务已创建"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"创建单个文件下载任务失败: {str(e)}")

@app.get("/api/files/status/{group_id}/{file_id}")
def get_file_status(group_id: str, file_id: int):
    """获取文件下载状态"""
    file_db = None
    try:
        file_db = _open_local_files_db(group_id)

        # 查询文件信息
        file_db.cursor.execute('''
            SELECT name, size, download_status
            FROM files
            WHERE file_id = ?
        ''', (file_id,))

        result = file_db.cursor.fetchone()

        if not result:
            # 文件不在数据库中，检查是否有同名文件在下载目录
            import os

            # 尝试从话题详情中获取文件名（这里需要额外的逻辑）
            # 暂时返回文件不存在的状态
            return {
                "file_id": file_id,
                "name": f"file_{file_id}",
                "size": 0,
                "download_status": "not_collected",
                "local_exists": False,
                "local_size": 0,
                "local_path": None,
                "is_complete": False,
                "message": "文件信息未收集，请先运行文件收集任务"
            }

        file_name, file_size, download_status = result

        # 检查本地文件是否存在（可能与正常名或冲突后缀名任一匹配）
        path_manager = get_db_path_manager()
        download_dir = os.path.join(path_manager.get_group_dir(group_id), "downloads")
        candidates = download_path_candidates(download_dir, file_name, file_id)
        file_path = next((path for path in candidates if os.path.exists(path)), candidates[0])

        local_exists = os.path.exists(file_path)
        local_size = os.path.getsize(file_path) if local_exists else 0

        return {
            "file_id": file_id,
            "name": file_name,
            "size": file_size,
            "download_status": download_status or "pending",
            "local_exists": local_exists,
            "local_size": local_size,
            "local_path": file_path if local_exists else None,
            "is_complete": local_exists and local_size == file_size
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取文件状态失败: {str(e)}")
    finally:
        if file_db:
            file_db.close()

@app.get("/api/files/check-local/{group_id}")
def check_local_file_status(group_id: str, file_name: str, file_size: int):
    """检查本地文件状态（不依赖数据库）"""
    try:
        # 清理文件名（与下载器同一份规则，避免状态查询与落地路径不一致）
        path_manager = get_db_path_manager()
        download_dir = os.path.join(path_manager.get_group_dir(group_id), "downloads")
        file_path = resolve_download_path(download_dir, file_name)
        safe_filename = os.path.basename(file_path)

        local_exists = os.path.exists(file_path)
        local_size = os.path.getsize(file_path) if local_exists else 0

        return {
            "file_name": file_name,
            "safe_filename": safe_filename,
            "expected_size": file_size,
            "local_exists": local_exists,
            "local_size": local_size,
            "local_path": file_path if local_exists else None,
            "is_complete": local_exists and (file_size == 0 or local_size == file_size),
            "download_dir": download_dir
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"检查本地文件失败: {str(e)}")

@app.get("/api/files/stats/{group_id}")
def get_file_stats(group_id: str):
    """获取指定群组的文件统计信息"""
    file_db = None
    try:
        file_db = _open_local_files_db(group_id)

        # 获取文件数据库统计
        stats = file_db.get_database_stats()

        # 获取下载状态统计
        # 首先检查是否有download_status列
        file_db.cursor.execute("PRAGMA table_info(files)")
        columns = [col[1] for col in file_db.cursor.fetchall()]

        if 'download_status' in columns:
            # 新版本数据库，有download_status列。
            # skipped 表示「本地已存在完整文件」——本质上是已下载成功，
            # 必须计入 downloaded，否则 downloaded+pending+failed 永远凑不齐总数。
            file_db.cursor.execute("""
                SELECT
                    COUNT(*) as total_files,
                    COUNT(CASE WHEN download_status IN ('completed', 'downloaded', 'skipped') THEN 1 END) as downloaded,
                    COUNT(CASE WHEN download_status = 'pending' THEN 1 END) as pending,
                    COUNT(CASE WHEN download_status = 'failed' THEN 1 END) as failed,
                    COUNT(CASE WHEN download_status = 'skipped' THEN 1 END) as skipped
                FROM files
            """)
            download_stats = file_db.cursor.fetchone()
        else:
            # 旧版本数据库，没有download_status列，只统计总数
            file_db.cursor.execute("SELECT COUNT(*) FROM files")
            total_files = file_db.cursor.fetchone()[0]
            download_stats = (total_files, 0, 0, 0, 0)  # 总数, 已下载, 待下载, 失败, 跳过

        result = {
            "database_stats": stats,
            "download_stats": {
                "total_files": download_stats[0] if download_stats else 0,
                "downloaded": download_stats[1] if download_stats else 0,
                "pending": download_stats[2] if download_stats else 0,
                "failed": download_stats[3] if download_stats else 0,
                "skipped": download_stats[4] if download_stats and len(download_stats) > 4 else 0,
            }
        }

        return result
    except HTTPException as exc:
        if exc.status_code == 404:
            return {
                "database_stats": {},
                "download_stats": {
                    "total_files": 0,
                    "downloaded": 0,
                    "pending": 0,
                    "failed": 0,
                    "skipped": 0,
                },
            }
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取文件统计失败: {str(e)}")
    finally:
        if file_db:
            file_db.close()

def _clear_group_image_cache(group_id: str) -> None:
    from .image_cache_manager import clear_group_cache_manager, get_image_cache_manager
    try:
        manager = get_image_cache_manager(group_id)
        manager.clear_cache()
    finally:
        clear_group_cache_manager(group_id)


@app.post("/api/files/clear/{group_id}")
async def clear_file_database(group_id: str):
    """删除指定群组的文件数据库及图片缓存，活跃任务期间拒绝执行。"""
    _ensure_no_active_group_task(group_id)
    try:
        db_path = get_db_path_manager().get_files_db_path(group_id)
        removed = await asyncio.to_thread(remove_sqlite_file, db_path)
        if removed:
            await asyncio.to_thread(_clear_group_image_cache, group_id)
        return {"message": f"群组 {group_id} 的文件数据库和图片缓存已删除" if removed else f"群组 {group_id} 的文件数据库不存在"}
    except HTTPException:
        raise
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=f"文件被占用，无法删除数据库文件: {exc}")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"删除文件数据库失败: {exc}")
    finally:
        with task_state_lock:
            _group_mutations_in_progress.discard(group_id)
        bump_data_revision()


@app.post("/api/topics/clear/{group_id}")
async def clear_topic_database(group_id: str):
    """删除指定群组的话题数据库及图片缓存，活跃任务期间拒绝执行。"""
    _ensure_no_active_group_task(group_id)
    try:
        db_path = get_db_path_manager().get_topics_db_path(group_id)
        removed = await asyncio.to_thread(remove_sqlite_file, db_path)
        if removed:
            await asyncio.to_thread(_clear_group_image_cache, group_id)
        return {"message": f"群组 {group_id} 的话题数据库和图片缓存已删除" if removed else f"群组 {group_id} 的话题数据库不存在"}
    except HTTPException:
        raise
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=f"文件被占用，无法删除数据库文件: {exc}")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"删除话题数据库失败: {exc}")
    finally:
        with task_state_lock:
            _group_mutations_in_progress.discard(group_id)
        bump_data_revision()


# 数据查询API路由
@app.get("/api/topics")
def get_topics(page: int = Query(1, ge=1, le=1_000_000), per_page: int = Query(20, ge=1, le=200), search: Optional[str] = Query(None, max_length=200)):
    """获取话题列表"""
    try:
        validate_pagination(page, per_page)
        crawler = get_crawler()

        offset = (page - 1) * per_page

        # 构建查询SQL
        if search:
            query = """
                SELECT topic_id, title, create_time, likes_count, comments_count, reading_count
                FROM topics
                WHERE title LIKE ?
                ORDER BY create_time DESC
                LIMIT ? OFFSET ?
            """
            params = (f"%{search}%", per_page, offset)
        else:
            query = """
                SELECT topic_id, title, create_time, likes_count, comments_count, reading_count
                FROM topics
                ORDER BY create_time DESC
                LIMIT ? OFFSET ?
            """
            params = (per_page, offset)

        crawler.db.cursor.execute(query, params)
        topics = crawler.db.cursor.fetchall()

        # 获取总数
        if search:
            crawler.db.cursor.execute("SELECT COUNT(*) FROM topics WHERE title LIKE ?", (f"%{search}%",))
        else:
            crawler.db.cursor.execute("SELECT COUNT(*) FROM topics")
        total = crawler.db.cursor.fetchone()[0]

        return {
            "topics": [
                {
                    "topic_id": str(topic[0]) if topic[0] is not None else None,
                    "title": topic[1],
                    "create_time": topic[2],
                    "likes_count": topic[3],
                    "comments_count": topic[4],
                    "reading_count": topic[5]
                }
                for topic in topics
            ],
            "pagination": {
                "page": page,
                "per_page": per_page,
                "total": total,
                "pages": (total + per_page - 1) // per_page
            }
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取话题列表失败: {str(e)}")

@app.get("/api/files/{group_id}")
def get_files(group_id: str, page: int = Query(1, ge=1, le=1_000_000), per_page: int = Query(20, ge=1, le=200), status: Optional[str] = Query(None, max_length=32)):
    """获取指定群组的文件列表"""
    file_db = None
    try:
        validate_pagination(page, per_page)
        validate_group_id(group_id)
        file_db = _open_local_files_db(group_id)

        offset = (page - 1) * per_page

        # 构建查询SQL
        if status:
            query = """
                SELECT file_id, name, size, download_count, create_time, download_status
                FROM files
                WHERE download_status = ?
                ORDER BY create_time DESC
                LIMIT ? OFFSET ?
            """
            params = (status, per_page, offset)
        else:
            query = """
                SELECT file_id, name, size, download_count, create_time, download_status
                FROM files
                ORDER BY create_time DESC
                LIMIT ? OFFSET ?
            """
            params = (per_page, offset)

        file_db.cursor.execute(query, params)
        files = file_db.cursor.fetchall()

        # 获取总数
        if status:
            file_db.cursor.execute("SELECT COUNT(*) FROM files WHERE download_status = ?", (status,))
        else:
            file_db.cursor.execute("SELECT COUNT(*) FROM files")
        total = file_db.cursor.fetchone()[0]

        return {
            "files": [
                {
                    "file_id": file[0],
                    "name": file[1],
                    "size": file[2],
                    "download_count": file[3],
                    "create_time": file[4],
                    "download_status": file[5] if len(file) > 5 else "unknown"
                }
                for file in files
            ],
            "pagination": {
                "page": page,
                "per_page": per_page,
                "total": total,
                "pages": (total + per_page - 1) // per_page
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取文件列表失败: {str(e)}")
    finally:
        if file_db:
            file_db.close()

# 群组相关API端点
@app.post("/api/local-groups/refresh")
async def refresh_local_groups():
    """
    手动刷新本地群（output）扫描缓存；不抛错，异常时返回旧缓存。
    """
    try:
        ids = await asyncio.to_thread(scan_local_groups)
        return {"success": True, "count": len(ids), "groups": sorted(list(ids))}
    except Exception as e:
        cached = get_cached_local_group_ids(force_refresh=False) or set()
        # 不报错，返回降级结果
        return {"success": False, "count": len(cached), "groups": sorted(list(cached)), "error": str(e)}

# 首页 /api/groups 拉取「当前账号群列表」的短缓存。
# 首页会周期刷新，而 Cookie 失效时每次请求都要等一次 1~10s 的网络往返；
# 成功结果缓存、失败结果负缓存，既挡住重复探测又能较快恢复。
# 具体秒数来自 [runtime]（采集中心 → 后台刷新与探测），未配置时回落到下面这组默认值，
# 与 backend/runtime_settings.py 的默认值保持一致。
# 缓存按 Cookie 分桶：账号检测与首页共用同一份结果，避免同一个 Cookie 被探测多次。
GROUPS_FETCH_CACHE_TTL_SECONDS = int(RUNTIME_SETTING_DEFAULTS["groups_cache_ttl"])
GROUPS_FETCH_FAILURE_TTL_SECONDS = int(RUNTIME_SETTING_DEFAULTS["groups_failure_ttl"])
_groups_fetch_cache: Dict[str, Dict[str, Any]] = {}
_groups_fetch_locks: Dict[str, threading.Lock] = {}
_groups_fetch_meta_lock = threading.Lock()

# 兼容旧名字（首页语义）
HOME_GROUPS_CACHE_TTL_SECONDS = GROUPS_FETCH_CACHE_TTL_SECONDS
HOME_GROUPS_FAILURE_TTL_SECONDS = GROUPS_FETCH_FAILURE_TTL_SECONDS

# 页面级出网的短 TTL 缓存。
# 群详情（名称/简介/人数）与「是否有专栏」变化极慢，但原来每次进群都打一次平台接口，
# 翻几个群就是一串不受控的请求——这也是 1059 的来源。缓存只放内存，不落库：
# 页面读路径写库会与采集写入抢锁（1.43 GB 的库上任何写事务都会被放大成秒级占用）。
GROUP_INFO_CACHE_TTL_SECONDS = 300.0
GROUP_COLUMNS_SUMMARY_CACHE_TTL_SECONDS = 600.0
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

# 账号探测并发度：多账号时顺序探测会让首屏等 N 个网络往返。
ACCOUNT_DETECT_MAX_WORKERS = 4


def clear_home_groups_cache() -> None:
    """失效群列表缓存（账号增删、重新登录后调用）。"""
    with _groups_fetch_meta_lock:
        _groups_fetch_cache.clear()


def _lock_for_cookie(cookie: str) -> threading.Lock:
    with _groups_fetch_meta_lock:
        lock = _groups_fetch_locks.get(cookie)
        if lock is None:
            lock = threading.Lock()
            _groups_fetch_locks[cookie] = lock
        return lock


def fetch_home_groups(cookie: str, force_refresh: bool = False, via_user: bool = False) -> List[dict]:
    """带 TTL / 负缓存 / 单飞的账号群列表拉取，首页与账号检测共用。

    - 成功：`[runtime] groups_cache_ttl` 内直接复用；
    - 失败：`[runtime] groups_failure_ttl` 内直接抛出上次的错误，不再发网络请求；
    - 同一 Cookie 并发调用只会有一条真正发出请求；
    - `via_user=True`（用户手动同步）跳过 TTL 并不过闸门。
    """
    if not cookie:
        return []
    if force_refresh:
        _apply_probe_gate(via_user=via_user)
        return fetch_groups_from_api(cookie)

    lock = _lock_for_cookie(cookie)
    with lock:
        now_ts = time.time()
        entry = _groups_fetch_cache.get(cookie) or {}
        settings = _runtime_settings()
        cache_ttl = float(settings.get("groups_cache_ttl") or 0)
        failure_ttl = float(settings.get("groups_failure_ttl") or 0)
        # 账号级 1059 冷却中：有旧缓存就先用旧缓存（哪怕已过期），
        # 没有再明确报「限流中，X 秒后自动重试」，绝不继续往平台上打。
        if rate_limit_guard.should_defer(via_user=via_user):
            if entry.get("groups") is not None:
                return entry["groups"]
            remaining = int(rate_limit_guard.wait_seconds())
            raise RuntimeError(f"平台限流中（code 1059），约 {remaining} 秒后自动重试")
        if entry.get("groups") is not None and now_ts - entry.get("built_at", 0.0) < cache_ttl:
            return entry["groups"]
        if entry.get("failed_at") and now_ts - entry["failed_at"] < failure_ttl:
            raise RuntimeError(entry.get("error") or "账号群列表获取失败")

        try:
            _apply_probe_gate(via_user=via_user)
            groups = fetch_groups_from_api(cookie)
        except Exception as exc:
            _groups_fetch_cache[cookie] = {
                "groups": None,
                "error": str(exc),
                "failed_at": time.time(),
                "built_at": 0.0,
            }
            raise

        _groups_fetch_cache[cookie] = {
            "groups": groups,
            "error": "",
            "failed_at": 0.0,
            "built_at": time.time(),
        }
        return groups


# 「获取账号群」失败时的降噪状态：首页会周期刷新，同一原因只记一次日志。
_account_groups_failure_state: Dict[str, Any] = {"reason": ""}

# 手动「同步账号信息」的冷却：连点按钮不应该打出一串平台请求。
_last_manual_groups_sync_at: float = 0.0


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


def _report_account_groups_failure(reason: str) -> None:
    """记录账号群拉取失败；仅在失败原因变化时写日志，避免刷屏。

    401/Unauthorized 单独点名，因为这代表 Cookie 真的失效，需要用户去重新登录，
    与网络抖动、风控等临时故障的处理方式不同。
    """
    normalized = reason.strip()
    if _account_groups_failure_state.get("reason") == normalized:
        return
    _account_groups_failure_state["reason"] = normalized
    lowered = normalized.lower()
    hint = ""
    if "401" in normalized or "unauthorized" in lowered:
        hint = "；该 Cookie 已失效，请到「账号管理」重新登录或更换账号"
    elif "403" in normalized:
        hint = "；账号被风控拦截，请稍后重试或降低请求频率"
    log_warning(f"获取账号群失败，已降级为本地群集合: {normalized}{hint}")


def _persist_group_meta_local(group_id: int, info: Dict[str, Any]):
    """
    将群组的封面、名称、群主与时间等元信息持久化到本地目录。
    这样即使后续账号 Cookie 失效，仅保留本地数据时，也能展示完整信息。
    """
    try:
        from pathlib import Path

        path_manager = get_db_path_manager()
        group_dir = path_manager.get_group_data_dir(str(group_id))
        meta_path = Path(group_dir) / "group_meta.json"

        meta = {
            "group_id": group_id,
            "name": info.get("name") or f"本地群（{group_id}）",
            "type": info.get("type", ""),
            "background_url": info.get("background_url", ""),
            "owner": info.get("owner", {}) or {},
            "statistics": info.get("statistics", {}) or {},
            "create_time": info.get("create_time"),
            "subscription_time": info.get("subscription_time"),
            "expiry_time": info.get("expiry_time"),
            "join_time": info.get("join_time"),
            "last_active_time": info.get("last_active_time"),
            "description": info.get("description", ""),
            "is_trial": info.get("is_trial", False),
            "trial_end_time": info.get("trial_end_time"),
            "membership_end_time": info.get("membership_end_time"),
        }

        with meta_path.open("w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"⚠️ 写入本地群组元数据失败: {e}")


def get_local_group_meta(gid_int: int) -> Dict[str, Any]:
    """从本地读取单群元信息：优先 group_meta.json，其次本地话题库。

    纯本地 IO（JSON 文件 + 一次 SQLite 查询），不触发网络请求与账号探测，
    因此可作为详情页冷启动的「秒开」数据源。
    """
    local_name = f"本地群（{gid_int}）"
    local_type = "local"
    local_bg = ""
    owner: Dict[str, Any] = {}
    join_time = None
    expiry_time = None
    last_active_time = None
    description = ""
    statistics: Dict[str, Any] = {}

    # 1. 优先读取本地元数据文件（如果之前有账号+本地时已经落盘）
    try:
        from pathlib import Path

        path_manager = get_db_path_manager()
        group_dir = path_manager.get_group_data_dir(str(gid_int))
        meta_path = Path(group_dir) / "group_meta.json"
        if meta_path.exists():
            with meta_path.open("r", encoding="utf-8") as f:
                meta = json.load(f)
            local_name = meta.get("name", local_name)
            local_type = meta.get("type", local_type)
            local_bg = meta.get("background_url", local_bg)
            owner = meta.get("owner", {}) or owner
            statistics = meta.get("statistics", {}) or statistics
            join_time = meta.get("join_time", join_time)
            expiry_time = meta.get("expiry_time", expiry_time)
            last_active_time = meta.get("last_active_time", last_active_time)
            description = meta.get("description", description)
    except Exception as e:
        print(f"⚠️ 读取本地群组 {gid_int} 元数据文件失败: {e}")

    # 2. 若元数据文件中仍缺少信息，再从本地数据库补充
    try:
        path_manager = get_db_path_manager()
        db_paths = path_manager.list_group_databases(str(gid_int))
        topics_db = db_paths.get("topics")
        if topics_db and os.path.exists(topics_db):
            db = ZSXQDatabase(topics_db)
            try:
                cur = db.cursor
                # 群组基础信息
                if not local_bg or local_name.startswith("本地群（"):
                    cur.execute(
                        "SELECT name, type, background_url FROM groups WHERE group_id = ? LIMIT 1",
                        (gid_int,),
                    )
                    row = cur.fetchone()
                    if row:
                        if row[0]:
                            local_name = row[0]
                        if row[1]:
                            local_type = row[1]
                        if row[2]:
                            local_bg = row[2]

                # 本地数据时间范围（以话题时间替代"加入/过期时间"的近似）
                if not join_time or not expiry_time:
                    cur.execute(
                        """
                        SELECT MIN(create_time), MAX(create_time)
                        FROM topics
                        WHERE group_id = ? AND create_time IS NOT NULL AND create_time != ''
                        """,
                        (gid_int,),
                    )
                    trow = cur.fetchone()
                    if trow:
                        if not join_time:
                            join_time = trow[0]
                        if not expiry_time:
                            expiry_time = trow[1]
                        if not last_active_time:
                            last_active_time = trow[1]

                # 简单统计：话题数量
                if not statistics:
                    cur.execute(
                        "SELECT COUNT(*) FROM topics WHERE group_id = ?",
                        (gid_int,),
                    )
                    topics_count = cur.fetchone()[0] or 0
                    statistics = {
                        "topics": {
                            "topics_count": topics_count,
                            "answers_count": 0,
                            "digests_count": 0,
                        }
                    }
            finally:
                db.close()
    except Exception as e:
        # 出错时降级为占位信息，不中断整个接口
        print(f"⚠️ 读取本地群组 {gid_int} 元数据失败: {e}")

    return {
        "group_id": gid_int,
        "name": local_name,
        "type": local_type,
        "background_url": local_bg,
        "owner": owner,
        "statistics": statistics,
        "status": None,
        "create_time": join_time,
        "subscription_time": None,
        "expiry_time": expiry_time,
        "join_time": join_time,
        "last_active_time": last_active_time,
        "description": description,
        "is_trial": False,
        "trial_end_time": None,
        "membership_end_time": None,
        "account": None,
        "source": "local",
    }


@app.get("/api/groups")
def get_groups(include_remote: bool = True, force: bool = False, user_initiated: bool = False):
    """获取群组列表：账号群 ∪ 本地目录群（去重合并）

    `include_remote=false` 时只返回本地目录群（纯本地 SQLite/文件读取，毫秒级），
    用于冷启动先把界面画出来；前端随后再请求完整版补上网络群。
    这样即使 Cookie 失效（每次网络探测要 1~10s），点进社群也不会先卡一段空白。

    `force=true` + `user_initiated=true` 是用户点「同步账号信息」：跳过 TTL 立即出网，
    但受 `[runtime] user_refresh_cooldown` 约束（连点不会打出一串平台请求），
    且不过出网闸门——用户就在界面上等着。
    """
    global _last_manual_groups_sync_at
    if force and user_initiated:
        cooldown = float(_runtime_settings().get("user_refresh_cooldown") or 0)
        now_ts = time.time()
        if cooldown > 0 and now_ts - _last_manual_groups_sync_at < cooldown:
            # 冷却期内重复点击：走缓存，不重复出网
            force = False
        else:
            _last_manual_groups_sync_at = now_ts
    try:
        # 自动构建群组→账号映射（多账号支持）
        # 该函数会按账号探测官方接口，是最慢的一环，本地优先时必须跳过。
        group_account_map = (
            build_account_group_detection(force_refresh=force, via_user=user_initiated)
            if include_remote else {}
        )
        # 本地目录索引与占用统计都按 TTL 缓存；写入类操作会主动失效，
        # 避免首页每次刷新都对每个群整目录 os.walk（图片/视频多时会把事件循环拖住）。
        local_ids = get_cached_local_group_ids(force_refresh=False)
        # 本地优先快照不遍历目录统计占用，先用缓存值/0，等完整请求再补齐
        local_storage_sizes = _group_storage_sizes_for(local_ids or [], allow_walk=include_remote)

        # 获取"当前账号"的群列表（优先账号默认账号，其次config.toml；若未配置则视为空集合）
        groups_data: List[dict] = []
        if include_remote:
            try:
                primary_cookie = get_primary_cookie()
                if primary_cookie:
                    groups_data = fetch_home_groups(primary_cookie, force_refresh=force, via_user=user_initiated)
                    _account_groups_failure_state["reason"] = ""
            except Exception as e:
                # 不阻断，降级为本地群集合。首页会周期性刷新，这里按「原因变化」去重，
                # 避免同一个 Cookie 失效在日志里反复刷屏；恢复成功时重置状态。
                _report_account_groups_failure(str(e))
                groups_data = []

        # 组装账号侧群为字典（id -> info）
        by_id: Dict[int, dict] = {}

        for group in groups_data or []:
            # 提取用户特定信息
            user_specific = group.get('user_specific', {}) or {}
            validity = user_specific.get('validity', {}) or {}
            trial = user_specific.get('trial', {}) or {}

            # 过期信息与状态
            actual_expiry_time = trial.get('end_time') or validity.get('end_time')
            is_trial = bool(trial.get('end_time'))

            status = None
            if actual_expiry_time:
                from datetime import datetime, timezone
                try:
                    end_time = datetime.fromisoformat(str(actual_expiry_time).replace('Z', '+00:00'))
                    # 接口可能返回不带时区的时间；naive 与 aware 相减会抛 TypeError 被静默吞掉，
                    # 这里统一按 UTC 解释，保证状态能算出来而不是永远为 None。
                    if end_time.tzinfo is None:
                        end_time = end_time.replace(tzinfo=timezone.utc)
                    now = datetime.now(timezone.utc)
                    days_until_expiry = (end_time - now).days
                    if days_until_expiry < 0:
                        status = 'expired'
                    elif days_until_expiry <= 7:
                        status = 'expiring_soon'
                    else:
                        status = 'active'
                except (TypeError, ValueError) as exc:
                    # 只接受解析失败，并把原因记进日志，避免再次出现无声失败
                    log_warning(f"群组到期时间解析失败: value={actual_expiry_time!r}, error={exc}")

            gid = group.get('group_id')
            try:
                gid = int(gid)
            except Exception:
                continue

            info = {
                "group_id": gid,
                "name": group.get('name', ''),
                "type": group.get('type', ''),
                "background_url": group.get('background_url', ''),
                "owner": group.get('owner', {}) or {},
                "statistics": group.get('statistics', {}) or {},
                "status": status,
                "create_time": group.get('create_time'),
                "subscription_time": validity.get('begin_time'),
                "expiry_time": actual_expiry_time,
                "join_time": user_specific.get('join_time'),
                "last_active_time": user_specific.get('last_active_time'),
                "description": group.get('description', ''),
                "is_trial": is_trial,
                "trial_end_time": trial.get('end_time'),
                "membership_end_time": validity.get('end_time'),
                "account": group_account_map.get(str(gid)),
                "source": "account",
                "size_bytes": local_storage_sizes.get(gid, 0),
            }
            by_id[gid] = info

        # 合并本地目录群
        for gid in local_ids or []:
            try:
                gid_int = int(gid)
            except Exception:
                continue
            if gid_int in by_id:
                # 标注来源为 account|local，并持久化一份元信息到本地
                src = by_id[gid_int].get("source", "account")
                if "local" not in src:
                    by_id[gid_int]["source"] = "account|local"
                by_id[gid_int]["size_bytes"] = local_storage_sizes.get(gid_int, 0)
                _persist_group_meta_local(gid_int, by_id[gid_int])
            else:
                # 仅存在于本地：优先从 group_meta.json 读取元信息，其次从本地数据库补全
                info = get_local_group_meta(gid_int)
                info["size_bytes"] = local_storage_sizes.get(gid_int, 0)
                by_id[gid_int] = info

        # 排序：按群ID升序；如需二级排序再按来源（账号优先）
        merged = [by_id[k] for k in sorted(by_id.keys())]

        return {
            "groups": merged,
            "total": len(merged),
            # 前端据此区分「本地快照」与「完整列表」，决定是否还需要补一次网络请求
            "local_only": not include_remote,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取群组列表失败: {str(e)}")


@app.get("/api/groups/{group_id}/meta")
def get_group_meta_local_http(group_id: str):
    """只读本地元信息（group_meta.json + 本地库），毫秒级，不触发任何账号探测。

    社群详情页冷启动先用它渲染标题/封面，再异步补充网络与统计信息，
    避免 Cookie 失效时首屏要等 1~10s 的账号探测。
    """
    try:
        gid = int(validate_group_id(group_id))
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="社群 ID 格式不正确")
    try:
        info = get_local_group_meta(gid)
        return info or {}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取本地社群信息失败: {str(e)}")

@app.get("/api/topics/{topic_id}/{group_id}")
def get_topic_detail(topic_id: str, group_id: str):
    """获取话题详情（仅从本地数据库读取，不主动爬取）

    注意：
    - 如果本地 topics 表中不存在该 topic_id，会返回 404；
    - 不会调用知识星球官方 API 拉取最新数据，如需补采请调用
      POST /api/topics/fetch-single/{group_id}/{topic_id}。
    """
    try:
        db = _open_local_topics_db(group_id, readonly=True)
        try:
            topic_detail = db.get_topic_detail(topic_id)
        finally:
            db.close()

        if not topic_detail:
            # 业务上这是一个"正常"的不存在场景，直接向外抛 404，
            # 避免被下面的通用异常包装成 500。
            raise HTTPException(status_code=404, detail="话题不存在")

        return topic_detail
    except HTTPException:
        # 保留原有的状态码（例如上面的 404）
        raise
    except Exception as e:
        # 只有真正的非 HTTPException 异常才包装为 500
        raise HTTPException(status_code=500, detail=f"获取话题详情失败: {str(e)}")

def _download_markdown_response(markdown: str, filename_stem: str):
    """Build a Markdown file download response."""
    file_path = write_temp_markdown_file(markdown, filename_stem)
    filename = f"{safe_filename(filename_stem)}.md"
    return FileResponse(
        file_path,
        media_type="text/markdown; charset=utf-8",
        filename=filename,
    )


def _topic_image_downloader(group_id: str):
    """构建用于 ZIP 归档的图片下载回调。

    优先使用 image_cache_manager 的本地缓存（避免重复下载）；缓存未命中时主动下载。
    返回的 callable 接收 url，返回本地图片路径或 None。
    """
    cache_manager = get_image_cache_manager(group_id)

    def _download(url: str):
        if not url:
            return None
        try:
            success, path, _err = cache_manager.download_and_cache(url, timeout=20)
            if success and path:
                return path
        except Exception as e:
            log_warning(f"导出 ZIP 时下载图片失败: url={url}, error={e}")
        return None

    return _download


# 每张图片只重试一次远程下载；导出属批量场景，失败就跳过，不拖慢整体
_DOCX_IMAGE_FETCH_TIMEOUT = 15


def _topic_image_bytes_resolver(group_id: str):
    """构建用于 docx 内嵌图片的解析器：优先数据库 BLOB，回退远程下载。

    返回的 callable 接收 image dict，返回 (bytes, content_type) 或 None。
    BLOB 优先是刻意的：已入库图片不受平台签名过期影响，且省掉一次网络往返；
    未入库的图片才走远程，并复用 image_cache_manager 以免和采集任务重复下载。
    """
    cache_manager = get_image_cache_manager(group_id)
    blob_conn = None
    blob_paths: List[str] = []

    try:
        path_manager = get_db_path_manager()
        blob_paths = [
            path_manager.get_topics_db_path(group_id),
            path_manager.get_files_db_path(group_id),
            path_manager.get_columns_db_path(group_id),
        ]
    except Exception as exc:
        log_warning(f"docx 导出定位图片库失败: group={group_id}, error={exc}")

    def _blob_lookup(image_id: Any):
        """在三个库里按 image_id 找 BLOB。"""
        nonlocal blob_conn
        if image_id in (None, ""):
            return None
        try:
            image_id_int = int(image_id)
        except (TypeError, ValueError):
            return None
        for db_path in blob_paths:
            if not db_path or not os.path.isfile(db_path):
                continue
            conn = None
            try:
                conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
                found = image_blob_module.get_image(conn, image_id_int)
                if found:
                    return found
            except sqlite3.Error:
                continue
            finally:
                if conn is not None:
                    conn.close()
        return None

    def _resolve(image: Dict[str, Any]):
        # 1) 数据库 BLOB
        content = _blob_lookup(image.get("image_id"))
        if content:
            return content

        # 2) 回退远程下载（原图 → 大图 → 缩略图逐个尝试）
        for url in _image_url_candidates(image):
            try:
                success, path, _err = cache_manager.download_and_cache(
                    url, timeout=_DOCX_IMAGE_FETCH_TIMEOUT
                )
                if success and path and os.path.isfile(path):
                    with open(path, "rb") as handle:
                        raw = handle.read()
                    if raw:
                        return raw, image_blob_module._guess_content_type(raw)
            except Exception as exc:
                log_warning(f"docx 导出下载图片失败: url={url}, error={exc}")
        return None

    return _resolve


def _image_url_candidates(image: Dict[str, Any]) -> List[str]:
    """按「原图 → 大图 → 缩略图」列出可用 URL。"""
    urls: List[str] = []
    for key in ("original", "large", "thumbnail"):
        value = image.get(key) or {}
        if isinstance(value, dict) and value.get("url"):
            urls.append(str(value["url"]))
    direct = image.get("url")
    if isinstance(direct, str) and direct:
        urls.append(direct)
    return urls


def _build_export_document(details: List[Dict[str, Any]], payload: "TopicsPdfExportRequest",
                           group_id: str, task_id: Optional[str] = None):
    """按请求的格式生成导出字节，返回 (bytes, 扩展名, media_type)。

    放在 PDF/docx 两条路径之间共用，避免两个入口各写一份循环与日志逻辑。
    """
    if payload.format == "docx":
        resolver = _topic_image_bytes_resolver(group_id) if payload.include_images else None
        if task_id and payload.include_images:
            add_task_log(task_id, "正在下载/读取话题图片并嵌入 Word...")
        data = build_topics_docx(
            details,
            group_id=group_id,
            include_comments=payload.include_comments,
            include_images=payload.include_images,
            image_resolver=resolver,
            page_break_between_topics=(payload.mode == "selected"),
        )
        return data, "docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

    data = build_topics_pdf(
        details,
        group_id=group_id,
        include_comments=payload.include_comments,
        page_break_between_topics=(payload.mode == "selected"),
    )
    return data, "pdf", "application/pdf"


def _download_topic_archive_response(detail: Dict[str, Any], filename_stem: str,
                                      *, group_id: str,
                                      render=topic_detail_to_markdown,
                                      render_kwargs: Optional[Dict[str, Any]] = None):
    """Build a ZIP download response containing Markdown + assets/."""
    file_path = write_temp_topic_archive(
        detail,
        filename_stem,
        render=render,
        render_kwargs=render_kwargs,
        image_downloader=_topic_image_downloader(group_id),
    )
    filename = f"{safe_filename(filename_stem)}.zip"
    return FileResponse(
        file_path,
        media_type="application/zip",
        filename=filename,
    )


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


def _resolve_ffmpeg_path() -> str:
    """只接受显式绝对路径或 PATH 中的绝对可执行文件，禁止当前目录程序劫持。"""
    configured = os.environ.get("ZSXQ_FFMPEG_PATH", "").strip()
    candidate = configured or shutil.which("ffmpeg")
    if not candidate:
        raise FileNotFoundError("ffmpeg not available")
    if not os.path.isabs(candidate) or not os.path.isfile(candidate):
        raise FileNotFoundError("ffmpeg 路径必须是已存在的绝对文件路径")
    return candidate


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


def _fetch_article_markdown(article_url: str, headers: Dict[str, str], fallback_title: str) -> str:
    """抓取外部文章并转 Markdown；逐跳校验地址，绝不携带知识星球凭据。"""
    max_bytes = 5 * 1024 * 1024
    current_url = article_url
    response = None
    try:
        current_url = _validate_public_https_url(current_url)
        safe_headers = {
            "User-Agent": "Mozilla/5.0 (compatible; ZsxqCrawler/1.0)",
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        for _ in range(6):
            response = requests.get(
                current_url, headers=safe_headers, timeout=(10, 30),
                stream=True, allow_redirects=False,
            )
            if response.is_redirect:
                location = response.headers.get("Location", "")
                if not location:
                    raise ValueError("外部文章重定向缺少 Location")
                current_url = _validate_public_https_url(urljoin(current_url, location))
                response.close()
                response = None
                continue
            response.raise_for_status()
            content_type = response.headers.get("content-type", "").lower()
            if "json" in content_type or (content_type and not any(kind in content_type for kind in ("text/html", "text/plain", "application/xhtml"))):
                return ""
            try:
                content_length = int(response.headers.get("Content-Length", "0") or 0)
            except ValueError as exc:
                raise ValueError("外部文章 Content-Length 无效") from exc
            if content_length < 0 or content_length > max_bytes:
                raise ValueError("外部文章超过 5MB 大小限制")
            raw = bytearray()
            for chunk in response.iter_content(chunk_size=16384):
                if not chunk:
                    continue
                if len(raw) + len(chunk) > max_bytes:
                    raise ValueError("外部文章超过 5MB 大小限制")
                raw.extend(chunk)
            encoding = response.encoding or "utf-8"
            try:
                text = bytes(raw).decode(encoding, errors="replace")
            except LookupError:
                text = bytes(raw).decode("utf-8", errors="replace")
            return article_html_to_markdown(text, fallback_title=fallback_title)
        raise ValueError("外部文章重定向次数过多")
    except Exception as exc:
        log_warning(f"Failed to export article_url as Markdown: url={article_url}, error={exc}")
        return ""
    finally:
        if response is not None:
            response.close()


@app.get("/api/topics/{topic_id}/{group_id}/export-md", dependencies=[Depends(require_export_license)])
async def export_topic_markdown(topic_id: str, group_id: str,
                                fetch_article: bool = True,
                                format: str = "zip"):
    """导出话题为 Markdown 单文件或包含资源的 ZIP 归档。

    - format=zip（默认）：返回 README.md + assets/ 目录的 zip 包，含头像与图片，离线可读
    - format=md：返回单个 .md 文件（图片用远程 URL）
    """
    try:
        crawler = get_crawler_for_group(group_id)
        topic_detail = crawler.db.get_topic_detail(topic_id)

        if not topic_detail:
            raise HTTPException(status_code=404, detail="Topic not found")

        article = ((topic_detail.get("talk") or {}).get("article") or {})
        article_url = article.get("article_url") or article.get("inline_article_url") or ""
        title = topic_detail.get("title") or article.get("title") or f"topic_{topic_id}"

        # 仅当导出格式为 md 且明确请求拉取外部文章时，才尝试外站抓取
        external_article_md = ""
        if format == "md" and fetch_article and article_url:
            external_article_md = await asyncio.to_thread(
                _fetch_article_markdown,
                article_url,
                crawler.get_stealth_headers(),
                title,
            )

        if format == "zip":
            return _download_topic_archive_response(
                topic_detail,
                f"{topic_id}_{title}",
                group_id=group_id,
                render=topic_detail_to_markdown,
                render_kwargs={"source_url": article_url or None},
            )

        # 单 .md 模式
        if external_article_md:
            markdown = external_article_md.rstrip() + (
                f"\n\n---\n\nSource: [{article.get('title') or article_url}]({article_url})\n"
            )
        else:
            markdown = topic_detail_to_markdown(topic_detail, source_url=article_url or None)

        return _download_markdown_response(markdown, f"{topic_id}_{title}")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Export Markdown failed: {str(e)}")


def _resolve_pdf_topic_ids(db: ZSXQDatabase, group_id: str, payload: TopicsPdfExportRequest) -> List[str]:
    if payload.mode == "selected":
        topic_ids = [str(item).strip() for item in payload.topic_ids if str(item).strip()]
        if not topic_ids:
            raise HTTPException(status_code=400, detail="请选择要打印的话题")
        return topic_ids

    joins: List[str] = []
    where = ["t.group_id = ?"]
    params: List[Any] = [group_id]

    if payload.tag_id is not None:
        joins.append("INNER JOIN topic_tags tt ON t.topic_id = tt.topic_id")
        where.append("tt.tag_id = ?")
        params.append(payload.tag_id)

    search = (payload.search or "").strip()
    if search:
        joins.extend([
            "LEFT JOIN questions q ON t.topic_id = q.topic_id",
            "LEFT JOIN answers a ON t.topic_id = a.topic_id",
            "LEFT JOIN talks tk ON t.topic_id = tk.topic_id",
        ])
        where.append("(t.title LIKE ? OR q.text LIKE ? OR tk.text LIKE ?)")
        params.extend([f"%{search}%"] * 3)

    sql = (
        "SELECT DISTINCT t.topic_id FROM topics t "
        + " ".join(joins)
        + " WHERE " + " AND ".join(where)
        + " ORDER BY t.create_time DESC"
    )
    if payload.mode == "first":
        sql += " LIMIT ?"
        params.append(payload.count or 20)

    return [str(row[0]) for row in db.conn.execute(sql, params).fetchall()]


@app.post("/api/topics/export-pdf", dependencies=[Depends(require_export_license)])
async def export_topics_pdf(payload: TopicsPdfExportRequest):
    """将选中、最新前N个或全部话题及其回答/评论导出为 PDF 或 Word。"""
    group_id = str(payload.group_id).strip()
    db = _open_local_topics_db(group_id)
    details: List[Dict[str, Any]] = []
    seen = set()
    missing = []

    try:
        topic_ids = _resolve_pdf_topic_ids(db, group_id, payload)
        for topic_id in topic_ids:
            if topic_id in seen:
                continue
            seen.add(topic_id)
            detail = db.get_topic_detail(topic_id)
            if detail:
                details.append(detail)
            else:
                missing.append(topic_id)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"读取话题详情失败: {str(e)}")
    finally:
        db.close()

    if missing:
        log_warning(f"PDF/Word export skipped missing topics: group={group_id}, count={len(missing)}")

    if not details:
        raise HTTPException(status_code=404, detail="未找到可导出的话题")

    data, extension, media_type = await asyncio.to_thread(
        _build_export_document, details, payload, group_id,
    )
    filename = (
        f"zsxq_topics_{safe_filename(group_id)}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.{extension}"
    )
    return Response(
        content=data,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


def run_pdf_export_task(task_id: str, payload_data: Dict[str, Any]) -> None:
    payload = TopicsPdfExportRequest(**payload_data)
    group_id = str(payload.group_id).strip()
    db = _open_local_topics_db(group_id)
    details: List[Dict[str, Any]] = []

    try:
        update_task(task_id, "running", "正在解析打印范围...")
        topic_ids = _resolve_pdf_topic_ids(db, group_id, payload)
        total = len(topic_ids)
        add_task_log(task_id, f"打印范围确定：{total} 个话题，包含评论={'是' if payload.include_comments else '否'}")
        if total == 0:
            raise RuntimeError("未找到可导出的话题")

        seen = set()
        for index, topic_id in enumerate(topic_ids, start=1):
            if is_task_stopped(task_id):
                return
            if topic_id in seen:
                continue
            seen.add(topic_id)
            detail = db.get_topic_detail(topic_id)
            if detail:
                details.append(detail)
            if index % 100 == 0 or index == total:
                add_task_log(task_id, f"读取话题详情：{index}/{total}")

        if not details:
            raise RuntimeError("未找到可导出的话题详情")
        if is_task_stopped(task_id):
            return

        update_task(task_id, "running", f"正在生成文档（{len(details)} 个话题）...")
        data, extension, _media_type = _build_export_document(
            details, payload, group_id, task_id=task_id,
        )

        export_dir = os.path.join(_get_output_dir(), "exports")
        os.makedirs(export_dir, exist_ok=True)
        filename = (
            f"zsxq_topics_{safe_filename(group_id)}_"
            f"{datetime.now().strftime('%Y%m%d_%H%M%S')}.{extension}"
        )
        export_path = os.path.join(export_dir, filename)
        with open(export_path, "wb") as f:
            f.write(data)

        label = "Word" if extension == "docx" else "PDF"
        update_task(
            task_id,
            "completed",
            f"{label} 已生成：{len(details)} 个话题",
            {
                # 保留 pdf_path 键名以兼容旧前端与既有下载端点
                "pdf_path": export_path,
                "filename": filename,
                "format": extension,
                "topics_count": len(details),
                "size_bytes": len(data),
            },
        )
    except HTTPException as exc:
        update_task(task_id, "failed", str(exc.detail))
    except Exception as exc:
        add_task_log(task_id, f"生成文档失败：{exc}")
        update_task(task_id, "failed", f"生成文档失败：{exc}")
    finally:
        db.close()


@app.post("/api/topics/export-pdf-task", dependencies=[Depends(require_export_license)])
def create_topics_pdf_task(payload: TopicsPdfExportRequest):
    """创建大范围 PDF/Word 导出后台任务，避免前端请求等待超时。"""
    label = "Word" if payload.format == "docx" else "PDF"
    scope = {
        "selected": f"导出选中话题（{len(payload.topic_ids)} 个）",
        "first": f"导出最新 {payload.count or 20} 个话题",
        "all": "导出全部话题",
    }.get(payload.mode, "导出话题")
    description = f"{label} {scope}"
    task_id = create_task("pdf_export", description, str(payload.group_id),
                              params=payload.model_dump())
    _spawn_task_worker(task_id, run_pdf_export_task, task_id, payload.model_dump())
    return {"task_id": task_id, "message": f"{label} 导出任务已创建", "success": True}


@app.get("/api/pdf-exports/{task_id}/download", dependencies=[Depends(require_export_license)])
def download_topics_pdf(task_id: str):
    task = current_tasks.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="文档导出任务不存在")
    if task.get("status") != "completed":
        raise HTTPException(status_code=409, detail="文档尚未生成完成")

    result = task.get("result") or {}
    export_path = str(result.get("pdf_path") or "")
    filename = str(result.get("filename") or "topics.pdf")
    if not export_path or not os.path.isfile(export_path):
        raise HTTPException(status_code=404, detail="导出文件不存在或已被清理")

    if filename.lower().endswith(".docx"):
        media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    else:
        media_type = "application/pdf"

    return FileResponse(
        export_path,
        media_type=media_type,
        filename=filename,
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/topics/{topic_id}/{group_id}/refresh")
async def refresh_topic(topic_id: str, group_id: str):
    """实时更新单个话题信息"""
    try:
        crawler = get_crawler_for_group(group_id)

        # 使用知识星球API获取最新话题信息
        url = f"https://api.zsxq.com/v2/topics/{topic_id}/info"
        headers = crawler.get_stealth_headers()

        response = await async_requests_get(url, headers=headers, timeout=30)

        if response.status_code == 200:
            data = response.json()
            if data.get('succeeded') and data.get('resp_data'):
                topic_data = data['resp_data']['topic']

                # 只更新话题的统计信息，避免创建重复记录
                success = crawler.db.update_topic_stats(topic_data)

                if not success:
                    return {"success": False, "message": "话题不存在或更新失败"}

                crawler.db.conn.commit()

                return {
                    "success": True,
                    "message": "话题信息已更新",
                    "updated_data": {
                        "likes_count": topic_data.get('likes_count', 0),
                        "comments_count": topic_data.get('comments_count', 0),
                        "reading_count": topic_data.get('reading_count', 0),
                        "readers_count": topic_data.get('readers_count', 0)
                    }
                }
            else:
                return {"success": False, "message": "API返回数据格式错误"}
        else:
            return {"success": False, "message": f"API请求失败: {response.status_code}"}

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"更新话题失败: {str(e)}")

@app.post("/api/topics/{topic_id}/{group_id}/fetch-comments")
def fetch_more_comments(topic_id: str, group_id: str):
    """手动获取话题的更多评论（在已存在本地话题记录的前提下）"""
    try:
        crawler = get_crawler_for_group(group_id)

        # 先获取话题基本信息（仅查本地）
        topic_detail = crawler.db.get_topic_detail(topic_id)
        if not topic_detail:
            # 同样这属于业务层面的"话题未采集"，直接返回 404
            raise HTTPException(status_code=404, detail="话题不存在")

        comments_count = topic_detail.get('comments_count', 0)
        if comments_count <= 8:
            return {
                "success": True,
                "message": f"话题只有 {comments_count} 条评论，无需获取更多",
                "comments_fetched": 0
            }

        # 获取更多评论
        try:
            additional_comments = crawler.fetch_all_comments(topic_id, comments_count)
            if additional_comments:
                crawler.db.import_additional_comments(topic_id, additional_comments)
                crawler.db.conn.commit()

                return {
                    "success": True,
                    "message": f"成功获取并导入 {len(additional_comments)} 条评论",
                    "comments_fetched": len(additional_comments)
                }
            else:
                return {
                    "success": False,
                    "message": "获取评论失败，可能是权限限制或网络问题",
                    "comments_fetched": 0
                }
        except Exception as e:
            return {
                "success": False,
                "message": f"获取评论时出错: {str(e)}",
                "comments_fetched": 0
            }

    except HTTPException:
        # 保留显式抛出的业务错误（例如 404）
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取更多评论失败: {str(e)}")

@app.delete("/api/topics/{topic_id}/{group_id}")
def delete_single_topic(topic_id: str, group_id: str):
    """删除单个话题及其所有关联数据"""
    crawler = None
    try:
        # 使用指定群组的爬虫实例，以便复用其数据库连接
        crawler = get_crawler_for_group(str(group_id))

        # 检查话题是否存在且属于该群组
        crawler.db.cursor.execute('SELECT COUNT(*) FROM topics WHERE topic_id = ? AND group_id = ?', (topic_id, group_id))
        exists = crawler.db.cursor.fetchone()[0] > 0
        if not exists:
            return {"success": False, "message": "话题不存在"}

        # 依赖顺序删除关联数据
        tables_to_clean = [
            'user_liked_emojis',
            'like_emojis',
            'likes',
            'images',
            'comments',
            'answers',
            'questions',
            'articles',
            'talks',
            'topic_files',
            'topic_tags',
            'topic_favorites'
        ]

        for table in tables_to_clean:
            crawler.db.cursor.execute(f'DELETE FROM {table} WHERE topic_id = ?', (topic_id,))

        # 最后删除话题本身（限定群组）
        crawler.db.cursor.execute('DELETE FROM topics WHERE topic_id = ? AND group_id = ?', (topic_id, group_id))

        deleted = crawler.db.cursor.rowcount
        crawler.db.conn.commit()

        return {"success": True, "deleted_topic_id": str(topic_id), "deleted": deleted > 0}
    except Exception as e:
        try:
            if crawler and hasattr(crawler, 'db') and crawler.db:
                crawler.db.conn.rollback()
        except Exception:
            pass
        raise HTTPException(status_code=500, detail=f"删除话题失败: {str(e)}")

# 单个话题采集 API
@app.post("/api/topics/fetch-single/{group_id}/{topic_id}")
async def fetch_single_topic(group_id: str, topic_id: str, fetch_comments: bool = True):
    """爬取并导入单个话题（用于特殊话题测试），可选拉取完整评论"""
    try:
        # 使用该群的自动匹配账号
        crawler = get_crawler_for_group(str(group_id))

        # 拉取话题详细信息
        url = f"https://api.zsxq.com/v2/topics/{topic_id}/info"
        headers = crawler.get_stealth_headers()
        response = await async_requests_get(url, headers=headers, timeout=30)

        if response.status_code != 200:
            raise HTTPException(status_code=response.status_code, detail="API请求失败")

        data = response.json()
        if not data.get("succeeded") or not data.get("resp_data"):
            raise HTTPException(status_code=400, detail="API返回失败")

        topic = (data.get("resp_data", {}) or {}).get("topic", {}) or {}

        if not topic:
            raise HTTPException(status_code=404, detail="未获取到有效话题数据")

        # 校验话题所属群组一致性
        topic_group_id = str((topic.get("group") or {}).get("group_id", ""))
        if topic_group_id and topic_group_id != str(group_id):
            raise HTTPException(status_code=400, detail="该话题不属于当前群组")

        # 判断话题是否已存在
        crawler.db.cursor.execute('SELECT topic_id FROM topics WHERE topic_id = ?', (topic_id,))
        existed = crawler.db.cursor.fetchone() is not None

        # 导入话题完整数据
        crawler.db.import_topic_data(topic)
        crawler.db.conn.commit()

        # 可选：获取完整评论
        comments_fetched = 0
        if fetch_comments:
            comments_count = topic.get("comments_count", 0) or 0
            if comments_count > 0:
                try:
                    additional_comments = crawler.fetch_all_comments(topic_id, comments_count)
                    if additional_comments:
                        crawler.db.import_additional_comments(topic_id, additional_comments)
                        crawler.db.conn.commit()
                        comments_fetched = len(additional_comments)
                except Exception as e:
                    # 不阻塞主流程
                    print(f"⚠️ 单话题评论获取失败: {e}")

        return {
            "success": True,
            "topic_id": str(topic_id),
            "group_id": int(group_id),
            "imported": "updated" if existed else "created",
            "comments_fetched": comments_fetched
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"单个话题采集失败: {str(e)}")

# 标签相关API端点
@app.get("/api/groups/{group_id}/tags")
def get_group_tags(group_id: str):
    """获取指定群组的所有标签"""
    try:
        db = _open_local_topics_db(group_id)
        try:
            tags = db.get_tags_by_group(int(group_id))
        finally:
            db.close()
        
        return {
            "tags": tags,
            "total": len(tags)
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取标签列表失败: {str(e)}")

@app.get("/api/groups/{group_id}/tags/{tag_id}/topics")
def get_topics_by_tag(group_id: int, tag_id: int, page: int = 1, per_page: int = 20):
    """根据标签获取指定群组的话题列表"""
    try:
        db = _open_local_topics_db(str(group_id))
        try:
            db.cursor.execute('SELECT COUNT(*) FROM tags WHERE tag_id = ? AND group_id = ?', (tag_id, group_id))
            tag_count = db.cursor.fetchone()[0]
            
            if tag_count == 0:
                raise HTTPException(status_code=404, detail="标签在该群组中不存在")

            result = db.get_topics_by_tag(tag_id, page, per_page)
        finally:
            db.close()
        
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"根据标签获取话题失败: {str(e)}")

# 收藏相关 API
# 收藏 = 本地收藏（topic_favorites）∪ 平台收藏（platform_favorites 缓存）。
# 本地收藏用于标记“本应用内收藏”；平台收藏来自知识星球 /v2/users/self/favorites。
# 平台收藏是分页接口，单页最多 20 条；最多翻这么多页，避免异常数据导致长循环。
FAVORITE_PAGE_SIZE = 20
MAX_FAVORITE_PAGES = 50
# 收藏翻页之间的最小间隔：一页 20 条，连翻 10 页就是一串连发请求
FAVORITE_PAGE_INTERVAL_SECONDS = 3.0
# 「补采缺失收藏」单轮最多补多少条（每条一次详情请求，走采集节流）
FAVORITES_FETCH_MAX_PER_RUN = 50


@app.get("/api/groups/{group_id}/favorites/count")
def get_favorites_count(group_id: int):
    """获取收藏合计数量（本地 ∪ 平台，按话题去重）"""
    try:
        db = _open_local_topics_db(str(group_id))
        try:
            total = db.count_favorites()
            local_count = db.count_local_favorites()
            platform_count = db.get_platform_favorite_count()
            last_sync = db.get_platform_favorites_last_sync()
        finally:
            db.close()
        return {
            "count": total,
            "local_count": local_count,
            "platform_count": platform_count,
            "platform_last_sync": last_sync,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取收藏数量失败: {str(e)}")

@app.get("/api/groups/{group_id}/favorites/topics")
def get_favorite_topics(group_id: int, page: int = 1, per_page: int = 20):
    """获取收藏话题列表（本地 ∪ 平台，按收藏时间倒序）"""
    try:
        db = _open_local_topics_db(str(group_id))
        try:
            result = db.get_favorite_topics(page, per_page)
        finally:
            db.close()
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取收藏话题失败: {str(e)}")

@app.post("/api/groups/{group_id}/favorites/sync-platform")
def sync_platform_favorites(group_id: int):
    """从知识星球同步平台收藏到本地缓存。

    平台收藏可能包含本期未采集的话题，这里只缓存 topic_id / group_id / favor_time；
    展示时再与本地 topics 表 JOIN，因此“平台收藏但本地没有数据”的话题不会凭空出现。
    """
    try:
        cookie = get_cookie_for_group(str(group_id))
        if not cookie or cookie == "your_cookie_here":
            raise HTTPException(status_code=400, detail="未找到可用 Cookie，请先在账号管理中配置")

        headers = build_stealth_headers(cookie)
        items: List[Dict[str, Any]] = []
        begin_time = ""
        seen_topic_ids = set()
        # 翻页是否「正常收敛」：拿到不足一页或空页才算完整列表。
        # 被 1059 打断、整页重复、达到翻页上限都属于不完整，此时不能拿它覆盖缓存。
        fetch_complete = False
        # 分页拉取：接口用 begin_time 向后翻页，直到返回不足一页或重复
        for _page_index in range(MAX_FAVORITE_PAGES):
            # 翻页之间插最小间隔：一页 20 条、连翻 10 页就是一串连发请求，
            # 这正是收藏同步最容易踩 1059 的地方。
            if _page_index and rate_limit_guard.wait_seconds() <= 0:
                _wait_or_stop(FAVORITE_PAGE_INTERVAL_SECONDS)
            if rate_limit_guard.should_defer():
                log_warning(
                    f"平台收藏翻页遇到风控冷却，本次按不完整处理: group={group_id}, "
                    f"剩余冷却 {int(rate_limit_guard.wait_seconds())} 秒"
                )
                break
            params: Dict[str, Any] = {"count": FAVORITE_PAGE_SIZE}
            if begin_time:
                params["begin_time"] = begin_time
            try:
                response = requests.get(
                    "https://api.zsxq.com/v2/users/self/favorites",
                    headers=headers,
                    params=params,
                    timeout=30,
                )
            except requests.RequestException as exc:
                raise HTTPException(status_code=502, detail=f"请求平台收藏失败: {exc}")

            try:
                payload = response.json()
            except ValueError:
                raise HTTPException(status_code=502, detail="平台收藏接口返回非 JSON")

            if not isinstance(payload, dict) or not payload.get("succeeded"):
                code = payload.get("code") if isinstance(payload, dict) else None
                if normalize_error_code(code) == 1059:
                    _note_rate_limit("favorites")
                text = (
                    payload.get("error_message")
                    or payload.get("error")
                    or payload.get("message")
                    or "未知原因"
                ) if isinstance(payload, dict) else "未知原因"
                if code in (401, 403):
                    raise HTTPException(
                        status_code=401,
                        detail=f"平台收藏需要重新登录（code={code}, {text}）",
                    )
                raise HTTPException(status_code=502, detail=f"平台收藏接口失败: code={code}, {text}")

            rate_limit_guard.mark_success()
            favorites = ((payload.get("resp_data") or {}) if isinstance(payload.get("resp_data"), dict) else {}).get("favorites") or []
            if not favorites:
                # 空页：平台明确表示没有更多（含"收藏已清空"），这是唯一能认定完整的空结果
                fetch_complete = True
                break

            page_new = 0
            oldest_time = ""
            for entry in favorites:
                if not isinstance(entry, dict):
                    continue
                topic = entry.get("topic") or {}
                topic_id = topic.get("topic_id")
                if topic_id in (None, ""):
                    continue
                topic_group = (topic.get("group") or {}).get("group_id")
                favor_time = str(entry.get("favor_time") or "")
                if favor_time:
                    if not oldest_time or favor_time < oldest_time:
                        oldest_time = favor_time
                if topic_id in seen_topic_ids:
                    continue
                seen_topic_ids.add(topic_id)
                page_new += 1
                # 只记录属于当前群组的收藏，避免把其他群的收藏写进本群库
                try:
                    topic_group_id = int(topic_group) if topic_group is not None else None
                except (TypeError, ValueError):
                    topic_group_id = None
                if topic_group_id is not None and str(topic_group_id) != str(group_id):
                    continue
                items.append({
                    "topic_id": topic_id,
                    "group_id": topic_group_id,
                    "favor_time": favor_time,
                })

            if len(favorites) < FAVORITE_PAGE_SIZE:
                fetch_complete = True
                break
            if page_new == 0:
                # 整页都是重复 id：分页没有推进，不能据此判定平台只有这些收藏
                break
            if not oldest_time or oldest_time == begin_time:
                break
            begin_time = oldest_time

        db = _open_local_topics_db(str(group_id))
        try:
            sync_result = db.replace_platform_favorites(items, complete=fetch_complete)
            total = db.count_favorites()
            last_sync = db.get_platform_favorites_last_sync()
        finally:
            db.close()

        log_info(
            f"平台收藏同步完成: group={group_id}, 写入={sync_result['written']}, "
            f"移除={sync_result['removed']}, 翻页完整={sync_result['completed']}, "
            f"守护={sync_result['guarded']}, 收藏合计={total}"
        )
        if not sync_result["completed"]:
            log_warning(
                f"平台收藏本次翻页未正常收敛（可能被风控打断），已保留原有缓存只做增量写入: "
                f"group={group_id}"
            )
        return {
            "success": True,
            "synced": sync_result["written"],
            "favorites_count": total,
            "platform_last_sync": last_sync,
            "complete": sync_result["completed"],
            "guarded": sync_result["guarded"],
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"同步平台收藏失败: {str(e)}")

@app.get("/api/groups/{group_id}/favorites/missing")
def get_missing_platform_favorites(group_id: int, limit: int = 200):
    """平台收藏里本地还没有正文的话题（只读本地库，不出网）。"""
    db = None
    try:
        db = _open_local_topics_db(str(group_id), readonly=True)
        topic_ids = db.list_platform_favorites_missing_local(limit=limit)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"读取缺失收藏失败: {str(e)}")
    finally:
        if db is not None:
            db.close()
    return {"missing_count": len(topic_ids), "topic_ids": topic_ids}


@app.post("/api/groups/{group_id}/favorites/fetch-missing")
async def fetch_missing_platform_favorites(group_id: int, request: FavoritesFetchRequest = None):
    """按正常采集节奏，逐条把「平台有收藏、本地没正文」的话题补进来。

    不在同步收藏时顺手拉正文——那样一页 20 条就是 20 次详情请求，必被 1059 拦截。
    这里做成独立任务：走 crawler 的节流、命中冷却就整轮等待，逐条如实计数。
    """
    limit = (request.limit if request else FAVORITES_FETCH_MAX_PER_RUN)
    limit = max(1, min(int(limit or FAVORITES_FETCH_MAX_PER_RUN), 500))
    try:
        task_id = create_task(
            "favorites_fetch",
            f"补采缺失的平台收藏（最多 {limit} 条，群组: {group_id}）",
            group_id,
        )

        def run_favorites_fetch_task(task_id: str, group_id: str, limit: int):
            try:
                update_task(task_id, "running", "开始补采缺失的平台收藏...")

                def log_callback(message: str):
                    add_task_log(task_id, message)

                def stop_check() -> bool:
                    return is_task_stopped(task_id)

                cookie = get_cookie_for_group(group_id)
                if not cookie:
                    add_task_log(task_id, "❌ 未找到可用 Cookie，请先在账号管理中配置")
                    update_task(task_id, "failed", "未找到可用 Cookie")
                    return

                path_manager = get_db_path_manager()
                crawler = ZSXQInteractiveCrawler(
                    cookie, group_id, path_manager.get_topics_db_path(group_id), log_callback
                )
                crawler.stop_check_func = stop_check

                db = None
                try:
                    db = _open_local_topics_db(str(group_id), readonly=True)
                    missing = db.list_platform_favorites_missing_local(limit=limit)
                finally:
                    if db is not None:
                        db.close()

                if not missing:
                    add_task_log(task_id, "✅ 平台收藏里的话题本地都已有正文，无需补采")
                    complete_crawl_task(task_id, group_id, "无需补采", {"new_topics": 0, "errors": 0})
                    return

                add_task_log(task_id, f"📋 需补采 {len(missing)} 条（按正常采集节奏逐条拉取）")
                headers = build_stealth_headers(cookie)
                ok = failed = skipped = 0

                for index, topic_id in enumerate(missing, 1):
                    if stop_check():
                        add_task_log(task_id, "🛑 任务已停止")
                        break
                    if rate_limit_guard.should_defer():
                        remaining = int(rate_limit_guard.wait_seconds())
                        add_task_log(
                            task_id, f"⏸ 平台限流冷却中，等待 {remaining} 秒后继续（第 {index}/{len(missing)} 条）"
                        )
                        if not rate_limit_guard.sleep_until_ready(should_stop=stop_check):
                            break

                    crawler.smart_delay()
                    try:
                        response = requests.get(
                            f"https://api.zsxq.com/v2/topics/{topic_id}", headers=headers, timeout=20
                        )
                        payload = response.json()
                    except Exception as exc:
                        failed += 1
                        add_task_log(task_id, f"⚠️ [{index}/{len(missing)}] 话题 {topic_id} 请求失败: {exc}")
                        continue

                    if not isinstance(payload, dict) or not payload.get("succeeded"):
                        code = normalize_error_code(payload.get("code")) if isinstance(payload, dict) else None
                        if code in TOPIC_GONE_ERROR_CODES:
                            skipped += 1
                            add_task_log(
                                task_id, f"⏭ [{index}/{len(missing)}] 话题 {topic_id} 已删除（code={code}），跳过"
                            )
                            continue
                        if code == 1059:
                            _note_rate_limit("favorites_fetch")
                            add_task_log(
                                task_id,
                                f"⚠️ [{index}/{len(missing)}] 话题 {topic_id} 命中风控，留待下一轮",
                            )
                            continue
                        failed += 1
                        add_task_log(
                            task_id, f"⚠️ [{index}/{len(missing)}] 话题 {topic_id} 平台返回失败（code={code}）"
                        )
                        continue

                    topic = (payload.get("resp_data") or {}).get("topic") or {}
                    if not topic:
                        failed += 1
                        add_task_log(task_id, f"⚠️ [{index}/{len(missing)}] 话题 {topic_id} 详情为空")
                        continue

                    stats = crawler.store_batch_data(
                        {"succeeded": True, "resp_data": {"topics": [topic]}}
                    )
                    if stats.get("errors"):
                        failed += 1
                        add_task_log(task_id, f"❌ [{index}/{len(missing)}] 话题 {topic_id} 入库失败（已整体回滚）")
                    else:
                        ok += 1
                        add_task_log(task_id, f"✅ [{index}/{len(missing)}] 话题 {topic_id} 已入库")

                if ok:
                    trigger_crawl_image_backfill(group_id, source_task_id=task_id, log_callback=log_callback)
                result = {
                    "new_topics": ok,
                    "updated_topics": 0,
                    "errors": failed,
                    "skipped": skipped,
                    "missing_before": len(missing),
                }
                complete_crawl_task(task_id, group_id, "缺失收藏补采完成", result)
            except Exception as e:
                if not is_task_stopped(task_id):
                    add_task_log(task_id, f"❌ 补采缺失收藏失败: {str(e)}")
                    update_task(task_id, "failed", f"补采失败: {str(e)}")

        _spawn_task_worker(task_id, run_favorites_fetch_task, task_id, str(group_id), limit)
        return {"task_id": task_id, "message": "任务已创建，正在后台补采"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"创建补采任务失败: {str(e)}")


@app.post("/api/groups/{group_id}/favorites/{topic_id}")
def add_local_favorite(group_id: int, topic_id: int):
    """把话题加入本地收藏（仅写入本地数据库）"""
    try:
        db = _open_local_topics_db(str(group_id))
        try:
            db.cursor.execute(
                'SELECT COUNT(*) FROM topics WHERE topic_id = ? AND group_id = ?',
                (topic_id, group_id)
            )
            if db.cursor.fetchone()[0] == 0:
                raise HTTPException(status_code=404, detail="话题在该群组中不存在")

            db.add_local_favorite(topic_id)
            count = db.count_favorites()
        finally:
            db.close()

        return {
            "success": True,
            "topic_id": str(topic_id),
            "is_local_favorite": True,
            "favorites_count": count,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"加入本地收藏失败: {str(e)}")

@app.delete("/api/groups/{group_id}/favorites/{topic_id}")
def remove_local_favorite(group_id: int, topic_id: int):
    """取消本地收藏（仅操作本地数据库；平台收藏不受影响）"""
    try:
        db = _open_local_topics_db(str(group_id))
        try:
            db.remove_local_favorite(topic_id)
            count = db.count_favorites()
            is_platform = topic_id in db.get_platform_favorite_ids()
        finally:
            db.close()

        return {
            "success": True,
            "topic_id": str(topic_id),
            "is_local_favorite": False,
            # 平台侧仍收藏时，话题继续留在收藏合集里
            "is_platform_favorite": is_platform,
            "favorites_count": count,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"取消本地收藏失败: {str(e)}")

def _backfill_blob_from_url(url: str, group_id: str, raw: bytes, content_type: str) -> None:
    """按 URL 把代理获取到的图片回填进数据库（同步，供线程池调用）。"""
    import sqlite3

    if not group_id or not url or not raw:
        return
    try:
        path_manager = get_db_path_manager()
        db_paths = [
            path_manager.get_topics_db_path(group_id),
            path_manager.get_files_db_path(group_id),
            path_manager.get_columns_db_path(group_id),
        ]
        for db_path in db_paths:
            if not db_path or not os.path.isfile(db_path):
                continue
            conn = None
            try:
                conn = sqlite3.connect(db_path, check_same_thread=False, timeout=30)
                # WAL + busy_timeout：图片批量写入不应把页面读请求冻住，
                # 也不该因为一次锁冲突就把「已判定不可恢复」的标记丢掉
                image_blob_module.tune_sqlite_conn(conn)
                image_blob_module.migrate_images_columns(conn)
                ids = image_blob_module.find_image_ids_by_url(conn, url)
                if ids:
                    image_blob_module.backfill_from_bytes(
                        conn, [(image_id, raw, content_type) for image_id in ids]
                    )
                    break
            except sqlite3.Error:
                continue
            finally:
                if conn is not None:
                    conn.close()
    except Exception:
        pass


def _load_proxy_image_sync(url: str, group_id: Optional[str]) -> Tuple[bytes, str, str]:
    image_cache_module.validate_image_url(url)  # 缓存命中前也必须校验，不能成为任意文件读取入口
    # 同一张坏图不要在每次渲染时重新排队等超时：短时间内直接快速失败。
    failure_key = image_request_pool.proxy_failure_key(group_id, url)
    cached_error = image_request_pool.proxy_failure_message(failure_key)
    if cached_error:
        raise HTTPException(status_code=404, detail=cached_error)
    cache_manager = get_image_cache_manager(group_id)
    if cache_manager.is_cached(url):
        cached_path = cache_manager.get_cached_path(url)
        if cached_path and cached_path.exists():
            content_type = mimetypes.guess_type(str(cached_path))[0] or "image/jpeg"
            image_request_pool.forget_proxy_failure(failure_key)
            return cached_path.read_bytes(), content_type, "HIT"
    success, cached_path, error = cache_manager.download_and_cache(
        url,
        timeout=image_request_pool.IMAGE_PROXY_DOWNLOAD_TIMEOUT,
        group_id=group_id,
    )
    if success and cached_path and cached_path.exists():
        content_type = mimetypes.guess_type(str(cached_path))[0] or "image/jpeg"
        image_request_pool.forget_proxy_failure(failure_key)
        return cached_path.read_bytes(), content_type, "MISS"
    message = f"图片加载失败: {error}"
    image_request_pool.remember_proxy_failure(failure_key, message)
    raise HTTPException(status_code=404, detail=message)


@app.get("/api/proxy-image")
async def proxy_image(url: str, group_id: str = None):
    """代理图片请求；缓存键不可信地址在校验前不可命中。"""
    try:
        if group_id is not None:
            validate_group_id(group_id)
        # 走独立执行器：远程图片下载很慢，绝不能占满 sync 端点共用的默认线程池，
        # 否则同页的本地 BLOB 图片会排队到「迟迟不加载」。
        content, content_type, cache_status = await asyncio.get_running_loop().run_in_executor(
            image_request_pool.get_proxy_executor(),
            _load_proxy_image_sync,
            url,
            group_id,
        )
        return Response(
            content=content,
            media_type=content_type,
            headers={
                "Cache-Control": "public, max-age=86400",
                "X-Cache-Status": cache_status,
                "X-Content-Type-Options": "nosniff",
            },
        )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"代理图片失败: {exc}")


@app.get("/api/groups/{group_id}/images/blob/{image_id}")
def get_image_blob(group_id: str, image_id: str):
    """从数据库读取已入库的图片 BLOB。三个库按话题→文件→专栏查找。

    image_id 以字符串传入（雪花 ID 避免前端精度丢失），此处再转为 int 查库。
    """
    import sqlite3

    try:
        try:
            image_id_int = int(image_id)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="图片 ID 无效")

        path_manager = get_db_path_manager()
        candidates = [
            path_manager.get_topics_db_path(group_id),
            path_manager.get_files_db_path(group_id),
            path_manager.get_columns_db_path(group_id),
        ]
        for db_path in candidates:
            if not db_path or not os.path.isfile(db_path):
                continue
            conn = None
            try:
                conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
                result = image_blob_module.get_image(conn, image_id_int)
                if result:
                    content, content_type = result
                    return Response(
                        content=content,
                        media_type=content_type,
                        headers={
                            "Cache-Control": "public, max-age=604800",
                            "Access-Control-Allow-Origin": "*",
                            "X-Image-Source": "DB",
                        },
                    )
            except sqlite3.Error:
                continue
            finally:
                if conn is not None:
                    conn.close()
        raise HTTPException(status_code=404, detail="图片未入库")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"读取图片数据库失败: {str(e)}")


@app.get("/api/groups/{group_id}/images/blob-stats")
def get_image_blob_stats(group_id: str):
    """统计指定群组三个库的图片入库情况（不读取 BLOB 内容）。"""
    import sqlite3

    try:
        path_manager = get_db_path_manager()
        db_paths = {
            "topics": path_manager.get_topics_db_path(group_id),
            "files": path_manager.get_files_db_path(group_id),
            "columns": path_manager.get_columns_db_path(group_id),
        }
        result: Dict[str, Any] = {}
        for name, db_path in db_paths.items():
            if not db_path or not os.path.isfile(db_path):
                result[name] = {"total": 0, "stored": 0}
                continue
            conn = None
            try:
                conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
                result[name] = image_blob_module.get_storage_stats(conn)
            except sqlite3.Error:
                result[name] = {"total": 0, "stored": 0}
            finally:
                if conn is not None:
                    conn.close()

        # 汇总完成度：只有 pending 为 0 才算真正"全部入库"
        total = sum(int(item.get("total") or 0) for item in result.values())
        stored = sum(int(item.get("stored") or 0) for item in result.values())
        pending = _count_pending_images(list(db_paths.items()))
        progress = image_backfill_progress.get_progress(group_id) or {}
        result["summary"] = {
            "total": total,
            "stored": stored,
            "pending": pending,
            "state": progress.get("state") or ("completed" if pending == 0 else ""),
            "percent": round(stored * 100.0 / total, 2) if total else 100.0,
            "updated_at": progress.get("updated_at"),
        }
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"统计图片入库失败: {str(e)}")


# 单次运行内连续失败/风控达到阈值后先冷却，再继续（不再整任务中止）
IMAGE_BACKFILL_MAX_CONSECUTIVE_FAILURES = 20
# 连续多少个话题的链接刷新被风控拦截后进入冷却（code 1059，继续请求只会加重风控）
IMAGE_REFRESH_BLOCK_LIMIT = 6
# 同一张图连续抓取失败多少次后标记为不可恢复（永久跳过），可在图片入库面板手动重试
IMAGE_FAIL_MARK_LIMIT = 3
# 单次运行最多冷却几次：超过则保留进度正常结束，等下一次任务继续
IMAGE_BACKFILL_MAX_COOLDOWNS = 3
# 采集后自动触发的单次入库上限（张）：配合系统设置的间隔，避免一次跑几小时又被风控打断
IMAGE_AUTO_BACKFILL_LIMIT = 300


def _interruptible_sleep(task_id: str, seconds: float) -> bool:
    """可被任务停止打断的等待；返回 False 表示任务已停止。"""
    deadline = time.time() + max(float(seconds), 0.0)
    while True:
        remaining = deadline - time.time()
        if remaining <= 0:
            return True
        if is_task_stopped(task_id):
            return False
        time.sleep(min(0.5, remaining))


def _wait_or_stop(seconds: float, should_stop: Optional[Callable[[], bool]] = None) -> bool:
    """可被停止标志打断的固定等待；返回 False 表示调用方应停止本轮。"""
    deadline = time.time() + max(float(seconds), 0.0)
    while True:
        remaining = deadline - time.time()
        if remaining <= 0:
            return True
        if should_stop is not None and should_stop():
            return False
        time.sleep(min(0.5, remaining))


def _image_url_expired(url: str) -> bool:
    """判断图片签名 URL 的 e 参数是否已过期（无法解析时按未过期处理）。"""
    try:
        expiry = parse_qs(urlparse(url).query).get("e")
        if not expiry:
            return False
        return int(expiry[0]) < int(time.time())
    except (TypeError, ValueError):
        return False


def _collect_image_urls_from_node(node: Any, acc: Dict[str, str]) -> None:
    """递归收集话题 JSON 里的 image_id -> 最新可用 URL 映射。"""
    if isinstance(node, dict):
        if "image_id" in node:
            url = image_blob_module.preferred_image_url(node)
            if url:
                acc[str(node["image_id"])] = url
        for value in node.values():
            _collect_image_urls_from_node(value, acc)
    elif isinstance(node, list):
        for item in node:
            _collect_image_urls_from_node(item, acc)


class TopicImageSaveRequest(BaseModel):
    enabled: bool = Field(description="是否保存该话题图片；关闭会删除已保存图片")


class TopicImageRefreshResult(NamedTuple):
    """话题图片链接刷新结果，保留可诊断的 HTTP/业务错误信息。"""

    urls: Dict[str, str]
    status: str
    http_status: Optional[int] = None
    error_code: Optional[int] = None
    error_type: str = ""


def _topic_refresh_failure_detail(result: TopicImageRefreshResult) -> str:
    """生成不含 Cookie、请求头和响应正文的失败摘要。"""
    parts = []
    if result.http_status is not None:
        parts.append(f"HTTP {result.http_status}")
    if result.error_code is not None:
        parts.append(f"code {result.error_code}")
    if result.error_type:
        parts.append(result.error_type)
    return " / ".join(parts) or result.status or "unknown"


COOKIE_HEALTH_OK = "ok"
COOKIE_HEALTH_INVALID = "invalid"
COOKIE_HEALTH_UNKNOWN = "unknown"


def probe_cookie_health(cookie: str, force_refresh: bool = False) -> str:
    """轻量判断 Cookie 是否仍能登录，返回 ok / invalid / unknown。

    只把明确的 401 / Unauthorized 判为失效；网络异常、风控等临时故障返回
    unknown，调用方应当继续尝试，避免把一次抖动误判成"必须重新登录"。
    ``force_refresh=True`` 会跳过 fetch_home_groups 的正缓存，用于运行中途复核。
    """
    if not cookie or cookie == "your_cookie_here":
        return COOKIE_HEALTH_INVALID
    # 账号检测已经确认失效的 Cookie：不必再发一次请求确认
    if _cookie_is_known_invalid(cookie):
        return COOKIE_HEALTH_INVALID
    try:
        fetch_home_groups(cookie, force_refresh=force_refresh)
        return COOKIE_HEALTH_OK
    except Exception as exc:
        text = str(exc)
        if "401" in text or "Unauthorized" in text:
            return COOKIE_HEALTH_INVALID
        return COOKIE_HEALTH_UNKNOWN


# 话题/作者已永久不可用的业务码：1007=话题不存在或已删除，1011=作者已被拉黑。
# 命中即标记图片不可恢复并跳过，绝不能当普通失败反复重试。
TOPIC_GONE_ERROR_CODES = (1007, 1011)


# 系统级临时故障：网络抖动、限流、服务端错误。重试自愈，**绝不能**据此把图片判死。
TRANSIENT_HTTP_STATUS = frozenset({408, 425, 429})


def _is_transient_refresh_failure(result: TopicImageRefreshResult) -> bool:
    """判断一次刷新失败是否属于系统级临时故障（可退避重试，不可永久跳过）。

    - 1059 风控（``rate_limited``）：平台临时拦截；
    - HTTP 429/408/425、5xx：限流或服务端故障；
    - 连接异常、超时、坏 JSON、无效 payload：网络层/网关抖动或被 WAF 拦截页顶替，
      拿不到可信结论，只能重试，**绝不能**据此把图片判死；
    - 只有明确的业务级 4xx（URL/权限，401 另判 Cookie）才算内容级失败。
    """
    if result.status == "rate_limited":
        return True
    if result.status != "blocked":
        return False
    if result.http_status is not None:
        if result.http_status >= 500 or result.http_status in TRANSIENT_HTTP_STATUS:
            return True
        if not 200 <= result.http_status < 300:
            # 明确 4xx：URL/权限问题，重试无意义
            return False
    if result.error_code:
        # 平台给了明确业务码（如 403），这是确定性结论，不能当临时故障
        return result.error_code >= 500
    # 既没有可信 HTTP 状态、也没有业务码（坏 JSON、被拦截页顶替）：不可信，按临时故障
    return True


def _fetch_topic_image_urls(
    topic_id: str,
    cookie: str,
    should_stop: Optional[Callable[[], bool]] = None,
) -> TopicImageRefreshResult:
    """重新拉取话题详情并区分真实 1059、删除、网络和业务失败。

    话题详情是图片链接刷新的唯一入口，平台对它的风控（code 1059）与网络抖动
    都是瞬时命中，实测同一请求稍后重试即成功。这里按全局统一策略对
    ``rate_limited`` 与系统级临时故障退避重试，避免一次抖动就白白失败一张图、
    并把话题计入熔断；重试耗尽后临时故障返回 ``transient``，调用方只计数、
    绝不写 blob_skip_at，下一轮还能救回。

    ``should_stop`` 让退避等待可被「停止任务」打断：重试曲线最长单次 30 秒，
    不可中断的 ``time.sleep`` 会让停止按钮失效、任务看起来卡死。
    """
    if not topic_id:
        return TopicImageRefreshResult({}, "deleted")
    retry_index = 0
    while True:
        if should_stop is not None and should_stop():
            return TopicImageRefreshResult({}, "stopped")
        result = _fetch_topic_image_urls_once(topic_id, cookie)
        if result.status == "rate_limited":
            if not should_retry_api_code(result.error_code, retry_index):
                return result
        elif not _is_transient_refresh_failure(result):
            return result
        # 单话题内的退避只按曲线走，不再叠加账号级冷却时长：
        # 两层叠加会让单张图等上十几分钟，「停止」也无从感知。账号级冷却的
        # 作用是让**其它出网路径**在这一轮让路，见 rate_limit_guard.should_defer()。
        wait_seconds = retry_wait_seconds(retry_index)
        if not _wait_or_stop(wait_seconds, should_stop):
            return TopicImageRefreshResult({}, "stopped")
        retry_index += 1
        if retry_index >= GLOBAL_API_MAX_RETRIES:
            if result.status == "blocked":
                return result._replace(status="transient")
            return result


def _fetch_topic_image_urls_once(topic_id: str, cookie: str) -> TopicImageRefreshResult:
    """发起一次话题详情请求并按错误码分类（不含重试）。"""
    try:
        response = requests.get(
            f"https://api.zsxq.com/v2/topics/{topic_id}",
            headers=build_stealth_headers(cookie or ""),
            timeout=20,
        )
    except requests.RequestException as exc:
        error_response = getattr(exc, "response", None)
        return TopicImageRefreshResult(
            {}, "blocked", getattr(error_response, "status_code", None), None, type(exc).__name__
        )
    except Exception as exc:
        return TopicImageRefreshResult({}, "blocked", None, None, type(exc).__name__)

    http_status = response.status_code
    if not 200 <= http_status < 300:
        return TopicImageRefreshResult({}, "blocked", http_status, None, f"HTTP {http_status}")
    try:
        payload = response.json()
    except ValueError as exc:
        return TopicImageRefreshResult({}, "blocked", http_status, None, type(exc).__name__)
    if not isinstance(payload, dict):
        return TopicImageRefreshResult({}, "blocked", http_status, None, "InvalidPayload")
    if not payload.get("succeeded"):
        error_code = normalize_error_code(payload.get("code"))
        if error_code in TOPIC_GONE_ERROR_CODES:
            return TopicImageRefreshResult({}, "deleted", http_status, error_code, "APIError")
        status = "rate_limited" if is_global_retry_code(error_code) else "blocked"
        if status == "rate_limited":
            # 账号级风控：登记冷却，其它出网线程据此让路（不再只有图片回填知道）
            _note_rate_limit("topic_detail")
        return TopicImageRefreshResult({}, status, http_status, error_code, "APIError")

    resp_data = payload.get("resp_data")
    topic = resp_data.get("topic") if isinstance(resp_data, dict) else None
    if not isinstance(topic, dict) or not topic:
        return TopicImageRefreshResult({}, "blocked", http_status, None, "InvalidPayload")
    rate_limit_guard.mark_success()
    urls: Dict[str, str] = {}
    _collect_image_urls_from_node(topic, urls)
    return TopicImageRefreshResult(urls, "", http_status)


def _count_pending_images(db_paths, topic_id: Optional[int] = None) -> int:
    """统计三库中仍未入库、且未被标记跳过的图片总数。

    与 ``list_pending_images_recent`` 的筛选口径一致（有可用 URL、未跳过），
    因此这个数字就是"还有多少张真正需要入库"。
    """
    import sqlite3

    total = 0
    for _name, db_path in db_paths:
        if not db_path or not os.path.isfile(db_path):
            continue
        conn = None
        try:
            conn = sqlite3.connect(db_path, check_same_thread=False)
            if not image_blob_module.has_table(conn, "images"):
                continue
            # 老库可能还没补齐 BLOB 列，这里不迁移，直接按 URL 统计
            url_expr = image_blob_module._pending_url_expression(conn, "images", alias="i")
            where = ["i.image_data IS NULL", f"({url_expr}) IS NOT NULL", f"({url_expr}) != ''"]
            params = []
            if image_blob_module.has_column(conn, "images", "blob_skip_at"):
                where.append("i.blob_skip_at IS NULL")
            if topic_id is not None:
                if not image_blob_module.has_column(conn, "images", "topic_id"):
                    continue
                where.append("CAST(i.topic_id AS TEXT) = ?")
                params.append(str(topic_id))
            row = conn.execute(
                f"SELECT COUNT(*) FROM images i WHERE {' AND '.join(where)}", params
            ).fetchone()
            total += int(row[0] or 0) if row else 0
        except Exception:
            continue
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    return total


def resume_incomplete_image_backfills() -> list:
    """启动时续跑上次未跑完的图片入库任务。

    图片入库按批推进，进程如果在两批之间被重启（关窗口/更新/崩溃），
    剩余图片此前没有任何机制接着入库。``image_backfill_progress`` 里
    ``state=running`` 的记录就是"没跑完"，这里在启动后自动重新入队，
    让"采集到的图片最终全部入库"不依赖用户手动再点一次。

    返回已重新入队的群组 ID 列表（便于日志与测试断言）。
    """
    resumed = []
    try:
        incomplete = image_backfill_progress.list_incomplete_groups()
    except Exception as exc:
        log_warning(f"读取图片入库续跑记录失败: {exc}")
        return resumed

    for item in incomplete or []:
        group_id = str(item.get("group_id") or "").strip()
        if not group_id or not group_id.isdigit():
            continue
        try:
            # 手动入口传 limit=0（不限量），让续跑一直做到没有待入库为止
            started = trigger_auto_image_backfill(
                group_id, label="启动续跑", limit=0
            )
        except Exception as exc:
            log_warning(f"图片入库续跑启动失败: group_id={group_id}, error={exc}")
            continue
        if started:
            resumed.append(group_id)
            log_info(f"图片入库续跑已入队: group_id={group_id}")
        else:
            log_warning(f"图片入库续跑跳过（该群已有入库任务在跑）: group_id={group_id}")
    if resumed:
        log_info(f"应用启动: 已续跑 {len(resumed)} 个群的图片入库")
    return resumed


# 话题级图片保存：按 (群组, 话题) 防重，并与关闭删除共用锁。
_topic_image_jobs_lock = threading.RLock()
_topic_image_jobs: Dict[Tuple[str, int], str] = {}
_topic_image_locks: Dict[Tuple[str, int], threading.Lock] = {}
_topic_image_generations: Dict[Tuple[str, int], int] = {}


def _topic_image_lock(key: Tuple[str, int]) -> threading.Lock:
    with _topic_image_jobs_lock:
        return _topic_image_locks.setdefault(key, threading.Lock())


def _topic_image_generation(key: Tuple[str, int]) -> int:
    with _topic_image_jobs_lock:
        return _topic_image_generations.get(key, 0)


def _topic_image_save_cancelled(key: Tuple[str, int], generation: int) -> bool:
    with _topic_image_jobs_lock:
        return _topic_image_generations.get(key, 0) != generation


def _validate_topic_image_topic(group_id: str, topic_id: str) -> Tuple[str, int]:
    group_id = validate_group_id(group_id)
    raw_topic_id = str(topic_id).strip()
    if not raw_topic_id.isascii() or not raw_topic_id.isdigit() or int(raw_topic_id) <= 0:
        raise HTTPException(status_code=400, detail="topic_id 必须是正整数")
    normalized = int(raw_topic_id)
    path_manager = get_db_path_manager()
    topics_path = path_manager.get_topics_db_path(group_id)
    columns_path = path_manager.get_columns_db_path(group_id)
    for db_path, table in ((topics_path, "topics"), (columns_path, "topic_details")):
        if not db_path or not os.path.isfile(db_path):
            continue
        conn = None
        try:
            conn = sqlite3.connect(db_path)
            row = conn.execute(
                f"SELECT 1 FROM {table} WHERE CAST(topic_id AS TEXT)=? LIMIT 1", (raw_topic_id,)
            ).fetchone()
            if row:
                return group_id, normalized
        except sqlite3.Error:
            continue
        finally:
            if conn is not None:
                conn.close()
    raise HTTPException(status_code=404, detail="话题不存在于该群组的本地数据库")


def _topic_image_db_paths(group_id: str):
    path_manager = get_db_path_manager()
    return [
        path_manager.get_topics_db_path(group_id),
        path_manager.get_files_db_path(group_id),
        path_manager.get_columns_db_path(group_id),
    ]


def _get_topic_image_status(group_id: str, topic_id: int) -> Dict[str, Any]:
    status = {"total": 0, "local": 0, "network": 0}
    for db_path in _topic_image_db_paths(group_id):
        if not db_path or not os.path.isfile(db_path):
            continue
        conn = None
        try:
            conn = sqlite3.connect(db_path)
            if not image_blob_module.has_table(conn, "images"):
                continue
            image_blob_module.migrate_images_columns(conn)
            counts = image_blob_module.get_topic_image_status(conn, topic_id)
            for key in status:
                status[key] += counts[key]
        finally:
            if conn is not None:
                conn.close()
    key = (group_id, topic_id)
    with _topic_image_jobs_lock:
        task_id = _topic_image_jobs.get(key, "")
    task = current_tasks.get(task_id) or {}
    saving = bool(task_id and task.get("status") in {"pending", "running", "paused", "stopping"})
    status.update({
        "topic_id": str(topic_id),
        "enabled": bool(status["local"] or saving),
        "saving": saving,
        "task_id": task_id if saving else None,
        "partial": bool(status["local"] and status["network"]),
    })
    return status


def _request_topic_image_save_stop(task_id: str) -> None:
    """只停止指定任务，不误停全局 crawler_instance。"""
    with task_state_lock:
        task = current_tasks.get(task_id)
        if not task or task.get("status") not in {"pending", "running", "paused", "stopping"}:
            return
        task_stop_flags[task_id] = True
        task["status"] = "stopping"
        task["message"] = "话题图片保存正在停止"
        task["updated_at"] = datetime.now()
        event = task_pause_events.get(task_id)
        if event is not None:
            event.set()
    add_task_log(task_id, "🛑 话题图片保存已关闭，正在停止")
    threading.Thread(target=_finalize_stopped_task_after_grace, args=(task_id,), daemon=True).start()


def _delete_topic_saved_images(group_id: str, topic_id: int) -> int:
    deleted = 0
    cache_manager = get_image_cache_manager(group_id)
    for db_path in _topic_image_db_paths(group_id):
        if not db_path or not os.path.isfile(db_path):
            continue
        conn = None
        try:
            conn = sqlite3.connect(db_path, check_same_thread=False)
            if not image_blob_module.has_table(conn, "images"):
                continue
            image_blob_module.migrate_images_columns(conn)
            if image_blob_module.has_column(conn, "images", "topic_id"):
                url_expr = image_blob_module._pending_url_expression(conn, "images")
                urls = [str(row[0]) for row in conn.execute(
                    f"SELECT {url_expr} FROM images WHERE CAST(topic_id AS TEXT)=?", (str(topic_id),)
                ) if row[0]]
                for url in urls:
                    cached = cache_manager.get_cached_path(url)
                    if cached and cached.exists():
                        try:
                            cached.unlink()
                        except OSError:
                            pass
            deleted += image_blob_module.clear_topic_image_blobs(conn, topic_id)
        finally:
            if conn is not None:
                conn.close()
    return deleted


def run_image_backfill_task(
    task_id: str,
    group_id: str,
    use_local_cache: bool = True,
    limit: int = 0,
    topic_id: Optional[int] = None,
    generation: Optional[int] = None,
) -> None:
    """后台任务：把群组三库中未入库的图片补进数据库 BLOB。

    进度会写入 ``image_backfill_progress``：进程中途重启后 ``state`` 仍是 running，
    下次启动由 ``resume_incomplete_image_backfills`` 自动续跑，保证最终 100% 入库。
    """
    import sqlite3

    processed = 0
    stored = 0
    failed = 0
    consecutive_failures = 0
    cooldowns = 0
    stop_reason = ""
    # 完成度口径：本次开始时统计一次待入库总数，结束时再统计剩余，用于判断是否真正跑完
    pending_at_start = 0
    pending_after = 0
    try:
        # 话题级保存不参与群级进度，也不写入启动续跑队列。
        topic_id = int(topic_id) if topic_id is not None else None
        topic_key = (group_id, topic_id) if topic_id is not None else None
        topic_generation = (
            int(generation) if generation is not None else _topic_image_generation(topic_key)
        ) if topic_key else 0

        update_task(task_id, "running", "开始图片入库")
        path_manager = get_db_path_manager()
        cache_manager = get_image_cache_manager(group_id)
        try:
            backfill_cookie = get_cookie_for_group(group_id)
        except Exception:
            backfill_cookie = None
        db_paths = [
            ("topics", path_manager.get_topics_db_path(group_id)),
            ("files", path_manager.get_files_db_path(group_id)),
            ("columns", path_manager.get_columns_db_path(group_id)),
        ]

        # 先把"未完成"写盘：即使随后被强杀/因 Cookie 失效提前退出，下次启动也能据此续跑
        pending_at_start = _count_pending_images(db_paths, topic_id=topic_id)
        if topic_id is None:
            image_backfill_progress.mark_running(group_id, pending=pending_at_start)

        # 预检 Cookie：失效时抓任何图片都只会拿到 401，若照常逐张尝试会先跑满
        # IMAGE_BACKFILL_MAX_CONSECUTIVE_FAILURES 张、再空转 3 轮风控长休眠。
        # 这里一次轻量探测就收工，并把原因写进任务状态，提示用户重新登录。
        if pending_at_start:
            # 用 force_refresh：需要的是"此刻还能不能登录"，不能命中几分钟前的旧正缓存
            health = probe_cookie_health(backfill_cookie, force_refresh=True)
            if health == COOKIE_HEALTH_INVALID:
                group_label = group_id
                try:
                    group_label = get_local_group_meta(int(group_id)).get("name") or group_id
                except Exception:
                    pass
                message = (
                    f"Cookie 已失效（401）：群「{group_label}」仍有 {pending_at_start} 张"
                    "图片待入库，请重新登录后再继续"
                )
                add_task_log(task_id, f"⛔ {message}")
                # 话题级保存不参与群级进度，也不写入启动续跑队列。
                if topic_id is None:
                    image_backfill_progress.update_progress(
                        group_id, 0, 0, 0, pending_at_start
                    )
                update_task(task_id, "failed", message)
                return
            if health == COOKIE_HEALTH_UNKNOWN:
                add_task_log(task_id, "⚠️ Cookie 预检未通过（非 401，可能是网络/风控），仍继续尝试")

        # 请求节奏跟随系统设置（config.toml [crawl]）：每次请求等待、每满一批长休眠
        pacing = CrawlPacer(load_crawl_settings(load_config))
        add_task_log(task_id, f"⏱️ 按系统设置节流：{pacing.describe()}")

        def wait_between_requests() -> bool:
            """按系统设置等待一次请求间隔；返回 False 表示任务已停止。"""
            if not _interruptible_sleep(task_id, pacing.next_delay()):
                return False
            if pacing.should_long_sleep():
                long_delay = pacing.long_sleep_delay()
                add_task_log(
                    task_id,
                    f"🛌 已请求 {pacing.request_count} 次，按系统设置长休眠 "
                    f"{long_delay/60:.1f} 分钟",
                )
                if not _interruptible_sleep(task_id, long_delay):
                    return False
            return True

        # 话题级刷新缓存：同一话题的多张图片只请求一次详情；失败的话题本次不再重试。
        topic_refresh: Dict[str, TopicImageRefreshResult] = {}
        refreshed_topic_count = 0
        deleted_skipped = 0
        missing_skipped = 0
        marked_unrecoverable = 0
        marked_failed = 0
        blocked_streak = 0
        blocked_topic_ids: set[str] = set()
        # 话题详情刷新明确 401 时置位：说明运行中途登录态过期，立即停本轮而不是逐张重试
        cookie_invalid_reason = False
        # 已标记不可恢复的图片永久跳过，不再重复检测；需要重试时用“重试跳过图片”入口清零标记
        skipped_at = datetime.now().isoformat(timespec="seconds")

        def mark_unrecoverable(image_id: int = 0, topic_id: str = "") -> int:
            """话题级标记与关闭删除共用锁，避免关闭后又被写回失败状态。

            返回三态与 `mark_images_unrecoverable` 一致：行数 / 0 / SKIP_MARK_FAILED。
            话题保存已被取消时按失败返回，避免调用方把"没写进去"记成"已跳过"。
            """
            if topic_key:
                with _topic_image_lock(topic_key):
                    if _topic_image_save_cancelled(topic_key, topic_generation):
                        return image_blob_module.SKIP_MARK_FAILED
                    return image_blob_module.mark_images_unrecoverable(
                        conn, skipped_at, image_id=image_id, topic_id=topic_id
                    )
            return image_blob_module.mark_images_unrecoverable(
                conn, skipped_at, image_id=image_id, topic_id=topic_id
            )

        def mark_failure(image_id: int, mark_skip: bool = True) -> bool:
            """话题级失败计数与关闭删除共用锁，避免关闭后继续写元数据。"""
            if topic_key:
                with _topic_image_lock(topic_key):
                    if _topic_image_save_cancelled(topic_key, topic_generation):
                        return False
                    return image_blob_module.mark_image_failure(
                        conn, image_id, IMAGE_FAIL_MARK_LIMIT, skipped_at,
                        mark_skip=mark_skip,
                    )
            return image_blob_module.mark_image_failure(
                conn, image_id, IMAGE_FAIL_MARK_LIMIT, skipped_at,
                mark_skip=mark_skip,
            )

        def resolve_image_url(topic_id: str, image_id: int, current_url: str) -> Tuple[str, str]:
            """过期链接的刷新：返回 (最新原图 URL, 状态)，状态同 _fetch_topic_image_urls。

            刷新成功但话题里已没有这张图片时，URL 为空字符串、状态仍为成功，
            调用方据此把图片记为“已不存在”而不是失败。
            老库没有 topic_id 列时返回 no_topic，只能按普通失败重试，不能判定为永久缺失。
            """
            nonlocal refreshed_topic_count
            if not topic_id:
                return "", "no_topic"
            cached = topic_refresh.get(topic_id)
            if cached is None:
                if not wait_between_requests():
                    return "", "stopped"
                cached = _fetch_topic_image_urls(
                    topic_id,
                    backfill_cookie or "",
                    should_stop=lambda: is_task_stopped(task_id),
                )
                if cached.status == "":
                    refreshed_topic_count += 1
                elif cached.status not in ("deleted", "stopped"):
                    if cached.status == "rate_limited":
                        label = "风控拦截"
                    elif cached.status == "transient":
                        label = "临时故障"
                    else:
                        label = "刷新失败"
                    add_task_log(
                        task_id,
                        f"⚠️ 话题 {topic_id} 图片链接{label}："
                        f"{_topic_refresh_failure_detail(cached)}",
                    )
                topic_refresh[topic_id] = cached
                if cached.status == "" and cached.urls:
                    # 一次刷新拿到的是整个话题的新签名：全部回写，别只记住当前这张
                    try:
                        image_blob_module.update_image_urls_bulk(conn, cached.urls)
                    except Exception:
                        pass
            if cached.status:
                return "", cached.status
            return cached.urls.get(str(image_id), ""), ""

        BATCH = 50
        for db_name, db_path in db_paths:
            if not db_path or not os.path.isfile(db_path):
                continue
            conn = None
            try:
                conn = sqlite3.connect(db_path, check_same_thread=False, timeout=30)
                # WAL + busy_timeout：图片批量写入不应把页面读请求冻住，
                # 也不该因为一次锁冲突就把「已判定不可恢复」的标记丢掉
                image_blob_module.tune_sqlite_conn(conn)
                image_blob_module.migrate_images_columns(conn)
                # 按话题创建时间倒序（新话题优先）取待入库，游标为 (create_time, image_id)；
                # 即使某批图片持续失败也不会被反复选中，遍历完即结束并释放群锁。
                after_create_time = ""
                after_image_id = 0
                while True:
                    if is_task_stopped(task_id):
                        add_task_log(task_id, "🛑 图片入库任务已停止")
                        return
                    pending = image_blob_module.list_pending_images_recent(
                        conn,
                        limit=BATCH,
                        after_create_time=after_create_time,
                        after_image_id=after_image_id,
                        skip_marked=True,
                        topic_id=topic_id,
                    )
                    if not pending:
                        break
                    batch = []
                    for image_id, url, image_topic_id, create_time in pending:
                        if topic_key and _topic_image_save_cancelled(topic_key, topic_generation):
                            add_task_log(task_id, "🛑 话题图片保存已取消")
                            return
                        after_image_id = image_id
                        after_create_time = create_time
                        if is_task_stopped(task_id):
                            break
                        raw = None
                        content_type = ""
                        # 优先读本地缓存（按 URL 的 md5 匹配，避免误用失效缓存）
                        if use_local_cache:
                            cached = cache_manager.get_cached_path(url)
                            if cached and cached.exists() and cached.stat().st_size > 0:
                                try:
                                    with open(cached, "rb") as fh:
                                        candidate = fh.read()
                                    # 校验缓存内容确实是图片，拒绝 0 字节/HTML 缓存
                                    if image_blob_module.looks_like_image(candidate):
                                        raw = candidate
                                        content_type = mimetypes.guess_type(str(cached))[0] or ""
                                except OSError:
                                    raw = None
                        # 签名已过期的链接只会返回 403 占位图，直接走刷新，省掉两次无效请求
                        refresh_status = ""
                        fresh_url = ""
                        if raw is None and not _image_url_expired(url):
                            if not wait_between_requests():
                                add_task_log(task_id, "🛑 图片入库任务已停止")
                                return
                            fetched = image_blob_module.fetch_url(url, cookie=backfill_cookie)
                            if fetched:
                                raw, content_type = fetched
                        if raw is None:
                            fresh_url, refresh_status = resolve_image_url(image_topic_id, image_id, url)
                            if refresh_status == "stopped":
                                add_task_log(task_id, "🛑 图片入库任务已停止")
                                return
                            if fresh_url and fresh_url != url:
                                image_blob_module.update_image_url(conn, image_id, fresh_url)
                                if not wait_between_requests():
                                    add_task_log(task_id, "🛑 图片入库任务已停止")
                                    return
                                fetched = image_blob_module.fetch_url(fresh_url, cookie=backfill_cookie)
                                if fetched:
                                    raw, content_type = fetched
                        if topic_key and _topic_image_save_cancelled(topic_key, topic_generation):
                            add_task_log(task_id, "🛑 话题图片保存已取消")
                            return
                        if raw and image_blob_module.looks_like_image(raw):
                            batch.append((image_id, raw, content_type))
                            consecutive_failures = 0
                            blocked_streak = 0
                            blocked_topic_ids.clear()
                        elif refresh_status == "deleted":
                            # 话题已删除：图片永久不可用，标记后跳过（不计失败、不触发熔断）
                            mark_result = (
                                mark_unrecoverable(topic_id=image_topic_id)
                                if image_topic_id
                                else mark_unrecoverable(image_id=image_id)
                            )
                            if mark_result == image_blob_module.SKIP_MARK_FAILED:
                                # 标记没落库就不能算"已跳过"：否则日志虚报跳过，图片仍留在
                                # 待入库里，下一轮会把已确认的死链再请求一遍。
                                failed += 1
                                consecutive_failures += 1
                                add_task_log(
                                    task_id,
                                    f"⚠️ 话题 {image_topic_id or image_id} 的跳过标记写库失败"
                                    f"（数据库被占用），图片保留待入库，稍后重试",
                                )
                            else:
                                marked_unrecoverable += mark_result
                                deleted_skipped += 1
                                consecutive_failures = 0
                                blocked_streak = 0
                                blocked_topic_ids.clear()
                        elif refresh_status == "" and not fresh_url:
                            # 话题还在但详情里已经没有这张图片：永久缺失，同样标记后跳过
                            mark_result = mark_unrecoverable(image_id=image_id)
                            if mark_result == image_blob_module.SKIP_MARK_FAILED:
                                failed += 1
                                consecutive_failures += 1
                                add_task_log(
                                    task_id,
                                    f"⚠️ 图片 {image_id} 的跳过标记写库失败"
                                    f"（数据库被占用），图片保留待入库，稍后重试",
                                )
                            else:
                                marked_unrecoverable += mark_result
                                missing_skipped += 1
                                consecutive_failures = 0
                                blocked_streak = 0
                                blocked_topic_ids.clear()
                        else:
                            failed += 1
                            if refresh_status in ("rate_limited", "transient"):
                                # 风控（1059）与网络/5xx 抖动都是**临时**故障：
                                # 只累计 blob_fail_count 用于观测与熔断判定，
                                # 绝不能写 blob_skip_at，否则可救回的图会被永久钉死。
                                # 下次命中同一张图成功下载时 store_image 会把计数清零。
                                mark_failure(image_id, mark_skip=False)
                                if refresh_status == "rate_limited":
                                    blocked_topic_ids.add(image_topic_id)
                                    blocked_streak = len(blocked_topic_ids)
                                    consecutive_failures = 0
                                else:
                                    blocked_topic_ids.clear()
                                    blocked_streak = 0
                                    consecutive_failures += 1
                            else:
                                blocked_topic_ids.clear()
                                blocked_streak = 0
                                consecutive_failures += 1
                                # 任何"这次没拿到图"的路径都必须计入失败次数，否则该图会被
                                # 反复重试、blob_fail_count 永远为 0、进度永远卡住。风控
                                # 分支已经在上面单独计数，这里覆盖其余情况（含签名过期后
                                # 刷新返回 deleted/blocked/URL 未命中等）。
                                if mark_failure(image_id):
                                    marked_failed += 1
                                # 链接刷新明确 401 = 登录态已失效。此时继续逐张重试只会
                                # 空转更多请求，直接停本轮并提示重新登录（与启动预检同一口径）。
                                if refresh_status == "blocked" and "HTTP 401" in _topic_refresh_failure_detail(
                                    topic_refresh.get(image_topic_id) or TopicImageRefreshResult({}, "blocked")
                                ):
                                    cookie_invalid_reason = True
                        processed += 1
                        if cookie_invalid_reason:
                            stop_reason = "Cookie 已失效（401），请重新登录后再继续"
                            break
                        if blocked_streak >= IMAGE_REFRESH_BLOCK_LIMIT:
                            # 风控不是“这张图坏了”，冷却后继续，不丢弃整轮进度
                            cooldowns += 1
                            add_task_log(
                                task_id,
                                f"⚠️ 连续 {blocked_streak} 个话题的链接刷新被风控拦截（code 1059），"
                                f"按系统设置长休眠后继续（第 {cooldowns}/{IMAGE_BACKFILL_MAX_COOLDOWNS} 次）",
                            )
                            blocked_streak = 0
                            blocked_topic_ids.clear()
                            consecutive_failures = 0
                            if cooldowns >= IMAGE_BACKFILL_MAX_COOLDOWNS:
                                stop_reason = "风控持续拦截，本次先到这里，剩余留待下次"
                                break
                            if not _interruptible_sleep(task_id, pacing.long_sleep_delay()):
                                add_task_log(task_id, "🛑 图片入库任务已停止")
                                return
                            continue
                        if consecutive_failures >= IMAGE_BACKFILL_MAX_CONSECUTIVE_FAILURES:
                            cooldowns += 1
                            add_task_log(
                                task_id,
                                f"⚠️ 连续 {consecutive_failures} 张图片抓取或链接刷新失败，"
                                f"按系统设置长休眠后继续（第 {cooldowns}/{IMAGE_BACKFILL_MAX_COOLDOWNS} 次）",
                            )
                            consecutive_failures = 0
                            if cooldowns >= IMAGE_BACKFILL_MAX_COOLDOWNS:
                                stop_reason = "连续抓取失败较多，本次先到这里，剩余留待下次"
                                break
                            if not _interruptible_sleep(task_id, pacing.long_sleep_delay()):
                                add_task_log(task_id, "🛑 图片入库任务已停止")
                                return
                            continue
                        if limit and processed >= limit:
                            break
                    if batch:
                        if topic_key:
                            with _topic_image_lock(topic_key):
                                if _topic_image_save_cancelled(topic_key, topic_generation):
                                    add_task_log(task_id, "🛑 话题图片保存已取消")
                                    return
                                stats_result = image_blob_module.backfill_from_bytes(conn, batch)
                        else:
                            stats_result = image_blob_module.backfill_from_bytes(conn, batch)
                        stored += stats_result["stored"]
                    skip_note = f"，跳过 {deleted_skipped + missing_skipped}" if (deleted_skipped or missing_skipped) else ""
                    add_task_log(
                        task_id,
                        f"[{db_name}] 已处理 {processed}，入库 {stored}，失败 {failed}{skip_note}",
                    )
                    # 每批落一次进度：中断后可从"已处理/已入库"继续判断完成度
                    pending_now = _count_pending_images(db_paths, topic_id=topic_id)
                    if topic_id is None:
                        image_backfill_progress.update_progress(
                            group_id, processed, stored, failed, pending_now
                        )
                    if stop_reason:
                        break
                    if limit and processed >= limit:
                        break
            except Exception as exc:
                add_task_log(task_id, f"❌ [{db_name}] 处理失败: {exc}")
                failed += 1
            finally:
                if conn is not None:
                    conn.close()
            if stop_reason:
                break
            if limit and processed >= limit:
                break

        refresh_note = f"，刷新 {refreshed_topic_count} 个话题链接" if refreshed_topic_count else ""
        deleted_note = f"，话题已删除跳过 {deleted_skipped}" if deleted_skipped else ""
        missing_note = f"，图片已不存在跳过 {missing_skipped}" if missing_skipped else ""
        marked_total = marked_unrecoverable + marked_failed
        marked_note = (
            f"，已标记不可恢复 {marked_total} 张（后续不再重复检测，可手动重试）"
            if marked_total
            else ""
        )
        limit_note = f"，本次上限 {limit} 张" if limit and processed >= limit else ""

        # 以"实际剩余待入库数量"判定是否真正跑完：只有 0 张剩余才算 100% 入库
        pending_after = _count_pending_images(db_paths, topic_id=topic_id)
        completeness_note = f"，剩余待入库 {pending_after} 张" if pending_after else "，已全部入库"

        # 群级任务留下剩余时，明确告诉用户下一步在哪继续（自动入库单次最多 300 张）
        continue_note = (
            f"，剩余 {pending_after} 张，可在「资源管理」继续入库"
            if topic_id is None and pending_after > 0
            else ""
        )

        if cookie_invalid_reason:
            # 运行中途登录态过期：保留 state=running 等用户重新登录后由启动续跑接着入库，
            # 但任务状态标成 failed 并明确提示，避免界面显示成"正常的本轮结束"。
            message = (
                f"Cookie 已失效（401），本轮已停止：本次入库 {stored} 张，"
                f"剩余 {pending_after} 张，请重新登录后再继续"
            )
            add_task_log(
                task_id,
                f"⛔ {message}（已处理 {processed}，入库 {stored}，失败 {failed}"
                f"{deleted_note}{missing_note}{marked_note}{refresh_note}）",
            )
            if topic_id is None:
                image_backfill_progress.update_progress(
                    group_id, processed, stored, failed, pending_after
                )
            update_task(task_id, "failed", message)
            return

        if stop_reason:
            add_task_log(
                task_id,
                f"⏸️ {stop_reason}（已处理 {processed}，入库 {stored}，失败 {failed}"
                f"{deleted_note}{missing_note}{marked_note}{refresh_note}{limit_note}"
                f"{completeness_note}{continue_note}）",
            )
            if topic_id is None:
                image_backfill_progress.update_progress(
                    group_id, processed, stored, failed, pending_after
                )
            update_task(task_id, "completed", f"图片入库暂停：本次入库 {stored} 张，剩余 {pending_after} 张待下次")
            return

        if pending_after > 0:
            # 不是"跑完了"，只是本轮结束（上限/跳过/失败留下的剩余）：保持 running 便于续跑
            add_task_log(
                task_id,
                f"⏸️ 本轮结束，仍有 {pending_after} 张待入库（已处理 {processed}，入库 {stored}，"
                f"失败 {failed}{deleted_note}{missing_note}{marked_note}{refresh_note}{limit_note}"
                f"{continue_note}）",
            )
            if topic_id is None:
                image_backfill_progress.update_progress(
                    group_id, processed, stored, failed, pending_after
                )
            update_task(
                task_id, "completed",
                f"图片入库本轮结束：入库 {stored} 张，剩余 {pending_after} 张待继续",
            )
            return

        add_task_log(
            task_id,
            f"✅ 图片入库完成（全部入库）：处理 {processed}，入库 {stored}，失败 {failed}"
            f"{deleted_note}{missing_note}{marked_note}{refresh_note}",
        )
        if topic_id is None:
            image_backfill_progress.mark_completed(
                group_id, processed, stored, failed, pending=0
            )
        task_label = f"话题 {topic_id} 图片保存完成" if topic_id is not None else "图片入库完成"
        update_task(task_id, "completed", f"{task_label}：{stored} 张，已无待入库图片")
    except Exception as e:
        # 异常中断：保留 running 状态，下次启动续跑
        if not is_task_stopped(task_id):
            add_task_log(task_id, f"❌ 图片入库任务失败: {e}")
            update_task(task_id, "failed", f"图片入库任务失败: {e}")


# 图片入库任务防重：每个群组同时最多一个，避免采集频繁触发时堆叠线程
_auto_backfill_lock = threading.Lock()
_auto_backfill_active: set = set()


def reset_image_skip_marks(group_id: str) -> int:
    """清除三库 images 表的“不可恢复/永久跳过”标记，返回重置图片数。"""
    path_manager = get_db_path_manager()
    cleared = 0
    for getter in (
        path_manager.get_topics_db_path,
        path_manager.get_files_db_path,
        path_manager.get_columns_db_path,
    ):
        db_path = getter(group_id)
        if not db_path or not os.path.isfile(db_path):
            continue
        conn = None
        try:
            conn = sqlite3.connect(db_path, check_same_thread=False)
            image_blob_module.migrate_images_columns(conn)
            cleared += image_blob_module.clear_skip_marks(conn)
        except sqlite3.Error:
            continue
        finally:
            if conn is not None:
                conn.close()
    return cleared


def trigger_crawl_image_backfill(
    group_id: str,
    source_task_id: str = "",
    log_callback=None,
) -> Optional[str]:
    """按统一全局策略决定采集结束后是否自动保存图片。"""
    if not load_crawl_settings(load_config).get("auto_save_images", False):
        return None
    return trigger_auto_image_backfill(
        group_id, source_task_id=source_task_id, log_callback=log_callback
    )


def trigger_auto_image_backfill(
    group_id: str,
    source_task_id: str = "",
    log_callback=None,
    label: str = "采集后自动",
    limit: Optional[int] = None,
) -> Optional[str]:
    """在独立线程触发图片入库；该群已有入库任务在跑时跳过。返回任务ID或None。

    limit 为单次处理上限（张）：自动触发默认走 IMAGE_AUTO_BACKFILL_LIMIT，
    手动触发传 0 表示不限量、按系统设置的节奏一直跑到遍历完。
    """
    if limit is None:
        limit = IMAGE_AUTO_BACKFILL_LIMIT
    with _auto_backfill_lock:
        if group_id in _auto_backfill_active:
            return None
        _auto_backfill_active.add(group_id)

    def emit(message: str) -> None:
        if log_callback:
            log_callback(message)
        elif source_task_id:
            add_task_log(source_task_id, message)

    def run_backfill_task() -> None:
        try:
            emit(f"🖼️ {label}启动图片入库任务: {task_id}")
            run_image_backfill_task(task_id, group_id, True, limit)
        finally:
            with _auto_backfill_lock:
                _auto_backfill_active.discard(group_id)

    try:
        task_id = create_task(
            "image_backfill", f"图片入库 ({group_id}，{label})", group_id,
            reserve_groups=not bool(source_task_id),
            params={"use_local_cache": True, "limit": limit, "label": label, "source_task_id": source_task_id},
        )
        _spawn_task_worker(task_id, run_backfill_task)
    except HTTPException as exc:
        if source_task_id:
            with _auto_backfill_lock:
                _auto_backfill_active.discard(group_id)
            log_warning(f"自动图片入库未启动: group_id={group_id}, error={exc.detail}")
            return None
        raise
    except Exception:
        with _auto_backfill_lock:
            _auto_backfill_active.discard(group_id)
        raise
    return task_id


def _clean_placeholder_blobs(group_id: str) -> dict:
    """清空三库中被误入库的知识星球防盗链占位图 BLOB。"""
    import sqlite3

    path_manager = get_db_path_manager()
    targets = [
        ("topics", path_manager.get_topics_db_path(group_id)),
        ("files", path_manager.get_files_db_path(group_id)),
        ("columns", path_manager.get_columns_db_path(group_id)),
    ]
    cleaned = {}
    for name, db_path in targets:
        if not db_path or not os.path.isfile(db_path):
            continue
        conn = None
        try:
            conn = sqlite3.connect(db_path, check_same_thread=False)
            image_blob_module.migrate_images_columns(conn)
            rows = conn.execute(
                "SELECT image_id, image_data FROM images "
                "WHERE image_data IS NOT NULL AND length(image_data)<=8192"
            ).fetchall()
            ids = [row[0] for row in rows if image_blob_module.is_placeholder_image(row[1])]
            if ids:
                conn.executemany(
                    "UPDATE images SET image_data=NULL, content_type=NULL, image_hash=NULL, "
                    "stored_hash=NULL, stored_size=NULL, compression=NULL, oversized=NULL, "
                    "stored_at=NULL WHERE image_id=?",
                    [(image_id,) for image_id in ids],
                )
                conn.commit()
            cleaned[name] = len(ids)
        except sqlite3.Error:
            cleaned[name] = 0
        finally:
            if conn is not None:
                conn.close()
    return cleaned


@app.post("/api/groups/{group_id}/images/clean-placeholders")
async def clean_placeholder_blobs(group_id: str):
    """清理已误入库的防盗链占位图；清理后这些图片会进入待重采队列。"""
    try:
        cleaned = await asyncio.to_thread(_clean_placeholder_blobs, group_id)
        return {"success": True, "cleaned": cleaned, "total": sum(cleaned.values())}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"清理占位图失败: {str(e)}")


def run_placeholder_repair_task(task_id: str, group_id: str, limit: int = 0) -> None:
    """修复占位图：先清理并用现有链接入库，仅对仍失败的图片刷新话题链接后再补一轮。"""
    import sqlite3

    import requests

    def run_backfill_round(label: str) -> None:
        """只在入库期间持锁，避免长时间阻塞用户手动补入库。"""
        with _auto_backfill_lock:
            if group_id in _auto_backfill_active:
                add_task_log(task_id, f"{label}：该群组已有入库任务在运行，跳过")
                return
            _auto_backfill_active.add(group_id)
        try:
            run_image_backfill_task(task_id, group_id, True, 0)
        finally:
            with _auto_backfill_lock:
                _auto_backfill_active.discard(group_id)

    try:
        update_task(task_id, "running", "开始修复占位图")

        # 1) 清理误入库的占位图（不持入库锁）
        cleaned = _clean_placeholder_blobs(group_id)
        add_task_log(task_id, f"清理占位图 BLOB：{cleaned}")

        # 2) 多数历史图片的链接尚未过期，带 Cookie 直接入库即可
        run_backfill_round("首轮入库")
        if is_task_stopped(task_id):
            add_task_log(task_id, "🛑 修复任务已停止")
            return

        # 3) 仅对首轮仍未入库的图片，按话题刷新链接（避免刷新全部历史话题）
        path_manager = get_db_path_manager()
        db_path = path_manager.get_topics_db_path(group_id)
        conn = sqlite3.connect(db_path, check_same_thread=False)
        try:
            image_blob_module.migrate_images_columns(conn)
            rows = conn.execute(
                "SELECT topic_id, COUNT(*) FROM images "
                "WHERE image_data IS NULL AND original_url LIKE 'http%' "
                "GROUP BY topic_id"
            ).fetchall()
        finally:
            conn.close()
        topic_ids = [row[0] for row in rows]
        if limit:
            topic_ids = topic_ids[:limit]
        add_task_log(task_id, f"首轮后仍未入库的话题：{len(topic_ids)} 个，尝试刷新链接")

        if topic_ids:
            update_task(task_id, "running", f"刷新 {len(topic_ids)} 个话题的图片链接")
            try:
                crawler = get_crawler_for_group(group_id)
            except Exception as exc:
                add_task_log(task_id, f"无法获取群组账号，跳过链接刷新：{exc}")
                crawler = None

            if crawler is not None:
                refreshed = 0
                failed = 0
                for index, topic_id in enumerate(topic_ids, 1):
                    if is_task_stopped(task_id):
                        add_task_log(task_id, "🛑 修复任务已停止")
                        return
                    try:
                        response = requests.get(
                            f"https://api.zsxq.com/v2/topics/{topic_id}/info",
                            headers=crawler.get_stealth_headers(),
                            timeout=30,
                        )
                        data = response.json()
                        if response.status_code == 401 or not data.get("succeeded"):
                            raise RuntimeError(f"API {response.status_code}: {data.get('error')}")
                        topic = ((data.get("resp_data") or {}).get("topic")) or {}
                        if topic:
                            crawler.db.import_topic_data(topic)
                            crawler.db.conn.commit()
                            refreshed += 1
                    except Exception as exc:
                        failed += 1
                        add_task_log(task_id, f"  话题 {topic_id} 刷新失败: {exc}")
                        if "401" in str(exc):
                            add_task_log(task_id, "❌ Cookie 已过期，请在账号管理中更新后重试；跳过后续刷新")
                            break
                    if index % 50 == 0 or index == len(topic_ids):
                        add_task_log(task_id, f"  已刷新 {index}/{len(topic_ids)}，成功 {refreshed}，失败 {failed}")
                    crawler.smart_delay(is_historical=True)
                add_task_log(task_id, f"链接刷新完成：成功 {refreshed}，失败 {failed}")

                if is_task_stopped(task_id):
                    add_task_log(task_id, "🛑 修复任务已停止")
                    return
                update_task(task_id, "running", "链接刷新后再次入库")
                run_backfill_round("链接刷新后入库")

        update_task(task_id, "completed", "占位图修复完成")
    except Exception as e:
        if not is_task_stopped(task_id):
            add_task_log(task_id, f"❌ 占位图修复失败: {e}")
            update_task(task_id, "failed", f"占位图修复失败: {e}")


@app.post("/api/groups/{group_id}/images/repair-placeholders")
def repair_placeholder_blobs(group_id: str, limit: int = 0):
    """后台修复：清理占位图、用现有链接入库，仅对仍失败的话题刷新链接后再补一轮。"""
    try:
        group_id = validate_group_id(group_id)
        task_id = create_task("image_repair", f"修复占位图 ({group_id})", group_id)
        _spawn_task_worker(task_id, run_placeholder_repair_task, task_id, group_id, limit)
        return {"message": "占位图修复任务已创建", "task_id": task_id}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"创建修复任务失败: {str(e)}")


@app.get("/api/groups/{group_id}/topics/{topic_id}/images/status")
def get_topic_image_status(group_id: str, topic_id: str):
    """返回话题图片本地/网络数量与保存任务状态。"""
    try:
        group_id, normalized = _validate_topic_image_topic(group_id, topic_id)
        return _get_topic_image_status(group_id, normalized)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"读取话题图片状态失败: {exc}")


@app.put("/api/groups/{group_id}/topics/{topic_id}/images/save")
def set_topic_image_save(group_id: str, topic_id: str, request: TopicImageSaveRequest):
    """开启时后台保存话题图片；关闭时停止任务并删除已保存图片。"""
    try:
        group_id, normalized = _validate_topic_image_topic(group_id, topic_id)
        key = (group_id, normalized)
        if not request.enabled:
            with _topic_image_jobs_lock:
                _topic_image_generations[key] = _topic_image_generations.get(key, 0) + 1
                old_task_id = _topic_image_jobs.pop(key, "")
            if old_task_id:
                _request_topic_image_save_stop(old_task_id)
            # 与工作线程的 BLOB 写入共用锁；取消代次确保写入前再次检查。
            with _topic_image_lock(key):
                deleted = _delete_topic_saved_images(group_id, normalized)
            status = _get_topic_image_status(group_id, normalized)
            status.update({"enabled": False, "saving": False, "task_id": None, "deleted": deleted})
            return status

        with _topic_image_jobs_lock:
            existing_id = _topic_image_jobs.get(key, "")
            existing = current_tasks.get(existing_id) or {}
            if existing.get("status") in {"pending", "running", "paused", "stopping"}:
                status = _get_topic_image_status(group_id, normalized)
                status["deduplicated"] = True
                return status

            # 重新开启时清零历史失败/跳过标记，给用户一次明确的恢复机会。
            # 创建任务与关闭请求在同一把锁内线性化，避免关闭返回后任务又被创建。
            for db_path in _topic_image_db_paths(group_id):
                if not db_path or not os.path.isfile(db_path):
                    continue
                conn = None
                try:
                    conn = sqlite3.connect(db_path)
                    if image_blob_module.has_table(conn, "images"):
                        image_blob_module.migrate_images_columns(conn)
                        conn.execute(
                            "UPDATE images SET blob_skip_at=NULL, blob_fail_count=0 "
                            "WHERE CAST(topic_id AS TEXT)=?", (str(normalized),)
                        )
                        conn.commit()
                finally:
                    if conn is not None:
                        conn.close()

            generation = _topic_image_generations.get(key, 0) + 1
            _topic_image_generations[key] = generation
            task_id = create_task(
                "topic_image_save", f"保存话题图片 ({group_id}，{normalized})", group_id,
                params={"topic_id": str(normalized), "use_local_cache": True},
            )
            _topic_image_jobs[key] = task_id

            def run_topic_save() -> None:
                try:
                    run_image_backfill_task(
                        task_id, group_id, True, 0,
                        topic_id=normalized, generation=generation,
                    )
                finally:
                    with _topic_image_jobs_lock:
                        if _topic_image_jobs.get(key) == task_id:
                            _topic_image_jobs.pop(key, None)

            try:
                _spawn_task_worker(task_id, run_topic_save)
            except Exception:
                with _topic_image_jobs_lock:
                    if _topic_image_jobs.get(key) == task_id:
                        _topic_image_jobs.pop(key, None)
                raise
            status = _get_topic_image_status(group_id, normalized)
            status.update({"enabled": True, "saving": True, "task_id": task_id, "deduplicated": False})
            return status
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"保存话题图片失败: {exc}")


@app.post("/api/groups/{group_id}/images/backfill")
def backfill_image_blobs(group_id: str):
    """启动把群组历史图片补入数据库的后台任务。"""
    try:
        started = trigger_auto_image_backfill(group_id, label="手动", limit=0)
        if not started:
            raise HTTPException(status_code=409, detail="该群组已有图片入库任务在运行")
        return {"message": "图片入库任务已创建", "task_id": started}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"创建图片入库任务失败: {str(e)}")


@app.post("/api/groups/{group_id}/images/retry-skipped")
def retry_skipped_images(group_id: str):
    """清除“已跳过”标记并重新入库，用于手动重试历史判定不可恢复的图片。"""
    try:
        cleared = reset_image_skip_marks(group_id)
        started = trigger_auto_image_backfill(group_id, label="手动重试跳过", limit=0)
        if not started:
            raise HTTPException(status_code=409, detail="该群组已有图片入库任务在运行")
        return {
            "message": f"已重置 {cleared} 张图片的跳过标记，图片入库任务已创建",
            "cleared": cleared,
            "task_id": started,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"重试跳过图片失败: {str(e)}")


@app.get("/api/cache/images/info/{group_id}")
def get_image_cache_info(group_id: str):
    """获取指定群组的图片缓存统计信息"""
    try:
        cache_manager = get_image_cache_manager(group_id)
        return cache_manager.get_cache_info()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取缓存信息失败: {str(e)}")


@app.delete("/api/cache/images/{group_id}")
def clear_image_cache(group_id: str):
    """清空指定群组的图片缓存"""
    try:
        cache_manager = get_image_cache_manager(group_id)
        success, message = cache_manager.clear_cache()

        if success:
            return {"success": True, "message": message}
        else:
            raise HTTPException(status_code=500, detail=message)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"清空缓存失败: {str(e)}")


@app.get("/api/groups/{group_id}/images/{image_path:path}")
def get_local_image(group_id: str, image_path: str):
    """获取群组本地缓存的图片"""
    from pathlib import Path
    
    try:
        path_manager = get_db_path_manager()
        group_dir = path_manager.get_group_data_dir(group_id)
        images_dir = Path(group_dir) / "images"
        
        # 安全检查：确保路径在图片目录内（不能用字符串前缀，images_backup 会绕过）
        images_root = images_dir.resolve()
        image_file = (images_root / image_path).resolve()
        if image_file != images_root and images_root not in image_file.parents:
            raise HTTPException(status_code=403, detail="禁止访问该路径")
        
        if not image_file.exists():
            raise HTTPException(status_code=404, detail="图片不存在")
        
        # 获取 MIME 类型
        content_type = mimetypes.guess_type(str(image_file))[0] or 'application/octet-stream'
        
        # 读取并返回图片
        with open(image_file, 'rb') as f:
            content = f.read()
        
        return Response(content=content, media_type=content_type)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取图片失败: {str(e)}")


@app.get("/api/groups/{group_id}/videos/{video_path:path}")
def get_local_video(group_id: str, video_path: str):
    """获取群组本地缓存的视频（支持范围请求，用于视频流播放）"""
    from pathlib import Path
    from fastapi.responses import FileResponse
    
    try:
        path_manager = get_db_path_manager()
        group_dir = path_manager.get_group_dir(group_id)
        videos_dir = Path(group_dir) / "column_videos"
        
        # 安全检查：确保路径在视频目录内（不能用字符串前缀，column_videos_backup 会绕过）
        videos_root = videos_dir.resolve()
        video_file = (videos_root / video_path).resolve()
        if video_file != videos_root and videos_root not in video_file.parents:
            raise HTTPException(status_code=403, detail="禁止访问该路径")
        
        if not video_file.exists():
            raise HTTPException(status_code=404, detail="视频不存在")
        
        # 获取 MIME 类型
        content_type = mimetypes.guess_type(str(video_file))[0] or 'video/mp4'
        
        # 使用 FileResponse 支持范围请求（视频拖动进度条）
        return FileResponse(
            path=str(video_file),
            media_type=content_type,
            filename=video_file.name
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取视频失败: {str(e)}")


# 与 backend/crawl_pacing.py 共用同一份默认值，避免面板与实际节奏不一致
_DEFAULT_CRAWL_SETTINGS = dict(CRAWL_SETTING_DEFAULTS)

# 采集设置字段的中文名；取值范围统一取自 CRAWL_SETTING_LIMITS
_CRAWL_SETTING_LABELS = {
    "crawl_interval_min": "最小爬取间隔（秒）",
    "crawl_interval_max": "最大爬取间隔（秒）",
    "long_sleep_interval_min": "最小长休眠（秒）",
    "long_sleep_interval_max": "最大长休眠（秒）",
    "pages_per_batch": "每批页数",
    "light_sync_days": "轻量同步天数",
    "auto_save_images": "采集完成后自动入库图片（单次最多 300 张）",
}

# 后台刷新参数的中文名（报错文案用）
_RUNTIME_SETTING_LABELS = {
    "ui_pause_when_hidden": "窗口隐藏时暂停轮询",
    "ui_revision_active_interval": "活跃时指纹间隔（毫秒）",
    "ui_revision_idle_interval": "空闲时指纹间隔（毫秒）",
    "ui_tasks_active_interval": "活跃时任务列表间隔（毫秒）",
    "ui_tasks_idle_interval": "空闲时任务列表间隔（毫秒）",
    "groups_cache_ttl": "账号群列表缓存（秒）",
    "groups_failure_ttl": "账号群失败负缓存（秒）",
    "account_detect_ttl": "账号探测缓存（秒）",
    "account_detect_failure_ttl": "账号探测负缓存（秒）",
    "user_refresh_cooldown": "手动同步冷却（秒）",
    "share_request_gate": "探测与采集共用出网闸门",
    "gate_min_interval": "闸门最小间隔（秒）",
    "gate_wait_timeout": "闸门最长等待（秒）",
    "max_platform_tasks": "同时运行的后台出网任务数",
}


@app.get("/api/settings/crawl")
def get_crawl_settings():
    """获取话题爬取设置（从 config.toml 的 [crawl] 读取）"""
    try:
        config = load_config() or {}
        stored = config.get("crawl", {}) or {}
        return parse_crawl_settings(stored)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取爬取设置失败: {str(e)}")


@app.post("/api/settings/crawl")
def update_crawl_settings(settings: dict):
    """更新话题爬取设置并持久化到 config.toml 的 [crawl] 段"""
    try:
        payload = settings or {}
        values: Dict[str, Any] = {}
        for key, default in _DEFAULT_CRAWL_SETTINGS.items():
            raw_value = payload.get(key, default)
            if isinstance(default, bool):
                values[key] = parse_bool_setting(raw_value, default)
                continue
            try:
                values[key] = type(default)(raw_value)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail=f"{key} 不是有效数值")

        for key, (low, high) in CRAWL_SETTING_LIMITS.items():
            if not low <= values[key] <= high:
                raise HTTPException(
                    status_code=400,
                    detail=f"{_CRAWL_SETTING_LABELS[key]}需在 {low:g}~{high:g} 之间",
                )
        if values["crawl_interval_min"] >= values["crawl_interval_max"]:
            raise HTTPException(status_code=400, detail="最小爬取间隔必须小于最大爬取间隔")
        if values["long_sleep_interval_min"] >= values["long_sleep_interval_max"]:
            raise HTTPException(status_code=400, detail="最小长休眠时间必须小于最大长休眠时间")

        config_path = _get_writable_config_path()
        config_content = _read_config_text(config_path)
        for key, value in values.items():
            config_content = _upsert_toml_value(config_content, "crawl", key, value)
        with open(config_path, "w", encoding="utf-8") as f:
            f.write(config_content)

        return {"success": True, "message": "爬取设置已更新", "settings": values}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"更新爬取设置失败: {str(e)}")


@app.get("/api/settings/runtime")
def get_runtime_settings():
    """读取后台刷新与探测的时间参数（config.toml 的 [runtime]）。"""
    try:
        config = load_config() or {}
        stored = config.get("runtime", {}) or {}
        return parse_runtime_settings(stored)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取后台刷新设置失败: {str(e)}")


@app.get("/api/runtime/rate-limit")
def get_rate_limit_state():
    """账号级风控冷却快照：是否在冷却、剩余秒数、累计命中次数与来源。

    只读、不触发任何平台请求，供调试页/日志排查「为什么这段时间不发请求」。
    """
    return rate_limit_guard.state()


@app.post("/api/settings/runtime")
def update_runtime_settings(settings: dict):
    """更新后台刷新参数并持久化到 config.toml 的 [runtime] 段（保存后立即生效）。"""
    try:
        payload = settings or {}
        defaults = dict(RUNTIME_SETTING_DEFAULTS)
        values: Dict[str, Any] = {}
        for key, default in defaults.items():
            raw_value = payload.get(key, default)
            if isinstance(default, bool):
                values[key] = parse_bool_setting(raw_value, default)
                continue
            try:
                values[key] = type(default)(raw_value)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail=f"{key} 不是有效数值")

        for key, (low, high) in RUNTIME_SETTING_LIMITS.items():
            if not low <= values[key] <= high:
                raise HTTPException(
                    status_code=400,
                    detail=f"{_RUNTIME_SETTING_LABELS.get(key, key)}需在 {low:g}~{high:g} 之间",
                )
        if values["ui_revision_active_interval"] > values["ui_revision_idle_interval"]:
            raise HTTPException(status_code=400, detail="活跃时的指纹间隔不能大于空闲间隔")
        if values["ui_tasks_active_interval"] > values["ui_tasks_idle_interval"]:
            raise HTTPException(status_code=400, detail="活跃时的任务列表间隔不能大于空闲间隔")

        config_path = _get_writable_config_path()
        config_content = _read_config_text(config_path)
        for key, value in values.items():
            config_content = _upsert_toml_value(config_content, "runtime", key, value)
        with open(config_path, "w", encoding="utf-8") as f:
            f.write(config_content)

        # 进程内缓存立刻失效：保存完下一次请求就按新节奏跑，不需要重启
        invalidate_runtime_settings_cache()
        return {"success": True, "message": "后台刷新设置已更新", "settings": values}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"更新后台刷新设置失败: {str(e)}")


@app.get("/api/groups/{group_id}/columns/summary")
def get_group_columns_summary(group_id: str):
    """获取群组专栏摘要信息，检查是否存在专栏内容。

    改为同步 def：内部含同步网络请求与 get_cookie_for_group 的账号探测，
    若留在 async 里会阻塞整个事件循环（实测把本地查询从 65ms 拖到 8s+）。
    """
    try:
        path_manager = get_db_path_manager()
        columns_db_path = path_manager.get_columns_db_path(group_id)
        if os.path.exists(columns_db_path):
            db = ZSXQColumnsDatabase(columns_db_path)
            try:
                stats = db.get_stats(int(group_id))
                columns = db.get_columns(int(group_id))
                if stats.get("columns_count", 0) > 0 or stats.get("topics_count", 0) > 0:
                    return {
                        "has_columns": True,
                        "title": columns[0].get("name") if columns else "专栏",
                        "source": "local",
                    }
            finally:
                db.close()

        cached_summary = _page_cache_get(
            "columns", group_id, GROUP_COLUMNS_SUMMARY_CACHE_TTL_SECONDS
        )
        if cached_summary is not None:
            return dict(cached_summary, source="cache")

        # 账号级 1059 冷却中：不发请求，按「无专栏」回退（本地库已在上方优先命中）
        if rate_limit_guard.should_defer():
            return {
                "has_columns": False,
                "title": None,
                "error": "平台限流中，稍后自动重试",
            }

        # 自动匹配该群组所属账号，获取对应Cookie
        cookie = get_cookie_for_group(group_id)
        
        if not cookie:
            return {
                "has_columns": False,
                "title": None,
                "error": "未找到可用Cookie"
            }

        # Cookie 已确认失效：跳过必然 401 的上游请求，直接按「无专栏」回退
        if _cookie_is_known_invalid(cookie):
            return {
                "has_columns": False,
                "title": None,
                "error": "Cookie 已失效",
            }
        
        headers = build_stealth_headers(cookie)
        url = f"https://api.zsxq.com/v2/groups/{group_id}/columns/summary"

        response = requests.get(url, headers=headers, timeout=30)
        
        if response.status_code == 200:
            data = response.json()
            if data.get('succeeded'):
                resp_data = data.get('resp_data', {})
                rate_limit_guard.mark_success()
                summary = {
                    "has_columns": resp_data.get('has_columns', False),
                    "title": resp_data.get('title', None)
                }
                _page_cache_put("columns", group_id, summary)
                return dict(summary)
            else:
                if normalize_error_code(data.get('code')) == 1059:
                    _note_rate_limit("columns_summary")
                return {
                    "has_columns": False,
                    "title": None,
                    "error": data.get('error_message', 'API返回失败')
                }
        else:
            return {
                "has_columns": False,
                "title": None,
                "error": f"HTTP {response.status_code}"
            }
    except requests.RequestException as e:
        return {
            "has_columns": False,
            "title": None,
            "error": f"网络请求失败: {str(e)}"
        }
    except Exception as e:
        return {
            "has_columns": False,
            "title": None,
            "error": f"获取专栏信息失败: {str(e)}"
        }


@app.get("/api/groups/{group_id}/info")
def get_group_info(group_id: str):
    """获取群组信息（带本地回退，避免401/500导致前端报错）。

    改为同步 def：内部有账号探测与同步网络请求，留在 async 里会阻塞事件循环。
    """
    try:
        # 本地回退数据构造（不访问官方API）
        def build_fallback(source: str = "fallback", note: str = None) -> dict:
            files_count = 0
            try:
                file_db = _open_local_files_db(group_id)
                try:
                    file_db.cursor.execute("SELECT COUNT(*) FROM files")
                    row = file_db.cursor.fetchone()
                    files_count = (row[0] or 0) if row else 0
                finally:
                    file_db.close()
            except Exception:
                files_count = 0

            try:
                gid = int(group_id)
            except Exception:
                gid = group_id

            result = {
                "group_id": gid,
                "name": f"群组 {group_id}",
                "description": "",
                "statistics": {"files": {"count": files_count}},
                "background_url": None,
                "account": get_account_summary_for_group_auto(group_id),
                "source": source,
            }
            if note:
                result["note"] = note
            return result

        # 5 分钟内的群详情直接用缓存，避免每次进群都打一次平台接口
        cached_info = _page_cache_get("group_info", group_id, GROUP_INFO_CACHE_TTL_SECONDS)
        if cached_info is not None:
            return dict(cached_info, source="cache")

        # 账号级 1059 冷却中：不发请求，直接本地回退
        if rate_limit_guard.should_defer():
            return build_fallback(note="rate_limited")

        # 自动匹配该群组所属账号，获取对应Cookie
        cookie = get_cookie_for_group(group_id)

        # 若没有可用 Cookie，直接返回本地回退，避免抛 400/500
        if not cookie:
            return build_fallback(note="no_cookie")

        # Cookie 已确认失效：跳过必然 401 的上游请求
        if _cookie_is_known_invalid(cookie):
            return build_fallback(note="cookie_invalid")

        # 调用官方接口
        url = f"https://api.zsxq.com/v2/groups/{group_id}"
        headers = {
            'Cookie': cookie,
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
        }

        response = requests.get(url, headers=headers, timeout=30)

        if response.status_code == 200:
            data = response.json()
            if data.get('succeeded'):
                group_data = data.get('resp_data', {}).get('group', {})
                rate_limit_guard.mark_success()
                info = {
                    "group_id": group_data.get('group_id'),
                    "name": group_data.get('name'),
                    "description": group_data.get('description'),
                    "statistics": group_data.get('statistics', {}),
                    "background_url": group_data.get('background_url'),
                    "account": get_account_summary_for_group_auto(group_id),
                    "source": "remote"
                }
                _page_cache_put("group_info", group_id, info)
                return dict(info)
            # 官方返回非 succeeded，也走回退
            if normalize_error_code(data.get('code')) == 1059:
                _note_rate_limit("group_info")
            return build_fallback(note="remote_response_failed")
        else:
            # 授权失败/权限不足 → 使用本地回退（200返回，减少前端告警）
            if response.status_code in (401, 403):
                return build_fallback(note=f"remote_api_{response.status_code}")
            # 其他状态码也回退
            return build_fallback(note=f"remote_api_{response.status_code}")

    except Exception:
        # 任何异常都回退为本地信息，避免 500
        return build_fallback(note="exception_fallback")

@app.get("/api/groups/{group_id}/topics")
def get_group_topics(group_id: int, page: int = 1, per_page: int = 20, search: Optional[str] = None):
    """获取指定群组的话题列表"""
    db = None
    try:
        db = _open_local_topics_db(str(group_id), readonly=True)
        cursor = db.cursor

        # 🧪 调试：打印当前使用的数据库路径
        try:
            db_path = getattr(db, "db_path", None)
            print(f"[DEBUG get_group_topics] group_id={group_id}, db_path={db_path}, page={page}, per_page={per_page}")
        except Exception as e:
            print(f"[DEBUG get_group_topics] failed to print db_path: {e}")

        offset = (page - 1) * per_page

        # 构建查询SQL - 包含所有内容类型
        if search:
            query = """
                SELECT
                    t.topic_id, t.title, t.create_time, t.likes_count, t.comments_count,
                    t.reading_count, t.type, t.digested, t.sticky,
                    q.text as question_text,
                    a.text as answer_text,
                    tk.text as talk_text,
                    u.user_id, u.name, u.avatar_url, t.imported_at
                FROM topics t
                LEFT JOIN questions q ON t.topic_id = q.topic_id
                LEFT JOIN answers a ON t.topic_id = a.topic_id
                LEFT JOIN talks tk ON t.topic_id = tk.topic_id
                LEFT JOIN users u ON tk.owner_user_id = u.user_id
                WHERE t.group_id = ? AND (t.title LIKE ? OR q.text LIKE ? OR tk.text LIKE ?)
                ORDER BY t.create_time DESC
                LIMIT ? OFFSET ?
            """
            params = (group_id, f"%{search}%", f"%{search}%", f"%{search}%", per_page, offset)
        else:
            query = """
                SELECT
                    t.topic_id, t.title, t.create_time, t.likes_count, t.comments_count,
                    t.reading_count, t.type, t.digested, t.sticky,
                    q.text as question_text,
                    a.text as answer_text,
                    tk.text as talk_text,
                    u.user_id, u.name, u.avatar_url, t.imported_at
                FROM topics t
                LEFT JOIN questions q ON t.topic_id = q.topic_id
                LEFT JOIN answers a ON t.topic_id = a.topic_id
                LEFT JOIN talks tk ON t.topic_id = tk.topic_id
                LEFT JOIN users u ON tk.owner_user_id = u.user_id
                WHERE t.group_id = ?
                ORDER BY t.create_time DESC
                LIMIT ? OFFSET ?
            """
            params = (group_id, per_page, offset)

        cursor.execute(query, params)
        topics = cursor.fetchall()

        # 🧪 调试：打印前若干条话题的 topic_id 和标题
        try:
            debug_rows = topics[:10]
            debug_list = [(row[0], row[1]) for row in debug_rows]
            print(f"[DEBUG get_group_topics] first topics from DB (topic_id, title): {debug_list}")

            # 特别打印"Offer选择"这条（如果存在）
            for row in debug_rows:
                title = row[1] or ""
                if isinstance(title, str) and title.startswith("Offer选择"):
                    print(f"[DEBUG get_group_topics] Offer topic row from DB: topic_id={row[0]}, title={title}")
        except Exception as e:
            print(f"[DEBUG get_group_topics] failed to debug topics: {e}")

        # 获取总数（与列表查询使用相同的 JOIN 和过滤条件，避免页码/总数不一致）
        if search:
            cursor.execute("""
                SELECT COUNT(*)
                FROM topics t
                LEFT JOIN questions q ON t.topic_id = q.topic_id
                LEFT JOIN answers a ON t.topic_id = a.topic_id
                LEFT JOIN talks tk ON t.topic_id = tk.topic_id
                WHERE t.group_id = ? AND (t.title LIKE ? OR q.text LIKE ? OR tk.text LIKE ?)
            """, (group_id, f"%{search}%", f"%{search}%", f"%{search}%"))
        else:
            cursor.execute("SELECT COUNT(*) FROM topics WHERE group_id = ?", (group_id,))
        total = cursor.fetchone()[0]

        # 处理话题数据
        topics_list = []
        image_status_map = {}
        if image_blob_module.has_table(db.conn, "images"):
            image_status_map = image_blob_module.get_topic_image_status_map(
                db.conn, [int(row[0]) for row in topics if row[0] is not None]
            )
        with _topic_image_jobs_lock:
            active_topic_jobs = {
                topic_id: task_id for (job_group, topic_id), task_id in _topic_image_jobs.items()
                if job_group == str(group_id)
                and (current_tasks.get(task_id) or {}).get("status") in {"pending", "running", "paused", "stopping"}
            }
        for topic in topics:
            # 注意：topic_id 可能超过 JavaScript 的安全整数范围（2^53-1），
            # 如果以数字形式传递到前端会发生精度丢失（例如 82811852151825212 变成 82811852151825220）。
            # 因此这里统一将 topic_id 序列化为字符串，前端也应按字符串处理。
            topic_data = {
                "topic_id": str(topic[0]) if topic[0] is not None else None,
                "title": topic[1],
                "create_time": topic[2],
                "likes_count": topic[3],
                "comments_count": topic[4],
                "reading_count": topic[5],
                "type": topic[6],
                "digested": bool(topic[7]) if topic[7] is not None else False,
                "sticky": bool(topic[8]) if topic[8] is not None else False,
                "imported_at": topic[15] if len(topic) > 15 else None  # 获取时间
            }
            image_counts = image_status_map.get(int(topic[0]), {"total": 0, "local": 0, "network": 0})
            saving = int(topic[0]) in active_topic_jobs
            topic_data.update({
                "image_total": image_counts["total"],
                "image_local_count": image_counts["local"],
                "image_network_count": image_counts["network"],
                "image_save_enabled": bool(image_counts["local"] or saving),
                "image_save_partial": bool(image_counts["local"] and image_counts["network"]),
                "image_save_saving": saving,
                "image_save_task_id": active_topic_jobs.get(int(topic[0])),
            })

            # 添加内容文本
            if topic[6] == 'q&a':
                # 问答类型话题
                topic_data['question_text'] = topic[9] if topic[9] else ''
                topic_data['answer_text'] = topic[10] if topic[10] else ''
            else:
                # 其他类型话题（talk、article等）
                topic_data['talk_text'] = topic[11] if topic[11] else ''
                if topic[12]:  # 有作者信息
                    topic_data['author'] = {
                        'user_id': topic[12],
                        'name': topic[13],
                        'avatar_url': topic[14]
                    }

            topics_list.append(topic_data)

        # 标记收藏状态（本地 ∪ 平台收藏合集）
        try:
            local_favorite_ids = db.get_local_favorite_ids()
            platform_favorite_ids = db.get_platform_favorite_ids()
        except Exception:
            local_favorite_ids = set()
            platform_favorite_ids = set()
        for item in topics_list:
            try:
                topic_id_int = int(item['topic_id'])
            except (TypeError, ValueError):
                topic_id_int = None
            is_local = topic_id_int in local_favorite_ids
            is_platform = topic_id_int in platform_favorite_ids
            item['is_local_favorite'] = is_local
            item['is_platform_favorite'] = is_platform
            item['favorite_source'] = (
                'local+platform' if (is_local and is_platform)
                else 'platform' if is_platform
                else 'local' if is_local
                else None
            )

        return {
            "topics": topics_list,
            "pagination": {
                "page": page,
                "per_page": per_page,
                "total": total,
                "pages": (total + per_page - 1) // per_page
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取群组话题失败: {str(e)}")
    finally:
        if db:
            db.close()

@app.get("/api/groups/{group_id}/digests")
def get_group_digests(group_id: str, page: int = 1, per_page: int = 20):
    """读取本群已入库的「精华主题」列表。

    精华由平台标记（``topics?scope=digests`` 的 ``digested=true``），
    这里只查本地库，不触发任何网络请求。
    """
    try:
        page, per_page = validate_pagination(page, per_page)
        db = _open_local_topics_db(group_id, readonly=True)
        try:
            result = db.get_digest_topics(group_id, page, per_page)
            total_digests = db.count_digest_topics(group_id)
        finally:
            db.close()
        return {
            "topics": result["topics"],
            "pagination": result["pagination"],
            "digest_count": total_digests,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取精华主题失败: {str(e)}")


@app.post("/api/groups/{group_id}/digests/fetch")
def fetch_group_digests(group_id: str, request: DigestFetchRequest):
    """采集本群的精华主题（后台任务）。

    走官方 ``scope=digests`` 逐页拉取，按 ``end_time`` 向前翻页；
    话题按常规链路入库（digested=true 随之落库），并复用图片入库与话题详情补抓。
    """
    try:
        task_id = create_task(
            "digest_fetch",
            f"采集精华主题 (群组: {group_id})",
            group_id,
            params=request.model_dump(),
        )

        def run_digest_task(task_id: str, group_id: str, settings: DigestFetchRequest) -> None:
            try:
                update_task(task_id, "running", "开始采集精华主题...")
                add_task_log(task_id, f"⭐ 开始采集群组 {group_id} 的精华主题")

                cookie = get_cookie_for_group(group_id)
                if not cookie:
                    update_task(task_id, "failed", "未找到可用 Cookie，请先配置账号")
                    add_task_log(task_id, "❌ 未找到可用 Cookie，请先配置账号")
                    return

                path_manager = get_db_path_manager()
                crawler = ZSXQInteractiveCrawler(
                    cookie, group_id, path_manager.get_topics_db_path(group_id),
                    lambda message: add_task_log(task_id, message),
                )
                crawler.stop_check_func = lambda: is_task_stopped(task_id)
                crawler.set_custom_intervals(
                    crawl_interval_min=settings.crawlIntervalMin,
                    crawl_interval_max=settings.crawlIntervalMax,
                    long_sleep_interval_min=settings.longSleepIntervalMin,
                    long_sleep_interval_max=settings.longSleepIntervalMax,
                )

                headers = crawler.get_stealth_headers()
                base_url = f"https://api.zsxq.com/v2/groups/{group_id}/topics"
                page_size = 20
                end_time = ""
                total_new = 0
                total_updated = 0
                total_skipped = 0
                pages = 0
                # 精华总数通常远小于全量话题；这里用「本页少于 page_size」作为结束条件，
                # 并额外限制最大翻页数，避免平台异常时无限循环。
                max_pages = 200
                # 平台对 scope=digests 会间歇性返回 code 1059（实测同一请求重试即成功），
                # 因此按页面退避重试，而不是一遇风控就整轮放弃。
                max_page_retries = 5
                while pages < max_pages:
                    if is_task_stopped(task_id):
                        add_task_log(task_id, "🛑 任务已被用户停止")
                        return

                    url = f"{base_url}?scope=digests&count={page_size}"
                    if end_time:
                        url += f"&end_time={requests.utils.quote(end_time, safe='')}"

                    payload = None
                    for attempt in range(max_page_retries):
                        if is_task_stopped(task_id):
                            add_task_log(task_id, "🛑 任务已被用户停止")
                            return
                        try:
                            response = requests.get(url, headers=headers, timeout=30)
                            payload = response.json()
                        except Exception as exc:
                            add_task_log(
                                task_id,
                                f"⚠️ 获取精华主题异常（第 {pages + 1} 页，"
                                f"第 {attempt + 1}/{max_page_retries} 次）: {exc}",
                            )
                            payload = None
                        else:
                            if payload.get("succeeded"):
                                break
                            code = payload.get("code")
                            detail_text = payload.get("info") or payload.get("error") or "未知错误"
                            if code != 1059:
                                add_task_log(
                                    task_id,
                                    f"⚠️ 获取精华主题失败（code={code}）: {detail_text}",
                                )
                                break
                            add_task_log(
                                task_id,
                                f"⚠️ 平台风控拦截（code 1059），"
                                f"等待后重试（第 {attempt + 1}/{max_page_retries} 次）",
                            )
                        if attempt < max_page_retries - 1:
                            if not _interruptible_sleep(task_id, 15 + attempt * 15):
                                add_task_log(task_id, "🛑 精华主题采集已停止")
                                return
                    else:
                        add_task_log(
                            task_id,
                            f"⚠️ 第 {pages + 1} 页连续 {max_page_retries} 次被风控拦截，停止翻页",
                        )
                        break

                    if not payload:
                        break
                    if not payload.get("succeeded"):
                        # 非 1059 的业务失败：已记录日志，结束本轮
                        break

                    topics = (payload.get("resp_data") or {}).get("topics") or []
                    if not topics:
                        break
                    pages += 1

                    stats = crawler.store_batch_data(
                        {
                            "succeeded": True,
                            "resp_data": {
                                "topics": topics,
                                # 传空 user_specific，store_batch_data 只读 topics
                                "user_specific": {},
                            },
                        },
                        light_sync=False,
                    )
                    total_new += stats.get("new_topics", 0)
                    total_updated += stats.get("updated_topics", 0)
                    total_skipped += stats.get("skipped_topics", 0)
                    add_task_log(
                        task_id,
                        f"⭐ 第 {pages} 页：新增 {stats.get('new_topics', 0)}，"
                        f"更新 {stats.get('updated_topics', 0)}，本页共 {len(topics)} 条",
                    )

                    # 本页不足一页即认为已到末尾；满载时才需要再请求下一页
                    if len(topics) < page_size:
                        break
                    end_time = topics[-1].get("create_time") or ""
                    if not end_time:
                        break
                    crawler.smart_delay()
                    if is_task_stopped(task_id):
                        add_task_log(task_id, "🛑 精华主题采集已停止")
                        return

                if is_task_stopped(task_id):
                    return

                message = f"精华主题采集完成：新增 {total_new}，更新 {total_updated}，共 {pages} 页"
                add_task_log(task_id, f"✅ {message}")
                trigger_crawl_image_backfill(group_id, source_task_id=task_id)
                update_task(task_id, "completed", message, {
                    "new_topics": total_new,
                    "updated_topics": total_updated,
                    "skipped_topics": total_skipped,
                    "pages": pages,
                })
            except Exception as e:
                if not is_task_stopped(task_id):
                    add_task_log(task_id, f"❌ 采集精华主题失败: {str(e)}")
                    update_task(task_id, "failed", f"采集精华主题失败: {str(e)}")

        if not _spawn_background_task(
            asyncio.to_thread(run_digest_task, task_id, group_id, request), task_id=task_id
        ):
            raise HTTPException(status_code=503, detail="服务正在关闭，精华采集任务未启动")

        return {"success": True, "task_id": task_id, "message": "精华主题采集任务已启动"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"启动精华主题采集失败: {str(e)}")


@app.get("/api/groups/{group_id}/stats")
def get_group_stats(group_id: int):
    """获取指定群组的统计信息"""
    try:
        db = _open_local_topics_db(str(group_id), readonly=True)
        cursor = db.cursor

        try:
            # 获取话题统计
            cursor.execute("SELECT COUNT(*) FROM topics WHERE group_id = ?", (group_id,))
            topics_count = cursor.fetchone()[0]

            # 获取用户统计 - 从talks表获取，因为topics表没有user_id字段
            cursor.execute("""
                SELECT COUNT(DISTINCT t.owner_user_id)
                FROM talks t
                JOIN topics tp ON t.topic_id = tp.topic_id
                WHERE tp.group_id = ?
            """, (group_id,))
            users_count = cursor.fetchone()[0]

            # 获取最新话题时间
            cursor.execute("SELECT MAX(create_time) FROM topics WHERE group_id = ?", (group_id,))
            latest_topic_time = cursor.fetchone()[0]

            # 获取最早话题时间
            cursor.execute("SELECT MIN(create_time) FROM topics WHERE group_id = ?", (group_id,))
            earliest_topic_time = cursor.fetchone()[0]

            # 获取总点赞数
            cursor.execute("SELECT SUM(likes_count) FROM topics WHERE group_id = ?", (group_id,))
            total_likes = cursor.fetchone()[0] or 0

            # 获取总评论数
            cursor.execute("SELECT SUM(comments_count) FROM topics WHERE group_id = ?", (group_id,))
            total_comments = cursor.fetchone()[0] or 0

            # 获取总阅读数
            cursor.execute("SELECT SUM(reading_count) FROM topics WHERE group_id = ?", (group_id,))
            total_readings = cursor.fetchone()[0] or 0

            # 本地已入库的精华话题数量（列表角标与空态判断用）
            digest_count = db.count_digest_topics(group_id)

            return {
                "group_id": group_id,
                "topics_count": topics_count,
                "digest_count": digest_count,
                "users_count": users_count,
                "latest_topic_time": latest_topic_time,
                "earliest_topic_time": earliest_topic_time,
                "total_likes": total_likes,
                "total_comments": total_comments,
                "total_readings": total_readings
            }
        finally:
            db.close()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取群组统计失败: {str(e)}")

@app.get("/api/groups/{group_id}/gap-candidates")
def get_group_gap_candidates(
    group_id: int,
    min_gap_hours: float = 72.0,
    max_gaps: int = 5,
    padding_hours: float = 12.0,
):
    """分析本地话题时间轴中的可疑断层，返回建议补全区间。"""
    db = None
    try:
        db = _open_local_topics_db(str(group_id), readonly=True)
        stats = db.get_timestamp_range_info()
        gaps = db.get_gap_candidates(
            max_gaps=max_gaps,
            min_gap_hours=min_gap_hours,
            padding_hours=padding_hours,
        )
        return {
            "group_id": group_id,
            "has_data": bool(stats.get("has_data")),
            "total_topics": int(stats.get("total_topics") or 0),
            "newest_timestamp": stats.get("newest_timestamp"),
            "oldest_timestamp": stats.get("oldest_timestamp"),
            "min_gap_hours": min_gap_hours,
            "max_gaps": max_gaps,
            "padding_hours": padding_hours,
            "gaps": gaps,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"分析群组断层失败: {str(e)}")
    finally:
        if db:
            db.close()

@app.get("/api/groups/{group_id}/database-info")
def get_group_database_info(group_id: int):
    """获取指定群组的数据库信息"""
    try:
        path_manager = get_db_path_manager()
        db_info = path_manager.get_database_info(str(group_id))

        return {
            "group_id": group_id,
            "database_info": db_info
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取数据库信息失败: {str(e)}")

@app.delete("/api/groups/{group_id}/topics")
def delete_group_topics(group_id: int):
    """删除指定群组的所有话题数据"""
    crawler = None
    try:
        # 使用指定群组的爬虫实例
        crawler = get_crawler_for_group(str(group_id))

        # 获取删除前的统计信息
        crawler.db.cursor.execute('SELECT COUNT(*) FROM topics WHERE group_id = ?', (group_id,))
        topics_count = crawler.db.cursor.fetchone()[0]

        if topics_count == 0:
            return {
                "message": "该群组没有话题数据",
                "deleted_count": 0
            }

        # 删除相关数据（按照外键依赖顺序）
        tables_to_clean = [
            ('user_liked_emojis', 'topic_id'),
            ('like_emojis', 'topic_id'),
            ('likes', 'topic_id'),
            ('images', 'topic_id'),
            ('comments', 'topic_id'),
            ('answers', 'topic_id'),
            ('questions', 'topic_id'),
            ('articles', 'topic_id'),
            ('talks', 'topic_id'),
            ('topic_files', 'topic_id'),  # 添加话题文件表
            ('topic_tags', 'topic_id'),   # 添加话题标签关联表
            ('topics', 'group_id')
        ]

        deleted_counts = {}

        for table, id_column in tables_to_clean:
            if id_column == 'group_id':
                # 直接按group_id删除
                crawler.db.cursor.execute(f'DELETE FROM {table} WHERE {id_column} = ?', (group_id,))
            else:
                # 按topic_id删除，需要先找到该群组的所有topic_id
                crawler.db.cursor.execute(f'''
                    DELETE FROM {table}
                    WHERE {id_column} IN (
                        SELECT topic_id FROM topics WHERE group_id = ?
                    )
                ''', (group_id,))

            deleted_counts[table] = crawler.db.cursor.rowcount

        # 提交事务
        crawler.db.conn.commit()

        return {
            "message": f"成功删除群组 {group_id} 的所有话题数据",
            "deleted_topics_count": topics_count,
            "deleted_details": deleted_counts
        }

    except Exception as e:
        # 回滚事务（crawler 初始化失败时不能访问其数据库）
        if crawler is not None and getattr(crawler, "db", None):
            try:
                crawler.db.conn.rollback()
            except Exception:
                pass
        raise HTTPException(status_code=500, detail=f"删除话题数据失败: {str(e)}")

@app.get("/api/task-logs/history")
def get_task_log_history():
    """列出所有有日志的任务（含历史任务），按创建时间倒序，供查看历史日志。"""
    items = []
    for task_id, logs in task_logs.items():
        if not logs:
            continue
        # 重启后 current_tasks 为空，使用从磁盘恢复的元数据
        task = current_tasks.get(task_id) or task_log_metadata.get(task_id) or {}
        items.append({
            "task_id": task_id,
            "type": task.get("type"),
            "message": task.get("message"),
            "status": task.get("status"),
            "group_id": task.get("group_id"),
            "group_ids": task.get("group_ids"),
            "created_at": task.get("created_at"),
            "started_at": task.get("started_at"),
            "log_count": len(logs),
            "has_params": bool(task.get("params")) or get_task_params(task_id) is not None,
        })
    items.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
    return {"tasks": items}


@app.delete("/api/task-logs/history")
def clear_task_log_history():
    """清除历史任务日志：只清除已完成/失败/停止任务的日志，保留运行中/等待中任务的日志。"""
    with task_state_lock:
        removable = [
            task_id for task_id, logs in task_logs.items()
            if (current_tasks.get(task_id, {}).get("status") in
                ("completed", "failed", "cancelled"))
            or task_id not in current_tasks
        ]
        cleared_tasks = len(removable)
        cleared_logs = 0
        for task_id in removable:
            cleared_logs += len(task_logs.get(task_id, []))
            task_logs.pop(task_id, None)
            task_log_metadata.pop(task_id, None)
            task_log_offsets.pop(task_id, None)
            task_log_sequences.pop(task_id, None)
            # 同时清理关联的停止标志/暂停事件，避免内存泄漏
            task_stop_flags.pop(task_id, None)
            task_pause_events.pop(task_id, None)
    # 参数记录一并清掉，避免 task_params 表里留下无法对应日志的孤儿行
    if removable:
        try:
            delete_task_params(removable)
        except Exception as exc:
            log_warning(f"清理任务参数失败: {exc}")
    return {"cleared_tasks": cleared_tasks, "cleared_logs": cleared_logs}


@app.get("/api/tasks/{task_id}/logs")
def get_task_logs(task_id: str):
    """获取任务日志（含历史任务；内存中无记录时按磁盘日志兜底）"""
    logs = task_logs.get(task_id)
    if not logs:
        entries = read_task_log_file(task_id)
        if not entries:
            raise HTTPException(status_code=404, detail="任务不存在或无日志")
        logs = []
        for entry in entries:
            ts = entry.get("timestamp", "")
            short_ts = ts[11:19] if len(ts) >= 19 else ""
            logs.append(f"[{short_ts}] {entry['message']}" if short_ts else entry["message"])

    return {
        "task_id": task_id,
        "logs": logs
    }

@app.get("/api/tasks/{task_id}/stream")
async def stream_task_logs(task_id: str, request: Request):
    """SSE 增量日志；使用单调事件 ID 支持 Last-Event-ID 重连去重。"""
    terminal_statuses = {"completed", "failed", "cancelled"}

    async def event_stream():
        connection = object()
        sse_connections.setdefault(task_id, []).append(connection)
        try:
            try:
                last_event_id = int(request.headers.get("Last-Event-ID", "0"))
            except (TypeError, ValueError):
                last_event_id = 0
            last_event_id = max(0, last_event_id)

            with task_state_lock:
                logs, offset = _log_absolute_range(task_id)
                task = dict(current_tasks.get(task_id) or {})
            # 客户端曾经看过的日志可能已被内存窗口裁掉，从这里能取到的第一条开始续传
            for sequence in range(max(last_event_id, offset) + 1, offset + len(logs) + 1):
                payload = {"type": "log", "message": logs[sequence - offset - 1], "id": sequence}
                yield f"id: {sequence}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
            last_event_id = max(last_event_id, offset + len(logs))

            if task:
                payload = {"type": "status", "status": task.get("status"), "message": task.get("message", "")}
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
            elif not logs:
                yield "data: {\"type\":\"status\",\"status\":\"unknown\",\"message\":\"任务不存在\"}\n\n"

            while task:
                await asyncio.sleep(0.5)
                with task_state_lock:
                    logs, offset = _log_absolute_range(task_id)
                    task = dict(current_tasks.get(task_id) or {})
                for sequence in range(max(last_event_id, offset) + 1, offset + len(logs) + 1):
                    payload = {"type": "log", "message": logs[sequence - offset - 1], "id": sequence}
                    yield f"id: {sequence}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                last_event_id = max(last_event_id, offset + len(logs))

                if not task:
                    break
                payload = {"type": "status", "status": task.get("status"), "message": task.get("message", "")}
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                if task.get("status") in terminal_statuses:
                    # 终态日志可能在线程收尾时追加，短暂排空后再关闭。
                    await asyncio.sleep(0.1)
                    with task_state_lock:
                        final_logs, final_offset = _log_absolute_range(task_id)
                    for sequence in range(max(last_event_id, final_offset) + 1, final_offset + len(final_logs) + 1):
                        payload = {"type": "log", "message": final_logs[sequence - final_offset - 1], "id": sequence}
                        yield f"id: {sequence}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    break
                yield "data: {\"type\":\"heartbeat\"}\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            connections = sse_connections.get(task_id)
            if connections is not None:
                if connection in connections:
                    connections.remove(connection)
                if not connections:
                    sse_connections.pop(task_id, None)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )

# 兼容旧前端地址；与 /api/proxy-image 共用域名白名单、DNS 校验和缓存实现。
@app.get("/api/proxy/image")
async def proxy_image_legacy(url: str, group_id: str = None):
    return await proxy_image(url, group_id)

# 设置相关API路由
@app.get("/api/settings/crawler")
def get_crawler_settings():
    """获取爬虫设置"""
    try:
        crawler = get_crawler_safe()
        if not crawler:
            return {
                "min_delay": 2.0,
                "max_delay": 5.0,
                "long_delay_interval": 15,
                "timestamp_offset_ms": 1,
                "debug_mode": False
            }

        return {
            "min_delay": crawler.min_delay,
            "max_delay": crawler.max_delay,
            "long_delay_interval": crawler.long_delay_interval,
            "timestamp_offset_ms": crawler.timestamp_offset_ms,
            "debug_mode": crawler.debug_mode
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取爬虫设置失败: {str(e)}")

class CrawlerSettingsRequest(BaseModel):
    min_delay: float = Field(default=2.0, ge=0.5, le=10.0)
    max_delay: float = Field(default=5.0, ge=1.0, le=20.0)
    long_delay_interval: int = Field(default=15, ge=5, le=100)
    timestamp_offset_ms: int = Field(default=1, ge=0, le=1000)
    debug_mode: bool = Field(default=False)

@app.post("/api/settings/crawler")
def update_crawler_settings(request: CrawlerSettingsRequest):
    """更新爬虫设置"""
    try:
        crawler = get_crawler_safe()
        if not crawler:
            raise HTTPException(status_code=404, detail="爬虫未初始化")

        # 验证设置
        if request.min_delay >= request.max_delay:
            raise HTTPException(status_code=400, detail="最小延迟必须小于最大延迟")

        # 更新设置
        crawler.min_delay = request.min_delay
        crawler.max_delay = request.max_delay
        crawler.long_delay_interval = request.long_delay_interval
        crawler.timestamp_offset_ms = request.timestamp_offset_ms
        crawler.debug_mode = request.debug_mode

        return {
            "message": "爬虫设置已更新",
            "settings": {
                "min_delay": crawler.min_delay,
                "max_delay": crawler.max_delay,
                "long_delay_interval": crawler.long_delay_interval,
                "timestamp_offset_ms": crawler.timestamp_offset_ms,
                "debug_mode": crawler.debug_mode
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"更新爬虫设置失败: {str(e)}")

class DownloaderSettingsRequest(BaseModel):
    """下载节奏设置。

    字段名保留旧名以兼容前端，但语义与 `config.toml [crawl]` 一一对应：
    - `download_interval_min/max` ↔ `download_interval_min/max`
    - `long_delay_min/max`         ↔ `long_sleep_interval_min/max`
    - `long_delay_interval`        ↔ `download_files_per_batch`

    保存后写入 config.toml，重启不丢，且对后台下载任务真正生效。
    """
    download_interval_min: float = Field(default=15.0, ge=1.0, le=300.0)
    download_interval_max: float = Field(default=30.0, ge=1.0, le=600.0)
    long_delay_interval: int = Field(default=10, ge=1, le=100)
    long_delay_min: float = Field(default=180.0, ge=10.0, le=3600.0)
    long_delay_max: float = Field(default=300.0, ge=10.0, le=3600.0)


def _download_settings_from_config() -> Dict[str, Any]:
    """从 config.toml [crawl] 读下载节奏，并映射成设置面板的字段名。"""
    settings = load_crawl_settings(load_config)
    return {
        "download_interval_min": settings["download_interval_min"],
        "download_interval_max": settings["download_interval_max"],
        "long_delay_interval": settings["download_files_per_batch"],
        "long_delay_min": settings["long_sleep_interval_min"],
        "long_delay_max": settings["long_sleep_interval_max"],
    }


def _crawl_section_values() -> Dict[str, Any]:
    """读取 [crawl] 原始值（仅返回本次允许写入的键）。"""
    config = load_config() or {}
    stored = config.get("crawl", {}) or {}
    return {key: stored.get(key, CRAWL_SETTING_DEFAULTS[key]) for key in _DEFAULT_CRAWL_SETTINGS}


@app.get("/api/settings/downloader")
def get_downloader_settings():
    """获取文件下载器设置（以 config.toml [crawl] 为准）。"""
    try:
        return _download_settings_from_config()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取下载器设置失败: {str(e)}")


@app.post("/api/settings/downloader")
def update_downloader_settings(request: DownloaderSettingsRequest):
    """更新文件下载器设置并持久化到 config.toml 的 [crawl] 段。"""
    try:
        if request.download_interval_min >= request.download_interval_max:
            raise HTTPException(status_code=400, detail="最小下载间隔必须小于最大下载间隔")
        if request.long_delay_min >= request.long_delay_max:
            raise HTTPException(status_code=400, detail="最小长休眠时间必须小于最大长休眠时间")

        values = dict(_crawl_section_values())
        values["download_interval_min"] = float(request.download_interval_min)
        values["download_interval_max"] = float(request.download_interval_max)
        values["download_files_per_batch"] = int(request.long_delay_interval)
        values["long_sleep_interval_min"] = float(request.long_delay_min)
        values["long_sleep_interval_max"] = float(request.long_delay_max)

        # 区间交叉校验（与 /api/settings/crawl 同一套规则）
        if values["long_sleep_interval_min"] >= values["long_sleep_interval_max"]:
            raise HTTPException(status_code=400, detail="最小长休眠时间必须小于最大长休眠时间")

        normalized = parse_crawl_settings(values)

        config_path = _get_writable_config_path()
        config_content = _read_config_text(config_path)
        for key in _DEFAULT_CRAWL_SETTINGS:
            config_content = _upsert_toml_value(config_content, "crawl", key, normalized[key])
        with open(config_path, "w", encoding="utf-8") as f:
            f.write(config_content)

        # 同步到常驻下载器实例（若已初始化），让交互式路径也看到新值
        crawler = get_crawler_safe()
        if crawler:
            try:
                downloader = crawler.get_file_downloader()
                downloader.download_interval_min = normalized["download_interval_min"]
                downloader.download_interval_max = normalized["download_interval_max"]
                downloader.long_delay_interval = normalized["download_files_per_batch"]
                downloader.files_per_batch = normalized["download_files_per_batch"]
                downloader.long_sleep_interval_min = normalized["long_sleep_interval_min"]
                downloader.long_sleep_interval_max = normalized["long_sleep_interval_max"]
            except Exception as exc:
                log_warning(f"同步下载器实例设置失败: {exc}")

        return {
            "message": "下载器设置已更新并保存到 config.toml",
            "settings": {
                "download_interval_min": normalized["download_interval_min"],
                "download_interval_max": normalized["download_interval_max"],
                "long_delay_interval": normalized["download_files_per_batch"],
                "long_delay_min": normalized["long_sleep_interval_min"],
                "long_delay_max": normalized["long_sleep_interval_max"],
            },
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"更新下载器设置失败: {str(e)}")

# =========================
# 自动账号匹配缓存与辅助函数
# =========================
ACCOUNT_DETECT_TTL_SECONDS = int(RUNTIME_SETTING_DEFAULTS["account_detect_ttl"])
# 失败（如 Cookie 失效 / 网络故障）时的短 TTL：避免每个页面请求都重跑一次
# 数秒级网络探测，同时又能较快恢复（重新登录后最多等这么久）。
ACCOUNT_DETECT_FAILURE_TTL_SECONDS = int(RUNTIME_SETTING_DEFAULTS["account_detect_failure_ttl"])
_account_detect_cache: Dict[str, Any] = {
    "built_at": 0,
    "group_to_account": {},
    "cookie_by_account": {},
    "invalid_accounts": set(),
    # 本轮探测里确实成功拿到群列表的账号 Cookie：config.toml 失效时就靠它兜底
    "healthy_cookies": {},
    # 上次探测是否失败；失败期间按 ACCOUNT_DETECT_FAILURE_TTL_SECONDS 复用空结果
    "failed_at": 0,
    "last_error": "",
}
# 单飞：同一时刻只允许一个探测在跑，其余请求等待同一份结果
_account_detect_lock = threading.Lock()
_account_detect_inflight: Optional[threading.Event] = None

def clear_account_detect_cache():
    """清除账号群组检测缓存，使新账号/删除账号后群组立即刷新"""
    _account_detect_cache["built_at"] = 0
    _account_detect_cache["group_to_account"] = {}
    _account_detect_cache["cookie_by_account"] = {}
    _account_detect_cache["invalid_accounts"] = set()
    _account_detect_cache["healthy_cookies"] = {}
    _account_detect_cache["failed_at"] = 0
    _account_detect_cache["last_error"] = ""
    # 账号体系变了，首页群列表缓存同样要失效，否则重新登录后仍展示旧群集合
    try:
        clear_home_groups_cache()
    except NameError:
        pass


def _get_config_cookie_source() -> Optional[Dict[str, Any]]:
    """获取 config.toml 中当前登录账号的伪账号源。

    格式都不像 Cookie 的值（半截 token / 用户 id）直接不算一个来源：拿它去探测
    必然 401，只会白占一次平台请求并把原因覆盖成「Cookie 失效」。
    """
    try:
        cfg = load_config()
        auth = cfg.get("auth", {}) if cfg else {}
        cookie = (auth.get("cookie") or "").strip()
        if not _cookie_looks_valid(cookie):
            return None
        return {
            "id": "default",
            "name": "当前登录账号",
            "cookie": cookie,
            "created_at": None,
            "is_default": True,
            "source": "config",
        }
    except Exception:
        return None

def _get_all_account_sources() -> List[Dict[str, Any]]:
    """获取所有账号来源，优先当前登录 Cookie，其次账号管理中的账号。"""
    sources: List[Dict[str, Any]] = []
    seen_cookies = set()

    config_source = _get_config_cookie_source()
    if config_source:
        cookie = (config_source.get("cookie") or "").strip()
        if cookie:
            sources.append(config_source)
            seen_cookies.add(cookie)

    try:
        sql_mgr = get_accounts_sql_manager()
        accounts = sql_mgr.get_accounts(mask_cookie=False)
        for acc in accounts or []:
            cookie = (acc.get("cookie") or "").strip()
            if not cookie or cookie in seen_cookies:
                continue
            sources.append(acc)
            seen_cookies.add(cookie)
    except Exception:
        pass
    return sources

def build_account_group_detection(force_refresh: bool = False, via_user: bool = False) -> Dict[str, Dict[str, Any]]:
    """
    构建自动匹配映射：group_id -> 账号摘要
    遍历所有账号来源，调用官方 /v2/groups 获取其可访问群组进行比对。

    缓存策略（直接影响页面加载速度）：
    - 成功：缓存 ACCOUNT_DETECT_TTL_SECONDS；
    - 失败：缓存 ACCOUNT_DETECT_FAILURE_TTL_SECONDS（负缓存）。此前失败不缓存，
      导致 Cookie 失效时每个页面请求都要重跑数秒网络探测。
    - 单飞：同一时刻只允许一个探测线程在跑，其余调用直接等待它的结果，
      避免页面首屏 7 个接口各自触发一次探测。
    """
    global _account_detect_inflight

    cache = _account_detect_cache

    def _fresh() -> Optional[Dict[str, Dict[str, Any]]]:
        """命中缓存则返回映射（成功或失败都可命中），否则 None。"""
        if force_refresh:
            return None
        now_ts = time.time()
        detect_ttl = float(_runtime_settings().get("account_detect_ttl") or 0)
        failure_ttl = float(_runtime_settings().get("account_detect_failure_ttl") or 0)
        if cache.get("group_to_account") and now_ts - cache.get("built_at", 0) < detect_ttl:
            return cache["group_to_account"]
        if cache.get("failed_at") and now_ts - cache["failed_at"] < failure_ttl:
            return {}
        return None

    hit = _fresh()
    if hit is not None:
        return hit

    # 单飞：把并发探测收敛成一次
    with _account_detect_lock:
        if _account_detect_inflight is not None:
            waiter = _account_detect_inflight
        else:
            waiter = None
            _account_detect_inflight = threading.Event()
    if waiter is not None:
        # 已有探测在跑：等它结束（绑定超时，避免异常时永久阻塞）
        waiter.wait(timeout=60)
        again = _fresh()
        if again is not None:
            return again
        return cache.get("group_to_account") or {}

    try:
        group_to_account: Dict[str, Dict[str, Any]] = {}
        cookie_by_account: Dict[str, str] = {}
        invalid_accounts: List[str] = []
        healthy_cookies: Dict[str, str] = {}
        last_error = ""

        sources = _get_all_account_sources()
        # 并发探测：多账号时顺序跑会让首屏等 N 个网络往返（每个 1~10s）。
        # 并发度受限，避免把官方接口打成集中请求。
        probe_results: Dict[str, Any] = {}

        def _probe(src: Dict[str, Any]):
            cookie = src.get("cookie", "")
            acc_id = src.get("id")
            if not cookie or cookie == "your_cookie_here" or not acc_id:
                return None
            # 与首页共用同一份带 TTL 的结果：同一 Cookie 不会被重复探测
            return acc_id, src, fetch_home_groups(cookie, force_refresh=force_refresh, via_user=via_user)

        if sources:
            with ThreadPoolExecutor(max_workers=min(ACCOUNT_DETECT_MAX_WORKERS, len(sources))) as pool:
                futures = {pool.submit(_probe, src): src for src in sources}
                for fut in as_completed(futures):
                    src = futures[fut]
                    acc_id = src.get("id")
                    cookie = src.get("cookie", "")
                    try:
                        result = fut.result()
                    except Exception as exc:
                        result = None
                        if acc_id:
                            cookie_by_account[acc_id] = cookie
                            last_error = str(exc)
                            log_warning(f"账号群组检测失败: account={acc_id}, reason={exc}")
                            if "401" in last_error or "Unauthorized" in last_error:
                                invalid_accounts.append(acc_id)
                        continue
                    if result:
                        probe_results[acc_id] = result
                        # 探测成功的登录态记下来：config.toml 失效时靠它兜底
                        healthy = (src.get("cookie") or "").strip()
                        if acc_id and healthy:
                            healthy_cookies[acc_id] = healthy

        # 按账号顺序合并，保证同一个群优先归属靠前的账号（与串行语义一致）
        for src in sources:
            acc_id = src.get("id")
            if not acc_id or acc_id not in probe_results:
                continue
            cookie_by_account.setdefault(acc_id, src.get("cookie", ""))
            _, _, groups = probe_results[acc_id]
            for g in groups or []:
                gid = str(g.get("group_id"))
                if gid and gid not in group_to_account:
                    group_to_account[gid] = {
                        "id": acc_id,
                        "name": src.get("name") or acc_id,
                        "created_at": src.get("created_at"),
                        "cookie": "***"
                    }

        cache["invalid_accounts"] = set(invalid_accounts)
        cache["cookie_by_account"] = cookie_by_account
        cache["healthy_cookies"] = healthy_cookies
        cache["last_error"] = last_error

        if group_to_account:
            cache["group_to_account"] = group_to_account
            cache["built_at"] = time.time()
            cache["failed_at"] = 0
        else:
            # 负缓存：短暂记住“这次探测没结果”，避免页面连续请求反复重试。
            cache["failed_at"] = time.time()
            log_warning(
                "账号群组检测未获取到任何结果，将在 "
                f"{int(ACCOUNT_DETECT_FAILURE_TTL_SECONDS)} 秒内复用该结果后再重试"
            )
        return group_to_account
    finally:
        # 无论成功失败都释放单飞锁，唤醒等待者
        with _account_detect_lock:
            event = _account_detect_inflight
            _account_detect_inflight = None
        if event is not None:
            event.set()

def get_cookie_for_group(group_id: str, force_refresh: bool = False) -> str:
    """根据自动匹配结果选择用于该群组的Cookie，失败则回退到 config.toml 或账号库。

    定时采集传入 force_refresh=True，避免命中启动时网络故障留下的旧映射。
    """
    mapping = build_account_group_detection(force_refresh=force_refresh)
    summary = mapping.get(str(group_id))
    cookie = None
    if summary:
        cookie = _account_detect_cache.get("cookie_by_account", {}).get(summary["id"])
    if not cookie:
        cfg = load_config()
        auth = cfg.get('auth', {}) if cfg else {}
        cookie = (auth.get('cookie', '') or '').strip()
    if not cookie or cookie == "your_cookie_here":
        # 账号群组检测失败（网络/风控）时不要直接放弃：账号库里通常仍有可用登录态，
        # 用它继续采集比回退到占位 Cookie 直接报错更有价值。
        cookie = _fallback_cookie_from_accounts()
        if cookie:
            log_warning(f"账号群组检测未匹配到群组 {group_id}，已回退到账号管理中的 Cookie")
    elif _cookie_is_known_invalid(cookie):
        # config.toml / 已被检测确认 401 的 Cookie 不要直接交出去：调用方拿它抓图
        # 会逐张打必然 401 的详情刷新，靠风控冷却白跑十几分钟。优先换成账号库里
        # 尚未判定失效的登录态；真没有可用账号时仍返回原 Cookie，由调用方预检拦下。
        fallback = _fallback_cookie_from_accounts()
        if fallback:
            log_warning(
                f"群组 {group_id} 的当前 Cookie 已失效，已改用账号管理中的可用 Cookie"
            )
            cookie = fallback
    return cookie


def _fallback_cookie_from_accounts() -> str:
    """账号检测无结果时的兜底 Cookie：优先最新账号，并跳过本次检测已确认失效的账号。"""
    try:
        sql_mgr = get_accounts_sql_manager()
        accounts = sql_mgr.get_accounts(mask_cookie=False)
    except Exception:
        return ""
    invalid = {str(item) for item in (_account_detect_cache.get("invalid_accounts") or set())}
    candidates = [
        acc for acc in (accounts or [])
        if str(acc.get("id")) not in invalid
    ]
    # 账号库按创建时间升序返回，越靠后越新；优先用最新的登录态。
    for acc in reversed(candidates):
        cookie = str(acc.get("cookie") or "").strip()
        if cookie and cookie != "your_cookie_here":
            return cookie
    return ""

def _cookie_is_known_invalid(cookie: str) -> bool:
    """账号检测已确认该 Cookie 401 失效时返回 True。

    首页/详情页会在 Cookie 失效期间反复请求上游接口，每次都要等 1~10s 才拿到 401。
    既然账号检测已经确认失效，就直接走本地回退，用户重新登录后
    clear_account_detect_cache() 会让判定自动恢复。
    """
    if not cookie:
        return False
    cache = _account_detect_cache
    invalid = {str(item) for item in (cache.get("invalid_accounts") or set())}
    if not invalid:
        return False
    for acc_id, acc_cookie in (cache.get("cookie_by_account") or {}).items():
        if acc_cookie == cookie and str(acc_id) in invalid:
            return True
    return False


def _healthy_cookie_from_accounts() -> str:
    """返回本轮账号探测里确认可用的 Cookie（没有则空串）。

    账号库按创建时间升序返回，越靠后越新；同一份 ``healthy_cookies`` 里优先取
    最新的那个，避免拿一个能用的旧登录态去顶替用户刚登录的新会话。
    """
    cache = _account_detect_cache
    healthy = cache.get("healthy_cookies") or {}
    if not healthy:
        return ""
    try:
        accounts = get_accounts_sql_manager().get_accounts(mask_cookie=False) or []
    except Exception:
        accounts = []
    for acc in reversed(accounts):
        cookie = str(acc.get("cookie") or "").strip()
        if cookie and cookie in healthy.values():
            return cookie
    return next(iter(healthy.values()), "")


# 一次进程生命周期内只尝试修复一次 config.toml，避免坏配置导致反复写盘
_config_cookie_heal_state: Dict[str, Any] = {"attempted": False, "result": ""}


def _heal_config_cookie() -> str:
    """config.toml 的 Cookie 不可用、而账号库里有可用登录态时，把后者写回 config.toml。

    触发条件（两条同时成立，避免网络故障时误覆盖用户配置）：

    - config.toml 里的 Cookie **格式就不像 Cookie**（半截 token / 用户 id），
      或已被账号探测确认 401；
    - 账号库里存在格式合法的 Cookie。

    写盘前留一份 ``config.toml.bak-cookie-<时间戳>``，写完清掉账号探测缓存与爬虫实例，
    页面立刻改用新 Cookie，重启后也不会再拿坏 Cookie 白打一次 401。
    返回 ``"healed"`` / ``"skipped"`` / 失败原因，便于日志与测试断言。
    """
    if _config_cookie_heal_state["attempted"]:
        return _config_cookie_heal_state["result"]
    _config_cookie_heal_state["attempted"] = True

    def _done(result: str) -> str:
        _config_cookie_heal_state["result"] = result
        return result

    try:
        cfg = load_config() or {}
        current = str((cfg.get("auth", {}) or {}).get("cookie") or "").strip()
    except Exception as exc:
        return _done(f"读取配置失败: {exc}")

    if _cookie_looks_valid(current) and not _cookie_is_known_invalid(current):
        return _done("skipped")

    candidate = _healthy_cookie_from_accounts()
    if not candidate:
        try:
            account = get_accounts_sql_manager().get_first_account(mask_cookie=False)
            candidate = str((account or {}).get("cookie") or "").strip()
        except Exception:
            candidate = ""
    if not _cookie_looks_valid(candidate):
        return _done("skipped")
    if candidate == current:
        return _done("skipped")

    try:
        config_path = _get_writable_config_path()
        text = _read_config_text(config_path)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = f"{config_path}.bak-cookie-{stamp}"
        if os.path.exists(config_path):
            shutil.copy2(config_path, backup)
        updated = _upsert_toml_value(text, "auth", "cookie", secret_store.seal(candidate))
        tmp_path = f"{config_path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as handle:
            handle.write(updated)
        os.replace(tmp_path, config_path)
    except Exception as exc:
        return _done(f"写回配置失败: {exc}")

    try:
        clear_account_detect_cache()
    except Exception:
        pass
    global crawler_instance
    crawler_instance = None
    log_warning(
        "config.toml 中的 Cookie 已不可用（格式异常或平台返回 401），"
        "已用账号管理中的有效登录态覆盖；原文件备份为 "
        f"{os.path.basename(backup)}"
    )
    return _done("healed")


def get_account_summary_for_group_auto(group_id: str) -> Optional[Dict[str, Any]]:
    """返回自动匹配到的账号摘要"""
    mapping = build_account_group_detection(force_refresh=False)
    summary = mapping.get(str(group_id))
    if summary:
        return summary

    # 如果没有匹配到具体群组，优先返回当前登录账号
    config_source = _get_config_cookie_source()
    if config_source:
        return {
            "id": config_source["id"],
            "name": config_source["name"],
            "created_at": config_source.get("created_at"),
            "cookie": "***",
            "is_default": True,
        }

    # 否则返回第一个账号
    try:
        sql_mgr = get_accounts_sql_manager()
        first_acc = sql_mgr.get_first_account(mask_cookie=True)
        if first_acc:
            return {
                "id": first_acc["id"],
                "name": first_acc["name"],
                "created_at": first_acc["created_at"],
                "cookie": first_acc["cookie"],
                "is_default": bool(first_acc.get("is_default")),
            }
    except Exception:
        pass

    return None

# =========================
# 新增：按时间区间爬取
# =========================

class CrawlTimeRangeRequest(BaseModel):
    startTime: Optional[str] = Field(default=None, description="开始时间，支持 YYYY-MM-DD 或 ISO8601，缺省则按 lastDays 推导")
    endTime: Optional[str] = Field(default=None, description="结束时间，默认当前时间（本地东八区）")
    lastDays: Optional[int] = Field(default=None, ge=1, le=3650, description="最近N天（与 startTime/endTime 互斥优先；当 startTime 缺省时可用）")
    perPage: Optional[int] = Field(default=20, ge=1, le=100, description="每页数量")
    # 可选的随机间隔设置（与其他爬取接口保持一致）
    crawlIntervalMin: Optional[float] = Field(default=None, ge=1.0, le=60.0, description="爬取间隔最小值(秒)")
    crawlIntervalMax: Optional[float] = Field(default=None, ge=1.0, le=60.0, description="爬取间隔最大值(秒)")
    longSleepIntervalMin: Optional[float] = Field(default=None, ge=60.0, le=3600.0, description="长休眠间隔最小值(秒)")
    longSleepIntervalMax: Optional[float] = Field(default=None, ge=60.0, le=3600.0, description="长休眠间隔最大值(秒)")
    pagesPerBatch: Optional[int] = Field(default=None, ge=5, le=50, description="每批次页面数")

    @field_validator("startTime", "endTime")
    @classmethod
    def validate_time_format(cls, value: Optional[str], info) -> Optional[str]:
        """时间格式非法时直接拒绝，而不是静默退化成「最近 30 天」。

        此前解析失败会被后台线程吞掉，用户输错日期毫无提示，最终采集范围
        与预期完全不同。这里用与后台同一套解析规则做前置校验。
        """
        if value is None or not str(value).strip():
            return None
        from datetime import datetime

        text = str(value).strip()
        try:
            if len(text) == 10 and text[4] == '-' and text[7] == '-':
                datetime.strptime(text, "%Y-%m-%d")
                return text
            normalized = text
            if "T" in normalized and len(normalized) == 16:
                normalized = normalized + ":00"
            if normalized.endswith("Z"):
                normalized = normalized.replace("Z", "+00:00")
            if len(normalized) >= 24 and normalized[-5] in ("+", "-") and normalized[-3] != ":":
                normalized = normalized[:-2] + ":" + normalized[-2:]
            datetime.fromisoformat(normalized)
        except Exception as exc:
            raise ValueError(
                f"{info.field_name} 时间格式无法识别（{text}）；请使用 YYYY-MM-DD 或 ISO8601，例如 2026-11-01T08:00:00"
            ) from exc
        return text


def run_crawl_time_range_task(task_id: str, group_id: str, request: "CrawlTimeRangeRequest"):
    """后台执行"按时间区间爬取"任务：仅导入位于区间 [startTime, endTime] 内的话题"""
    try:
        from datetime import datetime, timedelta, timezone

        # 解析用户输入时间
        def parse_user_time(s: Optional[str]) -> Optional[datetime]:
            if not s:
                return None
            t = s.strip()
            try:
                # 仅日期：YYYY-MM-DD -> 当天00:00:00（东八区）
                if len(t) == 10 and t[4] == '-' and t[7] == '-':
                    dt = datetime.strptime(t, '%Y-%m-%d')
                    return dt.replace(tzinfo=timezone(timedelta(hours=8)))
                # datetime-local (无秒)：YYYY-MM-DDTHH:MM
                if 'T' in t and len(t) == 16:
                    t = t + ':00'
                # 尾部Z -> +00:00
                if t.endswith('Z'):
                    t = t.replace('Z', '+00:00')
                # 兼容 +0800 -> +08:00
                if len(t) >= 24 and (t[-5] in ['+', '-']) and t[-3] != ':':
                    t = t[:-2] + ':' + t[-2:]
                dt = datetime.fromisoformat(t)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone(timedelta(hours=8)))
                return dt
            except Exception:
                return None

        bj_tz = timezone(timedelta(hours=8))
        now_bj = datetime.now(bj_tz)

        start_dt = parse_user_time(request.startTime)
        end_dt = parse_user_time(request.endTime) if request.endTime else None

        # 请求阶段已校验格式；这里若仍失败说明格式被其他路径绕过，明确报错而不是静默降级
        if request.startTime and start_dt is None:
            add_task_log(task_id, f"❌ 开始时间无法解析: {request.startTime}")
            update_task(task_id, "failed", f"开始时间格式无法识别: {request.startTime}")
            return
        if request.endTime and end_dt is None:
            add_task_log(task_id, f"❌ 结束时间无法解析: {request.endTime}")
            update_task(task_id, "failed", f"结束时间格式无法识别: {request.endTime}")
            return

        # 若指定了最近N天，以 end_dt（默认现在）为终点推导 start_dt
        if request.lastDays and request.lastDays > 0:
            if end_dt is None:
                end_dt = now_bj
            start_dt = end_dt - timedelta(days=request.lastDays)

        # 默认 end_dt = 现在
        if end_dt is None:
            end_dt = now_bj
        # 默认 start_dt = end_dt - 30天
        if start_dt is None:
            start_dt = end_dt - timedelta(days=30)

        # 保证时间顺序
        if start_dt > end_dt:
            start_dt, end_dt = end_dt, start_dt

        update_task(task_id, "running", "开始按时间区间爬取...")
        add_task_log(task_id, f"🗓️ 时间范围: {start_dt.isoformat()} ~ {end_dt.isoformat()}")

        # 停止检查
        def stop_check():
            return is_task_stopped(task_id)

        # 爬虫实例（绑定该群组）
        def log_callback(message: str):
            add_task_log(task_id, message)

        cookie = get_cookie_for_group(group_id)
        path_manager = get_db_path_manager()
        db_path = path_manager.get_topics_db_path(group_id)

        crawler = ZSXQInteractiveCrawler(cookie, group_id, db_path, log_callback)
        crawler.stop_check_func = stop_check

        # 可选：应用自定义间隔设置
        if any([
            request.crawlIntervalMin, request.crawlIntervalMax,
            request.longSleepIntervalMin, request.longSleepIntervalMax,
            request.pagesPerBatch
        ]):
            crawler.set_custom_intervals(
                crawl_interval_min=request.crawlIntervalMin,
                crawl_interval_max=request.crawlIntervalMax,
                long_sleep_interval_min=request.longSleepIntervalMin,
                long_sleep_interval_max=request.longSleepIntervalMax,
                pages_per_batch=request.pagesPerBatch
            )

        per_page = request.perPage or 20
        total_stats = {'new_topics': 0, 'updated_topics': 0, 'errors': 0, 'pages': 0}
        end_time_param = None  # 从最新开始
        max_retries_per_page = 10

        while True:
            if is_task_stopped(task_id):
                add_task_log(task_id, "🛑 任务已停止")
                break

            retry = 0
            page_processed = False
            last_time_dt_in_page = None

            while retry < max_retries_per_page:
                if is_task_stopped(task_id):
                    break

                data = crawler.fetch_topics_safe(
                    scope="all",
                    count=per_page,
                    end_time=end_time_param,
                    is_historical=True if end_time_param else False
                )

                # 会员过期
                if data and isinstance(data, dict) and data.get('expired'):
                    add_task_log(task_id, f"❌ 会员已过期: {data.get('message')}")
                    update_task(task_id, "failed", "会员已过期", data)
                    return

                if not data:
                    retry += 1
                    total_stats['errors'] += 1
                    add_task_log(task_id, f"❌ 页面获取失败 (重试{retry}/{max_retries_per_page})")
                    continue

                topics = (data.get('resp_data', {}) or {}).get('topics', []) or []
                if not topics:
                    add_task_log(task_id, "📭 无更多数据，任务结束")
                    page_processed = True
                    end_time_param = None
                    break

                # 过滤时间范围
                from datetime import datetime
                filtered = []
                for t in topics:
                    ts = t.get('create_time')
                    dt = None
                    try:
                        if ts:
                            ts_fixed = ts.replace('+0800', '+08:00') if ts.endswith('+0800') else ts
                            dt = datetime.fromisoformat(ts_fixed)
                    except Exception:
                        dt = None

                    if dt:
                        last_time_dt_in_page = dt  # 该页数据按时间降序；循环结束后持有最后（最老）时间
                        if start_dt <= dt <= end_dt:
                            filtered.append(t)

                # 仅导入时间范围内的数据
                if filtered:
                    filtered_data = {'succeeded': True, 'resp_data': {'topics': filtered}}
                    page_stats = crawler.store_batch_data(filtered_data)
                    total_stats['new_topics'] += page_stats.get('new_topics', 0)
                    total_stats['updated_topics'] += page_stats.get('updated_topics', 0)
                    total_stats['errors'] += page_stats.get('errors', 0)

                total_stats['pages'] += 1
                page_processed = True

                # 计算下一页的 end_time（使用该页最老话题时间 - 偏移毫秒）
                oldest_in_page = topics[-1].get('create_time')
                try:
                    dt_oldest = datetime.fromisoformat(oldest_in_page.replace('+0800', '+08:00'))
                    dt_oldest = dt_oldest - timedelta(milliseconds=crawler.timestamp_offset_ms)
                    end_time_param = dt_oldest.strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + '+0800'
                except Exception:
                    end_time_param = oldest_in_page

                # 若该页最老时间已早于 start_dt，则后续更老数据均不在范围内，结束
                if last_time_dt_in_page and last_time_dt_in_page < start_dt:
                    add_task_log(task_id, "✅ 已到达起始时间之前，任务结束")
                    break

                # 成功处理后进行长休眠检查
                crawler.check_page_long_delay()
                break  # 成功后跳出重试循环

            if not page_processed:
                add_task_log(task_id, "🚫 当前页面达到最大重试次数，终止任务")
                break

            # 结束条件：没有下一页时间或已越过起始边界
            if not end_time_param or (last_time_dt_in_page and last_time_dt_in_page < start_dt):
                break

        trigger_crawl_image_backfill(group_id, source_task_id=task_id)
        complete_crawl_task(task_id, group_id, "时间区间爬取完成", total_stats)
    except Exception as e:
        if not is_task_stopped(task_id):
            add_task_log(task_id, f"❌ 时间区间爬取失败: {str(e)}")
            update_task(task_id, "failed", f"时间区间爬取失败: {str(e)}")


@app.post("/api/crawl/range/{group_id}")
async def crawl_by_time_range(group_id: str, request: CrawlTimeRangeRequest):
    """按时间区间爬取话题（支持最近N天或自定义开始/结束时间）"""
    try:
        task_id = create_task("crawl_time_range", f"按时间区间爬取 (群组: {group_id})", group_id,
                              params=request.model_dump())
        await asyncio.to_thread(capture_topic_time_baseline, task_id, group_id)
        _spawn_task_worker(task_id, run_crawl_time_range_task, task_id, group_id, request)
        return {"task_id": task_id, "message": "任务已创建，正在后台执行"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"创建时间区间爬取任务失败: {str(e)}")
def _delete_group_local_sync(group_id: str) -> Dict[str, Any]:
    """在线程中删除群组目录，避免文件 IO 阻塞事件循环。"""
    details = {
        "topics_db_removed": False, "files_db_removed": False, "columns_db_removed": False,
        "downloads_dir_removed": False, "images_cache_removed": False, "group_dir_removed": False,
    }
    path_manager = get_db_path_manager()
    group_dir = path_manager.get_group_dir(group_id)
    for key, db_path in (
        ("topics_db_removed", path_manager.get_topics_db_path(group_id)),
        ("files_db_removed", path_manager.get_files_db_path(group_id)),
        ("columns_db_removed", path_manager.get_columns_db_path(group_id)),
    ):
        try:
            details[key] = remove_sqlite_file(db_path)
        except PermissionError as exc:
            raise HTTPException(status_code=409, detail=f"数据库被占用，无法删除: {exc}")
    _clear_group_image_cache(group_id)
    details["images_cache_removed"] = True
    if os.path.isdir(group_dir):
        try:
            shutil.rmtree(group_dir)
            details["group_dir_removed"] = True
            details["downloads_dir_removed"] = True
        except PermissionError as exc:
            raise HTTPException(status_code=409, detail=f"群组目录被占用，无法删除: {exc}")
    return details


@app.delete("/api/groups/{group_id}")
async def delete_group_local(group_id: str):
    """删除指定社群的本地数据；任务活跃或删除期间拒绝新任务。"""
    _ensure_no_active_group_task(group_id)
    try:
        details = await asyncio.to_thread(_delete_group_local_sync, group_id)
        gid_int = int(group_id)
        with _group_storage_cache_lock:
            _group_storage_cache.get("sizes", {}).pop(gid_int, None)
        if gid_int in _local_groups_cache.get("ids", set()):
            _local_groups_cache["ids"].discard(gid_int)
            _local_groups_cache["scanned_at"] = time.time()
        return {
            "success": True,
            "message": f"群组 {group_id} 本地数据" + ("已删除" if any(details.values()) else "不存在"),
            "details": details,
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"删除群组本地数据失败: {exc}")
    finally:
        with task_state_lock:
            _group_mutations_in_progress.discard(group_id)
        bump_data_revision()



# =========================
# 专栏相关 API
# =========================

def get_columns_db(group_id: str) -> ZSXQColumnsDatabase:
    """获取指定群组的专栏数据库实例"""
    path_manager = get_db_path_manager()
    db_path = path_manager.get_columns_db_path(group_id)
    return ZSXQColumnsDatabase(db_path)


@app.get("/api/groups/{group_id}/columns")
def get_group_columns(group_id: str, must_read_only: bool = False):
    """获取群组的专栏目录列表（从本地数据库）。

    ``must_read_only=true`` 只返回本机标记为「必看」的专栏。
    必看是本地标记：平台 columns 接口会忽略未知 scope（实测传不存在的值仍返回全量），
    因此无法从上游直接取到「必看」子集。
    """
    try:
        db = get_columns_db(group_id)
        try:
            all_columns = db.get_columns(int(group_id))
            stats = db.get_stats(int(group_id))
        finally:
            db.close()
        must_read_count = sum(1 for item in all_columns if item.get("is_must_read"))
        columns = (
            [item for item in all_columns if item.get("is_must_read")]
            if must_read_only
            else all_columns
        )
        return {
            "columns": columns,
            "stats": stats,
            "must_read_count": must_read_count,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取专栏目录失败: {str(e)}")


@app.post("/api/groups/{group_id}/columns/must-read")
def set_group_must_read_columns(group_id: str, request: MustReadColumnsRequest):
    """整体覆盖该群的「必看专栏」标记。

    平台没有可按必看过滤的接口，因此这里保存用户在本机的选择：
    传空列表即清空全部必看标记。未采集的专栏会被计入 ``missing``。
    """
    try:
        db = get_columns_db(group_id)
        try:
            result = db.set_must_read_columns(int(group_id), request.column_ids)
            columns = db.get_columns(int(group_id))
        finally:
            db.close()
        return {
            "success": True,
            "result": result,
            "must_read_columns": [item for item in columns if item.get("is_must_read")],
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"更新必看专栏失败: {str(e)}")


@app.get("/api/groups/{group_id}/columns/{column_id}/topics")
def get_column_topics(group_id: str, column_id: str):
    """获取专栏下的文章列表（从本地数据库）"""
    try:
        db = get_columns_db(group_id)
        topics = db.get_column_topics(column_id)
        column = db.get_column(column_id)
        db.close()
        return {
            "column": column,
            "topics": topics
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取专栏文章列表失败: {str(e)}")


@app.get("/api/groups/{group_id}/columns/topics/{topic_id}")
def get_column_topic_detail(group_id: str, topic_id: str):
    """获取专栏文章详情（从本地数据库）"""
    try:
        db = get_columns_db(group_id)
        detail = db.get_topic_detail(int(topic_id))
        db.close()

        if not detail:
            raise HTTPException(status_code=404, detail="文章详情不存在")

        # 解析 raw_json 获取 Q&A 类型内容
        if detail.get('raw_json'):
            try:
                raw_data = json.loads(detail['raw_json'])
                topic_type = raw_data.get('type', '')

                # Q&A 类型：提取 question 和 answer
                if topic_type == 'q&a':
                    question = raw_data.get('question', {})
                    answer = raw_data.get('answer', {})

                    detail['question'] = {
                        'text': question.get('text', ''),
                        'owner': question.get('owner'),
                        'images': question.get('images', []),
                    }
                    detail['answer'] = {
                        'text': answer.get('text', ''),
                        'owner': answer.get('owner'),
                        'images': answer.get('images', []),
                    }
                    # 如果 full_text 为空，使用 answer.text
                    if not detail.get('full_text') and answer.get('text'):
                        detail['full_text'] = answer.get('text', '')

                # talk 类型：如果 full_text 为空，从 talk 提取
                elif topic_type == 'talk':
                    talk = raw_data.get('talk', {})
                    if not detail.get('full_text') and talk.get('text'):
                        detail['full_text'] = talk.get('text', '')

            except (json.JSONDecodeError, TypeError):
                pass

        return detail
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取文章详情失败: {str(e)}")


def _hydrate_column_topic_detail(detail: Dict[str, Any]) -> Dict[str, Any]:
    """Hydrate Q&A/talk fields for column topic export."""
    if detail.get('raw_json'):
        try:
            raw_data = json.loads(detail['raw_json'])
            topic_type = raw_data.get('type', '')

            if topic_type == 'q&a':
                question = raw_data.get('question', {})
                answer = raw_data.get('answer', {})
                detail['question'] = {
                    'text': question.get('text', ''),
                    'owner': question.get('owner'),
                    'images': question.get('images', []),
                }
                detail['answer'] = {
                    'text': answer.get('text', ''),
                    'owner': answer.get('owner'),
                    'images': answer.get('images', []),
                }
                if not detail.get('full_text') and answer.get('text'):
                    detail['full_text'] = answer.get('text', '')
            elif topic_type == 'talk':
                talk = raw_data.get('talk', {})
                if not detail.get('full_text') and talk.get('text'):
                    detail['full_text'] = talk.get('text', '')
        except (json.JSONDecodeError, TypeError):
            pass
    return detail


@app.get("/api/groups/{group_id}/columns/topics/{topic_id}/export-md", dependencies=[Depends(require_export_license)])
def export_column_topic_markdown(group_id: str, topic_id: str, format: str = "zip"):
    """导出专栏文章为 Markdown 单文件或包含资源的 ZIP 归档。

    - format=zip（默认）：返回 README.md + assets/ 目录的 zip 包，含头像与图片
    - format=md：返回单个 .md 文件（图片用远程 URL）
    """
    try:
        db = get_columns_db(group_id)
        detail = db.get_topic_detail(int(topic_id))
        db.close()

        if not detail:
            raise HTTPException(status_code=404, detail="Column topic detail not found")

        detail = _hydrate_column_topic_detail(detail)
        title = detail.get("title") or f"topic_{topic_id}"

        if format == "zip":
            return _download_topic_archive_response(
                detail,
                f"{topic_id}_{title}",
                group_id=group_id,
                render=column_topic_detail_to_markdown,
            )

        markdown = column_topic_detail_to_markdown(detail)
        return _download_markdown_response(markdown, f"{topic_id}_{title}")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Export Markdown failed: {str(e)}")


@app.post("/api/groups/{group_id}/columns/fetch")
def fetch_group_columns(group_id: str, request: ColumnsSettingsRequest):
    """采集群组的所有专栏内容（后台任务）"""
    try:
        # 复用统一任务创建逻辑，保证字段结构与 progress/stop/pause 初始化一致
        task_id = create_task("columns_fetch", "正在采集专栏内容...", group_id,
                              params=request.model_dump())

        # 添加到后台任务
        if not _spawn_background_task(_fetch_columns_task(task_id, group_id, request), task_id=task_id):
            raise HTTPException(status_code=503, detail="服务正在关闭，专栏采集任务未启动")
        
        return {
            "success": True,
            "task_id": task_id,
            "message": "专栏采集任务已启动"
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"启动专栏采集失败: {str(e)}")


async def _fetch_columns_task(task_id: str, group_id: str, settings: ColumnsSettingsRequest):
    """专栏采集后台任务"""
    log_id = None
    db = None
    
    try:
        # 获取配置参数
        crawl_interval_min = settings.crawlIntervalMin or 2.0
        crawl_interval_max = settings.crawlIntervalMax or 5.0
        long_sleep_min = settings.longSleepIntervalMin or 30.0
        long_sleep_max = settings.longSleepIntervalMax or 60.0
        items_per_batch = settings.itemsPerBatch or 10
        download_files = settings.downloadFiles if settings.downloadFiles is not None else True
        # 视频自 v1.0.0 起不下载、不再写入 videos 表；downloadVideos 入参保留仅为兼容旧前端。
        if settings.downloadImages is not None:
            download_images = settings.downloadImages
        elif settings.cacheImages is not None:
            download_images = settings.cacheImages
        else:
            download_images = True
        cache_images = download_images
        incremental_mode = settings.incrementalMode if settings.incrementalMode is not None else False
        
        update_task(task_id, "running", "开始采集专栏内容...")
        add_task_log(task_id, f"📚 开始采集群组 {group_id} 的专栏内容")
        add_task_log(task_id, "=" * 50)
        add_task_log(task_id, "⚙️ 采集配置:")
        add_task_log(task_id, f"   ⏱️ 请求间隔: {crawl_interval_min}~{crawl_interval_max} 秒")
        add_task_log(task_id, f"   😴 长休眠间隔: {long_sleep_min}~{long_sleep_max} 秒")
        add_task_log(task_id, f"   📦 批次大小: {items_per_batch} 个请求")
        add_task_log(task_id, f"   📥 下载文件: {'是' if download_files else '否'}")
        add_task_log(task_id, "   🎬 视频: 不下载、不入库（仅缓存封面）")
        add_task_log(task_id, f"   🖼️ 下载图片: {'是' if download_images else '否'}")
        add_task_log(task_id, f"   🔄 增量模式: {'是（刷新已存在内容，跳过已下载文件）' if incremental_mode else '否（全量采集）'}")
        add_task_log(task_id, "=" * 50)
        
        cookie = get_cookie_for_group(group_id)
        if not cookie:
            raise Exception("未找到可用Cookie，请先配置账号")
        
        headers = build_stealth_headers(cookie)
        db = get_columns_db(group_id)
        log_id = db.start_crawl_log(int(group_id), 'full_fetch')
        
        columns_count = 0
        topics_count = 0
        details_count = 0
        files_count = 0
        images_count = 0
        videos_count = 0
        files_skipped = 0  # 跳过的文件数（已存在）
        videos_skipped = 0  # 跳过的视频数（已存在）
        request_count = 0  # 请求计数器，用于触发长休眠
        
        # 1. 获取专栏目录列表（带重试机制）
        add_task_log(task_id, "📂 获取专栏目录列表...")
        columns_url = f"https://api.zsxq.com/v2/groups/{group_id}/columns"
        max_retries = GLOBAL_API_MAX_RETRIES
        columns = None
        
        for retry in range(max_retries):
            if is_task_stopped(task_id):
                break
            
            try:
                resp = await async_requests_get(columns_url, headers=headers, timeout=30)
                request_count += 1
            except Exception as req_err:
                log_exception(f"获取专栏目录请求异常: group_id={group_id}, url={columns_url}")
                if retry < max_retries - 1:
                    wait_time = 2 if retry < 3 else (5 if retry < 6 else 10)
                    add_task_log(task_id, f"   ⚠️ 请求异常，等待{wait_time}秒后重试 ({retry+1}/{max_retries})")
                    await asyncio.sleep(wait_time)
                    continue
                raise Exception(f"获取专栏目录请求异常: {req_err}")
            
            if resp.status_code != 200:
                log_error(f"获取专栏目录失败: group_id={group_id}, HTTP {resp.status_code}, response={resp.text[:500] if resp.text else 'empty'}")
                if retry < max_retries - 1:
                    wait_time = 2 if retry < 3 else (5 if retry < 6 else 10)
                    add_task_log(task_id, f"   ⚠️ HTTP {resp.status_code}，等待{wait_time}秒后重试 ({retry+1}/{max_retries})")
                    await asyncio.sleep(wait_time)
                    continue
                raise Exception(f"获取专栏目录失败: HTTP {resp.status_code}")
            
            try:
                data = resp.json()
            except Exception as json_err:
                log_exception(f"解析专栏目录JSON失败: group_id={group_id}, response={resp.text[:500] if resp.text else 'empty'}")
                raise Exception(f"解析专栏目录失败: {json_err}")
                
            if not data.get('succeeded'):
                error_code = data.get('code')
                error_msg = data.get('error_message', '未知错误')
                
                # 检查是否是会员过期
                if 'expired' in error_msg.lower() or data.get('resp_data', {}).get('expired'):
                    raise Exception(f"会员已过期: {error_msg}")
                
                if should_retry_api_code(error_code, retry, max_retries):
                    wait_time = retry_wait_seconds(retry)
                    add_task_log(task_id, f"   ⚠️ 命中全局重试错误码 {error_code}，等待{wait_time}秒后重试 ({retry+1}/{max_retries})")
                    await asyncio.sleep(wait_time)
                    continue

                if is_global_retry_code(error_code):
                    log_error(f"获取专栏目录重试{max_retries}次后仍失败: group_id={group_id}, code={error_code}")
                    raise Exception(f"获取专栏目录失败，重试{max_retries}次后仍遇到反爬限制")
                else:
                    log_error(f"获取专栏目录API失败: group_id={group_id}, code={error_code}, message={error_msg}, response={json.dumps(data, ensure_ascii=False)[:500]}")
                    raise Exception(f"API返回失败: {error_msg} (code={error_code})")
            else:
                # 成功获取
                columns = data.get('resp_data', {}).get('columns', [])
                if retry > 0:
                    add_task_log(task_id, f"   ✅ 重试成功 (第{retry+1}次尝试)")
                break
        
        if columns is None:
            raise Exception("获取专栏目录失败")
        add_task_log(task_id, f"✅ 获取到 {len(columns)} 个专栏目录")
        
        if len(columns) == 0:
            add_task_log(task_id, "ℹ️ 该群组没有专栏内容")
            update_task(task_id, "completed", "该群组没有专栏内容")
            db.close()
            return
        
        # 2. 遍历每个专栏
        for col_idx, column in enumerate(columns, 1):
            if is_task_stopped(task_id):
                add_task_log(task_id, "🛑 任务已被用户停止")
                break
            
            column_id = column.get('column_id')
            column_name = column.get('name', '未命名')
            column_topics_count = column.get('statistics', {}).get('topics_count', 0)
            db.insert_column(int(group_id), column)
            columns_count += 1
            
            add_task_log(task_id, "")
            add_task_log(task_id, f"📁 [{col_idx}/{len(columns)}] 专栏: {column_name}")
            add_task_log(task_id, f"   📊 预计文章数: {column_topics_count}")
            
            # 检查是否需要长休眠
            if request_count > 0 and request_count % items_per_batch == 0:
                sleep_time = random.uniform(long_sleep_min, long_sleep_max)
                add_task_log(task_id, f"   😴 已完成 {request_count} 次请求，休眠 {sleep_time:.1f} 秒...")
                await asyncio.sleep(sleep_time)
            
            # 随机延迟
            delay = random.uniform(crawl_interval_min, crawl_interval_max)
            add_task_log(task_id, f"   ⏳ 等待 {delay:.1f} 秒后获取文章列表...")
            await asyncio.sleep(delay)
            
            # 获取专栏文章列表
            topics_url = f"https://api.zsxq.com/v2/groups/{group_id}/columns/{column_id}/topics?count=100&sort=default&direction=desc"
            topics_list = None
            max_topic_list_retries = GLOBAL_API_MAX_RETRIES
            for retry in range(max_topic_list_retries):
                if is_task_stopped(task_id):
                    break

                if retry > 0:
                    add_task_log(task_id, f"   🔄 重试获取文章列表 ({retry+1}/{max_topic_list_retries})")

                try:
                    topics_resp = await async_requests_get(topics_url, headers=headers, timeout=30)
                    request_count += 1
                except Exception as req_err:
                    log_exception(f"获取专栏文章列表请求异常: column_id={column_id}, url={topics_url}")
                    if retry < max_topic_list_retries - 1:
                        wait_time = 2 if retry < 3 else (5 if retry < 6 else 10)
                        add_task_log(task_id, f"   ⚠️ 请求异常，等待{wait_time}秒后重试 ({retry+1}/{max_topic_list_retries})")
                        await asyncio.sleep(wait_time)
                        continue
                    add_task_log(task_id, f"   ⚠️ 获取文章列表请求异常: {req_err}")
                    break

                if topics_resp.status_code != 200:
                    log_error(f"获取专栏文章列表失败: column_id={column_id}, HTTP {topics_resp.status_code}, response={topics_resp.text[:500] if topics_resp.text else 'empty'}")
                    if retry < max_topic_list_retries - 1:
                        wait_time = 2 if retry < 3 else (5 if retry < 6 else 10)
                        add_task_log(task_id, f"   ⚠️ HTTP {topics_resp.status_code}，等待{wait_time}秒后重试 ({retry+1}/{max_topic_list_retries})")
                        await asyncio.sleep(wait_time)
                        continue
                    add_task_log(task_id, f"   ⚠️ 获取文章列表失败: HTTP {topics_resp.status_code}")
                    break

                try:
                    topics_data = topics_resp.json()
                except Exception as json_err:
                    log_exception(f"解析专栏文章列表JSON失败: column_id={column_id}, response={topics_resp.text[:500] if topics_resp.text else 'empty'}")
                    if retry < max_topic_list_retries - 1:
                        wait_time = 2 if retry < 3 else (5 if retry < 6 else 10)
                        add_task_log(task_id, f"   ⚠️ 解析文章列表失败，等待{wait_time}秒后重试 ({retry+1}/{max_topic_list_retries})")
                        await asyncio.sleep(wait_time)
                        continue
                    add_task_log(task_id, f"   ⚠️ 解析文章列表失败: {json_err}")
                    break

                if not topics_data.get('succeeded'):
                    error_code = topics_data.get('code', 'unknown')
                    error_message = topics_data.get('error_message', '未知错误')

                    if should_retry_api_code(error_code, retry, max_topic_list_retries):
                        wait_time = retry_wait_seconds(retry)
                        add_task_log(task_id, f"   ⚠️ 命中全局重试错误码 {error_code}，等待{wait_time}秒后重试 ({retry+1}/{max_topic_list_retries})")
                        await asyncio.sleep(wait_time)
                        continue

                    if is_global_retry_code(error_code):
                        log_error(f"获取专栏文章列表重试{max_topic_list_retries}次后仍失败: column_id={column_id}, code={error_code}, message={error_message}")
                        add_task_log(task_id, f"   ❌ 文章列表重试{max_topic_list_retries}次后仍失败: {error_message} (code={error_code})")
                        break

                    log_error(f"获取专栏文章列表失败: column_id={column_id}, code={error_code}, message={error_message}")
                    add_task_log(task_id, f"   ⚠️ 获取文章列表失败: {error_message} (code={error_code})")
                    break

                topics_list = topics_data.get('resp_data', {}).get('topics', [])
                if retry > 0:
                    add_task_log(task_id, f"   ✅ 文章列表重试成功 (第{retry+1}次尝试)")
                break

            if topics_list is None:
                continue
            add_task_log(task_id, f"   📝 获取到 {len(topics_list)} 篇文章")
            
            # 3. 遍历每篇文章
            for topic_idx, topic in enumerate(topics_list, 1):
                if is_task_stopped(task_id):
                    break
                
                topic_id = topic.get('topic_id')
                topic_title = topic.get('title', '无标题')[:30]
                db.insert_column_topic(column_id, int(group_id), topic)
                topics_count += 1
                
                # 增量模式：已存在的文章仍获取详情刷新内容（正文/统计/评论/图片），
                # 但下方下载阶段会跳过已存在的文件/视频，保留增量模式的效率优势。
                if incremental_mode and db.topic_detail_exists(topic_id):
                    add_task_log(task_id, f"   📄 [{topic_idx}/{len(topics_list)}] {topic_title}... ♻️ 已存在，刷新内容")
                else:
                    add_task_log(task_id, f"   📄 [{topic_idx}/{len(topics_list)}] {topic_title}...")
                
                # 获取文章详情（带重试机制）
                max_retries = GLOBAL_API_MAX_RETRIES
                topic_detail = None
                
                for retry in range(max_retries):
                    if is_task_stopped(task_id):
                        break
                    
                    # 检查是否需要长休眠
                    if request_count > 0 and request_count % items_per_batch == 0:
                        sleep_time = random.uniform(long_sleep_min, long_sleep_max)
                        add_task_log(task_id, f"      😴 已完成 {request_count} 次请求，休眠 {sleep_time:.1f} 秒...")
                        await asyncio.sleep(sleep_time)
                    
                    # 随机延迟
                    delay = random.uniform(crawl_interval_min, crawl_interval_max)
                    await asyncio.sleep(delay)
                    
                    # 获取文章详情
                    detail_url = f"https://api.zsxq.com/v2/topics/{topic_id}/info"
                    try:
                        detail_resp = await async_requests_get(detail_url, headers=headers, timeout=30)
                        request_count += 1
                    except Exception as req_err:
                        log_exception(f"获取文章详情请求异常: topic_id={topic_id}, url={detail_url}")
                        add_task_log(task_id, f"      ⚠️ 获取详情请求异常: {req_err}")
                        continue
                    
                    if detail_resp.status_code != 200:
                        log_error(f"获取文章详情失败: topic_id={topic_id}, HTTP {detail_resp.status_code}, response={detail_resp.text[:500] if detail_resp.text else 'empty'}")
                        add_task_log(task_id, f"      ⚠️ 获取详情失败: HTTP {detail_resp.status_code}")
                        continue
                    
                    try:
                        detail_data = detail_resp.json()
                    except Exception as json_err:
                        log_exception(f"解析文章详情JSON失败: topic_id={topic_id}, response={detail_resp.text[:500] if detail_resp.text else 'empty'}")
                        add_task_log(task_id, f"      ⚠️ 解析详情失败: {json_err}")
                        continue
                        
                    if not detail_data.get('succeeded'):
                        error_code = detail_data.get('code')
                        error_message = detail_data.get('error_message', '未知错误')
                        
                        if should_retry_api_code(error_code, retry, max_retries):
                            wait_time = retry_wait_seconds(retry)
                            add_task_log(task_id, f"      ⚠️ 命中全局重试错误码 {error_code}，等待{wait_time}秒后重试 ({retry+1}/{max_retries})")
                            await asyncio.sleep(wait_time)
                            continue

                        if is_global_retry_code(error_code):
                            log_error(f"获取文章详情重试{max_retries}次后仍失败: topic_id={topic_id}, code={error_code}, message={error_message}")
                            add_task_log(task_id, f"      ❌ 重试{max_retries}次后仍失败: {error_message} (code={error_code})")
                            break
                        else:
                            log_error(f"获取文章详情失败: topic_id={topic_id}, code={error_code}, message={error_message}, full_response={json.dumps(detail_data, ensure_ascii=False)[:500]}")
                            add_task_log(task_id, f"      ⚠️ 获取详情失败: {error_message} (code={error_code})")
                            break
                    else:
                        # 成功获取详情
                        topic_detail = detail_data.get('resp_data', {}).get('topic', {})
                        if retry > 0:
                            add_task_log(task_id, f"      ✅ 重试成功 (第{retry+1}次尝试)")
                        break
                
                # 如果没有获取到详情，跳过后续处理
                if not topic_detail:
                    continue
                db.insert_topic_detail(int(group_id), topic_detail, json.dumps(topic_detail, ensure_ascii=False))
                details_count += 1
                
                # 处理文件下载
                if download_files:
                    talk = topic_detail.get('talk', {})
                    topic_files = talk.get('files', [])
                    content_voice = topic_detail.get('content_voice')
                    
                    all_files = topic_files.copy()
                    if content_voice:
                        all_files.append(content_voice)
                    
                    for file_info in all_files:
                        if is_task_stopped(task_id):
                            break
                        
                        file_id = file_info.get('file_id')
                        file_name = file_info.get('name', '')
                        file_size = file_info.get('size', 0)
                        
                        if file_id:
                            add_task_log(task_id, f"      📥 下载文件: {file_name[:40]}...")
                            
                            # 检查是否需要长休眠
                            if request_count > 0 and request_count % items_per_batch == 0:
                                sleep_time = random.uniform(long_sleep_min, long_sleep_max)
                                add_task_log(task_id, f"      😴 已完成 {request_count} 次请求，休眠 {sleep_time:.1f} 秒...")
                                await asyncio.sleep(sleep_time)
                            
                            delay = random.uniform(crawl_interval_min, crawl_interval_max)
                            await asyncio.sleep(delay)
                            
                            try:
                                result = await _download_column_file(
                                    group_id, file_id, file_name, file_size,
                                    topic_id, db, headers, task_id
                                )
                                if result == "downloaded":
                                    files_count += 1
                                    request_count += 1
                                    add_task_log(task_id, "         ✅ 文件下载成功")
                                elif result == "skipped":
                                    files_skipped += 1
                                # "skipped" 时日志已在函数内输出
                            except Exception as fe:
                                log_exception(f"文件下载失败: file_id={file_id}, file_name={file_name}, topic_id={topic_id}")
                                add_task_log(task_id, f"         ⚠️ 文件下载失败: {fe}")
                
                # 下载图片
                if cache_images:
                    talk = topic_detail.get('talk', {}) if 'talk' in topic_detail else {}
                    topic_images = talk.get('images', [])
                    
                    for image in topic_images:
                        if is_task_stopped(task_id):
                            break
                        
                        original_url = image.get('original', {}).get('url')
                        image_id = image.get('image_id')
                        
                        if original_url and image_id:
                            try:
                                cache_manager = get_image_cache_manager(group_id)
                                success, local_path, error_msg = cache_manager.download_and_cache(
                                    original_url, group_id=str(group_id)
                                )
                                if success and local_path:
                                    db.update_image_local_path(image_id, str(local_path))
                                    images_count += 1
                                elif error_msg:
                                    add_task_log(task_id, f"      ⚠️ 图片下载失败: {error_msg}")
                            except Exception as ie:
                                log_exception(f"图片下载失败: image_id={image_id}, url={original_url}")
                                add_task_log(task_id, f"      ⚠️ 图片下载失败: {ie}")
                
                # 处理视频
                talk_for_video = topic_detail.get('talk', {}) if 'talk' in topic_detail else {}
                video = talk_for_video.get('video')
                
                if video and video.get('video_id'):
                    video_id = video.get('video_id')
                    video_size = video.get('size', 0)
                    video_duration = video.get('duration', 0)
                    cover = video.get('cover', {})
                    cover_url = cover.get('url')
                    
                    add_task_log(task_id, f"      🎬 发现视频: ID={video_id}, 大小={video_size/(1024*1024):.1f}MB, 时长={video_duration}秒")
                    
                    # 缓存视频封面（跟随图片缓存选项）
                    if cache_images and cover_url:
                        try:
                            cache_manager = get_image_cache_manager(group_id)
                            success, cover_local, error_msg = cache_manager.download_and_cache(cover_url)
                            if success and cover_local:
                                # 视频不再入 videos 表，封面仅作为文件缓存保留
                                add_task_log(task_id, "      ✅ 视频封面缓存成功")
                            elif error_msg:
                                log_warning(f"视频封面缓存失败: video_id={video_id}, url={cover_url}, error={error_msg}")
                                add_task_log(task_id, f"      ⚠️ 视频封面缓存失败: {error_msg}")
                        except Exception as ve:
                            log_exception(f"视频封面缓存失败: video_id={video_id}, url={cover_url}")
                            add_task_log(task_id, f"      ⚠️ 视频封面缓存失败: {ve}")
                    
                    # 视频自 v1.0.0 起不下载、不入库：只缓存封面，不请求 m3u8、不调 ffmpeg
                    add_task_log(task_id, "      ⏭️ 视频不下载（仅保留封面缓存）")
                
                # 更新进度
                update_task(task_id, "running", f"进度: {details_count} 篇文章, {files_count} 个文件, {videos_count} 个视频, {images_count} 张图片")
        
        # 完成
        add_task_log(task_id, "")
        add_task_log(task_id, "=" * 50)
        add_task_log(task_id, "🎉 专栏采集完成！")
        add_task_log(task_id, "📊 统计:")
        add_task_log(task_id, f"   📁 专栏目录: {columns_count} 个")
        add_task_log(task_id, f"   📝 文章列表: {topics_count} 篇")
        add_task_log(task_id, f"   📄 文章详情: {details_count} 篇（含刷新已存在）")
        add_task_log(task_id, f"   📥 下载文件: {files_count} 个" + (f" (跳过 {files_skipped} 个已存在)" if files_skipped > 0 else ""))
        add_task_log(task_id, f"   🎬 下载视频: {videos_count} 个" + (f" (跳过 {videos_skipped} 个已存在)" if videos_skipped > 0 else ""))
        add_task_log(task_id, f"   🖼️ 下载图片: {images_count} 张")
        add_task_log(task_id, f"   📡 总请求数: {request_count} 次")
        add_task_log(task_id, "=" * 50)
        
        db.update_crawl_log(log_id, columns_count=columns_count, topics_count=topics_count,
                          details_count=details_count, files_count=files_count, status='completed')

        result_msg = f"采集完成: {columns_count} 个专栏, {details_count} 篇文章（含刷新）, {files_count} 个文件, {videos_count} 个视频"
        trigger_crawl_image_backfill(group_id, source_task_id=task_id)
        update_task(task_id, "completed", result_msg)
        
    except Exception as e:
        error_msg = str(e)
        add_task_log(task_id, "")
        add_task_log(task_id, f"❌ 采集失败: {error_msg}")
        update_task(task_id, "failed", f"采集失败: {error_msg}")
        
        try:
            if db and log_id:
                db.update_crawl_log(log_id, status='failed', error_message=error_msg)
        except Exception:
            pass
    finally:
        if db is not None:
            try:
                db.close()
            except Exception as exc:
                log_warning(f"关闭专栏数据库失败: group_id={group_id}, error={exc}")


def _write_column_file_part(response, part_path: str, expected_size: int, task_id: Optional[str]) -> int:
    """流式写入临时文件并限制大小；调用方负责关闭响应和原子替换。"""
    max_bytes = min(expected_size if expected_size > 0 else 2 * 1024 ** 3, 4 * 1024 ** 3)
    total = 0
    try:
        with open(part_path, "wb") as output:
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if not chunk:
                    continue
                if task_id and is_task_stopped(task_id):
                    raise RuntimeError("任务已停止")
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError("专栏文件超过大小限制")
                output.write(chunk)
    except Exception:
        if os.path.exists(part_path):
            os.remove(part_path)
        raise
    if expected_size > 0 and total != expected_size:
        if os.path.exists(part_path):
            os.remove(part_path)
        raise IOError(f"文件下载不完整: 预期 {expected_size} 字节，实际 {total} 字节")
    if total <= 0:
        if os.path.exists(part_path):
            os.remove(part_path)
        raise IOError("文件下载内容为空")
    return total


async def _download_column_file(group_id: str, file_id: int, file_name: str, file_size: int,
                                topic_id: int, db: ZSXQColumnsDatabase, headers: dict, task_id: Optional[str] = None) -> str:
    """下载专栏文件
    
    Returns:
        str: "downloaded" 表示新下载, "skipped" 表示已存在跳过, 或抛出异常
    """
    # 先检查本地文件是否已存在
    path_manager = get_db_path_manager()
    group_dir = path_manager.get_group_dir(group_id)
    downloads_dir = os.path.join(group_dir, "column_downloads")
    # 远端返回的文件名不可信：统一取 basename，防止 ../ 或绝对路径越界写入
    safe_file_name = os.path.basename(str(file_name or "").replace("\\", "/"))
    if safe_file_name in ("", ".", ".."):
        safe_file_name = f"file_{file_id}"
    local_path = os.path.join(downloads_dir, safe_file_name)
    
    # 如果文件已存在且大小匹配，跳过下载
    if os.path.exists(local_path):
        existing_size = os.path.getsize(local_path)
        if existing_size == file_size or (file_size == 0 and existing_size > 0):
            db.update_file_download_status(file_id, 'completed', local_path)
            if task_id:
                add_task_log(task_id, f"         ⏭️ 文件已存在，跳过下载 ({existing_size/(1024*1024):.2f}MB)")
            return "skipped"
    
    # 获取下载URL（带重试机制）
    download_url = f"https://api.zsxq.com/v2/files/{file_id}/download_url"
    max_retries = GLOBAL_API_MAX_RETRIES
    real_url = None
    cookie = headers.get('Cookie') or headers.get('cookie') or ''
    mobile_api_headers = build_zsxq_mobile_headers(cookie, group_id) if cookie else headers
    mobile_stream_headers = build_zsxq_file_stream_headers(cookie, group_id, include_cookie=False) if cookie else headers
    
    for retry in range(max_retries):
        try:
            resp = await async_requests_get(download_url, headers=mobile_api_headers, timeout=30)
        except Exception as req_err:
            if retry < max_retries - 1:
                wait_time = 2 if retry < 3 else (5 if retry < 6 else 10)
                await asyncio.sleep(wait_time)
                continue
            log_exception(f"获取下载链接请求异常: file_id={file_id}")
            raise Exception(f"获取下载链接请求异常: {req_err}")
        
        if resp.status_code != 200:
            if retry < max_retries - 1:
                wait_time = 2 if retry < 3 else (5 if retry < 6 else 10)
                await asyncio.sleep(wait_time)
                continue
            error_msg = f"获取下载链接失败: HTTP {resp.status_code}, URL={download_url}, Response={resp.text[:500] if resp.text else 'empty'}"
            log_error(error_msg)
            raise Exception(error_msg)
        
        data = resp.json()
        if not data.get('succeeded'):
            error_code = data.get('code')
            error_message = data.get('error_message', '未知错误')
            
            if should_retry_api_code(error_code, retry, max_retries):
                wait_time = retry_wait_seconds(retry)
                await asyncio.sleep(wait_time)
                continue

            if is_global_retry_code(error_code):
                log_error(f"获取下载链接重试{max_retries}次后仍失败: file_id={file_id}, code={error_code}")
                raise Exception(f"获取下载链接失败，重试{max_retries}次后仍遇到反爬限制")
            elif is_mobile_only_error(error_code, error_message):
                error_msg = f"移动端请求画像仍被拒绝: code={error_code}, message={error_message}, file_id={file_id}, file_name={file_name}"
                log_error(error_msg)
                raise Exception(f"Mobile profile rejected: {error_message} (code={error_code})")
            else:
                error_msg = f"获取下载链接失败: code={error_code}, message={error_message}, file_id={file_id}, file_name={file_name}"
                log_error(error_msg)
                raise Exception(f"获取下载链接失败: {error_message} (code={error_code})")
        else:
            real_url = data.get('resp_data', {}).get('download_url')
            break
    
    if not real_url:
        raise Exception("下载链接为空")
    _validate_public_https_url(real_url)

    os.makedirs(downloads_dir, exist_ok=True)
    
    # 下载文件（带重试机制，处理 SSL 错误等网络问题）
    download_retries = 3
    last_error = None
    
    for download_attempt in range(download_retries):
        file_resp = None
        try:
            file_resp = await _async_get_public_https(real_url, headers=mobile_stream_headers, stream=True, timeout=300)
            if file_resp.status_code in [401, 403] and cookie:
                file_resp.close()
                cookie_stream_headers = build_zsxq_file_stream_headers(cookie, group_id, include_cookie=True)
                file_resp = await _async_get_public_https(real_url, headers=cookie_stream_headers, stream=True, timeout=300)
            if file_resp.status_code == 200:
                part_path = f"{local_path}.{os.getpid()}.{download_attempt}.part"
                try:
                    await asyncio.to_thread(_write_column_file_part, file_resp, part_path, file_size, task_id)
                    os.replace(part_path, local_path)
                finally:
                    if os.path.exists(part_path):
                        os.remove(part_path)
                db.update_file_download_status(file_id, 'completed', local_path)
                return "downloaded"
            else:
                last_error = f"HTTP {file_resp.status_code}"
                if download_attempt < download_retries - 1:
                    log_warning(f"文件下载失败 (尝试 {download_attempt + 1}/{download_retries}): {last_error}, file_id={file_id}")
                    await asyncio.sleep(2 * (download_attempt + 1))  # 递增等待
                    continue
        except requests.exceptions.SSLError as ssl_err:
            last_error = f"SSL错误: {ssl_err}"
            if download_attempt < download_retries - 1:
                log_warning(f"文件下载SSL错误 (尝试 {download_attempt + 1}/{download_retries}): file_id={file_id}, error={ssl_err}")
                await asyncio.sleep(3 * (download_attempt + 1))  # SSL错误等待更久
                continue
        except requests.exceptions.RequestException as req_err:
            last_error = f"网络错误: {req_err}"
            if download_attempt < download_retries - 1:
                log_warning(f"文件下载网络错误 (尝试 {download_attempt + 1}/{download_retries}): file_id={file_id}, error={req_err}")
                await asyncio.sleep(2 * (download_attempt + 1))
                continue
        finally:
            if file_resp is not None:
                file_resp.close()
    
    # 所有重试都失败
    db.update_file_download_status(file_id, 'failed')
    raise Exception(f"下载失败 (重试{download_retries}次): {last_error}")


async def _download_column_video(group_id: str, video_id: int, video_size: int, video_duration: int,
                                 topic_id: int, db: ZSXQColumnsDatabase, headers: dict, task_id: Optional[str] = None) -> str:
    """下载专栏视频（m3u8格式）

    已停用：v1.0.0 起视频不下载、不入库，采集流程不再调用本函数；
    保留实现仅用于手工排查，不要在新流程里重新启用。
    
    Returns:
        str: "downloaded" 表示新下载, "skipped" 表示已存在跳过, 或抛出异常
    """
    import subprocess
    
    # 先检查本地视频是否已存在
    path_manager = get_db_path_manager()
    group_dir = path_manager.get_group_dir(group_id)
    videos_dir = os.path.join(group_dir, "column_videos")
    video_filename = f"video_{video_id}.mp4"
    local_path = os.path.join(videos_dir, video_filename)
    
    # 如果视频已存在且大小>0，跳过下载
    if os.path.exists(local_path):
        existing_size = os.path.getsize(local_path)
        if existing_size > 0:
            db.update_video_download_status(video_id, 'completed', '', local_path)
            if task_id:
                add_task_log(task_id, f"         ⏭️ 视频已存在，跳过下载 ({existing_size/(1024*1024):.1f}MB)")
            return "skipped"
    
    # 获取视频URL（带重试机制）
    video_url_api = f"https://api.zsxq.com/v2/videos/{video_id}/url"
    max_retries = GLOBAL_API_MAX_RETRIES
    m3u8_url = None
    cookie = headers.get('Cookie') or headers.get('cookie') or ''
    mobile_api_headers = build_zsxq_mobile_headers(cookie, group_id) if cookie else headers
    
    for retry in range(max_retries):
        try:
            resp = await async_requests_get(video_url_api, headers=mobile_api_headers, timeout=30)
        except Exception as req_err:
            if retry < max_retries - 1:
                wait_time = 2 if retry < 3 else (5 if retry < 6 else 10)
                await asyncio.sleep(wait_time)
                continue
            log_exception(f"获取视频链接请求异常: video_id={video_id}")
            raise Exception(f"获取视频链接请求异常: {req_err}")
        
        if resp.status_code != 200:
            if retry < max_retries - 1:
                wait_time = 2 if retry < 3 else (5 if retry < 6 else 10)
                await asyncio.sleep(wait_time)
                continue
            error_msg = f"获取视频链接失败: HTTP {resp.status_code}, URL={video_url_api}, Response={resp.text[:500] if resp.text else 'empty'}"
            log_error(error_msg)
            raise Exception(error_msg)
        
        data = resp.json()
        if not data.get('succeeded'):
            error_code = data.get('code')
            error_message = data.get('error_message', '未知错误')
            
            if should_retry_api_code(error_code, retry, max_retries):
                wait_time = retry_wait_seconds(retry)
                await asyncio.sleep(wait_time)
                continue

            if is_global_retry_code(error_code):
                log_error(f"获取视频链接重试{max_retries}次后仍失败: video_id={video_id}, code={error_code}")
                raise Exception(f"获取视频链接失败，重试{max_retries}次后仍遇到反爬限制")
            elif is_mobile_only_error(error_code, error_message):
                error_msg = f"移动端请求画像仍被拒绝: code={error_code}, message={error_message}, video_id={video_id}, topic_id={topic_id}"
                log_error(error_msg)
                raise Exception(f"Mobile profile rejected: {error_message} (code={error_code})")
            else:
                error_msg = f"获取视频链接失败: code={error_code}, message={error_message}, video_id={video_id}, topic_id={topic_id}"
                log_error(error_msg)
                raise Exception(f"获取视频链接失败: {error_message} (code={error_code})")
        else:
            m3u8_url = data.get('resp_data', {}).get('url')
            break
    
    if not m3u8_url:
        raise Exception("视频链接为空")
    _validate_public_https_url(m3u8_url)

    os.makedirs(videos_dir, exist_ok=True)
    
    # 更新状态为下载中
    db.update_video_download_status(video_id, 'downloading', m3u8_url)
    
    # 使用 ffmpeg 下载到 .part，只有退出码为 0 且文件非空才原子替换。
    part_path = f"{local_path}.{os.getpid()}.part.mp4"
    process = None
    stderr_file = tempfile.TemporaryFile(mode="w+b")
    max_output_bytes = 4 * 1024 ** 3
    try:
        ffmpeg_path = _resolve_ffmpeg_path()
        ffmpeg_check = subprocess.run(
            [ffmpeg_path, "-version"], capture_output=True, text=True, timeout=10, check=False,
        )
        if ffmpeg_check.returncode != 0:
            raise RuntimeError("ffmpeg not available")

        ffmpeg_headers = ""
        ffmpeg_header_map = build_zsxq_mobile_headers(cookie, group_id, include_host=False) if cookie else headers
        # Cookie/Origin 会随 ffmpeg 应用到所有 HLS 子资源，不能带上去；签名 URL 自行承载授权。
        for header_name in ["Referer", "User-Agent", "Accept-Language"]:
            header_value = ffmpeg_header_map.get(header_name) or ffmpeg_header_map.get(header_name.lower())
            if header_value:
                ffmpeg_headers += f"{header_name}: {header_value}\r\n"

        cmd = [
            ffmpeg_path, "-nostdin", "-y", "-loglevel", "error",
            "-headers", ffmpeg_headers,
            "-protocol_whitelist", "https,tcp,tls,crypto", "-i", m3u8_url,
            "-c", "copy", "-bsf:a", "aac_adtstoasc", part_path,
        ]
        log_info(f"开始下载视频: video_id={video_id}")
        if task_id:
            add_task_log(task_id, f"         🎬 开始下载视频 (预计时长: {video_duration}秒, 大小: {video_size/(1024*1024):.1f}MB)")

        process = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=stderr_file, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        deadline = time.monotonic() + 3600
        last_log_time = time.monotonic()
        while process.poll() is None:
            if task_id and is_task_stopped(task_id):
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                raise RuntimeError("任务已停止")
            if time.monotonic() >= deadline:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                raise TimeoutError("视频下载超过 1 小时限制")
            if os.path.exists(part_path) and os.path.getsize(part_path) > max_output_bytes:
                process.kill()
                process.wait(timeout=5)
                raise ValueError("视频超过 4GB 大小限制")
            now = time.monotonic()
            if task_id and now - last_log_time >= 5:
                add_task_log(task_id, f"         ⏳ 视频下载中... (已用时 {int(now - (deadline - 3600))}秒)")
                last_log_time = now
            await asyncio.sleep(0.5)

        returncode = process.wait(timeout=5)
        if returncode != 0:
            stderr_file.seek(0)
            stderr_text = stderr_file.read().decode("utf-8", errors="replace")[-2000:]
            raise RuntimeError(f"ffmpeg 退出码 {returncode}: {stderr_text.strip()[-300:]}")
        if not os.path.exists(part_path) or os.path.getsize(part_path) <= 0:
            raise RuntimeError("ffmpeg 未生成有效视频文件")
        if os.path.getsize(part_path) > max_output_bytes:
            raise ValueError("视频超过 4GB 大小限制")
        os.replace(part_path, local_path)
        db.update_video_download_status(video_id, 'completed', m3u8_url, local_path)
        final_size = os.path.getsize(local_path)
        log_info(f"视频下载成功: video_id={video_id}, size={final_size}")
        if task_id:
            add_task_log(task_id, f"         ✅ 视频下载完成 ({final_size/(1024*1024):.1f}MB)")
        return "downloaded"
    except FileNotFoundError:
        db.update_video_download_status(video_id, 'pending_manual', m3u8_url)
        m3u8_link_file = os.path.join(videos_dir, f"video_{video_id}.m3u8.txt")
        with open(m3u8_link_file, 'w', encoding='utf-8') as f:
            f.write(f"Video ID: {video_id}\nDuration: {video_duration} seconds\nSize: {video_size} bytes\nM3U8 URL: {m3u8_url}\n")
        raise Exception("ffmpeg未安装，已保存m3u8链接到文件，请手动下载")
    except (TimeoutError, subprocess.TimeoutExpired) as exc:
        db.update_video_download_status(video_id, 'failed', m3u8_url)
        raise Exception("视频下载超时") from exc
    except Exception:
        db.update_video_download_status(video_id, 'failed', m3u8_url)
        raise
    finally:
        if process is not None and process.poll() is None:
            try:
                process.kill()
                process.wait(timeout=5)
            except Exception:
                pass
        stderr_file.close()
        if os.path.exists(part_path):
            try:
                os.remove(part_path)
            except OSError:
                pass


@app.get("/api/groups/{group_id}/columns/stats")
def get_columns_stats(group_id: str):
    """获取专栏统计信息"""
    try:
        db = get_columns_db(group_id)
        stats = db.get_stats(int(group_id))
        db.close()
        return stats
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取专栏统计失败: {str(e)}")


@app.delete("/api/groups/{group_id}/columns/all")
def delete_all_columns(group_id: str):
    """删除群组的所有专栏数据"""
    try:
        db = get_columns_db(group_id)
        stats = db.clear_all_data(int(group_id))
        db.close()
        return {
            "success": True,
            "message": "已清空专栏数据",
            "deleted": stats
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"删除专栏数据失败: {str(e)}")


@app.get("/api/groups/{group_id}/columns/topics/{topic_id}/comments")
async def get_column_topic_full_comments(group_id: str, topic_id: str):
    """获取专栏文章的完整评论列表（从API实时获取并持久化到数据库）"""
    try:
        # 账号探测与 Cookie 解析是同步 IO，放到线程池，避免冻结事件循环
        cookie = await asyncio.to_thread(get_cookie_for_group, group_id)
        if not cookie:
            raise HTTPException(status_code=400, detail="No valid cookie found for this group")
        # 使用与专栏采集相同的请求头构建方式
        headers = build_stealth_headers(cookie)

        # 获取完整评论（参数与官网一致）
        comments_url = f"https://api.zsxq.com/v2/topics/{topic_id}/comments?sort=asc&count=30&with_sticky=true"
        log_info(f"Fetching comments from: {comments_url}")
        resp = await async_requests_get(comments_url, headers=headers, timeout=30)

        if resp.status_code != 200:
            log_error(f"Failed to fetch comments: HTTP {resp.status_code}, response={resp.text[:500] if resp.text else 'empty'}")
            raise HTTPException(status_code=resp.status_code, detail=f"Failed to fetch comments: HTTP {resp.status_code}")

        data = resp.json()
        log_debug(f"Comments API response: succeeded={data.get('succeeded')}, resp_data keys={list(data.get('resp_data', {}).keys()) if data.get('resp_data') else 'None'}")

        if not data.get('succeeded'):
            # 尝试多种错误消息格式
            resp_data = data.get('resp_data', {})
            error_msg = resp_data.get('message') or resp_data.get('error_msg') or data.get('error_msg') or data.get('message')
            error_code = resp_data.get('code') or resp_data.get('error_code') or data.get('code')
            log_error(f"Comments API failed: code={error_code}, message={error_msg}, full_response={json.dumps(data, ensure_ascii=False)[:500]}")
            raise HTTPException(status_code=400, detail=f"API error: {error_msg or 'Request failed'} (code: {error_code})")

        comments = data.get('resp_data', {}).get('comments', [])

        # 处理评论数据，包括 replied_comments
        processed_comments = []
        for comment in comments:
            processed = {
                'comment_id': comment.get('comment_id'),
                'parent_comment_id': comment.get('parent_comment_id'),
                'text': comment.get('text', ''),
                'create_time': comment.get('create_time'),
                'likes_count': comment.get('likes_count', 0),
                'rewards_count': comment.get('rewards_count', 0),
                'replies_count': comment.get('replies_count', 0),
                'sticky': comment.get('sticky', False),
                'owner': comment.get('owner'),
                'repliee': comment.get('repliee'),
                'images': comment.get('images', []),
            }

            # 处理嵌套的 replied_comments
            replied_comments = comment.get('replied_comments', [])
            if replied_comments:
                processed['replied_comments'] = [
                    {
                        'comment_id': rc.get('comment_id'),
                        'parent_comment_id': rc.get('parent_comment_id'),
                        'text': rc.get('text', ''),
                        'create_time': rc.get('create_time'),
                        'likes_count': rc.get('likes_count', 0),
                        'owner': rc.get('owner'),
                        'repliee': rc.get('repliee'),
                        'images': rc.get('images', []),
                    }
                    for rc in replied_comments
                ]

            processed_comments.append(processed)

        # 持久化评论到数据库
        try:
            db = get_columns_db(group_id)
            saved_count = db.import_comments(int(topic_id), processed_comments)
            db.close()
            log_info(f"Saved {saved_count} comments to database for topic {topic_id}")
        except Exception as e:
            log_error(f"Failed to save comments to database: {e}")
            # 不阻断流程，评论仍然返回给前端

        # 计算总评论数（包括嵌套回复）
        total_count = sum(1 + len(c.get('replied_comments', [])) for c in processed_comments)

        return {
            'success': True,
            'comments': processed_comments,
            'total': total_count
        }

    except HTTPException:
        raise
    except Exception as e:
        log_exception(f"获取专栏完整评论失败: topic_id={topic_id}")
        raise HTTPException(status_code=500, detail=f"获取完整评论失败: {str(e)}")


if __name__ == "__main__":
    import sys
    port = 8208  # 默认端口
    if len(sys.argv) > 2 and sys.argv[1] == "--port":
        try:
            port = int(sys.argv[2])
        except ValueError:
            port = 8208
    log_info(f"启动后端服务: host=127.0.0.1, port={port}")
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None, access_log=False)
    server = uvicorn.Server(config)
    app.state.uvicorn_server = server
    server.run()
