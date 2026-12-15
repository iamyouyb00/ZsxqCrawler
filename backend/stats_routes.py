"""统计与本地数据域：数据库总量统计、重置全部本地数据。

从 main.py 搬出（第七刀 2/3）。任务/日志/群缓存这些进程级状态全部来自 runtime_state，
与 main 引用同一批对象；只有三项 main 侧能力用 configure() 注入（任务占用检查、
群缓存失效、运行时句柄释放），未注入时调用直接抛 RuntimeError。
"""

from __future__ import annotations

import gc
import json
import os
import shutil
import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException

from .crawler_registry import clear_account_detect_cache, is_configured
from .db_path_manager import get_db_path_manager
from .packaged_path import get_project_root
from .runtime_state import (
    _active_group_tasks,
    _group_mutations_in_progress,
    _local_groups_cache,
    bump_data_revision,
    current_tasks,
    reset_task_sequence,
    sse_connections,
    task_log_metadata,
    task_log_offsets,
    task_log_sequences,
    task_logs,
    task_pause_events,
    task_state_lock,
    task_stop_flags,
)
from .zsxq_database import ZSXQDatabase
from .zsxq_file_database import ZSXQFileDatabase

# 与 main 完全同口径：输出目录默认 "output"（可用 OUTPUT_DIR 覆盖）且相对进程工作目录。
LOCAL_OUTPUT_DIR = os.environ.get("OUTPUT_DIR", "output")
project_root = get_project_root()

router = APIRouter()


@router.delete("/api/local-data/reset")
def reset_all_local_data():
    ensure_no_active_tasks()
    try:
        details = {
            "output_dir_removed": False,
            "database_dir_removed": False,
            "cache_dir_removed": False,
            "downloads_dir_removed": False,
            "config_removed": False,
            "env_files_removed": [],
            "accounts_json_reset": False,
            "accounts_json_backup_removed": False,
            "task_state_cleared": False,
        }
        errors = []

        close_runtime_handles()
        gc.collect()
        time.sleep(0.3)

        def remove_dir(key: str, path: str) -> None:
            if not os.path.exists(path):
                return
            try:
                shutil.rmtree(path, ignore_errors=False)
                details[key] = True
            except Exception as exc:
                errors.append({"path": path, "error": str(exc)})

        def remove_file(key: str, path: str) -> None:
            if not os.path.exists(path):
                return
            try:
                os.remove(path)
                details[key] = True
            except Exception as exc:
                errors.append({"path": path, "error": str(exc)})

        path_manager = get_db_path_manager()
        # 使用打包路径适配器获取输出目录
        try:
            from .packaged_path import get_output_dir
            output_dir = get_output_dir()
        except ImportError:
            output_dir = LOCAL_OUTPUT_DIR if os.path.isabs(LOCAL_OUTPUT_DIR) else os.path.join(project_root, LOCAL_OUTPUT_DIR)
        database_root = (
            os.path.dirname(path_manager.base_dir)
            if os.path.basename(path_manager.base_dir) == "databases"
            else path_manager.base_dir
        )

        remove_dir("output_dir_removed", output_dir)
        if os.path.abspath(database_root) != os.path.abspath(output_dir):
            remove_dir("database_dir_removed", database_root)

        try:
            from .packaged_path import get_data_dir
            data_dir = get_data_dir()
        except ImportError:
            data_dir = project_root
        remove_dir("cache_dir_removed", os.path.join(data_dir, "cache"))
        remove_dir("downloads_dir_removed", os.path.join(data_dir, "downloads"))
        remove_file("config_removed", os.path.join(data_dir, "config.toml"))

        for env_path in (
            os.path.join(project_root, ".env"),
            os.path.join(project_root, ".env.local"),
            os.path.join(project_root, "frontend", ".env"),
            os.path.join(project_root, "frontend", ".env.local"),
            os.path.join(project_root, "frontend", ".env.development.local"),
            os.path.join(project_root, "frontend", ".env.production.local"),
        ):
            if not os.path.exists(env_path):
                continue
            try:
                os.remove(env_path)
                details["env_files_removed"].append(env_path)
            except Exception as exc:
                errors.append({"path": env_path, "error": str(exc)})

        accounts_path = os.path.join(data_dir, "accounts.json")
        try:
            with open(accounts_path, "w", encoding="utf-8") as f:
                json.dump({"accounts": [], "group_account_map": {}}, f, ensure_ascii=False, indent=2)
            details["accounts_json_reset"] = True
        except Exception as exc:
            errors.append({"path": accounts_path, "error": str(exc)})

        remove_file("accounts_json_backup_removed", accounts_path + ".backup")

        _local_groups_cache["ids"] = set()
        _local_groups_cache["scanned_at"] = time.time()
        invalidate_group_storage_cache()
        clear_account_detect_cache()

        current_tasks.clear()
        task_logs.clear()
        task_log_sequences.clear()
        task_log_offsets.clear()
        task_log_metadata.clear()
        task_stop_flags.clear()
        task_pause_events.clear()
        sse_connections.clear()
        _active_group_tasks.clear()
        with task_state_lock:
            reset_task_sequence()
        details["task_state_cleared"] = True

        success = len(errors) == 0
        return {
            "success": success,
            "message": "已重置为初始状态" if success else "重置部分完成，部分文件删除失败",
            "details": details,
            "errors": errors,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"重置全部本地数据失败: {str(e)}")
    finally:
        with task_state_lock:
            _group_mutations_in_progress.discard("*")
        # 数据目录被清空：推进修订号，前端下一次轮询一定刷新
        bump_data_revision()


@router.get("/api/database/stats")
def get_database_stats():
    """获取数据库统计信息"""
    try:
        configured = is_configured()
        path_manager = get_db_path_manager()
        groups_info = path_manager.list_all_groups()
        has_local_data = bool(groups_info)
        if not configured and not has_local_data:
            return {
                "configured": False,
                "has_local_data": False,
                "topic_database": {
                    "stats": {},
                    "timestamp_info": {
                        "total_topics": 0,
                        "oldest_timestamp": "",
                        "newest_timestamp": "",
                        "has_data": False,
                    },
                },
                "file_database": {
                    "stats": {},
                },
            }

        # 聚合所有本地群组的数据库统计信息

        if not groups_info:
            # 已配置但尚未产生本地数据
            return {
                "configured": True,
                "has_local_data": False,
                "topic_database": {
                    "stats": {},
                    "timestamp_info": {
                        "total_topics": 0,
                        "oldest_timestamp": "",
                        "newest_timestamp": "",
                        "has_data": False,
                    },
                },
                "file_database": {
                    "stats": {},
                },
            }

        aggregated_topic_stats: Dict[str, int] = {}
        aggregated_file_stats: Dict[str, int] = {}

        oldest_ts: Optional[str] = None
        newest_ts: Optional[str] = None
        total_topics = 0
        has_data = False

        for gi in groups_info:
            group_id = gi.get("group_id")
            topics_db_path = gi.get("topics_db")
            if not topics_db_path:
                continue

            # 话题数据库统计
            db = ZSXQDatabase(topics_db_path)
            try:
                topic_stats = db.get_database_stats()
                ts_info = db.get_timestamp_range_info()
            finally:
                db.close()

            for table, count in (topic_stats or {}).items():
                aggregated_topic_stats[table] = aggregated_topic_stats.get(table, 0) + int(count or 0)

            if ts_info.get("has_data"):
                has_data = True
                ot = ts_info.get("oldest_timestamp")
                nt = ts_info.get("newest_timestamp")
                if ot:
                    if oldest_ts is None or ot < oldest_ts:
                        oldest_ts = ot
                if nt:
                    if newest_ts is None or nt > newest_ts:
                        newest_ts = nt
                total_topics += int(ts_info.get("total_topics") or 0)

            # 文件数据库统计（如存在）
            db_paths = path_manager.list_group_databases(str(group_id))
            files_db_path = db_paths.get("files")
            if files_db_path:
                fdb = ZSXQFileDatabase(files_db_path)
                try:
                    file_stats = fdb.get_database_stats()
                finally:
                    fdb.close()

                for table, count in (file_stats or {}).items():
                    aggregated_file_stats[table] = aggregated_file_stats.get(table, 0) + int(count or 0)

        timestamp_info = {
            "total_topics": total_topics,
            "oldest_timestamp": oldest_ts or "",
            "newest_timestamp": newest_ts or "",
            "has_data": has_data,
        }

        return {
            "configured": configured,
            "has_local_data": True,
            "topic_database": {
                "stats": aggregated_topic_stats,
                "timestamp_info": timestamp_info,
            },
            "file_database": {
                "stats": aggregated_file_stats,
            },
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取数据库统计失败: {str(e)}")


# ---------------------------------------------------------------------------
# main 侧能力注入
# 三项都是「其它域的实现细节」：任务占用检查读任务表、群缓存失效改 group_storage_cache、
# close_runtime_handles 要按顺序关闭爬虫/下载器/数据库句柄。未注入时直接抛 RuntimeError。
# ---------------------------------------------------------------------------


def _not_configured(name: str):
    def _raise(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"stats_routes 尚未 configure()：{name} 未注入")

    return _raise


ensure_no_active_tasks = _not_configured("ensure_no_active_tasks")
invalidate_group_storage_cache = _not_configured("invalidate_group_storage_cache")
close_runtime_handles = _not_configured("close_runtime_handles")


def configure(
    *,
    ensure_no_active_tasks: Any,
    invalidate_group_storage_cache: Any,
    close_runtime_handles: Any,
) -> None:
    """把 main 侧三项能力绑进本模块（幂等，重复调用以最后一次为准）。"""
    globals()["ensure_no_active_tasks"] = ensure_no_active_tasks
    globals()["invalidate_group_storage_cache"] = invalidate_group_storage_cache
    globals()["close_runtime_handles"] = close_runtime_handles
