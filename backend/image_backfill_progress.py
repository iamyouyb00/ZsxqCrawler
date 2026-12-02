# -*- coding: utf-8 -*-
"""图片入库进度持久化：让「中断 → 重启 → 继续」不丢进度，并能对外报告完成度。

背景：图片入库任务按 BATCH=50 分批处理，一批入库后写库、再取下一批。若进程在
两批之间被重启（用户关窗口、更新版本、崩溃），此前没有任何"未完成"记录：

- 任务内存态随进程消失，界面显示状态 unknown；
- 没有任何东西会在下次启动时把剩余图片接着入库，用户只能凭记忆手动再点一次。

本模块把每个群的入库进度落到配置库：

    image_backfill_progress(
        group_id       TEXT PRIMARY KEY,
        state          TEXT,   -- running / interrupted / completed
        processed      INTEGER,
        stored         INTEGER,
        failed         INTEGER,
        pending        INTEGER, -- 最近一次统计的待入库数量
        updated_at     TEXT
    )

`state='running'` 的行就代表"上次没跑完"，启动时据此自动续跑；跑完清成 completed。
写库失败不影响入库本身，只丢进度展示。
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime
from typing import Any, Dict, Optional

from .db_path_manager import get_db_path_manager

_lock = threading.RLock()

_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS image_backfill_progress (
    group_id   TEXT PRIMARY KEY,
    state      TEXT NOT NULL,
    processed  INTEGER NOT NULL DEFAULT 0,
    stored     INTEGER NOT NULL DEFAULT 0,
    failed     INTEGER NOT NULL DEFAULT 0,
    pending    INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
)
"""

STATE_RUNNING = "running"
STATE_INTERRUPTED = "interrupted"
STATE_COMPLETED = "completed"
# 用户主动点「停止」：与异常中断区分开。运行中崩溃/关窗保留 running（下次自动续跑），
# 手动停止写 stopped，启动续跑不会再把它捞起来，必须用户再点一次入库才恢复。
STATE_STOPPED = "stopped"


def _connect() -> sqlite3.Connection:
    db_path = get_db_path_manager().get_config_db_path()
    conn = sqlite3.connect(db_path, timeout=10, check_same_thread=False)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
    except sqlite3.Error:
        pass
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(_CREATE_SQL)
    conn.commit()


def _now() -> str:
    return datetime.now().isoformat(sep=" ", timespec="seconds")


def mark_running(group_id: str, pending: int = 0) -> bool:
    """任务开始：写入 running 状态。任何失败都静默忽略。"""
    if not group_id:
        return False
    conn = None
    try:
        conn = _connect()
        with _lock:
            _ensure_schema(conn)
            conn.execute(
                """
                INSERT INTO image_backfill_progress
                    (group_id, state, processed, stored, failed, pending, updated_at)
                VALUES (?, ?, 0, 0, 0, ?, ?)
                ON CONFLICT(group_id) DO UPDATE SET
                    state=excluded.state, processed=0, stored=0, failed=0,
                    pending=excluded.pending, updated_at=excluded.updated_at
                """,
                (str(group_id), STATE_RUNNING, int(pending or 0), _now()),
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


def update_progress(
    group_id: str,
    processed: int,
    stored: int,
    failed: int,
    pending: int,
    state: str = STATE_RUNNING,
) -> bool:
    """分批推进时更新进度，供界面显示与判断是否完成。"""
    if not group_id:
        return False
    conn = None
    try:
        conn = _connect()
        with _lock:
            _ensure_schema(conn)
            conn.execute(
                """
                INSERT INTO image_backfill_progress
                    (group_id, state, processed, stored, failed, pending, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(group_id) DO UPDATE SET
                    -- 用户手动停止后，正在收尾的任务仍会写一次 running 进度；
                    -- 用 stopped 覆盖它，否则下次启动又会被自动续跑。
                    state=CASE
                        WHEN image_backfill_progress.state = 'stopped'
                             AND excluded.state = 'running' THEN 'stopped'
                        ELSE excluded.state
                    END,
                    processed=excluded.processed,
                    stored=excluded.stored, failed=excluded.failed,
                    pending=excluded.pending, updated_at=excluded.updated_at
                """,
                (
                    str(group_id), str(state), int(processed or 0), int(stored or 0),
                    int(failed or 0), int(pending or 0), _now(),
                ),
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


def mark_completed(
    group_id: str,
    processed: int,
    stored: int,
    failed: int,
    pending: int = 0,
) -> bool:
    """任务正常结束：pending 应为 0，表示该群已无待入库图片。"""
    return update_progress(group_id, processed, stored, failed, pending, STATE_COMPLETED)


def mark_stopped(group_id: str, pending: Optional[int] = None) -> bool:
    """用户主动停止：写 stopped，启动续跑不会再自动捞起这个群。

    只改 state（可选顺带把 pending 刷新成最新值），不重置已有计数——用户下次
    手动点「图片入库」时 `mark_running()` 会把状态改回 running 并重新计数。
    """
    if not group_id:
        return False
    conn = None
    try:
        conn = _connect()
        with _lock:
            _ensure_schema(conn)
            if pending is None:
                conn.execute(
                    "UPDATE image_backfill_progress SET state=?, updated_at=? WHERE group_id=?",
                    (STATE_STOPPED, _now(), str(group_id)),
                )
            else:
                conn.execute(
                    "UPDATE image_backfill_progress SET state=?, pending=?, updated_at=? "
                    "WHERE group_id=?",
                    (STATE_STOPPED, int(pending or 0), _now(), str(group_id)),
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


def get_progress(group_id: str) -> Optional[Dict[str, Any]]:
    """读取单群进度；不存在返回 None。"""
    if not group_id:
        return None
    conn = None
    try:
        conn = _connect()
        with _lock:
            _ensure_schema(conn)
            row = conn.execute(
                "SELECT group_id, state, processed, stored, failed, pending, updated_at "
                "FROM image_backfill_progress WHERE group_id=?",
                (str(group_id),),
            ).fetchone()
        if not row:
            return None
        return {key: row[key] for key in row.keys()}
    except Exception:
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def list_incomplete_groups() -> list:
    """返回上次没跑完的群组（state=running），启动续跑时使用。"""
    conn = None
    try:
        conn = _connect()
        with _lock:
            _ensure_schema(conn)
            rows = conn.execute(
                "SELECT group_id, pending FROM image_backfill_progress WHERE state=?",
                (STATE_RUNNING,),
            ).fetchall()
        return [{"group_id": row["group_id"], "pending": row["pending"]} for row in rows]
    except Exception:
        return []
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def clear(group_id: str) -> bool:
    """删除某群进度记录（删除群组数据时调用）。"""
    if not group_id:
        return False
    conn = None
    try:
        conn = _connect()
        with _lock:
            _ensure_schema(conn)
            conn.execute("DELETE FROM image_backfill_progress WHERE group_id=?", (str(group_id),))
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