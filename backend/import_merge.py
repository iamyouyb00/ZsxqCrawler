#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""导入包与本地同群数据的行级合并。

设计原则：
1. 本地已有数据优先，导入包只补缺失。
2. 不覆盖 download_status / local_path / download_time / cover_local_path。
3. 对自增主键表，只复制"新增 topic / 新增 file"关联的数据，避免重复行。
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set


PRESERVE_FIELDS = {
    "download_status",
    "local_path",
    "download_time",
    "cover_local_path",
}


def _table_exists(conn: sqlite3.Connection, schema: str, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM {}.sqlite_master WHERE type='table' AND name=?".format(schema),
        (table,),
    ).fetchone()
    return row is not None


def _columns(conn: sqlite3.Connection, schema: str, table: str) -> List[str]:
    if not _table_exists(conn, schema, table):
        return []
    return [row[1] for row in conn.execute("PRAGMA {}.table_info({})".format(schema, table))]


def _common_columns(conn: sqlite3.Connection, table: str) -> List[str]:
    src = _columns(conn, "src", table)
    dst = _columns(conn, "main", table)
    return [column for column in src if column in dst]


def _quote(identifier: str) -> str:
    return '"{}"'.format(identifier.replace('"', '""'))


def _insert_missing(
    conn: sqlite3.Connection,
    table: str,
    keys: Sequence[str],
    extra_where: str = "",
) -> int:
    """从 src.<table> 插入 main.<table> 中不存在的行。"""
    columns = _common_columns(conn, table)
    if not columns or any(key not in columns for key in keys):
        return 0

    key_sql = " AND ".join(
        "d.{0}=s.{0}".format(_quote(key)) for key in keys
    )
    where = "NOT EXISTS (SELECT 1 FROM main.{0} d WHERE {1})".format(
        _quote(table), key_sql
    )
    if extra_where:
        where += " AND ({})".format(extra_where)

    col_sql = ", ".join(_quote(column) for column in columns)
    select_sql = ", ".join("s.{}".format(_quote(column)) for column in columns)
    sql = "INSERT INTO main.{0} ({1}) SELECT {2} FROM src.{0} s WHERE {3}".format(
        _quote(table), col_sql, select_sql, where
    )
    return conn.execute(sql).rowcount


def _new_ids_set(conn: sqlite3.Connection, table: str, column: str = "topic_id") -> Set[str]:
    return {
        str(row[0])
        for row in conn.execute("SELECT {} FROM main.{}".format(_quote(column), _quote(table)))
        if row[0] is not None
    }


def _create_temp_id_table(
    conn: sqlite3.Connection,
    table_name: str,
    ids: Iterable[str],
    column: str = "id",
) -> None:
    conn.execute("DROP TABLE IF EXISTS temp.{}".format(_quote(table_name)))
    conn.execute(
        "CREATE TEMP TABLE {}({} TEXT PRIMARY KEY)".format(_quote(table_name), _quote(column))
    )
    conn.executemany(
        "INSERT OR IGNORE INTO temp.{}({}) VALUES (?)".format(_quote(table_name), _quote(column)),
        ((str(value),) for value in ids),
    )


def _copy_related_by_new_parent(
    conn: sqlite3.Connection,
    table: str,
    parent_column: str,
    temp_table: str,
    keys: Sequence[str],
) -> int:
    """只复制 parent 在新增集合中的关联行，避免自增表重复。"""
    columns = _common_columns(conn, table)
    if not columns or parent_column not in columns or any(key not in columns for key in keys):
        return 0

    key_sql = " AND ".join(
        "d.{0}=s.{0}".format(_quote(key)) for key in keys
    )
    col_sql = ", ".join(_quote(column) for column in columns)
    select_sql = ", ".join("s.{}".format(_quote(column)) for column in columns)
    sql = """
        INSERT INTO main.{table} ({cols})
        SELECT {select_sql}
        FROM src.{table} s
        JOIN temp.{temp} n ON CAST(s.{parent} AS TEXT)=n.id
        WHERE NOT EXISTS (
            SELECT 1 FROM main.{table} d WHERE {key_sql}
        )
    """.format(
        table=_quote(table),
        cols=col_sql,
        select_sql=select_sql,
        temp=_quote(temp_table),
        parent=_quote(parent_column),
        key_sql=key_sql,
    )
    return conn.execute(sql).rowcount


def _count(conn: sqlite3.Connection, table: str) -> int:
    if not _table_exists(conn, "main", table):
        return 0
    return int(conn.execute("SELECT COUNT(*) FROM main.{}".format(_quote(table))).fetchone()[0])


def _attach_source(conn: sqlite3.Connection, src_path: str) -> None:
    conn.execute("ATTACH DATABASE ? AS src", (src_path,))


def _detach_source(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("DETACH DATABASE src")
    except sqlite3.Error:
        pass


def _open_dst(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys=OFF")
    return conn


def merge_topic_db(src_path: str, dst_path: str, group_id: str, report: Dict[str, Any]) -> Set[str]:
    """合并话题库，返回新增的 topic_id 集合。"""
    conn = _open_dst(dst_path)
    try:
        _attach_source(conn, src_path)
        existing_topics = _new_ids_set(conn, "topics")
        source_topics = {
            str(row[0])
            for row in conn.execute("SELECT topic_id FROM src.topics")
            if row[0] is not None
        }
        new_topic_ids = source_topics - existing_topics

        report["groups"] = {}
        report["groups"]["groups"] = _insert_missing(conn, "groups", ["group_id"])
        report["groups"]["users"] = _insert_missing(conn, "users", ["user_id"])
        report["groups"]["tags"] = _insert_missing(conn, "tags", ["tag_id"])
        report["groups"]["topics"] = _insert_missing(conn, "topics", ["topic_id"])

        _create_temp_id_table(conn, "import_new_topics", new_topic_ids)

        # 新增话题的附属内容整组复制，避免自增表重复。
        for table, keys in (
            ("talks", ["id"]),
            ("articles", ["id"]),
            ("likes", ["id"]),
            ("like_emojis", ["id"]),
            ("user_liked_emojis", ["id"]),
            ("questions", ["id"]),
            ("answers", ["id"]),
            ("topic_tags", ["id"]),
            ("topic_files", ["id"]),
        ):
            report["groups"][table] = _copy_related_by_new_parent(
                conn, table, "topic_id", "import_new_topics", keys
            )

        # 评论/图片：新增话题整组复制；已有话题按业务 ID 补缺失。
        report["groups"]["comments"] = _insert_missing(conn, "comments", ["comment_id"])
        report["groups"]["images"] = _insert_missing(conn, "images", ["image_id"])

        try:
            conn.execute(
                "UPDATE main.groups SET topics_count=(SELECT COUNT(*) FROM main.topics WHERE group_id=?) WHERE group_id=?",
                (group_id, group_id),
            )
        except sqlite3.Error:
            pass

        conn.commit()
        report["topics_before"] = len(existing_topics)
        report["topics_after"] = _count(conn, "topics")
        return new_topic_ids
    finally:
        _detach_source(conn)
        conn.close()


def merge_file_db(
    src_path: str,
    dst_path: str,
    new_topic_ids: Set[str],
    report: Dict[str, Any],
) -> None:
    """合并文件库；本地已有文件的下载状态与路径永不覆盖。"""
    conn = _open_dst(dst_path)
    try:
        _attach_source(conn, src_path)
        existing_files = _new_ids_set(conn, "files", "file_id")

        report["files"] = {}
        report["files"]["groups"] = _insert_missing(conn, "groups", ["group_id"])
        report["files"]["users"] = _insert_missing(conn, "users", ["user_id"])
        report["files"]["topics"] = _insert_missing(conn, "topics", ["topic_id"])
        report["files"]["files"] = _insert_missing(conn, "files", ["file_id"])

        source_files = {
            str(row[0])
            for row in conn.execute("SELECT file_id FROM src.files")
            if row[0] is not None
        }
        new_file_ids = source_files - existing_files
        _create_temp_id_table(conn, "import_new_files", new_file_ids, column="id")

        report["files"]["file_topic_relations"] = _copy_related_by_new_parent(
            conn, "file_topic_relations", "file_id", "import_new_files", ["id"]
        )

        _create_temp_id_table(conn, "import_new_topics_files", new_topic_ids)
        for table, parent in (
            ("talks", "topic_id"),
            ("topic_files", "topic_id"),
            ("columns", "column_id"),
            ("topic_columns", "topic_id"),
            ("solutions", "topic_id"),
        ):
            if parent == "column_id":
                continue
            _copy_related_by_new_parent(conn, table, parent, "import_new_topics_files", ["id"])

        for table, key in (
            ("comments", "comment_id"),
            ("images", "image_id"),
            ("like_emojis", "id"),
            ("latest_likes", "id"),
            ("user_liked_emojis", "id"),
        ):
            if key in ("id",):
                # 自增表只复制新增话题相关内容，上面已处理主要表。
                continue
            report["files"][table] = _insert_missing(conn, table, [key])

        conn.commit()
        report["files_before"] = len(existing_files)
        report["files_after"] = _count(conn, "files")
    finally:
        _detach_source(conn)
        conn.close()


def merge_columns_db(src_path: str, dst_path: str, report: Dict[str, Any]) -> None:
    """合并专栏库；已有图片/文件/视频的本地状态不覆盖。"""
    conn = _open_dst(dst_path)
    try:
        _attach_source(conn, src_path)
        report["columns"] = {
            "users": _insert_missing(conn, "users", ["user_id"]),
            "columns": _insert_missing(conn, "columns", ["column_id"]),
            "topic_details": _insert_missing(conn, "topic_details", ["topic_id"]),
            "column_topics": _insert_missing(conn, "column_topics", ["topic_id", "column_id"]),
            "topic_owners": _insert_missing(conn, "topic_owners", ["topic_id", "owner_type"]),
            "comments": _insert_missing(conn, "comments", ["comment_id"]),
            "images": _insert_missing(conn, "images", ["image_id"]),
            "files": _insert_missing(conn, "files", ["file_id"]),
            "videos": _insert_missing(conn, "videos", ["video_id"]),
        }
        conn.commit()
        report["column_topics_after"] = _count(conn, "column_topics")
    finally:
        _detach_source(conn)
        conn.close()


def copy_missing_assets(src_group_dir: str, dst_group_dir: str) -> Dict[str, int]:
    """复制导入包中本地缺失的物理文件，已存在的不覆盖。"""
    stats = {"copied": 0, "skipped_existing": 0}
    if not os.path.isdir(src_group_dir):
        return stats
    os.makedirs(dst_group_dir, exist_ok=True)
    for root, _dirs, files in os.walk(src_group_dir):
        rel_root = os.path.relpath(root, src_group_dir)
        for name in files:
            if name.endswith(".db") or name == "group_meta.json":
                continue
            rel = name if rel_root == "." else os.path.join(rel_root, name)
            target = os.path.join(dst_group_dir, rel)
            if os.path.exists(target):
                stats["skipped_existing"] += 1
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(os.path.join(root, name), target)
            stats["copied"] += 1
    return stats


def merge_group(src_group_dir: str, dst_group_dir: str, group_id: str) -> Dict[str, Any]:
    """合并单个社群的三类数据库与物理文件。"""
    report: Dict[str, Any] = {"group_id": group_id, "action": "merged", "errors": []}
    os.makedirs(dst_group_dir, exist_ok=True)

    for kind in ("topics", "files", "columns"):
        src_db = os.path.join(src_group_dir, "zsxq_{}_{}.db".format(kind, group_id))
        dst_db = os.path.join(dst_group_dir, "zsxq_{}_{}.db".format(kind, group_id))
        if not os.path.exists(src_db):
            report[kind] = {"skipped": "source_db_missing"}
            continue
        if not os.path.exists(dst_db):
            # 本地没有该库：直接复制整库，不涉及状态覆盖。
            shutil.copy2(src_db, dst_db)
            report[kind] = {"action": "copied"}
            continue
        try:
            if kind == "topics":
                new_topic_ids = merge_topic_db(src_db, dst_db, group_id, report)
            elif kind == "files":
                new_topic_ids = report.get("_new_topic_ids", set())
                merge_file_db(src_db, dst_db, new_topic_ids, report)
            else:
                merge_columns_db(src_db, dst_db, report)
            if kind == "topics":
                report["_new_topic_ids"] = new_topic_ids
        except Exception as exc:  # 单库失败不影响其他库，由主流程判断回滚
            report["errors"].append("{}: {}".format(kind, exc))

    report["assets"] = copy_missing_assets(src_group_dir, dst_group_dir)
    report.pop("_new_topic_ids", None)
    return report
