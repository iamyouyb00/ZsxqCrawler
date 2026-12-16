"""图片域：图片入库任务、话题级图片保存、占位图修复、图片 blob/代理读取。

从 `main.py` 搬出（第八刀 3/3，main 最终从 12322 行降到 ~5600 行）。
只有两项 main 侧能力需要注入：
- `fetch_home_groups`：Cookie 健康探测复用 main 的 TTL 缓存与账号级 1059 冷却
- `get_local_group_meta`：入库任务写进度前要拿群名称（群详情仍住在 main）

两项都通过 `configure()` 注入，未装配即抛 `RuntimeError`。
**状态唯一性**：`_topic_image_jobs` / `_topic_image_locks` / `_topic_image_generations` /
`_topic_image_jobs_lock`（话题级保存防重与代数）和 `_auto_backfill_active` / `_auto_backfill_lock`
（采集后自动入库防重）只在本模块存在一份。main 的 `get_group_topics` 要读话题图片任务状态，
必须调 `active_topic_image_jobs(group_id)`，不能自己再建一份 dict，否则页面状态会读空。
"""
from __future__ import annotations

import asyncio
import mimetypes
import os
import requests
import sqlite3
import threading
import time
from datetime import datetime
from fastapi import HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple
from urllib.parse import parse_qs, urlparse
from . import rate_limit_guard
from . import image_backfill_progress
from . import image_blob_store as image_blob_module
from . import image_cache_manager as image_cache_module
from . import image_request_pool
from .crawl_helpers import _note_rate_limit, build_stealth_headers
from .crawl_pacing import CrawlPacer, load_crawl_settings
from .crawler_registry import cookie_is_known_invalid as _cookie_is_known_invalid, get_cookie_for_group, get_crawler_for_group
from .db_path_manager import get_db_path_manager
from .image_cache_manager import get_image_cache_manager
from .logger_config import log_info, log_warning
from .runtime_state import current_tasks, task_pause_events, task_state_lock, task_stop_flags
from .task_runtime import _finalize_stopped_task_after_grace, _spawn_task_worker, add_task_log, create_task, is_task_stopped, update_task
from .validators import validate_group_id
from .zsxq_interactive_crawler import load_config
from .zsxq_retry import GLOBAL_API_MAX_RETRIES, TOPIC_GONE_ERROR_CODES, is_global_retry_code, normalize_error_code, retry_wait_seconds, should_retry_api_code

from fastapi import APIRouter

router = APIRouter()

# ===== 常量与状态（搬出时原样保留注释） =====

# 每张图片只重试一次远程下载；导出属批量场景，失败就跳过，不拖慢整体
_DOCX_IMAGE_FETCH_TIMEOUT = 15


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


COOKIE_HEALTH_OK = "ok"
COOKIE_HEALTH_INVALID = "invalid"
COOKIE_HEALTH_UNKNOWN = "unknown"


# 系统级临时故障：网络抖动、限流、服务端错误。重试自愈，**绝不能**据此把图片判死。
TRANSIENT_HTTP_STATUS = frozenset({408, 425, 429})


# 话题级图片保存：按 (群组, 话题) 防重，并与关闭删除共用锁。
# 容器与只读访问器已下沉到 topic_image_state（多个路由域要读，避免路由域反依赖），
# 这里 import 的是**同一批对象**，写入权仍在本模块。
from .topic_image_state import (  # noqa: E402  # 与下方 _DEPS/configure 同属装配段
    _topic_image_generations,
    _topic_image_jobs,
    _topic_image_jobs_lock,
    _topic_image_locks,
    active_topic_image_jobs,  # noqa: F401  # 对外兼容面：main/测试仍可能从本模块取
)


# 图片入库任务防重：每个群组同时最多一个，避免采集频繁触发时堆叠线程
_auto_backfill_lock = threading.Lock()
_auto_backfill_active: set = set()

_DEPS: Dict[str, Any] = {}


def configure(**deps: Any) -> None:
    """装配 main 侧能力（其余依赖都是直接 import）。"""
    _DEPS.update({key: value for key, value in deps.items() if value is not None})


def _require(name: str):
    value = _DEPS.get(name)
    if value is None:
        raise RuntimeError(f"image_routes 未装配 {name}，请检查 main 的 configure() 调用")
    return value


def fetch_home_groups(*args: Any, **kwargs: Any):
    return _require("fetch_home_groups")(*args, **kwargs)


def get_local_group_meta(*args: Any, **kwargs: Any):
    return _require("get_local_group_meta")(*args, **kwargs)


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


@router.get("/api/proxy-image")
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


@router.get("/api/groups/{group_id}/images/blob/{image_id}")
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


@router.get("/api/groups/{group_id}/images/blob-stats")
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


@router.post("/api/groups/{group_id}/images/clean-placeholders")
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

        refreshed = 0
        failed = 0
        if topic_ids:
            update_task(task_id, "running", f"刷新 {len(topic_ids)} 个话题的图片链接")
            try:
                crawler = get_crawler_for_group(group_id)
            except Exception as exc:
                add_task_log(task_id, f"无法获取群组账号，跳过链接刷新：{exc}")
                crawler = None

            if crawler is not None:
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
                            # 原子导入并检查返回值：写入失败不能计为刷新成功
                            if not crawler.db.import_topic_data(topic, atomic=True):
                                try:
                                    crawler.db.conn.rollback()
                                except Exception:
                                    pass
                                raise RuntimeError("写入数据库失败（已回滚）")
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

        final_message = "占位图修复完成"
        final_result: Dict[str, Any] = {"cleaned": cleaned, "refreshed": refreshed, "refresh_failed": failed}
        if failed:
            final_message += f"（⚠️ 链接刷新成功 {refreshed}，失败 {failed} 个话题，可稍后重试）"
            final_result["partial"] = True
            final_result["errors"] = failed
        update_task(task_id, "completed", final_message, final_result)
    except Exception as e:
        if not is_task_stopped(task_id):
            add_task_log(task_id, f"❌ 占位图修复失败: {e}")
            update_task(task_id, "failed", f"占位图修复失败: {e}")


@router.post("/api/groups/{group_id}/images/repair-placeholders")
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


@router.put("/api/groups/{group_id}/topics/{topic_id}/images/save")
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


@router.post("/api/groups/{group_id}/images/backfill")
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


@router.post("/api/groups/{group_id}/images/retry-skipped")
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


@router.get("/api/groups/{group_id}/images/{image_path:path}")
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


@router.get("/api/groups/{group_id}/videos/{video_path:path}")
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


def _clear_group_image_cache(group_id: str) -> None:
    from .image_cache_manager import clear_group_cache_manager, get_image_cache_manager
    try:
        manager = get_image_cache_manager(group_id)
        manager.clear_cache()
    finally:
        clear_group_cache_manager(group_id)


@router.get("/api/groups/{group_id}/topics/{topic_id}/images/status")
def get_topic_image_status(group_id: str, topic_id: str):
    """返回话题图片本地/网络数量与保存任务状态。"""
    try:
        group_id, normalized = _validate_topic_image_topic(group_id, topic_id)
        return _get_topic_image_status(group_id, normalized)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"读取话题图片状态失败: {exc}")


@router.get("/api/proxy/image")
async def proxy_image_legacy(url: str, group_id: str = None):
    return await proxy_image(url, group_id)
