"""专栏域：专栏列表/详情/评论、专栏采集任务、专栏导出、专栏摘要。

从 `main.py` 搬出（第八刀 2/3）。除两项 main 侧能力外全部是直接 import：
- `download_topic_archive_response`：导出 ZIP 的响应构造（与话题导出共用，仍在 main）
- `trigger_crawl_image_backfill`：专栏采集成功后触发图片入库（图片域仍在 main）

两项都通过 `configure()` 注入，未装配时调用会抛 `RuntimeError`，不会静默空跑。
页面出网缓存、SSRF 校验、公网 GET 全部来自 `crawl_helpers`，与 main 共用同一份缓存。
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import requests
from datetime import datetime, timedelta
from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field
from typing import Any, Dict, List, Optional
from . import rate_limit_guard
from .crawl_helpers import (
    _async_get_public_https,
    _download_markdown_response,
    _note_rate_limit,
    _page_cache_get,
    _page_cache_put,
    _validate_public_https_url,
    async_requests_get,
    build_stealth_headers,
)
from .crawler_registry import cookie_is_known_invalid as _cookie_is_known_invalid, get_cookie_for_group
from .db_path_manager import get_db_path_manager
from .image_cache_manager import get_image_cache_manager
from .license_routes import require_export_license
from .logger_config import log_debug, log_error, log_exception, log_info, log_warning
from .task_runtime import _spawn_background_task, add_task_log, create_task, is_task_stopped, update_task
from .zsxq_columns_database import ZSXQColumnsDatabase
from .zsxq_markdown_exporter import column_topic_detail_to_markdown
from .zsxq_request_profiles import build_zsxq_file_stream_headers, build_zsxq_mobile_headers, is_mobile_only_error
from .zsxq_retry import GLOBAL_API_MAX_RETRIES, is_global_retry_code, normalize_error_code, retry_wait_seconds, should_retry_api_code

from fastapi import APIRouter

router = APIRouter()

# 专栏摘要页面出网缓存 TTL（秒）：专栏有无、篇数变化极慢，10 分钟内不重复打平台接口。
GROUP_COLUMNS_SUMMARY_CACHE_TTL_SECONDS = 600.0

_DEPS: Dict[str, Any] = {}


def configure(**deps: Any) -> None:
    """装配 main 侧能力（其余依赖都是直接 import）。"""
    _DEPS.update({key: value for key, value in deps.items() if value is not None})


def _require(name: str):
    value = _DEPS.get(name)
    if value is None:
        raise RuntimeError(f"columns_routes 未装配 {name}，请检查 main 的 configure() 调用")
    return value


def download_topic_archive_response(*args: Any, **kwargs: Any):
    return _require("download_topic_archive_response")(*args, **kwargs)


def trigger_crawl_image_backfill(*args: Any, **kwargs: Any):
    return _require("trigger_crawl_image_backfill")(*args, **kwargs)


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


class MustReadColumnsRequest(BaseModel):
    """必看专栏清单更新请求。

    平台 ``columns`` 接口不支持按「必看」过滤，实测未知 scope 会被忽略并返回
    全部专栏（用 ``scope=__nonsense__`` 对照确认），因此「必看」只能作为本地
    标记保存：这里只提交被选中的 column_id 列表。
    """
    column_ids: List[str] = Field(default_factory=list, max_length=200, description="被标记为必看的专栏ID列表")


def get_columns_db(group_id: str) -> ZSXQColumnsDatabase:
    """获取指定群组的专栏数据库实例"""
    path_manager = get_db_path_manager()
    db_path = path_manager.get_columns_db_path(group_id)
    return ZSXQColumnsDatabase(db_path)


@router.get("/api/groups/{group_id}/columns")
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


@router.post("/api/groups/{group_id}/columns/must-read")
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


@router.get("/api/groups/{group_id}/columns/{column_id}/topics")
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


@router.get("/api/groups/{group_id}/columns/topics/{topic_id}")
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


@router.get("/api/groups/{group_id}/columns/topics/{topic_id}/export-md", dependencies=[Depends(require_export_license)])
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
            return download_topic_archive_response(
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


@router.post("/api/groups/{group_id}/columns/fetch")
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


class ColumnTaskStopped(RuntimeError):
    """专栏任务被用户停止时使用的专用异常，不得计入采集失败统计。"""


async def _wait_rate_limit_cooldown(task_id: str) -> bool:
    """后台专栏任务遇到账号级 1059 冷却时让路（可被停止打断）。"""
    notified = False
    while rate_limit_guard.should_defer():
        if is_task_stopped(task_id):
            return False
        if not notified:
            add_task_log(
                task_id,
                f"⏳ 账号处于 1059 冷却中（剩余 {int(rate_limit_guard.wait_seconds())} 秒），等待后继续...",
            )
            notified = True
        await asyncio.sleep(1)
    return not is_task_stopped(task_id)


async def _fetch_column_topics_page(
    topics_url: str,
    headers: Dict[str, str],
    column_id: Any,
    task_id: str,
    max_retries: int,
) -> tuple:
    """请求专栏文章列表的一页，返回 (topics_list, 实际请求次数)。失败时 topics_list 为 None。"""
    topics_list = None
    requests_used = 0
    for retry in range(max_retries):
        if is_task_stopped(task_id):
            break
        if not await _wait_rate_limit_cooldown(task_id):
            break

        if retry > 0:
            add_task_log(task_id, f"   🔄 重试获取文章列表 ({retry+1}/{max_retries})")

        try:
            topics_resp = await async_requests_get(topics_url, headers=headers, timeout=30)
            requests_used += 1
        except Exception as req_err:
            log_exception(f"获取专栏文章列表请求异常: column_id={column_id}, url={topics_url}")
            if retry < max_retries - 1:
                wait_time = 2 if retry < 3 else (5 if retry < 6 else 10)
                add_task_log(task_id, f"   ⚠️ 请求异常，等待{wait_time}秒后重试 ({retry+1}/{max_retries})")
                await asyncio.sleep(wait_time)
                continue
            add_task_log(task_id, f"   ⚠️ 获取文章列表请求异常: {req_err}")
            break

        if topics_resp.status_code != 200:
            log_error(f"获取专栏文章列表失败: column_id={column_id}, HTTP {topics_resp.status_code}, response={topics_resp.text[:500] if topics_resp.text else 'empty'}")
            if retry < max_retries - 1:
                wait_time = 2 if retry < 3 else (5 if retry < 6 else 10)
                add_task_log(task_id, f"   ⚠️ HTTP {topics_resp.status_code}，等待{wait_time}秒后重试 ({retry+1}/{max_retries})")
                await asyncio.sleep(wait_time)
                continue
            add_task_log(task_id, f"   ⚠️ 获取文章列表失败: HTTP {topics_resp.status_code}")
            break

        try:
            topics_data = topics_resp.json()
        except Exception as json_err:
            log_exception(f"解析专栏文章列表JSON失败: column_id={column_id}, response={topics_resp.text[:500] if topics_resp.text else 'empty'}")
            if retry < max_retries - 1:
                wait_time = 2 if retry < 3 else (5 if retry < 6 else 10)
                add_task_log(task_id, f"   ⚠️ 解析文章列表失败，等待{wait_time}秒后重试 ({retry+1}/{max_retries})")
                await asyncio.sleep(wait_time)
                continue
            add_task_log(task_id, f"   ⚠️ 解析文章列表失败: {json_err}")
            break

        if not topics_data.get('succeeded'):
            error_code = topics_data.get('code', 'unknown')
            error_message = topics_data.get('error_message', '未知错误')
            if str(error_code) == '1059':
                _note_rate_limit("columns_topics")

            if should_retry_api_code(error_code, retry, max_retries):
                wait_time = retry_wait_seconds(retry)
                add_task_log(task_id, f"   ⚠️ 命中全局重试错误码 {error_code}，等待{wait_time}秒后重试 ({retry+1}/{max_retries})")
                await asyncio.sleep(wait_time)
                continue

            if is_global_retry_code(error_code):
                log_error(f"获取专栏文章列表重试{max_retries}次后仍失败: column_id={column_id}, code={error_code}, message={error_message}")
                add_task_log(task_id, f"   ❌ 文章列表重试{max_retries}次后仍失败: {error_message} (code={error_code})")
                break

            log_error(f"获取专栏文章列表失败: column_id={column_id}, code={error_code}, message={error_message}")
            add_task_log(task_id, f"   ⚠️ 获取文章列表失败: {error_message} (code={error_code})")
            break

        topics_list = topics_data.get('resp_data', {}).get('topics', [])
        rate_limit_guard.mark_success()
        if retry > 0:
            add_task_log(task_id, f"   ✅ 文章列表重试成功 (第{retry+1}次尝试)")
        break
    return topics_list, requests_used


def _record_column_task_cancelled(task_id: str, db: Any, log_id: Any, reason: str,
                                  columns_count: int = 0, topics_count: int = 0,
                                  details_count: int = 0, files_count: int = 0) -> None:
    """统一收尾：停止任务写 cancelled，不记录“采集完成”，也不触发后续回填。"""
    add_task_log(task_id, "")
    add_task_log(task_id, f"🛑 {reason}")
    update_task(task_id, "cancelled", reason)
    try:
        if db is not None and log_id:
            db.update_crawl_log(
                log_id,
                columns_count=columns_count,
                topics_count=topics_count,
                details_count=details_count,
                files_count=files_count,
                status="cancelled",
                error_message=reason,
            )
    except Exception:
        pass


async def _fetch_columns_task(task_id: str, group_id: str, settings: ColumnsSettingsRequest):
    """专栏采集后台任务"""
    log_id = None
    db = None
    
    try:
        # 获取配置参数（请求间隔兜底与 CRAWL_SETTING_DEFAULTS 保持一致，避免未传参时快于全局默认）
        crawl_interval_min = settings.crawlIntervalMin or 5.0
        crawl_interval_max = settings.crawlIntervalMax or 10.0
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
        details_failed = 0  # 详情获取/入库失败的文章数
        column_list_failures = 0  # 文章列表未完整获取的专栏数
        files_failed = 0  # 专栏文件下载失败数
        images_failed = 0  # 专栏图片下载失败数
        request_count = 0  # 请求计数器，用于触发长休眠
        
        # 1. 获取专栏目录列表（带重试机制）
        add_task_log(task_id, "📂 获取专栏目录列表...")
        columns_url = f"https://api.zsxq.com/v2/groups/{group_id}/columns"
        max_retries = GLOBAL_API_MAX_RETRIES
        columns = None
        
        for retry in range(max_retries):
            if is_task_stopped(task_id):
                break
            if not await _wait_rate_limit_cooldown(task_id):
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
                if normalize_error_code(error_code) == 1059:
                    _note_rate_limit("columns_directory")
                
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
                rate_limit_guard.mark_success()
                columns = data.get('resp_data', {}).get('columns', [])
                if retry > 0:
                    add_task_log(task_id, f"   ✅ 重试成功 (第{retry+1}次尝试)")
                break
        
        if columns is None:
            if is_task_stopped(task_id):
                raise ColumnTaskStopped("专栏采集已被用户停止")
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
            
            # 获取专栏文章列表（补翻页：接口一页最多 100 条，旧版只取第一页，超过 100 篇的专栏会漏文章）
            topics_list: List[Dict[str, Any]] = []
            seen_topic_ids = set()
            column_end_time: Optional[str] = None
            column_pages = 0
            list_failed = False
            while column_pages < 50:
                topics_url = f"https://api.zsxq.com/v2/groups/{group_id}/columns/{column_id}/topics?count=100&sort=default&direction=desc"
                if column_end_time:
                    topics_url += f"&end_time={requests.utils.quote(column_end_time, safe='')}"
                page_topics, requests_used = await _fetch_column_topics_page(
                    topics_url, headers, column_id, task_id, GLOBAL_API_MAX_RETRIES
                )
                request_count += requests_used
                if page_topics is None:
                    if is_task_stopped(task_id):
                        raise ColumnTaskStopped("专栏采集已被用户停止")
                    list_failed = True
                    break
                new_topics = []
                for item in page_topics:
                    tid = str(item.get('topic_id') or '')
                    if tid and tid not in seen_topic_ids:
                        seen_topic_ids.add(tid)
                        new_topics.append(item)
                topics_list.extend(new_topics)
                column_pages += 1
                if len(page_topics) < 100 or not new_topics:
                    break
                last_time = page_topics[-1].get('create_time') or ''
                if not last_time:
                    break
                try:
                    dt = datetime.fromisoformat(last_time.replace('+0800', '+08:00')) - timedelta(milliseconds=1)
                    next_end_time = dt.strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + '+0800'
                except Exception:
                    break
                if next_end_time == column_end_time:
                    break
                column_end_time = next_end_time
                await asyncio.sleep(random.uniform(crawl_interval_min, crawl_interval_max))

            if list_failed:
                column_list_failures += 1
                add_task_log(task_id, f"   ⚠️ 专栏「{column_name}」文章列表未完整获取（已取回 {len(topics_list)} 篇），计入失败数")
                if not topics_list:
                    continue
            if column_pages > 1:
                add_task_log(task_id, f"   📚 共翻 {column_pages} 页，去重后 {len(topics_list)} 篇文章")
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
                    if not await _wait_rate_limit_cooldown(task_id):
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
                        if str(error_code) == '1059':
                            _note_rate_limit("columns_detail")
                        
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
                        rate_limit_guard.mark_success()
                        topic_detail = detail_data.get('resp_data', {}).get('topic', {})
                        if retry > 0:
                            add_task_log(task_id, f"      ✅ 重试成功 (第{retry+1}次尝试)")
                        break
                
                # 如果没有获取到详情（或入库失败），计失败数，任务收尾会如实提示
                if not topic_detail:
                    if is_task_stopped(task_id):
                        raise ColumnTaskStopped("专栏采集已被用户停止")
                    details_failed += 1
                    add_task_log(task_id, f"   ❌ 文章 {topic_id} 详情获取失败，已计入失败数")
                    continue
                try:
                    db.insert_topic_detail(int(group_id), topic_detail, json.dumps(topic_detail, ensure_ascii=False))
                except Exception as db_exc:
                    details_failed += 1
                    log_exception(f"文章详情入库失败: topic_id={topic_id}")
                    add_task_log(task_id, f"   ❌ 文章 {topic_id} 详情入库失败: {db_exc}")
                    continue
                details_count += 1
                
                # 处理文件下载（问答附件与语音也属于提取到的数据，不能只下载 talk.files）
                if download_files:
                    all_files = _iter_topic_files(topic_detail)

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
                            except ColumnTaskStopped:
                                raise
                            except Exception as fe:
                                files_failed += 1
                                log_exception(f"文件下载失败: file_id={file_id}, file_name={file_name}, topic_id={topic_id}")
                                add_task_log(task_id, f"         ⚠️ 文件下载失败: {fe}")
                
                # 下载图片（含问答图片与评论图片树）
                if cache_images:
                    topic_images = _iter_topic_images(topic_detail)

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
                                    images_failed += 1
                                    add_task_log(task_id, f"      ⚠️ 图片下载失败: {error_msg}")
                            except Exception as ie:
                                images_failed += 1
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
        
        if is_task_stopped(task_id):
            raise ColumnTaskStopped("专栏采集已被用户停止")

        # 完成
        add_task_log(task_id, "")
        add_task_log(task_id, "=" * 50)
        add_task_log(task_id, "🎉 专栏采集完成！")
        add_task_log(task_id, "📊 统计:")
        add_task_log(task_id, f"   📁 专栏目录: {columns_count} 个")
        add_task_log(task_id, f"   📝 文章列表: {topics_count} 篇")
        add_task_log(task_id, f"   📄 文章详情: {details_count} 篇（含刷新已存在）")
        if details_failed:
            add_task_log(task_id, f"   ❌ 文章详情失败: {details_failed} 篇")
        if column_list_failures:
            add_task_log(task_id, f"   ❌ 文章列表未完整获取: {column_list_failures} 个专栏")
        if files_failed:
            add_task_log(task_id, f"   ❌ 文件下载失败: {files_failed} 个")
        if images_failed:
            add_task_log(task_id, f"   ❌ 图片下载失败: {images_failed} 张")
        add_task_log(task_id, f"   📥 下载文件: {files_count} 个" + (f" (跳过 {files_skipped} 个已存在)" if files_skipped > 0 else ""))
        add_task_log(task_id, f"   🎬 下载视频: {videos_count} 个" + (f" (跳过 {videos_skipped} 个已存在)" if videos_skipped > 0 else ""))
        add_task_log(task_id, f"   🖼️ 下载图片: {images_count} 张")
        add_task_log(task_id, f"   📡 总请求数: {request_count} 次")
        add_task_log(task_id, "=" * 50)
        
        db.update_crawl_log(log_id, columns_count=columns_count, topics_count=topics_count,
                          details_count=details_count, files_count=files_count, status='completed')

        result_msg = f"采集完成: {columns_count} 个专栏, {details_count} 篇文章（含刷新）, {files_count} 个文件, {videos_count} 个视频"
        trigger_crawl_image_backfill(group_id, source_task_id=task_id)
        result_payload = {
            "columns_count": columns_count,
            "topics_count": topics_count,
            "details_count": details_count,
            "details_failed": details_failed,
            "column_list_failures": column_list_failures,
            "files_count": files_count,
            "files_failed": files_failed,
            "images_count": images_count,
            "images_failed": images_failed,
            "errors": details_failed + column_list_failures + files_failed + images_failed,
        }
        total_problems = details_failed + column_list_failures + files_failed + images_failed
        if total_problems:
            result_payload["partial"] = True
            result_msg = (
                f"{result_msg}（⚠️ 详情失败 {details_failed} 篇，列表不完整 {column_list_failures} 个专栏，"
                f"文件失败 {files_failed} 个，图片失败 {images_failed} 张）"
            )
        update_task(task_id, "completed", result_msg, result_payload)
        
    except ColumnTaskStopped as stop_exc:
        reason = str(stop_exc) or "专栏采集已被用户停止"
        _record_column_task_cancelled(
            task_id, db, log_id, reason,
            columns_count=locals().get("columns_count", 0) or 0,
            topics_count=locals().get("topics_count", 0) or 0,
            details_count=locals().get("details_count", 0) or 0,
            files_count=locals().get("files_count", 0) or 0,
        )
    except Exception as e:
        if is_task_stopped(task_id):
            _record_column_task_cancelled(
                task_id, db, log_id, "专栏采集已被用户停止",
                columns_count=locals().get("columns_count", 0) or 0,
                topics_count=locals().get("topics_count", 0) or 0,
                details_count=locals().get("details_count", 0) or 0,
                files_count=locals().get("files_count", 0) or 0,
            )
        else:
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
                    raise ColumnTaskStopped("任务已停止")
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
        if task_id and not await _wait_rate_limit_cooldown(task_id):
            raise ColumnTaskStopped("任务已停止，取消获取下载链接")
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
            if normalize_error_code(error_code) == 1059:
                _note_rate_limit("columns_file")
            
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
            rate_limit_guard.mark_success()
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


@router.get("/api/groups/{group_id}/columns/stats")
def get_columns_stats(group_id: str):
    """获取专栏统计信息"""
    try:
        db = get_columns_db(group_id)
        stats = db.get_stats(int(group_id))
        db.close()
        return stats
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取专栏统计失败: {str(e)}")


@router.delete("/api/groups/{group_id}/columns/all")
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


def _normalize_comment_tree(comments: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """递归保留评论的全部层级 replied_comments，避免深层回复在返回/入库前丢失。"""
    normalized: List[Dict[str, Any]] = []
    for comment in comments or []:
        if not isinstance(comment, dict):
            continue
        processed = {
            'comment_id': comment.get('comment_id'),
            'parent_comment_id': comment.get('parent_comment_id') or comment.get('reply_comment_id'),
            'reply_comment_id': comment.get('reply_comment_id'),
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
        replies = comment.get('replied_comments') or []
        if replies:
            processed['replied_comments'] = _normalize_comment_tree(replies)
        normalized.append(processed)
    return normalized


def _iter_topic_images(topic_detail: Dict[str, Any]) -> List[Dict[str, Any]]:
    """收集专栏文章全部图片（talk/question/answer + 评论树，含多层回复），按 image_id 去重。"""
    images: List[Dict[str, Any]] = []
    seen: set = set()

    def add_images(items: Any) -> None:
        for image in items or []:
            if not isinstance(image, dict):
                continue
            image_id = image.get('image_id')
            key = image_id if image_id is not None else id(image)
            if key in seen:
                continue
            seen.add(key)
            images.append(image)

    for part_name in ('talk', 'question', 'answer'):
        part = topic_detail.get(part_name)
        if isinstance(part, dict):
            add_images(part.get('images'))

    pending = [c for c in (topic_detail.get('show_comments') or []) if isinstance(c, dict)]
    while pending:
        comment = pending.pop(0)
        add_images(comment.get('images'))
        pending.extend([r for r in (comment.get('replied_comments') or []) if isinstance(r, dict)])
    return images


def _iter_topic_files(topic_detail: Dict[str, Any]) -> List[Dict[str, Any]]:
    """收集专栏文章全部可下载文件（talk/question/answer 附件 + content_voice），按 file_id 去重。"""
    files: List[Dict[str, Any]] = []
    seen: set = set()

    def add_file(item: Any) -> None:
        if not isinstance(item, dict):
            return
        file_id = item.get('file_id')
        if not file_id or file_id in seen:
            return
        seen.add(file_id)
        files.append(item)

    talk = topic_detail.get('talk') or {}
    if isinstance(talk, dict):
        for file_info in talk.get('files') or []:
            add_file(file_info)
    add_file(topic_detail.get('content_voice'))
    for part_name in ('question', 'answer'):
        part = topic_detail.get(part_name)
        if isinstance(part, dict):
            for file_info in part.get('files') or []:
                add_file(file_info)
    return files


def _persist_columns_comments(group_id: str, topic_id: str, comments: List[Dict[str, Any]]) -> int:
    """把已规范化评论树写入专栏库；关闭连接由 finally 保证。"""
    db = None
    try:
        db = get_columns_db(group_id)
        saved = db.import_comments(int(topic_id), comments)
        log_info(f"Saved {saved} comments to database for topic {topic_id}")
        return saved
    finally:
        if db is not None:
            try:
                db.close()
            except Exception:
                pass


def _count_comment_tree(comments: List[Dict[str, Any]]) -> int:
    """统计评论树节点总数（含任意深度回复）。"""
    total = 0
    stack = [c for c in comments or [] if isinstance(c, dict)]
    while stack:
        comment = stack.pop()
        total += 1
        stack.extend(r for r in (comment.get('replied_comments') or []) if isinstance(r, dict))
    return total


@router.get("/api/groups/{group_id}/columns/topics/{topic_id}/comments")
async def get_column_topic_full_comments(group_id: str, topic_id: str):
    """获取专栏文章的完整评论列表（从API实时获取并持久化到数据库）"""
    try:
        # 账号探测与 Cookie 解析是同步 IO，放到线程池，避免冻结事件循环
        cookie = await asyncio.to_thread(get_cookie_for_group, group_id)
        if not cookie:
            raise HTTPException(status_code=400, detail="No valid cookie found for this group")
        # 使用与专栏采集相同的请求头构建方式
        headers = build_stealth_headers(cookie)

        # 获取完整评论（参数与官网一致；分页拉取直到不足一页，避免只拿前 30 条）
        comments_base_url = f"https://api.zsxq.com/v2/topics/{topic_id}/comments?sort=asc&count=30&with_sticky=true"
        all_comments: List[Dict[str, Any]] = []
        begin_time: Optional[str] = None

        def _save_partial_comments() -> None:
            if not all_comments:
                return
            try:
                saved = _persist_columns_comments(
                    group_id, topic_id, _normalize_comment_tree(all_comments)
                )
                log_warning(
                    f"评论分页中途失败，已先保存已获取的 {len(all_comments)} 条（写入 {saved} 条）：topic={topic_id}"
                )
            except Exception as save_exc:
                log_error(f"Failed to save partial comments for topic {topic_id}: {save_exc}")

        for page in range(50):
            comments_url = comments_base_url
            if begin_time:
                comments_url += f"&begin_time={requests.utils.quote(begin_time, safe='')}"
            log_info(f"Fetching comments from: {comments_url}")
            try:
                resp = await async_requests_get(comments_url, headers=headers, timeout=30)
            except Exception as req_exc:
                _save_partial_comments()
                raise HTTPException(
                    status_code=502,
                    detail=f"获取完整评论失败（第 {page + 1} 页，已获取 {len(all_comments)} 条）: {req_exc}",
                )

            if resp.status_code != 200:
                log_error(f"Failed to fetch comments: HTTP {resp.status_code}, response={resp.text[:500] if resp.text else 'empty'}")
                _save_partial_comments()
                raise HTTPException(
                    status_code=resp.status_code,
                    detail=f"Failed to fetch comments: HTTP {resp.status_code}（第 {page + 1} 页，已获取 {len(all_comments)} 条）",
                )

            try:
                data = resp.json()
            except Exception as json_exc:
                log_error(f"Failed to parse comments JSON: {json_exc}")
                _save_partial_comments()
                raise HTTPException(
                    status_code=502,
                    detail=f"解析评论响应失败（第 {page + 1} 页，已获取 {len(all_comments)} 条）",
                )
            log_debug(f"Comments API response: succeeded={data.get('succeeded')}, resp_data keys={list(data.get('resp_data', {}).keys()) if data.get('resp_data') else 'None'}")

            if not data.get('succeeded'):
                resp_data = data.get('resp_data', {})
                error_msg = resp_data.get('message') or resp_data.get('error_msg') or data.get('error_msg') or data.get('message')
                error_code = resp_data.get('code') or resp_data.get('error_code') or data.get('code')
                log_error(f"Comments API failed: code={error_code}, message={error_msg}, full_response={json.dumps(data, ensure_ascii=False)[:500]}")
                if normalize_error_code(error_code) == 1059:
                    _note_rate_limit("columns_comments")
                    remaining = int(rate_limit_guard.wait_seconds())
                    _save_partial_comments()
                    raise HTTPException(
                        status_code=429,
                        detail=(
                            f"平台限流（1059），已登记冷却，请约 {remaining} 秒后重试"
                            f"（第 {page + 1} 页，已获取 {len(all_comments)} 条）"
                        ),
                    )
                _save_partial_comments()
                raise HTTPException(status_code=400, detail=f"API error: {error_msg or 'Request failed'} (code: {error_code})")

            rate_limit_guard.mark_success()
            page_comments = data.get('resp_data', {}).get('comments', []) or []
            all_comments.extend(page_comments)
            if len(page_comments) < 30:
                break
            last_time = page_comments[-1].get('create_time')
            if not last_time:
                break
            try:
                last_dt = datetime.fromisoformat(last_time.replace('+0800', '+08:00'))
                next_begin = (last_dt + timedelta(milliseconds=1)).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + '+0800'
            except Exception:
                break
            if next_begin == begin_time:
                break
            begin_time = next_begin
            await asyncio.sleep(1)

        comments = all_comments

        # 递归处理评论数据（含任意深度的 replied_comments）
        processed_comments = _normalize_comment_tree(comments)

        # 持久化评论到数据库：写入失败必须报错，不能前端拿到评论却本地没存却返回成功
        try:
            _persist_columns_comments(group_id, topic_id, processed_comments)
        except Exception as e:
            log_error(f"Failed to save comments to database: {e}")
            raise HTTPException(status_code=500, detail=f"评论已获取但写入数据库失败: {e}")

        # 计算总评论数（包括任意深度的嵌套回复）
        total_count = _count_comment_tree(processed_comments)

        return {
            'success': True,
            'comments': processed_comments,
            'total': total_count,
            'complete': True
        }

    except HTTPException:
        raise
    except Exception as e:
        log_exception(f"获取专栏完整评论失败: topic_id={topic_id}")
        raise HTTPException(status_code=500, detail=f"获取完整评论失败: {str(e)}")


@router.get("/api/groups/{group_id}/columns/summary")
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
