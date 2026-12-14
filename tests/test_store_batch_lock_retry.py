# -*- coding: utf-8 -*-
"""批量写入（轻量同步 / 补录评论 / 整批 commit）遇到数据库锁时退避重试。"""

import sqlite3
import types

import pytest

from backend import zsxq_interactive_crawler as crawler_mod
from backend.zsxq_database import ZSXQDatabase
from backend.zsxq_interactive_crawler import (
    STORE_LOCK_MAX_ATTEMPTS,
    ZSXQInteractiveCrawler,
)


@pytest.fixture()
def recorded_sleeps(monkeypatch):
    """替换采集模块内的 time 对象，避免动到全局 time.sleep。"""

    class FakeTime:
        def __init__(self):
            self.sleeps = []

        def sleep(self, seconds):
            self.sleeps.append(seconds)

    fake = FakeTime()
    monkeypatch.setattr(crawler_mod, "time", fake)
    return fake.sleeps


@pytest.fixture()
def retry(recorded_sleeps):
    fake_self = types.SimpleNamespace(log=lambda *a, **k: None, db=None)
    return types.MethodType(ZSXQInteractiveCrawler._retry_on_lock, fake_self)


def test_lock_is_retried_until_success(retry, recorded_sleeps):
    calls = {"count": 0}

    def write():
        calls["count"] += 1
        if calls["count"] < 3:
            raise sqlite3.OperationalError("database is locked")
        return "ok"

    assert retry(write, "轻量同步") == "ok"
    assert calls["count"] == 3
    assert len(recorded_sleeps) == 2
    # 200ms 起、倍增、上限 500ms
    assert recorded_sleeps[0] == pytest.approx(0.2)
    assert recorded_sleeps[1] == pytest.approx(0.4)


def test_lock_gives_up_after_max_attempts(retry, recorded_sleeps):
    calls = {"count": 0}

    def write():
        calls["count"] += 1
        raise sqlite3.OperationalError("database is locked")

    with pytest.raises(sqlite3.OperationalError):
        retry(write, "提交本批话题事务")
    assert calls["count"] == STORE_LOCK_MAX_ATTEMPTS
    assert len(recorded_sleeps) == STORE_LOCK_MAX_ATTEMPTS - 1
    assert max(recorded_sleeps) <= 0.5


def test_non_lock_error_is_not_retried(retry, recorded_sleeps):
    def write():
        raise sqlite3.OperationalError("no such table: topics")

    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        retry(write, "轻量同步")
    assert recorded_sleeps == []


def test_real_connection_lock_is_recovered(tmp_path, monkeypatch):
    """另一个连接持写锁 0.15s，重试必须撑过这段窗口。"""
    import threading
    import time as real_time

    db_path = str(tmp_path / "topics.db")
    db = ZSXQDatabase(db_path)
    holder = sqlite3.connect(db_path, timeout=0, check_same_thread=False)
    holder.execute("BEGIN IMMEDIATE")
    # 生产日志里 locked 只有 6ms 就返回：这里同样把等待窗口压到 0，
    # 强制第一次写入立即撞锁，再依赖 _retry_on_lock 的退避拿回写锁。
    db.conn.execute("PRAGMA busy_timeout=0")

    def release():
        threading.Event().wait(0.15)
        holder.rollback()

    thread = threading.Thread(target=release)
    thread.start()

    sleeps = []

    def record_and_sleep(seconds):
        sleeps.append(seconds)
        real_time.sleep(seconds)

    monkeypatch.setattr(crawler_mod, "time", types.SimpleNamespace(sleep=record_and_sleep))

    fake_self = types.SimpleNamespace(log=lambda *a, **k: None, db=db)
    retry = types.MethodType(ZSXQInteractiveCrawler._retry_on_lock, fake_self)

    def write():
        db.cursor.execute(
            "INSERT OR REPLACE INTO groups (group_id, name, type, background_url, created_at) "
            "VALUES (1, 'g', 't', '', '2026-12-14T00:00:00.000+0800')"
        )
        return "ok"

    assert retry(write, "轻量同步") == "ok"
    thread.join(1)
    assert sleeps, "撞锁后应至少等待一次再重试"
    db.close()
    holder.close()
