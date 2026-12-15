import importlib
import os
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend import db_path_manager as db_path_module
from backend import file_routes
from backend.zsxq_file_downloader import ZSXQFileDownloader


@pytest.fixture(scope="module")
def backend_main(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("file_download_backend")
    old_data = os.environ.get("ZSXQ_DATA_DIR")
    old_logs = os.environ.get("ZSXQ_LOG_DIR")
    os.environ["ZSXQ_DATA_DIR"] = str(data_dir)
    os.environ["ZSXQ_LOG_DIR"] = str(data_dir / "logs")
    try:
        return importlib.import_module("backend.main")
    finally:
        if old_data is None:
            os.environ.pop("ZSXQ_DATA_DIR", None)
        else:
            os.environ["ZSXQ_DATA_DIR"] = old_data
        if old_logs is None:
            os.environ.pop("ZSXQ_LOG_DIR", None)
        else:
            os.environ["ZSXQ_LOG_DIR"] = old_logs


@pytest.fixture
def client(backend_main, monkeypatch):
    monkeypatch.setattr(backend_main, "API_TOKEN", "")
    # 文件域路由已搬到 file_routes（第十刀），任务五件套打实现模块才生效。
    monkeypatch.setattr(file_routes, "create_task", Mock(return_value="task-test"))
    spawn = Mock()
    monkeypatch.setattr(file_routes, "_spawn_task_worker", spawn)
    # 不进入 lifespan，避免启动调度器或执行任何真实采集。
    yield TestClient(backend_main.app), spawn


@pytest.fixture
def database_downloader():
    connection = sqlite3.connect(":memory:")
    connection.execute("""
        CREATE TABLE files (
            file_id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            size INTEGER,
            download_count INTEGER,
            create_time TEXT,
            download_status TEXT DEFAULT 'pending',
            local_path TEXT,
            download_time TIMESTAMP
        )
    """)
    rows = [
        (101, "pending.txt", 1, 1, "2026-01-01T00:00:00", "pending"),
        (102, "failed.txt", 1, 2, "2026-01-02T00:00:00", "failed"),
        (103, "completed.txt", 1, 3, "2026-01-03T00:00:00", "completed"),
        (82811852151825212, "large-id.txt", 1, 4, "2026-01-04T00:00:00", "failed"),
    ]
    connection.executemany(
        "INSERT INTO files (file_id, name, size, download_count, create_time, download_status) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        rows,
    )
    connection.commit()

    downloader = ZSXQFileDownloader.__new__(ZSXQFileDownloader)
    downloader.file_db = SimpleNamespace(conn=connection, cursor=connection.cursor())
    downloader.download_dir = "unused-download-dir"
    downloader.log = Mock()
    downloader.check_stop = Mock(return_value=False)
    downloader.download_file = Mock(return_value=False)
    yield downloader
    connection.close()


def downloaded_ids(downloader):
    return [call.args[0]["file"]["id"] for call in downloader.download_file.call_args_list]


def test_database_filter_combines_failed_status_and_string_file_ids(database_downloader):
    stats = database_downloader.download_files_from_database(
        status_filter="failed",
        file_ids=["102", "82811852151825212"],
        order_by="file_id ASC",
    )

    assert stats == {"total_files": 2, "downloaded": 0, "skipped": 0, "failed": 2}
    assert downloaded_ids(database_downloader) == [102, 82811852151825212]


def test_database_empty_file_ids_selects_nothing(database_downloader):
    stats = database_downloader.download_files_from_database(status_filter="failed", file_ids=[])

    assert stats["total_files"] == 0
    database_downloader.download_file.assert_not_called()


def test_database_file_ids_are_parameterized(database_downloader):
    stats = database_downloader.download_files_from_database(
        status_filter="failed",
        file_ids=["102) OR 1=1 --"],
    )

    assert stats["total_files"] == 0
    database_downloader.download_file.assert_not_called()
    assert database_downloader.file_db.conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 4


def test_database_default_filter_remains_pending(database_downloader):
    stats = database_downloader.download_files_from_database()

    assert stats["total_files"] == 1
    assert downloaded_ids(database_downloader) == [101]


def mock_download_task(backend_main, monkeypatch):
    downloader = Mock()
    downloader.collect_incremental_files.return_value = {"total_files": 1, "new_files": 0}
    downloader.collect_files_by_time.return_value = {"total_files": 1, "new_files": 0}
    downloader.download_files_from_database.return_value = {"total_files": 0}
    downloader_class = Mock(return_value=downloader)
    monkeypatch.setattr("backend.zsxq_file_downloader.ZSXQFileDownloader", downloader_class)
    monkeypatch.setattr(
        db_path_module,
        "get_db_path_manager",
        Mock(return_value=SimpleNamespace(get_files_db_path=Mock(return_value="unused.db"))),
    )
    monkeypatch.setattr(file_routes, "get_cookie_for_group", Mock(return_value="test-cookie"))
    monkeypatch.setattr(file_routes, "update_task", Mock())
    monkeypatch.setattr(file_routes, "add_task_log", Mock())
    monkeypatch.setattr(file_routes, "is_task_stopped", Mock(return_value=False))
    return downloader


def test_none_mode_skips_collection_and_passes_filters(backend_main, monkeypatch):
    downloader = mock_download_task(backend_main, monkeypatch)

    file_routes.run_file_download_task(
        "task-none", "123", None, "create_time",
        collect_mode="none", status_filter="failed", file_ids=["102", "103"],
    )

    downloader.collect_incremental_files.assert_not_called()
    downloader.collect_files_by_time.assert_not_called()
    downloader.download_files_from_database.assert_called_once_with(
        max_files=None,
        status_filter="failed",
        file_ids=["102", "103"],
        order_by="create_time DESC",
        start_time=None,
        end_time=None,
        last_days=None,
    )


def test_default_task_mode_keeps_incremental_collection(backend_main, monkeypatch):
    downloader = mock_download_task(backend_main, monkeypatch)

    file_routes.run_file_download_task("task-default", "123", None, "download_count")

    downloader.collect_incremental_files.assert_called_once_with()
    assert downloader.download_files_from_database.call_args.kwargs["status_filter"] == "pending"
    assert downloader.download_files_from_database.call_args.kwargs["file_ids"] is None


def run_collect_worker(backend_main, spawn):
    worker = spawn.call_args.args[1]
    worker(*spawn.call_args.args[2:])


@pytest.mark.parametrize(
    ("query", "expected_latest", "expected_incremental"),
    [("", False, True), ("?mode=incremental", False, True), ("?mode=latest", True, False)],
)
def test_collect_endpoint_modes_keep_incremental_default(
    backend_main, client, monkeypatch, query, expected_latest, expected_incremental
):
    test_client, spawn = client
    response = test_client.post(f"/api/files/collect/123{query}")
    assert response.status_code == 200

    downloader = mock_download_task(backend_main, monkeypatch)
    run_collect_worker(backend_main, spawn)

    assert downloader.collect_files_by_time.call_count == int(expected_latest)
    assert downloader.collect_incremental_files.call_count == int(expected_incremental)
    if expected_latest:
        downloader.collect_files_by_time.assert_called_once_with(sort="by_create_time")


def test_file_stats_empty_database_returns_zero_counts(client):
    test_client, spawn = client

    response = test_client.get("/api/files/stats/987654321")

    assert response.status_code == 200
    assert response.json()["download_stats"] == {
        "total_files": 0,
        "downloaded": 0,
        "pending": 0,
        "failed": 0,
        # skipped 单独暴露：它表示「本地已存在」，已计入 downloaded
        "skipped": 0,
    }
    spawn.assert_not_called()


def test_collect_endpoint_rejects_invalid_mode(client):
    test_client, spawn = client
    response = test_client.post("/api/files/collect/123?mode=range")

    assert response.status_code == 422
    spawn.assert_not_called()


def test_download_endpoint_rejects_invalid_collect_mode(client):
    test_client, spawn = client
    response = test_client.post("/api/files/download/123", json={"collect_mode": "all"})

    assert response.status_code == 422
    spawn.assert_not_called()


def test_download_request_keeps_string_ids_and_rejects_invalid_values(backend_main):
    request = file_routes.FileDownloadRequest(
        collect_mode="none", status_filter="failed", file_ids=[" 82811852151825212 "]
    )
    assert request.collect_mode == "none"
    assert request.status_filter == "failed"
    assert request.file_ids == ["82811852151825212"]
    assert file_routes.FileDownloadRequest().collect_mode is None
    assert file_routes.FileDownloadRequest().status_filter == "pending"
    assert file_routes.FileDownloadRequest().file_ids is None

    with pytest.raises(ValidationError):
        file_routes.FileDownloadRequest(file_ids=[82811852151825212])
    with pytest.raises(ValidationError):
        file_routes.FileDownloadRequest(file_ids=[""])
    with pytest.raises(ValidationError):
        file_routes.FileDownloadRequest(status_filter="failed OR 1=1")


def test_download_endpoint_forwards_new_filters(client):
    test_client, spawn = client
    response = test_client.post(
        "/api/files/download/123",
        json={"collect_mode": "none", "status_filter": "failed", "file_ids": ["102"]},
    )

    assert response.status_code == 200
    args = spawn.call_args.args
    assert args[0] == "task-test"
    assert args[1].__name__ == "run_file_download_task"
    assert args[-2] == "failed"
    assert args[-1] == ["102"]

