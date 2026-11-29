#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""任务参数持久化。

背景：采集/下载的请求参数此前只作为函数实参传给后台线程，任务本身只记录
`type / description / group_id`。进程重启后无法回答「上次用的是 7 天还是 30 天」
「按页数还是按时间」「排序方式是什么」，用户只能重新猜一遍。

这里把每次任务创建时的完整参数写入配置库的 `task_params` 表：

    task_params(
        task_id     TEXT PRIMARY KEY,
        task_type   TEXT,
        group_id    TEXT,
        group_ids   TEXT,        -- JSON 数组
        params_json TEXT,        -- 完整参数（JSON）
        created_at  TEXT
    )

设计取舍：
- 独立小表而不是塞进 `accounts` 库的其它表，便于按 task_id 直接查询与清理；
- 用 `task_id` 做主键，重复写入走 UPSERT，避免同一任务多次登记出现歧义；
- 写库失败绝不影响任务本身，只记日志（参数丢失比不上任务跑不起来严重）。
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from .db_path_manager import get_db_path_manager

_lock = threading.RLock()

# 保留参数记录的任务数量上限，避免长跑后无界增长
MAX_RETAINED_TASK_PARAMS = 2000

_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS task_params (
    task_id     TEXT PRIMARY KEY,
    task_type   TEXT,
    group_id    TEXT,
    group_ids   TEXT,
    params_json TEXT,
    created_at  TEXT NOT NULL
)
"""


def _connect() -> sqlite3.Connection:
    """打开配置库连接（与账号库同一个文件）。"""
    db_path = get_db_path_manager().get_config_db_path()
    conn = sqlite3.connect(db_path, timeout=10, check_same_thread=False)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
    except sqlite3.Error:
        pass
    conn.row_factory = sqlite3.Row
    return conn


def ensure_schema(conn: Optional[sqlite3.Connection] = None) -> None:
    """确保 task_params 表存在；可传入已有连接以复用。"""
    own = conn is None
    if own:
        conn = _connect()
    try:
        with _lock:
            conn.execute(_CREATE_SQL)
            conn.commit()
    finally:
        if own and conn is not None:
            conn.close()


def _json_safe(value: Any) -> Any:
    """把 Pydantic 模型 / datetime / set 等转换为可 JSON 序列化的结构。"""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    # Pydantic v2：优先用 model_dump(mode="json")，datetime 会被转成 ISO 字符串
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        try:
            return dump(mode="json")
        except TypeError:
            try:
                return dump()
            except Exception:
                return str(value)
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (set, frozenset, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, Iterable) and not isinstance(value, (bytes, bytearray)):
        try:
            return [_json_safe(v) for v in value]
        except Exception:
            return str(value)
    return str(value)


def save_task_params(
    task_id: str,
    task_type: str,
    params: Optional[Dict[str, Any]] = None,
    group_id: Optional[str] = None,
    group_ids: Optional[List[str]] = None,
) -> bool:
    """写入（或覆盖）一个任务的参数记录。失败只返回 False，不抛异常。"""
    if not task_id:
        return False
    payload = _json_safe(params or {})
    try:
        params_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        params_json = json.dumps({"unserializable": str(payload)}, ensure_ascii=False)
    group_ids_json = json.dumps([str(g) for g in (group_ids or [])], ensure_ascii=False)

    conn = None
    try:
        conn = _connect()
        with _lock:
            ensure_schema(conn)
            conn.execute(
                """
                INSERT INTO task_params (task_id, task_type, group_id, group_ids, params_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    task_type   = excluded.task_type,
                    group_id    = excluded.group_id,
                    group_ids   = excluded.group_ids,
                    params_json = excluded.params_json
                """,
                (
                    str(task_id),
                    str(task_type or ""),
                    None if group_id is None else str(group_id),
                    group_ids_json,
                    params_json,
                    datetime.now().isoformat(sep=" ", timespec="seconds"),
                ),
            )
            # 只保留最近 MAX_RETAINED_TASK_PARAMS 条
            conn.execute(
                """
                DELETE FROM task_params
                WHERE task_id NOT IN (
                    SELECT task_id FROM task_params ORDER BY created_at DESC LIMIT ?
                )
                """,
                (MAX_RETAINED_TASK_PARAMS,),
            )
            conn.commit()
        return True
    except Exception:
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def get_task_params(task_id: str) -> Optional[Dict[str, Any]]:
    """读取单个任务的参数记录；不存在返回 None。"""
    if not task_id:
        return None
    conn = None
    try:
        conn = _connect()
        with _lock:
            ensure_schema(conn)
            row = conn.execute(
                "SELECT task_id, task_type, group_id, group_ids, params_json, created_at "
                "FROM task_params WHERE task_id = ?",
                (str(task_id),),
            ).fetchone()
        if not row:
            return None
        try:
            params = json.loads(row["params_json"] or "{}")
        except (TypeError, ValueError):
            params = {}
        try:
            group_ids = json.loads(row["group_ids"] or "[]")
        except (TypeError, ValueError):
            group_ids = []
        return {
            "task_id": row["task_id"],
            "task_type": row["task_type"],
            "group_id": row["group_id"],
            "group_ids": group_ids,
            "params": params,
            "created_at": row["created_at"],
        }
    except Exception:
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def delete_task_params(task_ids: List[str]) -> int:
    """批量删除参数记录，返回删除条数。"""
    ids = [str(t) for t in (task_ids or []) if t]
    if not ids:
        return 0
    conn = None
    try:
        conn = _connect()
        with _lock:
            ensure_schema(conn)
            placeholders = ",".join("?" for _ in ids)
            cur = conn.execute(f"DELETE FROM task_params WHERE task_id IN ({placeholders})", ids)
            conn.commit()
            return int(cur.rowcount or 0)
    except Exception:
        return 0
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass