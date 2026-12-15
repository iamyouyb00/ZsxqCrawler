#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""导出域路由：``/api/export/*`` 全量与所选社群的 zip 导出、进度查询与下载。

清单与打包实现统一在 ``archive_utils``（与导入域共用），保证「导出的包能被导入」。
本模块**不 import backend.main**；两处 main 侧能力由 :func:`configure` 在装配时注入：

- ``spawn_task``：登记后台协程（main 的 ``_spawn_background_task``，含关闭检查与任务释放）
- ``build_manifest``：组装清单（需要出网取账号侧元信息，由 main 侧注入）

未调用 ``configure`` 就使用导出接口会抛 RuntimeError，避免装配漏配时静默跑到空实现。
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from .archive_utils import (
    find_group_dirs_under_output,
    get_directory_size,
    get_output_dir,
    is_safe_zip_path,
    zip_directory_with_manifest,
)
from .license_routes import require_export_license
from .logger_config import log_error
from .packaged_path import get_data_dir
from .runtime_state import _shutdown_event, export_state, export_state_lock
from .runtime_state import set_export_state as _set_export_state
from .validators import validate_group_id

router = APIRouter(prefix="/api/export", tags=["export"])

_spawn_task: Optional[Callable[[Any], bool]] = None
_build_manifest: Optional[Callable[..., Dict[str, Any]]] = None


def configure(
    *,
    spawn_task: Callable[[Any], bool],
    build_manifest: Callable[..., Dict[str, Any]],
) -> None:
    """装配 main 侧能力；在 ``app.include_router`` 前调用一次。"""
    global _spawn_task, _build_manifest
    _spawn_task = spawn_task
    _build_manifest = build_manifest


def _require_spawner() -> Callable[[Any], bool]:
    if _spawn_task is None:
        raise RuntimeError("export_routes 未配置 spawn_task，请先调用 configure()")
    return _spawn_task


def _require_manifest_builder() -> Callable[..., Dict[str, Any]]:
    if _build_manifest is None:
        raise RuntimeError("export_routes 未配置 build_manifest，请先调用 configure()")
    return _build_manifest


async def run_export_task(group_ids: Optional[List[str]] = None, mode: str = "all_output") -> None:
    """后台导出任务：生成清单、压缩目录、把 zip 路径写进共享导出状态。"""
    build_manifest = _require_manifest_builder()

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
        output_dir = get_output_dir()
        if not os.path.isdir(output_dir):
            raise RuntimeError("output 文件夹不存在")
        archive_root = os.path.relpath(output_dir, get_data_dir()).replace("\\", "/")
        if not is_safe_zip_path(archive_root) or archive_root.startswith(".."):
            archive_root = "output"

        all_groups = find_group_dirs_under_output(output_dir)
        if group_ids is None:
            groups = all_groups
            allowed_dirs = None
        else:
            requested = {str(item) for item in group_ids}
            groups = [item for item in all_groups if str(item["group_id"]) in requested]
            allowed_dirs = [item["path"] for item in groups]
            selected_size = sum(get_directory_size(item["path"]) for item in groups)
        if not groups:
            raise RuntimeError("所选社群没有可导出的本地数据")

        data_size = None if group_ids is None else selected_size
        manifest = build_manifest(mode, output_dir, archive_root, groups, data_size)
        _set_export_state(percent=5, phase="生成清单", message=f"共 {len(groups)} 个社群")
        zip_path = await asyncio.to_thread(
            zip_directory_with_manifest,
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
        if _require_spawner()(coroutine):
            return True
    except Exception as exc:
        log_error(f"导出任务启动失败: {exc}", exception=exc)
    _set_export_state(
        status="error", phase="导出失败", message="导出任务启动失败",
        error="导出任务启动失败", zip_path=None,
    )
    return False


@router.get("/all", dependencies=[Depends(require_export_license)])
async def export_all_output_folder():
    """同步导出整个 output 目录（大库请用 /all/start 的后台任务）。"""
    try:
        output_dir = get_output_dir()
        if not os.path.isdir(output_dir):
            raise HTTPException(status_code=404, detail="output 文件夹不存在")

        archive_root = os.path.relpath(output_dir, get_data_dir()).replace("\\", "/")
        if not is_safe_zip_path(archive_root) or archive_root.startswith(".."):
            archive_root = "output"
        groups = find_group_dirs_under_output(output_dir)
        manifest = _require_manifest_builder()("all_output", output_dir, archive_root, groups)
        zip_path = await asyncio.to_thread(zip_directory_with_manifest, output_dir, archive_root, manifest)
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


@router.post("/all/start", dependencies=[Depends(require_export_license)])
def start_all_export():
    """启动后台全量导出任务，立即返回。"""
    if not _reserve_export("all_output"):
        with export_state_lock:
            return {"started": False, "status": export_state["status"], "filename": export_state.get("filename")}
    if not _start_export_background(run_export_task(None, "all_output")):
        raise HTTPException(status_code=503, detail="导出任务启动失败")
    return {"started": True, "status": "running"}


@router.post("/groups/start", dependencies=[Depends(require_export_license)])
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
    if not _start_export_background(run_export_task(normalized, "selected_groups")):
        raise HTTPException(status_code=503, detail="导出任务启动失败")
    return {"started": True, "status": "running", "groups_count": len(normalized)}


@router.get("/progress")
def get_export_progress():
    with export_state_lock:
        data = dict(export_state)
    data.pop("zip_path", None)
    return data


@router.get("/all/progress")
def get_all_export_progress():
    with export_state_lock:
        data = dict(export_state)
    data.pop("zip_path", None)
    return data


@router.get("/download", dependencies=[Depends(require_export_license)])
@router.get("/all/download", dependencies=[Depends(require_export_license)])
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