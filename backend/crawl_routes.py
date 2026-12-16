"""采集/群列表域：历史与全量/增量采集、按时间范围采集、群列表、刷新本地群、群体积统计。

第十二刀从 `backend/main.py` 搬出（19 个对象、820 行正文）。注入 7 项 main 侧能力，
每一项都有明确的「为什么不能跟着搬」：

| 注入项 | 为什么留在 main |
|--------|-----------------|
| `_group_storage_cache` / `_group_storage_cache_lock` | main 的 `_invalidate_group_storage_cache()` 与概览页群体积统计都在改同一份缓存；各持一份会出现「清了一边、另一边仍命中旧值」。注入的是**同一个 dict 对象**，不是副本 |
| `_persist_group_meta_local` | 群元信息落盘与导入域（`import_routes` 也注入它）共用同一实现，定义在 main 更靠后位置 |
| `capture_topic_time_baseline` | 采集任务开跑前要打时间基线，该函数与定时域、任务框架共用 |
| `fetch_home_groups` | 群列表出网必须复用 main 那套 TTL 缓存 + 账号级 1059 冷却 + 出网闸门 |
| `get_local_group_meta` | 本地群元信息读取被群详情、导出等多处使用 |
| `scan_local_groups` | 本地群扫描与导入域共用 |

函数类注入一律用**晚绑定 lambda**（测试 patch `main.fetch_home_groups` 等仍然生效）；
缓存 dict 与锁直接传对象（身份必须一致）。未装配即抛 `RuntimeError`。

口径：本模块**不 import backend.main**；测试侧 patch 目标要打 `backend.crawl_routes.X`。
"""
from .archive_utils import (
    get_directory_size as _get_directory_size,
    get_output_dir as _get_output_dir,
)
from .crawl_helpers import _runtime_settings
from .crawler_registry import (
    build_account_group_detection,
    get_cookie_for_group,
    get_primary_cookie,
)
from .db_path_manager import get_db_path_manager
from .image_routes import trigger_crawl_image_backfill
from .logger_config import log_warning
from .runtime_state import _local_groups_cache
from .task_runtime import (
    _spawn_task_worker,
    add_task_log,
    complete_crawl_task,
    create_task,
    is_task_stopped,
    update_task,
)
from .zsxq_interactive_crawler import ZSXQInteractiveCrawler
from fastapi import APIRouter
from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator
from typing import Any, Dict, Iterable, List, Optional
import asyncio
import os
import time

router = APIRouter()

# 本地群缓存目录扫描 TTL 与群目录占用统计 TTL（环境变量可覆盖，语义与 main 原实现一致）。
try:
    LOCAL_GROUPS_CACHE_TTL_SECONDS = float(os.environ.get("LOCAL_GROUPS_CACHE_TTL", "15"))
except Exception:
    LOCAL_GROUPS_CACHE_TTL_SECONDS = 15.0
try:
    GROUP_STORAGE_CACHE_TTL_SECONDS = float(os.environ.get("GROUP_STORAGE_CACHE_TTL", "60"))
except Exception:
    GROUP_STORAGE_CACHE_TTL_SECONDS = 60.0


# ---------------------------------------------------------------------------
# main 侧能力注入（未装配即抛 RuntimeError，避免静默跑空实现）
# ---------------------------------------------------------------------------
_DEPS: Dict[str, Any] = {}


def _not_configured(name: str):
    def _raise(*_args: Any, **_kwargs: Any):
        raise RuntimeError(f"crawl_routes.{name} 未装配：main 启动时需要 configure(...)")

    return _raise

_group_storage_cache: Any = _not_configured("_group_storage_cache")
_group_storage_cache_lock: Any = _not_configured("_group_storage_cache_lock")
_persist_group_meta_local: Any = _not_configured("_persist_group_meta_local")
capture_topic_time_baseline: Any = _not_configured("capture_topic_time_baseline")
fetch_home_groups: Any = _not_configured("fetch_home_groups")
get_local_group_meta: Any = _not_configured("get_local_group_meta")
scan_local_groups: Any = _not_configured("scan_local_groups")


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


@router.post("/api/crawl/historical/{group_id}")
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


@router.post("/api/crawl/all/{group_id}")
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


@router.post("/api/crawl/incremental/{group_id}")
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


@router.post("/api/crawl/latest-until-complete/{group_id}")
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


@router.post("/api/local-groups/refresh")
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


_account_groups_failure_state: Dict[str, Any] = {"reason": ""}


_last_manual_groups_sync_at: float = 0.0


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


@router.get("/api/groups")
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
        total_stats = {'new_topics': 0, 'updated_topics': 0, 'errors': 0, 'comment_errors': 0, 'pages': 0}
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
                missing_time = 0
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
                    else:
                        # 时间戳缺失/无法解析不能静默丢弃：先按范围内处理入库
                        missing_time += 1
                        filtered.append(t)

                if missing_time:
                    add_task_log(
                        task_id,
                        f"⚠️ 本页有 {missing_time} 条话题 create_time 缺失或无法解析，"
                        f"已按范围内处理入库（未静默丢弃）",
                    )

                # 仅导入时间范围内的数据
                if filtered:
                    filtered_data = {'succeeded': True, 'resp_data': {'topics': filtered}}
                    page_stats = crawler.store_batch_data(filtered_data)
                    total_stats['new_topics'] += page_stats.get('new_topics', 0)
                    total_stats['updated_topics'] += page_stats.get('updated_topics', 0)
                    total_stats['errors'] += page_stats.get('errors', 0)
                    total_stats['comment_errors'] += page_stats.get('comment_errors', 0)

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


@router.post("/api/crawl/range/{group_id}")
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


def configure(
    *,
    group_storage_cache: Any,
    group_storage_cache_lock: Any,
    persist_group_meta_local: Any,
    capture_topic_time_baseline: Any,
    fetch_home_groups: Any,
    get_local_group_meta: Any,
    scan_local_groups: Any,
) -> None:
    """把 main 侧七项能力绑进本模块（幂等，重复调用以最后一次为准）。

    缓存 dict / 锁按对象身份绑定（main 侧还在原地改它）；函数按晚绑定 lambda 绑定。
    """
    globals()["_group_storage_cache"] = group_storage_cache
    globals()["_group_storage_cache_lock"] = group_storage_cache_lock
    globals()["_persist_group_meta_local"] = persist_group_meta_local
    globals()["capture_topic_time_baseline"] = capture_topic_time_baseline
    globals()["fetch_home_groups"] = fetch_home_groups
    globals()["get_local_group_meta"] = get_local_group_meta
    globals()["scan_local_groups"] = scan_local_groups
