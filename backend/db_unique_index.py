"""SQLite 唯一索引迁移：为语义唯一但历史无约束的表补唯一索引。

背景：多个表的主键是自增 id，但业务上按若干列唯一（如 talks.topic_id）。
历史的 INSERT OR IGNORE / INSERT OR REPLACE 因没有唯一约束而失效，导致重复行。
本模块在数据库初始化时幂等地清理已有重复行（保留最早一条）并创建唯一索引，
使现有的 upsert 语句真正生效。
"""

from __future__ import annotations

import sqlite3
from typing import Iterable, Tuple


def ensure_unique_index(
    conn: sqlite3.Connection,
    table: str,
    index_name: str,
    key_columns: Iterable[str],
    verbose: bool = False,
) -> bool:
    """清理 table 中按 key_columns 重复的行并创建唯一索引。

    返回是否实际创建了新索引。对不存在的表静默跳过。
    """
    keys = list(key_columns)
    if not keys:
        return False

    try:
        # 表是否存在
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if row is None:
            return False

        # 索引已存在则跳过（历史重复行假定此前已清理）
        existing = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (index_name,)
        ).fetchone()
        if existing is not None:
            return False

        # 确认所有 key 列都存在于表中
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if not all(k in cols for k in keys):
            return False

        key_list = ", ".join(keys)
        # 删除重复行：每组保留 rowid 最小（最早插入）的一条
        conn.execute(
            f"DELETE FROM {table} WHERE rowid NOT IN ("
            f"SELECT MIN(rowid) FROM {table} GROUP BY {key_list})"
        )
        conn.execute(
            f"CREATE UNIQUE INDEX {index_name} ON {table} ({key_list})"
        )
        conn.commit()
        if verbose:
            print(f"✅ 唯一索引已创建: {index_name} on {table}({key_list})")
        return True
    except sqlite3.Error:
        # 迁移失败不应阻断数据库初始化
        return False


# (表名, 索引名, 业务唯一列)
MIGRATIONS: Tuple[Tuple[str, str, Tuple[str, ...]], ...] = (
    # 话题库
    ("talks", "uq_topics_talks_topic", ("topic_id",)),
    ("articles", "uq_topics_articles_topic_article", ("topic_id", "article_id")),
    ("likes", "uq_topics_likes_topic_user", ("topic_id", "user_id")),
    ("like_emojis", "uq_topics_like_emojis_topic_emoji", ("topic_id", "emoji_key")),
    ("user_liked_emojis", "uq_topics_user_liked_emojis_topic_emoji", ("topic_id", "emoji_key")),
    ("questions", "uq_topics_questions_topic", ("topic_id",)),
    ("answers", "uq_topics_answers_topic", ("topic_id",)),
    ("topic_files", "uq_topics_topic_files_topic_file", ("topic_id", "file_id")),
    # 文件库
    ("file_topic_relations", "uq_files_relations_file_topic", ("file_id", "topic_id")),
    ("latest_likes", "uq_files_latest_likes_topic_user", ("topic_id", "owner_user_id")),
    ("like_emojis", "uq_files_like_emojis_topic_emoji", ("topic_id", "emoji_key")),
    ("user_liked_emojis", "uq_files_user_liked_emojis_topic_emoji", ("topic_id", "emoji_key")),
    ("topic_columns", "uq_files_topic_columns_topic_column", ("topic_id", "column_id")),
    ("solutions", "uq_files_solutions_topic_task", ("topic_id", "task_id")),
    ("solution_files", "uq_files_solution_files_solution_file", ("solution_id", "file_id")),
)


def apply_unique_index_migrations(conn: sqlite3.Connection, tables: Iterable[str], verbose: bool = False) -> int:
    """对指定表集合应用唯一索引迁移，返回创建的索引数量。

    tables 为允许迁移的表名集合（避免把同名表误用于不同库结构）。
    """
    allowed = set(tables)
    created = 0
    for table, index_name, keys in MIGRATIONS:
        if table not in allowed:
            continue
        if ensure_unique_index(conn, table, index_name, keys, verbose=verbose):
            created += 1
    return created
