#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""归档包（导出 / 导入）共用的路径、清单与打包工具。

这一层只依赖标准库和 backend 内独立的工具模块，**不 import backend.main**：
- ``packaged_path``：开发/打包环境的 output 目录解析
- ``image_cache_manager``：封面图缓存（写进清单的 data URL）
- ``import_merge``：清单里的 schema_version

导出路由（``export_routes.py``）和导入路由（仍在 ``main.py``）共用这里的实现，
保证「导出的包能被导入」这条契约只有一份代码。

账号侧的社群元信息（成员数、试用期等）需要出网，由调用方通过
``account_meta_map`` 参数注入，本模块不碰 Cookie 与平台请求。
"""

import base64
import json
import mimetypes
import os
import posixpath
import sqlite3
import tempfile
import zipfile
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from fastapi import HTTPException

from . import image_cache_manager as image_cache_module
from . import import_merge as import_merge_module

LOCAL_OUTPUT_DIR = os.environ.get("OUTPUT_DIR", "output")


# ---------------------------------------------------------------------------
# output 目录与路径安全
# ---------------------------------------------------------------------------

def get_output_dir() -> str:
    """返回本地 output 目录。

    与 main 的 ``LOCAL_OUTPUT_DIR`` 保持同一语义：``OUTPUT_DIR`` 为绝对路径时直接用，
    相对路径一律以数据目录为基准（默认 ``<数据目录>/output``，等价 packaged_path.get_output_dir）。
    """
    if os.path.isabs(LOCAL_OUTPUT_DIR):
        return LOCAL_OUTPUT_DIR
    from .packaged_path import get_data_dir
    return os.path.join(get_data_dir(), LOCAL_OUTPUT_DIR)


def is_safe_zip_path(path: str) -> bool:
    """压缩包内的相对路径是否安全（不允许绝对路径、盘符、. 与 ..）。"""
    normalized = path.replace("\\", "/")
    if not normalized or normalized.startswith("/"):
        return False
    drive, _ = os.path.splitdrive(normalized)
    if drive:
        return False
    parts = [part for part in normalized.split("/") if part]
    return bool(parts) and all(part not in {".", ".."} for part in parts)


def safe_zip_join(base_dir: str, archive_path: str) -> str:
    """把压缩包内的相对路径拼到 base_dir 下，越界即拒绝。"""
    if not is_safe_zip_path(archive_path):
        raise HTTPException(status_code=400, detail=f"压缩包包含非法路径: {archive_path}")
    target = os.path.abspath(os.path.join(base_dir, *archive_path.replace("\\", "/").split("/")))
    base_abs = os.path.abspath(base_dir)
    if target != base_abs and not target.startswith(base_abs + os.sep):
        raise HTTPException(status_code=400, detail=f"压缩包路径越界: {archive_path}")
    return target


def is_ignored_export_import_path(path: str) -> bool:
    """SQLite 旁路文件与配置库不参与导出/导入。"""
    normalized = path.replace("\\", "/").strip("/")
    filename = posixpath.basename(normalized)
    if not filename:
        return False
    if filename.endswith(("-wal", "-shm")):
        return True
    if filename in {"zsxq_config.db", "zsxq_config.db-wal", "zsxq_config.db-shm"}:
        return True
    return False


def get_directory_size(path: str) -> int:
    total = 0
    if not os.path.exists(path):
        return total
    for root, _, files in os.walk(path):
        for filename in files:
            file_path = os.path.join(root, filename)
            rel_path = os.path.relpath(file_path, path).replace("\\", "/")
            if is_ignored_export_import_path(rel_path):
                continue
            try:
                if os.path.isfile(file_path):
                    total += os.path.getsize(file_path)
            except OSError:
                continue
    return total


def find_group_dirs_under_output(output_dir: str) -> List[Dict[str, str]]:
    """列出 output 与 output/databases 下的纯数字群目录（去重）。"""
    results: List[Dict[str, str]] = []
    candidates = [output_dir, os.path.join(output_dir, "databases")]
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


# ---------------------------------------------------------------------------
# 社群元信息（本地库 / group_meta.json / 平台账号）合并
# ---------------------------------------------------------------------------

def safe_int_value(value: Any) -> int:
    try:
        return int(value or 0)
    except Exception:
        return 0


def normalize_group_statistics(
    statistics: Any,
    *,
    topics_count: Optional[int] = None,
    users_count: Optional[int] = None,
    files_count: Optional[int] = None,
) -> Dict[str, Any]:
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

    normalized["members"] = {**members, "count": safe_int_value(member_count)}
    normalized["topics"] = {
        **topics,
        "topics_count": safe_int_value(topic_count),
        "answers_count": safe_int_value(answer_count),
        "digests_count": safe_int_value(digest_count),
    }
    normalized["files"] = {**files, "count": safe_int_value(file_count)}
    normalized["members_count"] = normalized["members"]["count"]
    normalized["topics_count"] = normalized["topics"]["topics_count"]
    normalized["files_count"] = normalized["files"]["count"]
    return normalized


def merge_group_statistics(*statistics_sources: Any) -> Dict[str, Any]:
    """合并多来源统计，保留每个字段里可信的最大非零值。"""
    merged = normalize_group_statistics({})
    for source in statistics_sources:
        if not isinstance(source, dict):
            continue
        normalized = normalize_group_statistics(source)
        merged["members"]["count"] = max(
            safe_int_value(merged.get("members", {}).get("count")),
            safe_int_value(normalized.get("members", {}).get("count")),
        )
        merged["topics"]["topics_count"] = max(
            safe_int_value(merged.get("topics", {}).get("topics_count")),
            safe_int_value(normalized.get("topics", {}).get("topics_count")),
        )
        merged["topics"]["answers_count"] = max(
            safe_int_value(merged.get("topics", {}).get("answers_count")),
            safe_int_value(normalized.get("topics", {}).get("answers_count")),
        )
        merged["topics"]["digests_count"] = max(
            safe_int_value(merged.get("topics", {}).get("digests_count")),
            safe_int_value(normalized.get("topics", {}).get("digests_count")),
        )
        merged["files"]["count"] = max(
            safe_int_value(merged.get("files", {}).get("count")),
            safe_int_value(normalized.get("files", {}).get("count")),
        )

    merged["members_count"] = merged["members"]["count"]
    merged["topics_count"] = merged["topics"]["topics_count"]
    merged["files_count"] = merged["files"]["count"]
    return merged


def apply_local_package_counts(statistics: Any, local_statistics: Any) -> Dict[str, Any]:
    """
    导入/导出包中的话题数、文件数应代表包内本地数据库的真实数据量；
    成员数仍优先使用官方/元数据中的社群成员数，本地库仅作为兜底。
    """
    combined = merge_group_statistics(statistics)
    local = normalize_group_statistics(local_statistics or {})
    local_topics_count = safe_int_value(local.get("topics", {}).get("topics_count"))
    local_files_count = safe_int_value(local.get("files", {}).get("count"))
    local_members_count = safe_int_value(local.get("members", {}).get("count"))

    if local_topics_count > 0:
        combined["topics"]["topics_count"] = local_topics_count
    if local_files_count > 0:
        combined["files"]["count"] = local_files_count
    if not safe_int_value(combined.get("members", {}).get("count")) and local_members_count > 0:
        combined["members"]["count"] = local_members_count

    combined["members_count"] = combined["members"]["count"]
    combined["topics_count"] = combined["topics"]["topics_count"]
    combined["files_count"] = combined["files"]["count"]
    return combined


def sqlite_count(cursor: sqlite3.Cursor, query: str, params: tuple = ()) -> int:
    try:
        cursor.execute(query, params)
        row = cursor.fetchone()
        return safe_int_value(row[0] if row else 0)
    except Exception:
        return 0


def merge_group_meta(base: Dict[str, Any], extra: Dict[str, Any], *, override: bool = False) -> Dict[str, Any]:
    if not isinstance(extra, dict):
        return base
    for key, value in extra.items():
        if value in (None, "", {}, []):
            continue
        if override or base.get(key) in (None, "", {}, []):
            base[key] = value
    return base


def load_group_meta_from_file(group_dir: str) -> Dict[str, Any]:
    meta_path = os.path.join(group_dir, "group_meta.json")
    if not os.path.exists(meta_path):
        return {}
    try:
        with open(meta_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_group_meta_from_db(group_id: str, group_dir: str) -> Dict[str, Any]:
    """从群目录下的 topics/files 库统计真实条数（只读 SQL 查询，不写库）。"""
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
                cursor.execute(
                    "SELECT name, type, background_url FROM groups WHERE CAST(group_id AS TEXT) = ? LIMIT 1",
                    (str(group_id),),
                )
                row = cursor.fetchone()
                if row:
                    meta.update({
                        "name": row[0],
                        "type": row[1],
                        "background_url": row[2],
                    })
            except Exception:
                pass

            topics_count = sqlite_count(
                cursor,
                "SELECT COUNT(*) FROM topics WHERE CAST(group_id AS TEXT) = ?",
                (str(group_id),),
            )
            if topics_count == 0:
                topics_count = sqlite_count(cursor, "SELECT COUNT(*) FROM topics")

            users_count = sqlite_count(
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
                users_count = sqlite_count(cursor, "SELECT COUNT(DISTINCT owner_user_id) FROM talks")

            answers_count = sqlite_count(
                cursor,
                "SELECT COUNT(*) FROM topics WHERE CAST(group_id AS TEXT) = ? AND answered = 1",
                (str(group_id),),
            )
            digests_count = sqlite_count(
                cursor,
                "SELECT COUNT(*) FROM topics WHERE CAST(group_id AS TEXT) = ? AND digested = 1",
                (str(group_id),),
            )
            topic_files_count = sqlite_count(cursor, "SELECT COUNT(*) FROM topic_files")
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
    meta["statistics"] = normalize_group_statistics(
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


def account_group_to_meta(group: Dict[str, Any]) -> Dict[str, Any]:
    """把平台群列表里的一条原始数据摊平成清单字段。"""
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
        "statistics": normalize_group_statistics(group.get("statistics", {}) or {}),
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


def build_image_data_url(image_path: str) -> str:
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


def get_group_cover_image_data_url(group_dir: str, cover_url: str) -> str:
    if not cover_url:
        return ""
    try:
        cache_manager = image_cache_module.ImageCacheManager(os.path.join(group_dir, "images"))
        success, path, _ = cache_manager.download_and_cache(cover_url, timeout=8)
        if success and path:
            return build_image_data_url(str(path))
    except Exception:
        return ""
    return ""


def build_group_manifest_entry(
    group_id: str,
    group_dir: str,
    account_meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    db_meta = load_group_meta_from_db(group_id, group_dir)
    file_meta = load_group_meta_from_file(group_dir)
    meta: Dict[str, Any] = {}
    merge_group_meta(meta, db_meta, override=True)
    merge_group_meta(meta, file_meta, override=True)
    merge_group_meta(meta, account_meta or {}, override=False)

    meta_statistics = merge_group_statistics(
        file_meta.get("statistics") if isinstance(file_meta, dict) else {},
        account_meta.get("statistics") if isinstance(account_meta, dict) else {},
    )
    statistics = apply_local_package_counts(meta_statistics, db_meta.get("statistics") or {})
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
        "cover_image_data_url": get_group_cover_image_data_url(group_dir, background_url),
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
        "size_bytes": get_directory_size(group_dir),
    }


# ---------------------------------------------------------------------------
# manifest 与 zip 打包
# ---------------------------------------------------------------------------

def build_export_manifest(
    export_type: str,
    source_path: str,
    archive_root: str,
    groups: List[Dict[str, str]],
    data_size_bytes: Optional[int] = None,
    account_meta_map: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """生成清单。account_meta_map 由调用方注入（本模块不出网）。"""
    meta_map = account_meta_map or {}
    exported_at = datetime.now().astimezone().isoformat(timespec="seconds")
    group_entries = [
        build_group_manifest_entry(item["group_id"], item["path"], meta_map.get(str(item["group_id"])))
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
            int(data_size_bytes) if data_size_bytes is not None else get_directory_size(source_path)
        ),
        "groups_count": len(group_entries),
        "groups": group_entries,
    }


def zip_directory_with_manifest(
    source_path: str,
    archive_root: str,
    manifest: Dict[str, Any],
    progress_callback: Optional[Callable[[int, int], None]] = None,
    allowed_dirs: Optional[List[str]] = None,
) -> str:
    """把目录打成 zip 并写入 manifest.json，返回临时 zip 路径（调用方负责删除）。"""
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
            if not is_ignored_export_import_path(posixpath.join(archive_root, rel_file)):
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
                if is_ignored_export_import_path(zip_name):
                    continue
                zf.write(file_path, zip_name)
                processed += 1
                if progress_callback and processed % 5 == 0:
                    progress_callback(processed, total_files)
    if progress_callback:
        progress_callback(processed, total_files)
    return temp_path