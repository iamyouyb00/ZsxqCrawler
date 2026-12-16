# -*- coding: utf-8 -*-
"""话题全文检索：FTS5 + 中文双字切分。

为什么不用内置 tokenizer：`unicode61` 把一整段汉字当成一个 token，搜「增长」匹配不到
「业绩增长」；`trigram` 又要求查询至少 3 个字符，而中文两字词（「复盘」「招聘」）恰恰是
最常见的查询。这里改为**只索引相邻双字**，查询时把关键词同样切成双字序列，用短语匹配，
2 个字即可命中，也不需要 SQLite 编译期额外选项。

表结构与约定：

- 虚拟表 `topic_search_fts(body)`，**rowid 直接用 topic_id**，删除走 rowid，不需要全表扫。
- `body` 存的是双字/英文词序列（空格分隔），不是原文；原文仍在 topics/talks/questions 表。
- 索引由 `index_topic()` 从库里聚合正文重建，调用方负责放在同一个事务里（采集导入路径）。
- 老库没有索引时 `table_exists()` 为 False，搜索退回 LIKE；用 `scripts/rebuild_fts.py` 补。

回归用例：`tests/backend/test_topic_search_fts.py`。
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any, Callable, Dict, List, Optional, Tuple

FTS_TABLE = "topic_search_fts"

# 连续汉字段，或长度 ≥2 的英文/数字词；标点与空白天然被切开
_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]+|[A-Za-z0-9_]{2,}")

# FTS5 的查询语法字符：用户输入里出现这些字符不能原样拼进 MATCH
_UNSAFE_RE = re.compile(r'["*:^()\-]')

# 聚合正文时最多取多少个字符（单条话题正文异常大时避免索引膨胀）
_MAX_BODY_CHARS = 20000

_BODY_SQL = """
SELECT
    t.title,
    (SELECT group_concat(text, ' ') FROM talks WHERE topic_id = t.topic_id),
    (SELECT group_concat(text, ' ') FROM questions WHERE topic_id = t.topic_id),
    (SELECT group_concat(text, ' ') FROM answers WHERE topic_id = t.topic_id),
    (SELECT group_concat(title, ' ') FROM articles WHERE topic_id = t.topic_id)
FROM topics t
WHERE t.topic_id = ?
"""


def index_tokens(text: Optional[str]) -> str:
    """把正文切成「相邻双字 + 英文整词」序列；空文本返回空串。"""
    if not text:
        return ""
    tokens: List[str] = []
    for match in _TOKEN_RE.finditer(text[:_MAX_BODY_CHARS]):
        piece = match.group(0)
        if piece[0].isascii():
            tokens.append(piece.lower())
            continue
        if len(piece) == 1:
            tokens.append(piece)
            continue
        tokens.extend(piece[i : i + 2] for i in range(len(piece) - 1))
    return " ".join(tokens)


def build_match(text: Optional[str]) -> Optional[str]:
    """把用户关键词转成 FTS5 MATCH 表达式；无法用双字表示（如单字查询）时返回 None。

    多个空格分隔的片段用 AND 连接，各片段内部用短语匹配，保证「招聘 面试」是
    「同时出现」而不是「任一出现」，也避免把相邻词误当成一个整体短语。
    """
    cleaned = _UNSAFE_RE.sub(" ", (text or "").strip())
    if not cleaned:
        return None

    groups: List[str] = []
    for chunk in cleaned.split():
        tokens: List[str] = []
        for match in _TOKEN_RE.finditer(chunk):
            piece = match.group(0)
            if piece[0].isascii():
                tokens.append(piece.lower())
            elif len(piece) > 1:
                tokens.extend(piece[i : i + 2] for i in range(len(piece) - 1))
            # 单字汉字没有双字可切，跳过；整个片段都没词时由下面统一回退
        if tokens:
            groups.append('"' + " ".join(tokens) + '"')
    if not groups:
        return None
    return " AND ".join(groups)


# 最近一次 ensure_schema 失败的原因。调用方（脚本/路由）读到 False 时应该把它打出来：
# 「attempt to write a readonly database」这类信息以前被 except 吞掉，导致排障只能靠猜。
LAST_SCHEMA_ERROR: Optional[str] = None


def ensure_schema(conn: sqlite3.Connection) -> bool:
    """确保 FTS 表存在；当前 SQLite 不支持 FTS5 时返回 False（调用方退回 LIKE）。

    失败原因同时记到 `LAST_SCHEMA_ERROR`，不要只看返回值——返回 False 可能是
    「没编译 FTS5」，也可能是「数据库只读」（Windows 上数据目录对当前进程不可写时，
    SQLite 连 -shm 都建不出来，会报 attempt to write a readonly database）。
    """
    global LAST_SCHEMA_ERROR
    try:
        conn.execute(
            f"CREATE VIRTUAL TABLE IF NOT EXISTS {FTS_TABLE} USING fts5(body, tokenize='unicode61')"
        )
        LAST_SCHEMA_ERROR = None
        return True
    except sqlite3.Error as exc:
        LAST_SCHEMA_ERROR = str(exc)
        return False


def table_exists(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (FTS_TABLE,)
    ).fetchone()
    return row is not None


def count_rows(conn: sqlite3.Connection) -> int:
    if not table_exists(conn):
        return 0
    row = conn.execute(f"SELECT COUNT(*) FROM {FTS_TABLE}").fetchone()
    return int(row[0]) if row else 0


def index_topic(conn: sqlite3.Connection, topic_id: Any) -> bool:
    """重建单条话题的索引；调用方负责事务与提交。"""
    try:
        row = conn.execute(_BODY_SQL, (topic_id,)).fetchone()
        if row is None:
            return False
        body = " ".join(str(part) for part in row if part)
        conn.execute(f"DELETE FROM {FTS_TABLE} WHERE rowid = ?", (topic_id,))
        tokens = index_tokens(body)
        if tokens:
            conn.execute(f"INSERT INTO {FTS_TABLE}(rowid, body) VALUES (?, ?)", (topic_id, tokens))
        return True
    except sqlite3.Error:
        return False


def remove_topic(conn: sqlite3.Connection, topic_id: Any) -> bool:
    """删除单条话题索引（话题被删除时调用）；调用方负责事务与提交。"""
    try:
        if not table_exists(conn):
            return False
        conn.execute(f"DELETE FROM {FTS_TABLE} WHERE rowid = ?", (topic_id,))
        return True
    except sqlite3.Error:
        return False


def match_condition(text: Optional[str], alias: str = "t") -> Optional[Tuple[str, List[Any]]]:
    """返回可直接拼进 WHERE 的条件与参数；不可用时返回 None（走 LIKE）。"""
    expression = build_match(text)
    if not expression:
        return None
    sql = f"{alias}.topic_id IN (SELECT rowid FROM {FTS_TABLE} WHERE {FTS_TABLE} MATCH ?)"
    return sql, [expression]


def rebuild(
    conn: sqlite3.Connection,
    batch_size: int = 200,
    on_progress: Optional[Callable[[int, int], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> Dict[str, int]:
    """全量重建索引（老库补索引 / 索引损坏时用）。返回统计信息。"""
    if not ensure_schema(conn):
        return {"indexed": 0, "total": 0, "ok": 0}
    total_row = conn.execute("SELECT COUNT(*) FROM topics").fetchone()
    total = int(total_row[0]) if total_row else 0
    indexed = 0
    for (topic_id,) in conn.execute("SELECT topic_id FROM topics ORDER BY topic_id"):
        if should_stop is not None and should_stop():
            break
        if index_topic(conn, topic_id):
            indexed += 1
        if indexed and indexed % batch_size == 0:
            conn.commit()
            if on_progress is not None:
                on_progress(indexed, total)
    conn.commit()
    try:
        conn.execute(f"INSERT INTO {FTS_TABLE}({FTS_TABLE}) VALUES('optimize')")
        conn.commit()
    except sqlite3.Error:
        pass
    if on_progress is not None:
        on_progress(indexed, total)
    return {"indexed": indexed, "total": total, "ok": 1}


def search_topic_ids(conn: sqlite3.Connection, text: str, limit: int = 50) -> List[str]:
    """在单个群库里按关键词取 topic_id（新→旧）。不可用时返回空列表。"""
    condition = match_condition(text, "t")
    if condition is None or not table_exists(conn):
        return []
    sql = f"SELECT t.topic_id FROM topics t WHERE {condition[0]} ORDER BY t.create_time DESC LIMIT ?"
    rows = conn.execute(sql, (*condition[1], limit)).fetchall()
    return [str(row[0]) for row in rows]