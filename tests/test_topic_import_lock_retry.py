# -*- coding: utf-8 -*-
"""话题写入遇到数据库锁时应有上限地重试，其它错误仍立即失败。"""

import sqlite3

import pytest

from backend import zsxq_database
from backend.zsxq_database import TOPIC_IMPORT_MAX_ATTEMPTS, ZSXQDatabase


@pytest.fixture()
def db(tmp_path):
    return ZSXQDatabase(str(tmp_path / "topics.db"))


@pytest.fixture()
def recorded_sleeps(monkeypatch):
    """替换模块内的 time 对象，避免动到全局 time.sleep。"""

    class FakeTime:
        def __init__(self):
            self.sleeps = []

        def sleep(self, seconds):
            self.sleeps.append(seconds)

    fake = FakeTime()
    monkeypatch.setattr(zsxq_database, "time", fake)
    return fake.sleeps


def test_lock_error_is_retried_until_success(db, recorded_sleeps, monkeypatch):
    calls = {"count": 0}

    def once(topic_data, atomic=False):
        calls["count"] += 1
        if calls["count"] < 3:
            return False, sqlite3.OperationalError("database is locked")
        return True, None

    monkeypatch.setattr(db, "_import_topic_data_once", once)

    assert db.import_topic_data({"topic_id": 1}, atomic=True) is True
    assert calls["count"] == 3
    # 两次失败各退避一次，且退避时间递增
    assert len(recorded_sleeps) == 2
    assert recorded_sleeps[1] > recorded_sleeps[0]


def test_lock_error_gives_up_after_max_attempts(db, recorded_sleeps, monkeypatch):
    calls = {"count": 0}

    def once(topic_data, atomic=False):
        calls["count"] += 1
        return False, sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(db, "_import_topic_data_once", once)

    assert db.import_topic_data({"topic_id": 2}) is False
    assert calls["count"] == TOPIC_IMPORT_MAX_ATTEMPTS
    assert len(recorded_sleeps) == TOPIC_IMPORT_MAX_ATTEMPTS - 1


def test_non_lock_error_is_not_retried(db, recorded_sleeps, monkeypatch):
    calls = {"count": 0}

    def once(topic_data, atomic=False):
        calls["count"] += 1
        return False, ValueError("bad payload")

    monkeypatch.setattr(db, "_import_topic_data_once", once)

    assert db.import_topic_data({"topic_id": 3}) is False
    assert calls["count"] == 1
    assert recorded_sleeps == []


def test_missing_topic_id_is_not_retried(db, recorded_sleeps, monkeypatch):
    calls = {"count": 0}

    def once(topic_data, atomic=False):
        calls["count"] += 1
        return False, None

    monkeypatch.setattr(db, "_import_topic_data_once", once)

    assert db.import_topic_data({}) is False
    assert calls["count"] == 1
    assert recorded_sleeps == []


def test_same_database_is_initialized_once_per_process(tmp_path, monkeypatch):
    """同一路径重复打开不应重跑建表 DDL（DDL 会拿写锁，和采集写入抢）。"""
    calls = {"count": 0}
    original = ZSXQDatabase._init_database

    def counting_init(self):
        calls["count"] += 1
        return original(self)

    monkeypatch.setattr(ZSXQDatabase, "_init_database", counting_init)
    path = str(tmp_path / "shared.db")

    ZSXQDatabase(path).conn.close()
    ZSXQDatabase(path).conn.close()
    assert calls["count"] == 1

    ZSXQDatabase(str(tmp_path / "another.db")).conn.close()
    assert calls["count"] == 2


def test_second_connection_lock_recovers(db, monkeypatch, tmp_path):
    """真实双连接：另一个连接短暂持写锁时，导入应在释放后成功。"""
    import threading
    import time as real_time

    blocker = sqlite3.connect(str(tmp_path / "topics.db"), check_same_thread=False)
    blocker.execute("PRAGMA busy_timeout=0")
    db.conn.execute("PRAGMA busy_timeout=0")
    blocker.execute("BEGIN IMMEDIATE")
    blocker.execute("INSERT OR REPLACE INTO groups (group_id, name, type, created_at) VALUES (9, 'lock-holder', 'x', '2026-01-01')")

    def release_later():
        real_time.sleep(0.6)
        blocker.commit()
        blocker.close()

    releaser = threading.Thread(target=release_later, daemon=True)
    releaser.start()
    try:
        ok = db.import_topic_data(
            {
                "topic_id": 99,
                "group": {"group_id": 9, "name": "g", "type": "free"},
                "type": "talk",
                "create_time": "2026-12-14T09:00:00.000+0800",
                "talk": {"text": "hello"},
            },
            atomic=True,
        )
    finally:
        releaser.join(timeout=5)
    assert ok is True
