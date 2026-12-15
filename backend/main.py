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

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, FileResponse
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
from .db_path_manager import get_db_path_manager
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
    task_state_lock,
)

# 兼容旧调用名：进度更新函数集中定义在 runtime_state，main 里保留别名。
# set_export_state 已随导出域搬到 export_routes，这里不再保留别名。
from .runtime_state import (  # noqa: E402
    bump_data_revision,
)
# 爬虫单例与账号 / Cookie 解析在 backend/crawler_registry.py：它决定「用哪个 Cookie、
# 哪个爬虫实例、哪个群归哪个账号」，是首页、采集、下载、导出清单的共同入口。
# 账号探测要拉群列表（走出网层），通过 crawler_registry.configure() 注入 fetch_home_groups。
from . import crawler_registry  # noqa: E402
from .crawler_registry import (  # noqa: E402
    clear_account_detect_cache,
    get_crawler_safe,
    heal_config_cookie as _heal_config_cookie,
    is_configured,
)
# 归档包（导出/导入）共用工具层在 backend/archive_utils.py：路径安全、群元信息合并、
# manifest 组装与 zip 打包。main 内保留原名别名，调用点不变。
from . import archive_utils  # noqa: E402
from .archive_utils import (  # noqa: E402
    get_output_dir as _get_output_dir,
    is_safe_zip_path as _is_safe_zip_path,
    zip_directory_with_manifest as _zip_directory_with_manifest,
)
# 使用SQL账号管理器
from .logger_config import (
    bind_context,
    ensure_configured,
    log_error,
    log_info,
    log_warning,
)

# 通用出网/缓存/打开数据库工具在 crawl_helpers（专栏域、图片域共用）。
# 这里保留同名别名：main 内 100+ 处调用点一行未改，且与各路由域共用同一份缓存状态。
from .crawl_helpers import (  # noqa: E402
    _note_rate_limit,
    _open_local_topics_db,
    build_stealth_headers,
    # 回归用例从 main 读这个别名（清缓存语义只在测试里用），保留导出。
    clear_page_outbound_cache,  # noqa: F401
    )
# 任务框架（任务生命周期、日志窗口、SSE 广播、后台登记、出网并发闸）在 task_runtime。
# 状态容器仍在 runtime_state，本模块与 task_runtime 引用同一批对象；main 保留同名别名，
# 100+ 处调用点一行未改。两项 main 侧能力（专栏时间进度校验、群缓存失效）见文件末尾 configure。
from .group_catalog import (  # noqa: E402
    _load_account_groups_meta_map,
    _persist_group_meta_local,
    clear_home_groups_cache,
    fetch_home_groups,
    get_local_group_meta,
    scan_local_groups,
)
from . import task_runtime  # noqa: E402
from .task_runtime import (  # noqa: E402
    # 回归用例从 main 读这份白名单（校验 scheduled_cycle 之类不进队列），保留别名。
    _OUTBOUND_TASK_TYPES,  # noqa: F401
    _ensure_no_active_group_task,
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
    _topic_image_downloader,
    _wait_or_stop,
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
from . import task_api_routes  # noqa: E402
app.include_router(task_api_routes.router)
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


# 本地群缓存：唯一真值在 runtime_state（统计域与群列表共用同一份）。
# 目录扫描 TTL 与群目录占用 TTL 已随采集/群列表域搬到 crawl_routes（第十二刀）。
_group_storage_cache: Dict[str, Any] = {"built_at": 0.0, "sizes": {}}
_group_storage_cache_lock = threading.Lock()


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


# 装配 crawler_registry 与 settings_routes：账号探测要拉群列表（fetch_home_groups 带 TTL
# 缓存、风控冷却与出网闸门），设置面板要读写常驻爬虫实例。这两项都在 main，
# 按依赖注入交出，避免新模块反向 import main。
crawler_registry.configure(
    fetch_home_groups=fetch_home_groups,
    clear_home_groups_cache=clear_home_groups_cache,
)
settings_routes_module.configure(get_crawler_safe=get_crawler_safe)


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


# 图片文件缓存的统计与清理已移到 backend/cache_routes.py。


# 与 backend/crawl_pacing.py 共用同一份默认值，避免面板与实际节奏不一致

# 采集/后台刷新设置的路由与字段中文名已移到 backend/settings_routes.py。


# 采集设置 / 后台刷新设置 / 风控冷却快照三条路由已移到 backend/settings_routes.py。


# 兼容旧前端地址；与 /api/proxy-image 共用域名白名单、DNS 校验和缓存实现。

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
