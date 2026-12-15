# -*- coding: utf-8 -*-
"""话题全文检索（FTS5 + 中文双字）回归。

约束四件事：
1. 中文按相邻双字切分，2 字关键词能命中 4 字正文（内置 unicode61 做不到）；
2. 查询表达式只用短语 + AND，用户输入里的 FTS 语法字符不会破坏语句；
3. 单字查询返回 None，调用方退回 LIKE（不要因为一个「增」字就让搜索报 500）；
4. 采集导入时同步写索引；老库可用 `rebuild()` 补齐，重建后同样的查询能命中。
"""

from __future__ import annotations

import sqlite3

from backend import topic_search
from backend.zsxq_database import ZSXQDatabase


def _topic(topic_id: int, text: str, title: str = "话题") -> dict:
    return {
        "topic_id": topic_id,
        "type": "talk",
        "create_time": "2026-01-01T00:00:00.000+0800",
        "title": title,
        "group": {"group_id": 999, "name": "测试群"},
        "talk": {"owner": {"user_id": 1, "name": "作者"}, "text": text},
    }


def test_index_tokens_uses_adjacent_bigrams():
    assert topic_search.index_tokens("业绩增长") == "业绩 绩增 增长"
    assert topic_search.index_tokens("复盘") == "复盘"
    # 英文整词保留、大小写归一；中文与英文之间的顺序不变
    assert topic_search.index_tokens("AI 复盘") == "ai 复盘"


def test_build_match_phrase_and_and():
    assert topic_search.build_match("招聘") == '"招聘"'
    assert topic_search.build_match("业绩增长") == '"业绩 绩增 增长"'
    assert topic_search.build_match("招聘 面试") == '"招聘" AND "面试"'
    # 单字无法用双字表示，交给 LIKE
    assert topic_search.build_match("增") is None
    assert topic_search.build_match("") is None


def test_build_match_strips_fts_syntax():
    expression = topic_search.build_match('增长"业绩*复盘:^()')
    assert expression is not None
    assert expression == '"增长" AND "业绩" AND "复盘"'
    # 全是单字符时不生成表达式（交给 LIKE），而不是拼出非法 MATCH
    assert topic_search.build_match("a*b-c") is None


def test_import_writes_index_and_two_char_query_hits(tmp_path):
    db = ZSXQDatabase(str(tmp_path / "topics.db"))
    try:
        assert db.import_topic_data(_topic(1, "今年的业绩增长很快"), atomic=True) is True
        assert topic_search.count_rows(db.conn) == 1

        condition = db.search_condition("增长")
        assert condition is not None
        sql, params = condition
        rows = db.conn.execute(f"SELECT topic_id FROM topics t WHERE {sql}", params).fetchall()
        assert [row[0] for row in rows] == [1]

        # 4 字关键词同样命中同一条
        assert topic_search.search_topic_ids(db.conn, "业绩增长") == ["1"]
    finally:
        db.close()


def test_single_char_query_falls_back_to_like(tmp_path):
    db = ZSXQDatabase(str(tmp_path / "topics.db"))
    try:
        db.import_topic_data(_topic(1, "今年的业绩增长很快"), atomic=True)
        assert db.search_condition("增") is None
        # 退回 LIKE 也必须能查到，不能因为 FTS 不可用就搜不到
        rows = db.conn.execute("SELECT topic_id FROM topics WHERE title LIKE ?", ("%增%",)).fetchall()
        assert rows == []
        rows = db.conn.execute(
            "SELECT t.topic_id FROM topics t LEFT JOIN talks tk ON t.topic_id = tk.topic_id "
            "WHERE tk.text LIKE ?",
            ("%增%",),
        ).fetchall()
        assert [row[0] for row in rows] == [1]
    finally:
        db.close()


def test_ensure_schema_records_failure_reason(tmp_path):
    """建表失败必须留下原文，否则排障只能看到「0/0 条」。

    真实踩过的坑：数据目录对当前进程不可写时，SQLite 因为建不出 `-shm` 把连接降级成
    只读，`CREATE VIRTUAL TABLE` 报 `attempt to write a readonly database`，而
    `BEGIN IMMEDIATE` 却成功——只看返回值分不清「没编译 FTS5」和「库只读」。
    """
    path = tmp_path / "readonly.db"
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE x(y)")
    conn.commit()
    conn.close()

    reader = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        assert topic_search.ensure_schema(reader) is False
        assert topic_search.LAST_SCHEMA_ERROR is not None
        assert "readonly" in topic_search.LAST_SCHEMA_ERROR.lower()
    finally:
        reader.close()


def test_rebuild_backfills_existing_rows(tmp_path):
    path = str(tmp_path / "topics.db")
    db = ZSXQDatabase(path)
    db.close()

    # 直接写库，模拟「索引还没建立就已经有历史数据」的老库
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO topics(topic_id, group_id, type, title, create_time) "
        "VALUES (7, 999, 'talk', '老话题', '2026-01-01T00:00:00.000+0800')"
    )
    conn.execute("INSERT INTO talks(topic_id, owner_user_id, text) VALUES (7, 1, '招聘与面试安排')")
    conn.commit()
    assert topic_search.count_rows(conn) == 0

    result = topic_search.rebuild(conn, batch_size=10)
    assert result["indexed"] == 1
    assert topic_search.count_rows(conn) == 1
    assert topic_search.search_topic_ids(conn, "面试") == ["7"]
    conn.close()