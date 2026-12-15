"""群维护域路由：单群导出、删除群本地数据。

两项 main 侧能力由 :func:`configure` 在装配时注入（未注入调用即抛 `RuntimeError`）：

- `build_manifest`：导出清单要带账号侧元信息（成员数、试用期），这份元信息由
  `group_catalog._load_account_groups_meta_map()` 出网/读账号库取回，与 `export_routes`
  共用同一个实现，不能各写一份（否则单群导出与全量导出的清单口径会分叉）；
- `remove_sqlite_file`：与「清空话题库」「清空文件库」共用同一份 sqlite 清理逻辑。

另外两项按**对象身份**注入：`group_storage_cache` / `group_storage_cache_lock`——它们是
`main._group_storage_cache` 本体（`crawl_routes`、`stats_routes` 读的也是它），本模块只
删掉该群的体积条目，各持一份会出现「删了群、概览页仍显示占用」。
"""

import asyncio
import os
import posixpath
import shutil
import threading
import time
from datetime import datetime
from typing import Any, Callable, Dict, MutableMapping

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from .archive_utils import (
    get_output_dir as _get_output_dir,
    is_safe_zip_path as _is_safe_zip_path,
    zip_directory_with_manifest as _zip_directory_with_manifest,
)
from .db_path_manager import get_db_path_manager
from .image_routes import _clear_group_image_cache
from .license_routes import require_export_license
from .runtime_state import (
    _group_mutations_in_progress,
    _local_groups_cache,
    bump_data_revision,
    task_state_lock,
)
from .task_runtime import _ensure_no_active_group_task

router = APIRouter()


def _not_configured(name: str) -> Callable[..., Any]:
    def _missing(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(
            f"{name} 未由 backend.main 装配（group_admin_routes.configure 未调用）"
        )

    return _missing


# 注入位留空实现：正文沿用 main 里的私有名（`_build_export_manifest` 等），
# 这里用同名的模块级占位符承接，configure() 把它们替换成 main 传入的函数/对象。
_build_export_manifest: Callable[..., Dict[str, Any]] = _not_configured("build_manifest")
remove_sqlite_file: Callable[[str], Any] = _not_configured("remove_sqlite_file")
_group_storage_cache: MutableMapping[str, Any] = {}
_group_storage_cache_lock: Any = threading.Lock()


def configure(
    *,
    build_manifest: Callable[..., Dict[str, Any]],
    remove_sqlite_file: Callable[[str], Any],
    group_storage_cache: MutableMapping[str, Any],
    group_storage_cache_lock: Any,
) -> None:
    """装配 main 侧能力（晚绑定：函数传 lambda，缓存 dict 与锁按对象身份传入）。"""
    globals().update(
        _build_export_manifest=build_manifest,
        remove_sqlite_file=remove_sqlite_file,
        _group_storage_cache=group_storage_cache,
        _group_storage_cache_lock=group_storage_cache_lock,
    )


# 数据目录基准（与 main 同一口径）。
try:
    from .packaged_path import get_data_dir

    data_dir = get_data_dir()
except ImportError:  # 直接以脚本方式运行 backend/ 下的文件时
    data_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))


@router.get("/api/groups/{group_id}/export", dependencies=[Depends(require_export_license)])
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

@router.delete("/api/groups/{group_id}")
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
