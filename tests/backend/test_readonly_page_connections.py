# -*- coding: utf-8 -*-
"""页面侧只读连接：能读、禁写、不跑建表/迁移。"""

import sqlite3

import pytest

from backend.zsxq_database import ZSXQDatabase
from backend import db_path_manager


def test_readonly_connection_skips_schema_init(tmp_path):
    """只读连接不得顺手建表：库里原本只有 topics，就应只剩 topics。"""
    db_path = str(tmp_path / "mini.db")
    raw = sqlite3.connect(db_path)
    raw.execute("CREATE TABLE topics (topic_id INTEGER PRIMARY KEY, create_time TEXT)")
    raw.commit()
    raw.close()

    db = ZSXQDatabase(db_path, readonly=True)
    try:
        tables = [row[0] for row in db.cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()]
        assert tables == ["topics"]
    finally:
        db.close()


def test_readonly_connection_rejects_writes(tmp_path):
    db_path = str(tmp_path / "topics.db")
    ZSXQDatabase(db_path).close()

    db = ZSXQDatabase(db_path, readonly=True)
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            db.cursor.execute(
                "INSERT OR REPLACE INTO groups (group_id, name, type, background_url, created_at) "
                "VALUES (1, 'g', 't', '', '2026-12-14T00:00:00.000+0800')"
            )
    finally:
        db.close()


def test_readonly_connection_can_read(tmp_path):
    db_path = str(tmp_path / "topics.db")
    writer = ZSXQDatabase(db_path)
    writer.cursor.execute(
        "INSERT OR REPLACE INTO groups (group_id, name, type, background_url, created_at) "
        "VALUES (7, 'g', 't', '', '2026-12-14T00:00:00.000+0800')"
    )
    writer.conn.commit()
    writer.close()

    db = ZSXQDatabase(db_path, readonly=True)
    try:
        assert db.get_database_stats()["groups"] == 1
    finally:
        db.close()


def test_writable_connection_is_default(tmp_path):
    db = ZSXQDatabase(str(tmp_path / "topics.db"))
    assert db.readonly is False
    db.close()


def test_page_entry_uses_readonly_connection(tmp_path, monkeypatch):
    """_open_local_topics_db(readonly=True) 必须返回只读连接。"""
    from backend import main as main_mod

    manager = db_path_manager.get_db_path_manager()
    db_path = manager.get_topics_db_path("123")
    from pathlib import Path

    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    ZSXQDatabase(db_path).close()

    db = main_mod._open_local_topics_db("123", readonly=True)
    try:
        assert db.readonly is True
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            db.cursor.execute("CREATE TABLE should_fail (a INTEGER)")
    finally:
        db.close()