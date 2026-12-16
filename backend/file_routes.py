"""文件域：文件列表/采集/下载（单个与批量）/状态/统计/清空。

第十刀从 `backend/main.py` 搬出（11 个对象、674 行正文）。口径与前面各刀一致：
本模块**不 import backend.main**，只用独立模块 + `configure()` 注入的 1 项 main 侧能力：

| 注入项 | 为什么必须由 main 提供 |
|--------|------------------------|
| `remove_sqlite_file` | `POST /api/files/clear/{group_id}` 与「删除群」「清空话题库」共用同一份 sqlite 文件清理逻辑，三处必须有同一行为 |

未装配就调用会抛 `RuntimeError`。测试侧 patch 目标要打 **本模块**（`backend.file_routes.X`），
打 `backend.main` 只会改别名、内部调用不受影响。下载并发闸（`file_downloader_instances`）
与任务五件套仍来自 `runtime_state` / `task_runtime`，本模块不复制任何状态。
"""
from .crawl_helpers import _open_local_files_db
from .crawler_registry import get_cookie_for_group
from .db_path_manager import get_db_path_manager
from .download_paths import download_path_candidates, resolve_download_path
from .image_routes import _clear_group_image_cache
from .runtime_state import (
    _group_mutations_in_progress,
    bump_data_revision,
    file_downloader_instances,
    task_state_lock,
)
from .task_runtime import (
    _ensure_no_active_group_task,
    _spawn_task_worker,
    add_task_log,
    create_task,
    is_task_stopped,
    update_task,
)
from .validators import validate_group_id, validate_pagination
from fastapi import APIRouter
from typing import Any, Dict
from fastapi import HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from typing import List, Literal, Optional
import asyncio
import math
import os
from . import rate_limit_guard

router = APIRouter()


# ---------------------------------------------------------------------------
# main 侧能力注入（未装配即抛 RuntimeError，避免静默跑空实现）
# ---------------------------------------------------------------------------
_DEPS: Dict[str, Any] = {}


def _not_configured(name: str):
    def _raise(*_args: Any, **_kwargs: Any):
        raise RuntimeError(f"file_routes.{name} 未装配：main 启动时需要 configure(...)")

    return _raise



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

        collect_errors = 0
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

            raw_collect_errors = getattr(downloader, "last_collect_errors", 0)
            try:
                collect_errors = int(raw_collect_errors or 0)
            except (TypeError, ValueError):
                collect_errors = 0
            add_task_log(
                task_id,
                f"📊 文件收集完成: {collect_result}"
                + (f"（⚠️ 收集失败 {collect_errors} 次，列表可能不完整）" if collect_errors else ""),
            )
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

        download_failed = int(result.get("failed", 0) or 0) if isinstance(result, dict) else 0
        incomplete = collect_errors + download_failed
        final_message = "文件下载完成"
        final_payload: Dict[str, Any] = {"downloaded_files": result}
        if incomplete:
            final_message += (
                f"（⚠️ 列表收集失败 {collect_errors} 次，下载失败 {download_failed} 个，可重试）"
            )
            final_payload["partial"] = True
            final_payload["errors"] = incomplete
            final_payload["collect_errors"] = collect_errors
            final_payload["download_failed"] = download_failed
            add_task_log(task_id, f"⚠️ {final_message}")
        else:
            add_task_log(task_id, "✅ 文件下载完成！")
        update_task(task_id, "completed", final_message, final_payload)
    except Exception as e:
        if not is_task_stopped(task_id):
            add_task_log(task_id, f"❌ 文件下载失败: {str(e)}")
            update_task(task_id, "failed", f"文件下载失败: {str(e)}")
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

        from .zsxq_file_downloader import FileDownloadStopped, ZSXQFileDownloader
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
        # 用户手动单文件下载：命中 1059 时不等待长冷却，也绝不继续重试冲击平台
        downloader.via_user = True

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
        try:
            result = downloader.download_file(file_info)
        except FileDownloadStopped:
            add_task_log(task_id, "🛑 下载任务被停止")
            return
        except rate_limit_guard.RateLimitExceeded as e:
            remaining = max(1, math.ceil(float(e.remaining_seconds or 0)))
            message = f"平台限流（1059），请约 {remaining} 秒后重试"
            add_task_log(task_id, f"⏳ {message}")
            update_task(task_id, "failed", message)
            return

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


@router.post("/api/files/collect/{group_id}")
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

                raw_collect_errors = getattr(downloader, "last_collect_errors", 0)
                try:
                    collect_errors = int(raw_collect_errors or 0)
                except (TypeError, ValueError):
                    collect_errors = 0

                payload = dict(result) if isinstance(result, dict) else {"result": result}
                if collect_errors:
                    final_message = (
                        f"文件列表收集完成（⚠️ 收集失败 {collect_errors} 次，列表可能不完整，可重试）"
                    )
                    payload["partial"] = True
                    payload["errors"] = collect_errors
                    payload["collect_errors"] = collect_errors
                    add_task_log(task_id, f"⚠️ {final_message}")
                else:
                    final_message = "文件列表收集完成"
                    add_task_log(task_id, "✅ 文件列表收集完成！")
                update_task(task_id, "completed", final_message, payload)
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


@router.post("/api/files/download/{group_id}")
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


@router.post("/api/files/download-single/{group_id}/{file_id}")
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


@router.get("/api/files/status/{group_id}/{file_id}")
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


@router.get("/api/files/check-local/{group_id}")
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


@router.get("/api/files/stats/{group_id}")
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


@router.post("/api/files/clear/{group_id}")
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


@router.get("/api/files/{group_id}")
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


def configure(
    *,
    remove_sqlite_file: Any,
) -> None:
    """把 main 侧共用能力绑进本模块（幂等，重复调用以最后一次为准）。"""
    globals()["remove_sqlite_file"] = remove_sqlite_file


remove_sqlite_file = _not_configured("remove_sqlite_file")
