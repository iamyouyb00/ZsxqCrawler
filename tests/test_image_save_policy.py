# -*- coding: utf-8 -*-
"""按需保存图片策略：全局开关、话题任务、来源与删除行为。"""

import asyncio
import importlib
import itertools
import os
import sqlite3
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend import image_routes
from backend import image_blob_store
from backend.zsxq_database import ZSXQDatabase


@pytest.fixture(scope="module")
def backend_main(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("image_save_policy")
    old_data = os.environ.get("ZSXQ_DATA_DIR")
    old_logs = os.environ.get("ZSXQ_LOG_DIR")
    os.environ["ZSXQ_DATA_DIR"] = str(data_dir)
    os.environ["ZSXQ_LOG_DIR"] = str(data_dir / "logs")
    try:
        yield importlib.import_module("backend.main")
    finally:
        if old_data is None:
            os.environ.pop("ZSXQ_DATA_DIR", None)
        else:
            os.environ["ZSXQ_DATA_DIR"] = old_data
        if old_logs is None:
            os.environ.pop("ZSXQ_LOG_DIR", None)
        else:
            os.environ["ZSXQ_LOG_DIR"] = old_logs


def test_crawl_image_backfill_respects_global_switch(backend_main, monkeypatch):
    calls = []
    monkeypatch.setattr(
        image_routes,
        "load_crawl_settings",
        lambda _loader: {"auto_save_images": False},
    )
    monkeypatch.setattr(
        image_routes,
        "trigger_auto_image_backfill",
        lambda *args, **kwargs: calls.append((args, kwargs)) or "task-1",
    )

    assert image_routes.trigger_crawl_image_backfill("123", source_task_id="crawl-1") is None
    assert calls == []

    monkeypatch.setattr(
        image_routes,
        "load_crawl_settings",
        lambda _loader: {"auto_save_images": True},
    )
    assert image_routes.trigger_crawl_image_backfill("123", source_task_id="crawl-1") == "task-1"
    assert calls == [(("123",), {"source_task_id": "crawl-1", "log_callback": None})]


def test_proxy_image_browsing_does_not_backfill_blob(backend_main, monkeypatch):
    backfill = Mock()
    monkeypatch.setattr(image_routes, "_backfill_blob_from_url", backfill)
    monkeypatch.setattr(
        image_routes,
        "_load_proxy_image_sync",
        lambda _url, _group_id: (b"image-bytes", "image/png", "MISS"),
    )

    response = asyncio.run(image_routes.proxy_image("https://images.zsxq.com/a.png", "123"))

    assert response.body == b"image-bytes"
    assert response.headers["X-Cache-Status"] == "MISS"
    backfill.assert_not_called()


def test_topic_image_status_map_and_clear_preserve_network_metadata():
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE images (image_id INTEGER PRIMARY KEY, topic_id TEXT, original_url TEXT)"
    )
    image_blob_store.migrate_images_columns(conn)
    conn.execute(
        "INSERT INTO images (image_id, topic_id, original_url, image_data) VALUES (1, '11', ?, ?)",
        ("https://images.zsxq.com/1.png", b"local-image"),
    )
    conn.execute(
        "INSERT INTO images (image_id, topic_id, original_url) VALUES (2, '11', ?)",
        ("https://images.zsxq.com/2.png",),
    )
    conn.execute(
        "INSERT INTO images (image_id, topic_id, original_url) VALUES (3, '22', ?)",
        ("https://images.zsxq.com/3.png",),
    )
    conn.commit()

    status = image_blob_store.get_topic_image_status_map(conn, [11, 22])
    assert status[11] == {"total": 2, "local": 1, "network": 1}
    assert status[22] == {"total": 1, "local": 0, "network": 1}

    assert image_blob_store.clear_topic_image_blobs(conn, 11) == 1
    rows = conn.execute(
        "SELECT image_id, original_url, image_data FROM images WHERE topic_id='11' ORDER BY image_id"
    ).fetchall()
    assert rows == [
        (1, "https://images.zsxq.com/1.png", None),
        (2, "https://images.zsxq.com/2.png", None),
    ]
    assert image_blob_store.get_topic_image_status(conn, 11) == {
        "total": 2,
        "local": 0,
        "network": 2,
    }
    conn.close()


def test_topic_image_serialization_marks_local_and_network_sources():
    db = ZSXQDatabase.__new__(ZSXQDatabase)
    db.conn = sqlite3.connect(":memory:")
    db.cursor = db.conn.cursor()
    db.cursor.execute(
        "CREATE TABLE images ("
        "image_id INTEGER PRIMARY KEY, type TEXT, thumbnail_url TEXT, "
        "thumbnail_width INTEGER, thumbnail_height INTEGER, large_url TEXT, "
        "large_width INTEGER, large_height INTEGER, original_url TEXT, "
        "original_width INTEGER, original_height INTEGER, original_size INTEGER, "
        "image_data BLOB, topic_id TEXT, owner_type TEXT)"
    )
    db.cursor.execute(
        "INSERT INTO images (image_id, topic_id, owner_type, original_url, image_data) "
        "VALUES (1, '11', 'talk', 'https://images.zsxq.com/1.png', X'00')"
    )
    db.cursor.execute(
        "INSERT INTO images (image_id, topic_id, owner_type, original_url) "
        "VALUES (2, '11', 'talk', 'https://images.zsxq.com/2.png')"
    )

    images = db._get_topic_images_by_owner(11, "talk")

    assert [item["source"] for item in images] == ["local", "network"]
    assert [item["image_id"] for item in images] == ["1", "2"]
    db.conn.close()


@pytest.fixture()
def topic_save_env(backend_main, monkeypatch, tmp_path):
    db_path = tmp_path / "zsxq_topics_123.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE topics (topic_id TEXT PRIMARY KEY)")
    conn.execute("INSERT INTO topics (topic_id) VALUES ('456')")
    conn.execute(
        "CREATE TABLE images (image_id INTEGER PRIMARY KEY, topic_id TEXT, original_url TEXT)"
    )
    image_blob_store.migrate_images_columns(conn)
    conn.execute(
        "INSERT INTO images (image_id, topic_id, original_url) VALUES (1, '456', ?)",
        ("https://images.zsxq.com/1.png",),
    )
    conn.execute(
        "INSERT INTO images (image_id, topic_id, original_url) VALUES (2, '456', ?)",
        ("https://images.zsxq.com/2.png",),
    )
    conn.commit()
    conn.close()

    key = ("123", 456)
    image_routes._topic_image_jobs.clear()
    image_routes._topic_image_generations.clear()
    image_routes._topic_image_locks.clear()
    monkeypatch.setattr(image_routes, "_validate_topic_image_topic", lambda _gid, _tid: key)
    monkeypatch.setattr(image_routes, "_topic_image_db_paths", lambda _gid: [str(db_path)])
    monkeypatch.setattr(
        image_routes,
        "get_image_cache_manager",
        lambda _gid: SimpleNamespace(get_cached_path=lambda _url: None),
    )
    monkeypatch.setattr(image_routes, "_spawn_task_worker", lambda *_args: None)

    stopped = []
    monkeypatch.setattr(
        image_routes,
        "_request_topic_image_save_stop",
        lambda task_id: stopped.append(task_id),
    )

    counter = itertools.count(1)
    created = []

    def fake_create_task(task_type, description, group_id, params=None):
        task_id = f"topic-task-{next(counter)}"
        created.append(task_id)
        backend_main.current_tasks[task_id] = {
            "task_id": task_id,
            "type": task_type,
            "status": "pending",
            "message": description,
            "group_id": group_id,
            "params": params or {},
        }
        return task_id

    monkeypatch.setattr(image_routes, "create_task", fake_create_task)
    yield SimpleNamespace(
        key=key,
        db_path=str(db_path),
        created=created,
        stopped=stopped,
        request=image_routes.TopicImageSaveRequest,
    )
    for task_id in created:
        backend_main.current_tasks.pop(task_id, None)
    image_routes._topic_image_jobs.clear()
    image_routes._topic_image_generations.clear()
    image_routes._topic_image_locks.clear()


def test_topic_save_deduplicates_and_disable_deletes_local_images(
    backend_main, topic_save_env
):
    enabled = topic_save_env.request(enabled=True)
    first = image_routes.set_topic_image_save("123", "456", enabled)
    second = image_routes.set_topic_image_save("123", "456", enabled)

    assert first["saving"] is True
    assert second["deduplicated"] is True
    assert len(topic_save_env.created) == 1

    conn = sqlite3.connect(topic_save_env.db_path)
    conn.execute(
        "UPDATE images SET image_data=?, content_type='image/png' WHERE image_id=1",
        (b"local-image",),
    )
    conn.commit()
    conn.close()

    disabled = image_routes.set_topic_image_save(
        "123", "456", topic_save_env.request(enabled=False)
    )

    assert disabled["enabled"] is False
    assert disabled["saving"] is False
    assert topic_save_env.stopped == [first["task_id"]]
    assert topic_save_env.key not in image_routes._topic_image_jobs

    conn = sqlite3.connect(topic_save_env.db_path)
    rows = conn.execute(
        "SELECT image_id, original_url, image_data FROM images ORDER BY image_id"
    ).fetchall()
    conn.close()
    assert disabled["deleted"] == 1, rows
    assert rows == [
        (1, "https://images.zsxq.com/1.png", None),
        (2, "https://images.zsxq.com/2.png", None),
    ]


def test_topic_save_worker_start_failure_cleans_job_mapping(
    backend_main, topic_save_env, monkeypatch
):
    def fail_to_start(*_args):
        raise RuntimeError("worker start failed")

    monkeypatch.setattr(image_routes, "_spawn_task_worker", fail_to_start)

    with pytest.raises(backend_main.HTTPException) as exc_info:
        image_routes.set_topic_image_save(
            "123", "456", topic_save_env.request(enabled=True)
        )

    assert exc_info.value.status_code == 500
    assert topic_save_env.key not in image_routes._topic_image_jobs


def test_topic_save_close_waits_for_task_creation_and_cancels_it(
    backend_main, topic_save_env, monkeypatch
):
    entered = threading.Event()
    release = threading.Event()
    close_done = threading.Event()
    errors = []
    original_migrate = image_blob_store.migrate_images_columns
    first_call = True

    def blocking_migrate(conn):
        nonlocal first_call
        if first_call:
            first_call = False
            entered.set()
            assert release.wait(timeout=5)
        return original_migrate(conn)

    monkeypatch.setattr(image_blob_store, "migrate_images_columns", blocking_migrate)

    def enable():
        try:
            image_routes.set_topic_image_save(
                "123", "456", topic_save_env.request(enabled=True)
            )
        except Exception as exc:  # pragma: no cover - 线程异常需要显式带出
            errors.append(exc)

    def disable():
        try:
            image_routes.set_topic_image_save(
                "123", "456", topic_save_env.request(enabled=False)
            )
        except Exception as exc:  # pragma: no cover
            errors.append(exc)
        finally:
            close_done.set()

    enable_thread = threading.Thread(target=enable)
    enable_thread.start()
    assert entered.wait(timeout=5)

    close_thread = threading.Thread(target=disable)
    close_thread.start()
    time.sleep(0.05)
    assert close_done.is_set() is False, "关闭请求不应在任务创建前返回"

    release.set()
    enable_thread.join(timeout=5)
    close_thread.join(timeout=5)

    assert errors == []
    assert close_done.is_set()
    assert len(topic_save_env.created) == 1
    assert topic_save_env.stopped == topic_save_env.created
    assert topic_save_env.key not in image_routes._topic_image_jobs
