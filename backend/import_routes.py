"""导入域：导入包校验 / 预览 / 确认 / 报告读取。

从 main.py 按「自包含域」搬出（第六刀 2/4）。导入链路的全部辅助函数只在本模块内被
调用，因此可以整体搬走；仍然住在 main 里的能力（本地群扫描、群元信息落盘、任务占用
检查）通过 configure() 注入，未注入时调用直接抛 RuntimeError，不会静默跑空实现。
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import posixpath
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request

from . import import_merge as import_merge_module
from .archive_utils import (
    apply_local_package_counts as _apply_local_package_counts,
    get_output_dir as _get_output_dir,
    is_ignored_export_import_path as _is_ignored_export_import_path,
    is_safe_zip_path as _is_safe_zip_path,
    load_group_meta_from_db as _load_group_meta_from_db,
    merge_group_statistics as _merge_group_statistics,
    normalize_group_statistics as _normalize_group_statistics,
    safe_zip_join as _safe_zip_join,
)
from .db_path_manager import get_db_path_manager
from .runtime_state import (
    bump_data_revision,
    import_progress,
    import_progress_lock,
    set_import_progress as _set_import_progress,
)

# 数据目录口径与 main.py 完全一致：打包态取用户数据目录，源码态退回仓库根。
try:
    from .packaged_path import get_data_dir

    data_dir = get_data_dir()
except ImportError:  # pragma: no cover - 仅在未安装依赖的精简环境下触发
    data_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))

router = APIRouter()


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


@router.post("/api/import/preview")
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


@router.post("/api/import/preview-path")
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


@router.post("/api/import/confirm-path")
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


@router.post("/api/import/confirm")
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


@router.get("/api/import/progress")
def get_import_progress():
    """返回最近一次导入的进度快照。"""
    with import_progress_lock:
        return dict(import_progress)


@router.get("/api/import/reports")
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


@router.get("/api/import/reports/{report_id}")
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


# ---------------------------------------------------------------------------
# main 侧能力注入
#
# _persist_group_meta_local 定义在 main.py 更靠后的位置，scan_local_groups 与
# get_active_task_ids 属于群列表 / 任务框架，搬走会把注入关系再反向做一遍，所以按既定
# 约定用 configure() 注入。未注入时调用直接抛 RuntimeError。
# ---------------------------------------------------------------------------


def _not_configured(name: str):
    def _raise(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"import_routes 尚未 configure()：{name} 未注入")

    return _raise


scan_local_groups = _not_configured("scan_local_groups")
get_active_task_ids = _not_configured("get_active_task_ids")
_persist_group_meta_local = _not_configured("_persist_group_meta_local")


def configure(
    *,
    scan_local_groups: Any,
    get_active_task_ids: Any,
    persist_group_meta_local: Any,
) -> None:
    """把 main 侧的三项能力绑进本模块（幂等，重复调用以最后一次为准）。"""
    globals()["scan_local_groups"] = scan_local_groups
    globals()["get_active_task_ids"] = get_active_task_ids
    globals()["_persist_group_meta_local"] = persist_group_meta_local
