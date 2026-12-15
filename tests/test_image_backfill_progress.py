# -*- coding: utf-8 -*-
"""图片入库「中断可续跑 + 完成度可验证」的回归测试。

背景：图片入库按 BATCH=50 分批推进。进程若在两批之间被重启（关窗口、更新、
崩溃），此前没有任何"未完成"记录，剩余图片不会被自动接着入库，界面也无法
回答"到底有没有 100% 入库"。

这里约束四件事：
1. 开始入库即写 ``state=running``；
2. 正常跑完（无剩余）才写 ``completed``；
3. pending > 0 时保持 running，便于下次续跑；
4. 启动时能列出未完成群组并重新入队。

注意：``db_path_manager`` 是模块级单例，测试必须把它的配置库指向临时目录；
只改 ``ZSXQ_DATA_DIR`` 在整包一起跑时无效（backend.main 早已导入完成），
会把假群写进用户的真实 output/databases，下次启动还会被当成待续跑任务。
"""

import importlib
import os
import sqlite3

import pytest

from backend import db_path_manager  # 路径管理器是独立模块，不要在 main 上取
from backend import image_routes
from backend import runtime_state  # 任务表/日志窗口的唯一真值在 runtime_state
from backend import task_api_routes  # 停止任务 → 图片进度标记的实现在 task_api_routes（第十四刀）


@pytest.fixture(scope="module")
def backend_main(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("image_backfill_progress")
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


@pytest.fixture(scope="module", autouse=True)
def isolated_config_db(tmp_path_factory, backend_main):
    """把配置库指向临时文件，保证测试不会污染真实 image_backfill_progress。"""
    from backend import db_path_manager

    db_file = tmp_path_factory.mktemp("cfg") / "zsxq_config.db"
    manager = db_path_manager.get_db_path_manager()
    original = manager.get_config_db_path

    def fake_config_db_path() -> str:
        return str(db_file)

    manager.get_config_db_path = fake_config_db_path
    try:
        yield str(db_file)
    finally:
        manager.get_config_db_path = original


@pytest.fixture()
def progress_store(backend_main):
    from backend import image_backfill_progress

    return image_backfill_progress


def test_table_is_created(backend_main, progress_store):
    conn = sqlite3.connect(db_path_manager.get_db_path_manager().get_config_db_path())
    try:
        progress_store.mark_running("111", pending=10)
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
    finally:
        conn.close()
    assert "image_backfill_progress" in tables


def test_mark_running_then_completed(progress_store):
    progress_store.mark_running("222", pending=7)
    record = progress_store.get_progress("222")
    assert record["state"] == "running"
    assert record["pending"] == 7

    progress_store.mark_completed("222", processed=7, stored=7, failed=0)
    record = progress_store.get_progress("222")
    assert record["state"] == "completed"
    assert record["pending"] == 0
    assert record["stored"] == 7


def test_incomplete_groups_lists_only_running(progress_store):
    progress_store.mark_running("333", pending=5)
    progress_store.mark_completed("444", processed=2, stored=2, failed=0)
    groups = {item["group_id"] for item in progress_store.list_incomplete_groups()}
    assert "333" in groups
    assert "444" not in groups


def test_update_progress_keeps_running_when_pending_left(progress_store):
    progress_store.mark_running("555", pending=100)
    progress_store.update_progress("555", processed=50, stored=50, failed=0, pending=50)
    record = progress_store.get_progress("555")
    assert record["state"] == "running"
    assert record["pending"] == 50
    assert record["processed"] == 50


def test_clear_removes_record(progress_store):
    progress_store.mark_running("666", pending=1)
    assert progress_store.clear("666") is True
    assert progress_store.get_progress("666") is None


def test_mark_stopped_excluded_from_resume(progress_store, backend_main, monkeypatch):
    """用户手动停止的群不应在下次启动时被自动续跑。"""
    progress_store.mark_running("909", pending=500)
    assert progress_store.mark_stopped("909") is True
    assert progress_store.get_progress("909")["state"] == "stopped"

    groups = {item["group_id"] for item in progress_store.list_incomplete_groups()}
    assert "909" not in groups

    started = []
    monkeypatch.setattr(
        image_routes, "trigger_auto_image_backfill",
        lambda group_id, **kw: started.append(group_id) or "task_x",
    )
    image_routes.resume_incomplete_image_backfills()
    assert "909" not in started


def test_update_progress_does_not_overwrite_stopped(progress_store):
    """停止后，正在收尾的任务还会写一次 running 进度，不能把 stopped 顶掉。"""
    progress_store.mark_running("910", pending=100)
    progress_store.mark_stopped("910")
    progress_store.update_progress("910", processed=10, stored=1, failed=0, pending=90)

    record = progress_store.get_progress("910")
    assert record["state"] == "stopped"
    assert record["processed"] == 10  # 计数仍要更新，便于界面显示
    assert record["pending"] == 90


def test_mark_running_clears_stopped(progress_store):
    """用户再次点「图片入库」时，mark_running 必须把 stopped 改回 running。"""
    progress_store.mark_running("911", pending=10)
    progress_store.mark_stopped("911")
    progress_store.mark_running("911", pending=10)

    assert progress_store.get_progress("911")["state"] == "running"


def test_stop_api_helper_marks_only_image_tasks(progress_store, backend_main):
    backend_main.current_tasks["task_api_stop"] = {
        "type": "image_backfill", "group_id": "912", "status": "stopping",
    }
    backend_main.current_tasks["task_other_stop"] = {
        "type": "crawl_historical", "group_id": "913", "status": "stopping",
    }
    try:
        progress_store.mark_running("912", pending=5)
        assert task_api_routes.mark_image_backfill_stopped("task_api_stop") == "912"
        assert progress_store.get_progress("912")["state"] == "stopped"

        assert task_api_routes.mark_image_backfill_stopped("task_other_stop") is None
        assert task_api_routes.mark_image_backfill_stopped("task_missing") is None
    finally:
        backend_main.current_tasks.pop("task_api_stop", None)
        backend_main.current_tasks.pop("task_other_stop", None)
        runtime_state.task_logs.pop("task_api_stop", None)



def test_resume_enqueues_incomplete_groups(backend_main, progress_store, monkeypatch):
    """启动续跑应把 state=running 的群重新入队，已完成的群不重复入队。"""
    import backend.image_backfill_progress as store

    store.mark_running("777", pending=3)
    store.mark_completed("888", processed=3, stored=3, failed=0)

    started = []
    monkeypatch.setattr(
        image_routes,
        "trigger_auto_image_backfill",
        lambda group_id, label="", limit=None, **kw: started.append((group_id, limit)) or "task_x",
    )

    resumed = image_routes.resume_incomplete_image_backfills()

    ids = {item[0] for item in started}
    assert "777" in ids
    assert "888" not in ids
    assert "777" in resumed
    # 续跑应不限量，一直做到没有待入库
    assert dict(started)["777"] == 0


def test_resume_ignores_non_numeric_group(backend_main, progress_store, monkeypatch):
    progress_store.mark_running("not-a-group", pending=1)
    started = []
    monkeypatch.setattr(
        image_routes, "trigger_auto_image_backfill",
        lambda group_id, **kw: started.append(group_id),
    )
    image_routes.resume_incomplete_image_backfills()
    assert "not-a-group" not in started


def test_count_pending_images_matches_query(backend_main, tmp_path):
    """完成度口径：有 URL 且未跳过的图片才算"待入库"。"""
    from backend.image_blob_store import migrate_images_columns

    db_path = str(tmp_path / "pending.db")
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE images (image_id INTEGER PRIMARY KEY, topic_id INTEGER, "
        "original_url TEXT, image_data BLOB)"
    )
    migrate_images_columns(conn)
    conn.execute("INSERT INTO images (image_id, original_url) VALUES (1, 'https://x/1.jpg')")
    conn.execute("INSERT INTO images (image_id, original_url, blob_skip_at) VALUES (2, 'https://x/2.jpg', '2026-01-01')")
    conn.execute("INSERT INTO images (image_id, original_url) VALUES (3, NULL)")
    conn.commit()
    conn.close()

    assert image_routes._count_pending_images([("topics", db_path)]) == 1


def test_count_pending_images_zero_for_missing_db(backend_main):
    assert image_routes._count_pending_images([("topics", "")]) == 0
    assert image_routes._count_pending_images([("topics", "/nonexistent/x.db")]) == 0