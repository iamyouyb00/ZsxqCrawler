# -*- coding: utf-8 -*-
"""出网并发闸、收藏缺失话题与运行时参数的回归。

三件事：
1. ``outbound_queue`` 名额满时会阻塞，但排队期间必须能被「停止」打断；
2. 平台收藏同步只缓存 ID，``list_platform_favorites_missing_local`` 要能准确捞出
   「平台有收藏、本地没有正文」的话题（否则用户点开收藏就是空白）；
3. ``max_platform_tasks`` 默认 1 且越界回退默认值。
"""

import threading
import time

import pytest

from backend import outbound_queue
from backend.runtime_settings import parse_runtime_settings
from backend.zsxq_database import ZSXQDatabase


@pytest.fixture(autouse=True)
def _clean_queue():
    outbound_queue.reset()
    yield
    outbound_queue.reset()


def test_second_task_waits_and_can_be_stopped():
    assert outbound_queue.acquire("t1", "采集", 1) is True
    assert outbound_queue.held_count() == 1

    started = time.monotonic()
    ok = outbound_queue.acquire("t2", "下载", 1, should_stop=lambda: True)
    elapsed = time.monotonic() - started

    assert ok is False, "名额已满且被停止时必须返回 False"
    assert elapsed < 2.0, "排队等待要每 0.5 秒检查停止标志，不能睡满"
    assert outbound_queue.held_count() == 1


def test_release_frees_slot_for_next_task():
    assert outbound_queue.acquire("t1", "采集", 1) is True
    outbound_queue.release("t1")
    assert outbound_queue.held_count() == 0
    assert outbound_queue.acquire("t2", "下载", 1) is True
    outbound_queue.release("t2")


def test_release_is_idempotent():
    outbound_queue.release("never-acquired")
    assert outbound_queue.held_count() == 0


def test_limit_allows_parallel_when_raised():
    assert outbound_queue.acquire("t1", "采集", 2) is True
    assert outbound_queue.acquire("t2", "下载", 2) is True
    assert outbound_queue.held_count() == 2


def test_max_platform_tasks_default_and_fallback():
    assert parse_runtime_settings({})["max_platform_tasks"] == 1
    assert parse_runtime_settings({"max_platform_tasks": 3})["max_platform_tasks"] == 3
    # 越界（0 / 99）回退默认值，不允许把并发关到 0 或开到失控
    assert parse_runtime_settings({"max_platform_tasks": 0})["max_platform_tasks"] == 1
    assert parse_runtime_settings({"max_platform_tasks": 99})["max_platform_tasks"] == 1


def test_outbound_task_types_cover_platform_tasks_only():
    from backend.main import _OUTBOUND_TASK_TYPES

    for name in ("crawl_incremental", "image_backfill", "favorites_fetch", "digest_fetch"):
        assert name in _OUTBOUND_TASK_TYPES
    assert "pdf_export" not in _OUTBOUND_TASK_TYPES, "导出不出网，不该被排队"
    assert "scheduled_cycle" not in _OUTBOUND_TASK_TYPES, "复合任务持锁会与子任务死锁"


def test_missing_platform_favorites_only_returns_absent_topics(tmp_path):
    db = ZSXQDatabase(str(tmp_path / "topics.db"))
    try:
        db.conn.execute(
            "INSERT OR REPLACE INTO platform_favorites (topic_id, group_id, favor_time) VALUES (?,?,?)",
            (1001, 999, "2026-01-03T00:00:00.000+0800"),
        )
        db.conn.execute(
            "INSERT OR REPLACE INTO platform_favorites (topic_id, group_id, favor_time) VALUES (?,?,?)",
            (1002, 999, "2026-01-02T00:00:00.000+0800"),
        )
        db.conn.execute(
            "INSERT OR REPLACE INTO topics (topic_id, group_id, type, create_time) VALUES (?,?,?,?)",
            (1001, 999, "talk", "2026-01-01T00:00:00.000+0800"),
        )
        db.conn.commit()

        missing = db.list_platform_favorites_missing_local()
        assert missing == [1002], "已入库的收藏不能再算缺失"
        assert db.list_platform_favorites_missing_local(limit=1) == [1002]
    finally:
        db.close()


def test_missing_favorites_empty_when_all_local(tmp_path):
    db = ZSXQDatabase(str(tmp_path / "topics.db"))
    try:
        assert db.list_platform_favorites_missing_local() == []
    finally:
        db.close()


def test_acquire_thread_safety():
    """多线程抢一个名额时只能有一个成功（避免并发写同一平台账号）。"""
    got = []

    def worker(name):
        if outbound_queue.acquire(name, "采集", 1):
            got.append(name)

    threads = [threading.Thread(target=worker, args=(f"t{i}",), daemon=True) for i in range(3)]
    for t in threads:
        t.start()
    time.sleep(0.2)
    assert len(got) == 1
    outbound_queue.reset()