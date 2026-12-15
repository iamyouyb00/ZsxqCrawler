# -*- coding: utf-8 -*-
"""图片入库的 Cookie 失效预检回归。

背景：Cookie 过期后，图片链接刷新会逐张拿到 HTTP 401。旧行为要先跑满
20 张连续失败、再空转 3 轮风控长休眠（实测约 15 分钟、60+ 次无效请求）才停；
而且停止后任务状态看起来像"正常的一轮结束"，用户不知道真正原因是没登录。

这里约束三件事：
1. ``probe_cookie_health`` 只把明确 401 判为失效，网络异常返回 unknown；
2. 入库开始前预检到失效时，立即结束本轮、写 ``failed`` 并保留 ``running`` 进度，
   不再向下游发起任何图片请求；
3. ``get_cookie_for_group`` 不会把账号检测已确认失效的 Cookie 当可用登录态返回。
"""

import importlib
import os
import sqlite3

import pytest
from backend import crawler_registry  # noqa: E402
from backend import db_path_manager  # 路径管理器是独立模块，不要在 main 上取
from backend import image_routes


@pytest.fixture(scope="module")
def backend_main(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("image_backfill_cookie")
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


@pytest.fixture()
def pending_topic_db(tmp_path):
    """造一个 topics 库：一张有 URL 的待入库图片。"""
    from backend.image_blob_store import migrate_images_columns

    db_path = tmp_path / "zsxq_topics_999.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE images (image_id INTEGER PRIMARY KEY, topic_id INTEGER, "
        "original_url TEXT, image_data BLOB, create_time TEXT)"
    )
    migrate_images_columns(conn)
    conn.execute(
        "INSERT INTO images (image_id, topic_id, original_url, create_time) "
        "VALUES (1, 11, 'https://img.example.com/1.jpg', '2026-01-01T00:00:00')"
    )
    conn.commit()
    conn.close()
    return str(db_path)


def test_probe_marks_401_as_invalid(backend_main, monkeypatch):
    def fake_fetch(cookie, force_refresh=False):
        raise Exception("API返回失败: code=401, Unauthorized")

    monkeypatch.setattr(backend_main, "fetch_home_groups", fake_fetch)
    assert image_routes.probe_cookie_health("some-cookie") == image_routes.COOKIE_HEALTH_INVALID


def test_probe_keeps_network_error_unknown(backend_main, monkeypatch):
    def fake_fetch(cookie, force_refresh=False):
        raise Exception("Connection reset by peer")

    monkeypatch.setattr(backend_main, "fetch_home_groups", fake_fetch)
    assert image_routes.probe_cookie_health("some-cookie") == image_routes.COOKIE_HEALTH_UNKNOWN


def test_probe_ok_when_groups_fetched(backend_main, monkeypatch):
    monkeypatch.setattr(
        backend_main, "fetch_home_groups", lambda cookie, force_refresh=False: [{"group_id": 1}]
    )
    assert image_routes.probe_cookie_health("some-cookie") == image_routes.COOKIE_HEALTH_OK


def test_probe_uses_known_invalid_cache_without_request(backend_main, monkeypatch):
    """账号检测已确认 401 的 Cookie 不应再发一次网络请求确认。"""
    crawler_registry.clear_account_detect_cache()
    crawler_registry._account_detect_cache["cookie_by_account"] = {"acc1": "dead-cookie"}
    crawler_registry._account_detect_cache["invalid_accounts"] = {"acc1"}

    def fail_fetch(cookie, force_refresh=False):
        raise AssertionError("已确认失效的 Cookie 不应再探测")

    monkeypatch.setattr(backend_main, "fetch_home_groups", fail_fetch)
    assert image_routes.probe_cookie_health("dead-cookie") == image_routes.COOKIE_HEALTH_INVALID
    crawler_registry.clear_account_detect_cache()


def test_backfill_stops_immediately_on_invalid_cookie(
    backend_main, progress_store, pending_topic_db, monkeypatch
):
    """预检失效：不发图片请求、任务判 failed、进度仍保留 running 以便续跑。"""
    group_id = "999"
    path_manager = db_path_manager.get_db_path_manager()
    monkeypatch.setattr(
        path_manager, "get_topics_db_path", lambda gid: pending_topic_db
    )
    monkeypatch.setattr(path_manager, "get_files_db_path", lambda gid: "")
    monkeypatch.setattr(path_manager, "get_columns_db_path", lambda gid: "")
    # 图片入库域自己持有 Cookie 解析入口，patch 要打 image_routes 而非 main
    monkeypatch.setattr(image_routes, "get_cookie_for_group", lambda gid, **kw: "dead-cookie")

    calls = []

    def fake_probe(cookie, force_refresh=False):
        calls.append("probe")
        return image_routes.COOKIE_HEALTH_INVALID

    monkeypatch.setattr(image_routes, "probe_cookie_health", fake_probe)

    fetched = []

    def fake_fetch_url(url, timeout=30, cookie=None):
        fetched.append(url)
        return None

    from backend import image_blob_store

    monkeypatch.setattr(image_blob_store, "fetch_url", fake_fetch_url)

    from backend import main as m

    m.current_tasks.clear()
    task_id = m.create_task("image_backfill", f"图片入库 ({group_id}，测试)", group_id)
    image_routes.run_image_backfill_task(task_id, group_id, limit=0)

    assert calls == ["probe"]
    assert fetched == [], "Cookie 已失效时不应发起任何图片下载"
    assert m.current_tasks[task_id]["status"] == "failed"

    record = progress_store.get_progress(group_id)
    assert record is not None
    assert record["state"] == "running", "保留 running 才能让下次启动自动续跑"
    assert record["pending"] == 1