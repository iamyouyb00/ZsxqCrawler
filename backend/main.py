"""
知识星球数据采集器 - FastAPI 后端服务
提供RESTful API接口来操作现有的爬虫功能
"""

import os
import sys
import asyncio
import shutil
import posixpath
import threading
from typing import Dict, Any, Optional, List
from datetime import datetime
from contextlib import asynccontextmanager
import json
import requests

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, Response, FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
import uvicorn
import random
import secrets
import time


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
from .zsxq_interactive_crawler import load_config
from .runtime_settings import (
    RUNTIME_SETTING_DEFAULTS,
)
from .zsxq_database import ZSXQDatabase
from .db_path_manager import get_db_path_manager
from .task_params_store import (
    delete_task_params,
    get_task_params,
)
from . import accounts_sql_manager as accounts_sql_module
from . import account_info_db as account_info_module
from . import image_cache_manager as image_cache_module
from . import image_request_pool as image_request_pool
from . import image_backfill_progress as image_backfill_progress
from . import secret_store
from .runtime_state import (
    _local_groups_cache,
    # 回归用例从 main 读组任务租约表（校验互斥/继承），保留别名。
    _active_group_tasks,  # noqa: F401
    _background_asyncio_task_ids,
    _background_asyncio_tasks,
    _background_threads,
    _group_mutations_in_progress,
    _shutdown_event,
    _task_worker_events,
    current_tasks,
    # export_state / export_state_lock 由 export_routes 使用；main 保留同名引用是
    # 对外兼容面（测试与外部读 backend.main.export_state 拿的就是同一个 dict）。
    export_state,  # noqa: F401
    export_state_lock,  # noqa: F401
    file_downloader_instances,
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
# set_export_state 已随导出域搬到 export_routes，这里不再保留别名。
from .runtime_state import (  # noqa: E402
    bump_data_revision,
    get_data_revision,
)
# 爬虫单例与账号 / Cookie 解析在 backend/crawler_registry.py：它决定「用哪个 Cookie、
# 哪个爬虫实例、哪个群归哪个账号」，是首页、采集、下载、导出清单的共同入口。
# 账号探测要拉群列表（走出网层），通过 crawler_registry.configure() 注入 fetch_home_groups。
from . import crawler_registry  # noqa: E402
from .crawler_registry import (  # noqa: E402
    clear_account_detect_cache,
    get_crawler_safe,
    get_primary_cookie,
    heal_config_cookie as _heal_config_cookie,
    is_configured,
)
# 归档包（导出/导入）共用工具层在 backend/archive_utils.py：路径安全、群元信息合并、
# manifest 组装与 zip 打包。main 内保留原名别名，调用点不变。
from . import archive_utils  # noqa: E402
from .archive_utils import (  # noqa: E402
    account_group_to_meta as _account_group_to_meta,
    get_output_dir as _get_output_dir,
    is_safe_zip_path as _is_safe_zip_path,
    zip_directory_with_manifest as _zip_directory_with_manifest,
)
# 使用SQL账号管理器
from .accounts_sql_manager import get_accounts_sql_manager
from .logger_config import (
    bind_context,
    ensure_configured,
    log_error,
    log_info,
    log_warning,
    read_task_log_file,
)
from .zsxq_retry import (
    normalize_error_code,
)
from . import rate_limit_guard

# 通用出网/缓存/打开数据库工具在 crawl_helpers（专栏域、图片域共用）。
# 这里保留同名别名：main 内 100+ 处调用点一行未改，且与各路由域共用同一份缓存状态。
from .crawl_helpers import (  # noqa: E402
    _apply_probe_gate,
    _note_rate_limit,
    _open_local_topics_db,
    _runtime_settings,
    build_stealth_headers,
    # 回归用例从 main 读这个别名（清缓存语义只在测试里用），保留导出。
    clear_page_outbound_cache,  # noqa: F401
    )
# 任务框架（任务生命周期、日志窗口、SSE 广播、后台登记、出网并发闸）在 task_runtime。
# 状态容器仍在 runtime_state，本模块与 task_runtime 引用同一批对象；main 保留同名别名，
# 100+ 处调用点一行未改。两项 main 侧能力（专栏时间进度校验、群缓存失效）见文件末尾 configure。
from . import task_runtime  # noqa: E402
from .task_runtime import (  # noqa: E402
    # 回归用例从 main 读这份白名单（校验 scheduled_cycle 之类不进队列），保留别名。
    _OUTBOUND_TASK_TYPES,  # noqa: F401
    _ensure_no_active_group_task,
    _log_absolute_range,
    _restore_task_logs_from_disk,
    _spawn_background_task,
    _spawn_task_worker,
    # TASK_LOG_MEMORY_LIMIT 本模块已不再使用，但回归用例通过 main 读/改它（打桩口径），保留别名。
    TASK_LOG_MEMORY_LIMIT,  # noqa: F401
    add_task_log,
    complete_crawl_task,
    create_task,
    get_active_task_ids,
    is_task_stopped,
    pause_task,
    resume_task,
    stop_task,
    update_task,
)
from .zsxq_markdown_exporter import (
    safe_filename,
    topic_detail_to_markdown,
    write_temp_topic_archive,
)
from .config_writer import (
    get_writable_config_path as _get_writable_config_path,
    read_config_text as _read_config_text,
    upsert_toml_value as _upsert_toml_value,
)
from .schedule_manager import (
    ScheduleManager,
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

from .cache_routes import router as cache_router  # noqa: E402
from .license_routes import require_export_license, router as license_router  # noqa: E402
from . import export_routes  # noqa: E402
from .mcp_routes import router as mcp_router  # noqa: E402
from .settings_routes import router as settings_router  # noqa: E402
from . import settings_routes as settings_routes_module  # noqa: E402

app.include_router(cache_router)
app.include_router(license_router)
app.include_router(mcp_router)
app.include_router(settings_router)
# 收藏域路由在 favorites_routes（本地收藏 ∪ 平台收藏缓存、缺失正文补采）。
# 它要的 main 侧能力（本地库、隐蔽头、风速控、可中断等待、任务框架入口）
# 在文件末尾 configure 注入——那些函数都定义在下方，这里只能先挂路由。
from . import favorites_routes  # noqa: E402

app.include_router(favorites_routes.router)
# 导入域路由在 import_routes（包校验 / 预览 / 确认 / 报告）。
# 它要的 main 侧能力（本地群扫描、群元信息落盘、任务占用检查）在文件末尾 configure 注入。
from . import import_routes  # noqa: E402

app.include_router(import_routes.router)
# 统计与本地数据域在 stats_routes（数据库总量、重置全部本地数据）。
from . import stats_routes  # noqa: E402

app.include_router(stats_routes.router)
# 定时调度域在 schedule_routes（定时设置、立即执行、跳过时段、定时轮次）。
from . import schedule_routes  # noqa: E402

app.include_router(schedule_routes.router)
from . import columns_routes  # noqa: E402
app.include_router(columns_routes.router)
from . import image_routes  # noqa: E402
from .image_routes import (  # noqa: E402
    _clear_group_image_cache,
    _get_topic_image_status,
    _topic_image_downloader,
    _validate_topic_image_topic,
    _wait_or_stop,
    proxy_image,
    resume_incomplete_image_backfills,
    trigger_crawl_image_backfill,
)
app.include_router(image_routes.router)
from . import topic_routes  # noqa: E402
app.include_router(topic_routes.router)
from . import file_routes  # noqa: E402
app.include_router(file_routes.router)
from . import account_routes  # noqa: E402
app.include_router(account_routes.router)
from . import crawl_routes  # noqa: E402
app.include_router(crawl_routes.router)
from . import group_routes  # noqa: E402
app.include_router(group_routes.router)
from .schedule_routes import trigger_scheduled_cycle  # noqa: E402
# 导出域路由在 export_routes；它需要的两处 main 侧能力（后台协程登记、出网清单）
# 在 _build_export_manifest 定义之后通过 configure 注入，见该函数处的说明。
app.include_router(export_routes.router)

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


# 全局变量：任务序号。爬虫实例与账号/Cookie 解析已移到 backend/crawler_registry.py。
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

# 本地群缓存：唯一真值在 runtime_state（统计域与群列表共用同一份）。
# 目录扫描 TTL 与群目录占用 TTL 已随采集/群列表域搬到 crawl_routes（第十二刀）。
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


# config.toml 读写（_toml_literal / _upsert_toml_value / _get_writable_config_path
# / _read_config_text）实现在 backend/config_writer.py，这里用别名导入保留旧调用名。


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

# 采集/下载日志中的进度特征：页面 3/10、检查页面 3、下载器 【3/10】/【第3个文件】


_restore_task_logs_from_disk()


        # 保留 task_logs/task_log_metadata，历史日志入口仍可列出并查看


# 区分“未传 result”与“显式传 None”：状态变更不应清空已产出结果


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


def remove_sqlite_file(db_path: str) -> bool:
    removed = False
    for path in (db_path, f"{db_path}-wal", f"{db_path}-shm"):
        if os.path.exists(path):
            os.remove(path)
            removed = True
    return removed

def close_runtime_handles() -> None:
    crawler = crawler_registry.get_crawler_instance()
    if crawler:
        try:
            if hasattr(crawler, "file_downloader") and crawler.file_downloader:
                if hasattr(crawler.file_downloader, "file_db") and crawler.file_downloader.file_db:
                    crawler.file_downloader.file_db.close()
        except Exception as e:
            print(f"⚠️ 关闭全局文件数据库连接失败: {e}")
        try:
            if hasattr(crawler, "db") and crawler.db:
                crawler.db.close()
        except Exception as e:
            print(f"⚠️ 关闭全局话题数据库连接失败: {e}")
        crawler_registry.reset_crawler()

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


# 需要串行化的后台出网任务类型：这些任务都会持续打平台 API，
# 同时跑多路最容易触发 1059。导出（pdf_export）与单文件下载不出网 API，不在此列。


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


def _build_export_manifest(export_type: str, source_path: str, archive_root: str,
                           groups: List[Dict[str, str]],
                           data_size_bytes: Optional[int] = None) -> Dict[str, Any]:
    """导出清单：账号侧元信息（成员数、试用期）要出网，由 main 取好后注入 archive_utils。"""
    return archive_utils.build_export_manifest(
        export_type,
        source_path,
        archive_root,
        groups,
        data_size_bytes,
        account_meta_map=_load_account_groups_meta_map(),
    )


# 装配导出域：清单要出网、后台协程要登记进 main 的任务集合，这两项只能由 main 提供。
export_routes.configure(
    spawn_task=_spawn_background_task,
    build_manifest=_build_export_manifest,
)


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


# MCP 图标与接入提示词已移到 backend/mcp_routes.py（只依赖 packaged_path）。


# MCP 提示词模板已移到 backend/mcp_routes.py 的 build_mcp_install_prompt()。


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
        crawler_registry.reset_crawler()
        clear_account_detect_cache()

        return {"message": "配置更新成功", "success": True}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"更新配置失败: {str(e)}")


def _ensure_no_active_tasks() -> None:
    with task_state_lock:
        active = [
            task_id for task_id, task in current_tasks.items()
            if task.get("status") in {"pending", "running", "paused", "stopping"}
        ]
        if active:
            raise HTTPException(status_code=409, detail=f"存在正在运行的任务，请先停止后再重置: {', '.join(active)}")
        _group_mutations_in_progress.add("*")


# 账号管理 API


# 账号"自我信息"持久化 (/v3/users/self)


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


def _topic_time_reached_window(topic_time: str, window: str) -> bool:
    """最新话题时间是否进入当前时段，区分“采到本时段新话题”与“只补到历史话题”。"""
    if not topic_time or not window:
        return False
    start = str(window).split("-")[0].strip()
    if ":" not in start:
        return True
    threshold = f"{datetime.now().date().isoformat()}T{start.zfill(5)}:00"
    return topic_time[:19] >= threshold


# 群组相关辅助函数
def fetch_groups_from_api(cookie: str) -> List[dict]:
    """从知识星球API获取群组列表"""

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


# 文件相关API路由


# 数据查询API路由


# 群组相关API端点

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

# 手动「同步账号信息」的冷却：连点按钮不应该打出一串平台请求。

# 装配 crawler_registry 与 settings_routes：账号探测要拉群列表（fetch_home_groups 带 TTL
# 缓存、风控冷却与出网闸门），设置面板要读写常驻爬虫实例。这两项都在 main，
# 按依赖注入交出，避免新模块反向 import main。
crawler_registry.configure(
    fetch_home_groups=fetch_home_groups,
    clear_home_groups_cache=clear_home_groups_cache,
)
settings_routes_module.configure(get_crawler_safe=get_crawler_safe)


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


def _resolve_ffmpeg_path() -> str:
    """只接受显式绝对路径或 PATH 中的绝对可执行文件，禁止当前目录程序劫持。"""
    configured = os.environ.get("ZSXQ_FFMPEG_PATH", "").strip()
    candidate = configured or shutil.which("ffmpeg")
    if not candidate:
        raise FileNotFoundError("ffmpeg not available")
    if not os.path.isabs(candidate) or not os.path.isfile(candidate):
        raise FileNotFoundError("ffmpeg 路径必须是已存在的绝对文件路径")
    return candidate


# 单个话题采集 API

# 标签相关API端点


# 话题/作者已永久不可用的业务码：1007=话题不存在或已删除，1011=作者已被拉黑。
# 命中即标记图片不可恢复并跳过，绝不能当普通失败反复重试。
# 常量本体在 zsxq_retry（收藏域也要用），这里保留同名别名，调用点一行未改。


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


# 图片文件缓存的统计与清理已移到 backend/cache_routes.py。


# 与 backend/crawl_pacing.py 共用同一份默认值，避免面板与实际节奏不一致

# 采集/后台刷新设置的路由与字段中文名已移到 backend/settings_routes.py。


# 采集设置 / 后台刷新设置 / 风控冷却快照三条路由已移到 backend/settings_routes.py。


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
# =========================
# 自动账号匹配缓存与辅助函数
# =========================
# =========================
# 新增：按时间区间爬取
# =========================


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


# 装配收藏域：它只用这些 main 侧能力（其余都是独立模块）。
# 放在文件末尾是因为 _open_local_topics_db / build_stealth_headers / _wait_or_stop /
# 任务框架五件套都定义在上方更靠后的位置，模块级执行到这里才全部绑定完成。
favorites_routes.configure(
    open_local_topics_db=_open_local_topics_db,
    build_stealth_headers=build_stealth_headers,
    note_rate_limit=_note_rate_limit,
    wait_or_stop=_wait_or_stop,
    create_task=create_task,
    update_task=update_task,
    add_task_log=add_task_log,
    is_task_stopped=is_task_stopped,
    complete_crawl_task=complete_crawl_task,
    spawn_task_worker=_spawn_task_worker,
    trigger_crawl_image_backfill=trigger_crawl_image_backfill,
)


# 装配导入域：它只用这三项 main 侧能力（其余都是独立模块）。
# 放在文件末尾是因为 _persist_group_meta_local 定义在上方更靠后的位置。
import_routes.configure(
    scan_local_groups=scan_local_groups,
    get_active_task_ids=get_active_task_ids,
    persist_group_meta_local=_persist_group_meta_local,
)


# 装配任务框架：只有这两项还住在 main。
task_runtime.configure(
    check_topic_time_progress=check_topic_time_progress,
    invalidate_group_storage_cache=_invalidate_group_storage_cache,
)


# 装配统计域：三项 main 侧能力（其余状态都来自 runtime_state）。
stats_routes.configure(
    ensure_no_active_tasks=_ensure_no_active_tasks,
    invalidate_group_storage_cache=_invalidate_group_storage_cache,
    close_runtime_handles=close_runtime_handles,
)


# 装配定时域：ScheduleManager 单例仍由本文件的 lifespan 持有，用 lambda 晚绑定取当前值。
schedule_routes.configure(
    get_schedule_manager=lambda: _schedule_manager,
    topic_time_reached_window=_topic_time_reached_window,
    capture_topic_time_baseline=capture_topic_time_baseline,
    check_topic_time_progress=check_topic_time_progress,
    scan_local_groups=scan_local_groups,
    trigger_crawl_image_backfill=trigger_crawl_image_backfill,
)


# 装配专栏域：导出 ZIP 响应构造与图片入库触发仍住在 main。
columns_routes.configure(
    download_topic_archive_response=_download_topic_archive_response,
    trigger_crawl_image_backfill=trigger_crawl_image_backfill,
)


# 装配图片域：Cookie 健康探测复用 main 的群列表缓存/1059 冷却，入库进度要拿群名称。
image_routes.configure(
    # 晚绑定：图片域调用时从 main 的全局取当前值，测试 patch main.fetch_home_groups 仍然生效。
    fetch_home_groups=lambda *args, **kwargs: fetch_home_groups(*args, **kwargs),
    get_local_group_meta=lambda *args, **kwargs: get_local_group_meta(*args, **kwargs),
)


# 装配话题域：ZIP 导出响应构造与 sqlite 文件清理仍住在 main（群导出/删除群共用同一份）。
topic_routes.configure(
    # 晚绑定：话题导出调用时从 main 的全局取当前值，测试 patch main.* 仍然生效。
    download_topic_archive_response=lambda *args, **kwargs: _download_topic_archive_response(*args, **kwargs),
    remove_sqlite_file=lambda *args, **kwargs: remove_sqlite_file(*args, **kwargs),
)


# 装配文件域：sqlite 文件清理与话题库/删除群共用同一份实现。
file_routes.configure(
    remove_sqlite_file=lambda *args, **kwargs: remove_sqlite_file(*args, **kwargs),
)


# 装配采集/群列表域：缓存 dict 与锁按对象身份绑定（main 侧还会原地改它），函数走晚绑定 lambda。
crawl_routes.configure(
    group_storage_cache=_group_storage_cache,
    group_storage_cache_lock=_group_storage_cache_lock,
    persist_group_meta_local=lambda *args, **kwargs: _persist_group_meta_local(*args, **kwargs),
    capture_topic_time_baseline=lambda *args, **kwargs: capture_topic_time_baseline(*args, **kwargs),
    fetch_home_groups=lambda *args, **kwargs: fetch_home_groups(*args, **kwargs),
    get_local_group_meta=lambda *args, **kwargs: get_local_group_meta(*args, **kwargs),
    scan_local_groups=lambda *args, **kwargs: scan_local_groups(*args, **kwargs),
)


# 装配群详情域：本地群元信息读取与导入域、采集/群列表域共用同一份实现。
group_routes.configure(
    get_local_group_meta=lambda *args, **kwargs: get_local_group_meta(*args, **kwargs),
)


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
