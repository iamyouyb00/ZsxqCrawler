import asyncio
import importlib
import io
import os
import sqlite3
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from backend import image_routes
from backend import columns_routes  # 专栏域与通用出网工具都已搬出 main，patch 必须打实现模块
from backend import crawl_helpers
from backend import topic_routes
from backend import image_cache_manager
from backend import task_runtime  # 任务租约释放的实现已搬到 task_runtime
from backend import runtime_state  # 任务表 / 日志窗口 / SSE 连接表的唯一真值
from backend import task_api_routes  # 日志流端点的实现已搬到 task_api_routes（第十四刀）
from backend.zsxq_file_downloader import ZSXQFileDownloader


@pytest.fixture(scope="module")
def backend_main(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("security_backend")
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


def make_request(path="/api/groups", token=None, query=b""):
    headers = [(b"x-api-token", token.encode())] if token is not None else []
    return Request({"type": "http", "method": "GET", "path": path, "headers": headers, "query_string": query})


def test_api_token_middleware(backend_main, monkeypatch):
    monkeypatch.setattr(backend_main, "API_TOKEN", "secret-token")

    async def call_next(request):
        return SimpleNamespace(status_code=200)

    assert asyncio.run(backend_main.require_api_token(make_request(), call_next)).status_code == 401
    assert asyncio.run(backend_main.require_api_token(make_request(token="wrong"), call_next)).status_code == 401
    assert asyncio.run(backend_main.require_api_token(make_request(token="secret-token"), call_next)).status_code == 200
    assert asyncio.run(backend_main.require_api_token(make_request(query=b"access_token=secret-token"), call_next)).status_code == 200
    assert asyncio.run(backend_main.require_api_token(make_request(path="/api/health"), call_next)).status_code == 200


@pytest.mark.parametrize("url", [
    "http://images.zsxq.com/a.jpg",
    "https://127.0.0.1/a.jpg",
    "https://images.zsxq.com.evil.example/a.jpg",
    "https://user:pass@images.zsxq.com/a.jpg",
    "file:///etc/passwd",
])
def test_image_url_rejects_untrusted_targets(monkeypatch, url):
    dns = Mock(return_value=[(2, 1, 6, "", ("93.184.216.34", 443))])
    monkeypatch.setattr(image_cache_manager.socket, "getaddrinfo", dns)
    with pytest.raises(ValueError):
        image_cache_manager.validate_image_url(url)
    dns.assert_not_called()


def test_image_url_rejects_private_dns(monkeypatch):
    monkeypatch.setattr(image_cache_manager.socket, "getaddrinfo", Mock(return_value=[
        (2, 1, 6, "", ("10.0.0.8", 443)),
    ]))
    with pytest.raises(ValueError, match="非公网"):
        image_cache_manager.validate_image_url("https://images.zsxq.com/a.jpg")


def test_image_cookie_only_sent_to_trusted_host(tmp_path):
    manager = image_cache_manager.ImageCacheManager(str(tmp_path))
    manager.cookie_provider = lambda _group_id: "session=secret"
    assert "Cookie" not in manager._request_headers("1", "https://evil.example/a.jpg")
    assert manager._request_headers("1", "https://images.zsxq.com/a.jpg")["Cookie"] == "session=secret"


def test_image_download_revalidates_redirect_and_cleans_temp(tmp_path, monkeypatch):
    manager = image_cache_manager.ImageCacheManager(str(tmp_path))
    manager.cookie_provider = lambda _group_id: "session=secret"
    monkeypatch.setattr(image_cache_manager.socket, "getaddrinfo", Mock(return_value=[
        (2, 1, 6, "", ("93.184.216.34", 443)),
    ]))
    redirect = Mock(is_redirect=True, headers={"Location": "https://evil.example/a.jpg"})
    get = Mock(return_value=redirect)
    monkeypatch.setattr(image_cache_manager.requests, "get", get)
    ok, path, error = manager.download_and_cache("https://images.zsxq.com/a.jpg", group_id="1")
    assert not ok and path is None and "白名单" in error
    assert get.call_count == 1
    assert not list(tmp_path.glob("*.part"))


def test_image_download_size_limit_leaves_no_cache(tmp_path, monkeypatch):
    manager = image_cache_manager.ImageCacheManager(str(tmp_path))
    monkeypatch.setattr(image_cache_manager.socket, "getaddrinfo", Mock(return_value=[
        (2, 1, 6, "", ("93.184.216.34", 443)),
    ]))
    response = Mock(is_redirect=False, headers={"content-type": "image/png", "Content-Length": "99999999"})
    response.raise_for_status.return_value = None
    monkeypatch.setattr(image_cache_manager.requests, "get", Mock(return_value=response))
    monkeypatch.setattr(image_cache_manager, "MAX_IMAGE_BYTES", 10)
    ok, path, error = manager.download_and_cache("https://images.zsxq.com/a.png")
    assert not ok and path is None and "20MB" in error
    assert not list(tmp_path.iterdir())


def make_zip(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries:
            archive.writestr(name, content)
    return buffer.getvalue()


def test_import_archive_rejects_zip_slip_and_cleans_temp(backend_main, monkeypatch):
    # 导入域已搬到 backend/import_routes，patch 目标必须指向实现所在模块（打 main 会打空）。
    from backend import import_routes

    monkeypatch.setattr(import_routes, "data_dir", str(Path(__file__).parent))
    with pytest.raises(HTTPException) as exc:
        import_routes._extract_archive_to_temp(make_zip([("../escape.txt", b"bad")]))
    assert exc.value.status_code == 400


def test_import_archive_limits(backend_main, monkeypatch):
    from backend import import_routes

    monkeypatch.setattr(import_routes, "MAX_IMPORT_COMPRESSION_RATIO", 2)
    with pytest.raises(HTTPException) as exc:
        import_routes._validate_import_archive(make_zip([("bomb.txt", b"0" * 10000)]))
    assert exc.value.status_code == 413
    monkeypatch.setattr(import_routes, "MAX_IMPORT_ENTRIES", 1)
    with pytest.raises(HTTPException) as exc:
        import_routes._validate_import_archive(make_zip([("a", b"a"), ("b", b"b")]))
    assert exc.value.status_code == 413


def test_task_logs_redact_cookie_and_terminal_state_is_sticky(backend_main, monkeypatch):
    task_id = "security-test-task"
    backend_main.current_tasks[task_id] = {"status": "cancelled", "message": "stopped"}
    runtime_state.task_logs[task_id] = []
    # 任务日志的实现已搬到 task_runtime，patch 目标必须指向实现所在模块（打 main 会打空）。
    monkeypatch.setattr(task_runtime, "log_task_event", lambda *args, **kwargs: None)
    backend_main.add_task_log(task_id, 'headers={"Cookie":"session=secret"}')
    backend_main.update_task(task_id, "completed", "must not overwrite")
    assert "session=secret" not in runtime_state.task_logs[task_id][0]
    assert "***" in runtime_state.task_logs[task_id][0]
    assert backend_main.current_tasks[task_id]["status"] == "cancelled"
    backend_main.current_tasks.pop(task_id, None)
    runtime_state.task_logs.pop(task_id, None)


def make_downloader(tmp_path, chunks, content_length=3):
    downloader = ZSXQFileDownloader.__new__(ZSXQFileDownloader)
    downloader.download_dir = str(tmp_path)
    downloader.log = lambda message: None
    downloader.check_stop = lambda: False
    downloader.get_download_url = lambda file_id: "https://file.zsxq.com/a"
    downloader.cookie = "session=secret"
    downloader.group_id = "1"
    downloader.download_count = 0
    downloader.current_batch_count = 0
    downloader._apply_download_intervals = lambda: None
    response = Mock(status_code=200, headers={"content-length": str(content_length)})
    response.iter_content.return_value = iter(chunks)
    downloader.session = SimpleNamespace(get=Mock(return_value=response))
    return downloader


def test_file_download_mismatch_preserves_existing_file(tmp_path):
    target = tmp_path / "a.txt"
    target.write_bytes(b"old-old")
    downloader = make_downloader(tmp_path, [b"xx"], content_length=3)
    assert downloader.download_file({"file": {"id": 1, "name": "a.txt", "size": 3}}) is False
    assert target.read_bytes() == b"old-old"
    assert not (tmp_path / "a.txt.part").exists()


def test_file_download_success_is_atomic(tmp_path):
    downloader = make_downloader(tmp_path, [b"a", b"bc"], content_length=3)
    assert downloader.download_file({"file": {"id": 1, "name": "a.txt", "size": 3}}) is True
    assert (tmp_path / "a.txt").read_bytes() == b"abc"
    assert not (tmp_path / "a.txt.part").exists()


def test_image_url_migration_is_versioned():
    from backend.image_blob_store import IMAGE_BLOB_SCHEMA_VERSION, migrate_images_columns

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE images (image_id INTEGER, original_url TEXT, large_url TEXT, thumbnail_url TEXT)")
    conn.execute("INSERT INTO images VALUES (1, '', 'large', 'thumb')")
    migrate_images_columns(conn)
    assert conn.execute("SELECT original_url FROM images").fetchone()[0] == "large"
    assert conn.execute("PRAGMA user_version").fetchone()[0] == IMAGE_BLOB_SCHEMA_VERSION
    conn.execute("UPDATE images SET original_url = ''")
    migrate_images_columns(conn)
    assert conn.execute("SELECT original_url FROM images").fetchone()[0] == ""
    conn.close()


def test_task_group_mutex_and_resume_stop_race(backend_main, monkeypatch):
    # 任务日志的实现已搬到 task_runtime，patch 目标必须指向实现所在模块（打 main 会打空）。
    monkeypatch.setattr(task_runtime, "log_task_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(backend_main, "_shutdown_event", threading.Event())
    task_id = backend_main.create_task("crawl_historical", "first", "123456")
    with pytest.raises(HTTPException) as exc:
        backend_main.create_task("download_single_file", "second", "123456")
    assert exc.value.status_code == 409
    assert task_runtime.pause_task(task_id)
    backend_main.stop_task(task_id)
    assert not task_runtime.resume_task(task_id)
    assert backend_main.current_tasks[task_id]["status"] == "stopping"
    backend_main.update_task(task_id, "cancelled", "stopped")
    backend_main.current_tasks.pop(task_id, None)


def test_delete_barrier_rejects_active_and_reserves_group(backend_main, monkeypatch):
    monkeypatch.setattr(backend_main, "_shutdown_event", threading.Event())
    group_id = "223344"
    backend_main.current_tasks["active-delete-test"] = {"group_id": group_id, "status": "running"}
    with pytest.raises(HTTPException) as exc:
        backend_main._ensure_no_active_group_task(group_id)
    assert exc.value.status_code == 409
    backend_main.current_tasks.clear()
    backend_main._ensure_no_active_group_task(group_id)
    with pytest.raises(HTTPException) as exc:
        backend_main.create_task("collect_files", "blocked", group_id)
    assert exc.value.status_code == 409
    backend_main._group_mutations_in_progress.clear()


def test_task_worker_releases_group_only_after_exit(backend_main, monkeypatch):
    monkeypatch.setattr(backend_main, "_shutdown_event", threading.Event())
    task_id = backend_main.create_task("collect_files", "worker", "334455")

    def target():
        backend_main.update_task(task_id, "running", "working")
        backend_main.update_task(task_id, "completed", "done")

    backend_main._spawn_task_worker(task_id, target)
    done = backend_main._task_worker_events[task_id]
    assert done.wait(2)
    assert backend_main.current_tasks[task_id]["status"] == "completed"
    assert backend_main._active_group_tasks.get("334455") is None
    assert task_id not in backend_main._task_worker_events
    backend_main.current_tasks.pop(task_id, None)


def test_sse_resume_uses_last_event_id_and_cleans_connection(backend_main, monkeypatch):
    # 任务日志的实现已搬到 task_runtime，patch 目标必须指向实现所在模块（打 main 会打空）。
    monkeypatch.setattr(task_runtime, "log_task_event", lambda *args, **kwargs: None)
    task_id = "sse-security-test"
    backend_main.current_tasks[task_id] = {"status": "completed", "message": "done"}
    runtime_state.task_logs[task_id] = ["first", "second"]
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": [(b"last-event-id", b"1")]})

    async def consume():
        response = await task_api_routes.stream_task_logs(task_id, request)
        return "".join([chunk async for chunk in response.body_iterator])

    body = asyncio.run(consume())
    assert "first" not in body
    assert "id: 2" in body and "second" in body
    assert task_id not in runtime_state.sse_connections
    backend_main.current_tasks.pop(task_id, None)
    runtime_state.task_logs.pop(task_id, None)


def test_article_fetch_rejects_private_dns_and_strips_credentials(backend_main, monkeypatch):
    monkeypatch.setattr(crawl_helpers.socket, "getaddrinfo", Mock(return_value=[
        (2, 1, 6, "", ("127.0.0.1", 443)),
    ]))
    get = Mock()
    monkeypatch.setattr(crawl_helpers.requests, "get", get)
    # 文章抓取已随话题域搬到 topic_routes（第九刀），patch 目标要打实现模块。
    assert topic_routes._fetch_article_markdown("https://article.example/post", {"Cookie": "secret"}, "title") == ""
    get.assert_not_called()


def test_proxy_cache_cannot_bypass_url_validation(backend_main, monkeypatch):
    manager = Mock()
    monkeypatch.setattr(image_routes, "get_image_cache_manager", Mock(return_value=manager))
    with pytest.raises(ValueError):
        image_routes._load_proxy_image_sync("https://evil.example/a.png", "1")
    manager.is_cached.assert_not_called()


def test_export_reservation_is_atomic(backend_main, monkeypatch):
    # 导出域已搬到 backend/export_routes.py：预留与启动都直接测该模块。
    from backend import export_routes

    monkeypatch.setattr(export_routes, "_shutdown_event", threading.Event())
    export_routes.export_state.update({"status": "idle", "zip_path": None})
    assert export_routes._reserve_export("all_output")
    assert not export_routes._reserve_export("selected_groups", 1)
    export_routes.export_state.update({"status": "idle", "zip_path": None})


def test_column_file_mismatch_removes_part_and_preserves_final(backend_main, tmp_path):
    target = tmp_path / "column.bin"
    target.write_bytes(b"original")
    part = tmp_path / "column.bin.part"
    response = Mock()
    response.iter_content.return_value = [b"bad"]
    with pytest.raises(IOError):
        columns_routes._write_column_file_part(response, str(part), 10, None)
    assert not part.exists()
    assert target.read_bytes() == b"original"


def test_column_file_stop_check_prevents_partial_write(backend_main, tmp_path, monkeypatch):
    part = tmp_path / "column.bin.part"
    response = Mock()
    response.iter_content.return_value = [b"partial"]
    # 专栏域已搬到 columns_routes，停止判断也从该模块的全局取。
    monkeypatch.setattr(columns_routes, "is_task_stopped", lambda _task_id: True)
    with pytest.raises(RuntimeError, match="停止"):
        columns_routes._write_column_file_part(response, str(part), 7, "stopped-task")
    assert not part.exists()


def test_schedule_run_now_passes_all_groups_to_worker(backend_main, monkeypatch):
    from backend import schedule_routes

    # 任务日志与定时域都已搬出 main：patch 目标必须指向实现所在模块（打 main 会打空）。
    monkeypatch.setattr(task_runtime, "log_task_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(backend_main, "_shutdown_event", threading.Event())
    settings = SimpleNamespace(run_crawl=True, run_download=False)
    # 定时单例仍由 main 持有，schedule_routes 通过注入的 get_schedule_manager() 晚绑定读取。
    monkeypatch.setattr(backend_main, "_schedule_manager", SimpleNamespace(settings=lambda: settings))
    monkeypatch.setattr(schedule_routes, "_scheduled_target_groups", lambda _settings: ["112233", "445566"])
    spawn = Mock()
    monkeypatch.setattr(schedule_routes, "_spawn_task_worker", spawn)
    result = schedule_routes.run_schedule_now()
    task_id = result["task_id"]
    try:
        assert backend_main.current_tasks[task_id]["group_ids"] == ["112233", "445566"]
        assert spawn.call_args.args[0] == task_id
        assert spawn.call_args.args[1] is schedule_routes.run_scheduled_cycle_task
        assert spawn.call_args.args[3] == ["112233", "445566"]
    finally:
        task_runtime._release_group_task(task_id)
        backend_main.current_tasks.pop(task_id, None)


def test_multi_group_task_reserves_every_group(backend_main, monkeypatch):
    # 任务日志的实现已搬到 task_runtime，patch 目标必须指向实现所在模块（打 main 会打空）。
    monkeypatch.setattr(task_runtime, "log_task_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(backend_main, "_shutdown_event", threading.Event())
    task_id = backend_main.create_task(
        "scheduled_cycle", "multi", "2 个群组", group_ids=["445566", "778899"],
    )
    try:
        assert backend_main.current_tasks[task_id]["group_ids"] == ["445566", "778899"]
        for group_id in ("445566", "778899"):
            with pytest.raises(HTTPException) as exc:
                backend_main.create_task("collect_files", "conflict", group_id)
            assert exc.value.status_code == 409
    finally:
        task_runtime._release_group_task(task_id)
        backend_main.current_tasks.pop(task_id, None)


def test_worker_start_failure_marks_failed_and_releases_group(backend_main, monkeypatch):
    # 任务日志的实现已搬到 task_runtime，patch 目标必须指向实现所在模块（打 main 会打空）。
    monkeypatch.setattr(task_runtime, "log_task_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(backend_main, "_shutdown_event", threading.Event())
    task_id = backend_main.create_task("collect_files", "failed start", "556677")
    monkeypatch.setattr(backend_main.threading, "Thread", Mock(side_effect=RuntimeError("cannot start")))
    with pytest.raises(RuntimeError, match="cannot start"):
        backend_main._spawn_task_worker(task_id, lambda: None)
    assert backend_main.current_tasks[task_id]["status"] == "failed"
    assert "556677" not in backend_main._active_group_tasks
    backend_main.current_tasks.pop(task_id, None)


def test_export_start_failure_rolls_back_reservation(backend_main, monkeypatch):
    from backend import export_routes

    async def coroutine():
        return None

    pending = coroutine()
    monkeypatch.setattr(export_routes, "_spawn_task", lambda _coroutine: False)
    export_routes.export_state.update({"status": "running", "zip_path": None})
    try:
        assert not export_routes._start_export_background(pending)
        assert export_routes.export_state["status"] == "error"
        assert export_routes.export_state["zip_path"] is None
    finally:
        pending.close()
        export_routes.export_state.update({"status": "idle", "zip_path": None})


def test_public_download_redirect_strips_cookies_cross_origin(backend_main, monkeypatch):
    monkeypatch.setattr(crawl_helpers.socket, "getaddrinfo", Mock(return_value=[
        (2, 1, 6, "", ("93.184.216.34", 443)),
    ]))
    redirect = Mock(status_code=302, headers={"Location": "https://cdn.example/file.bin"})
    final = Mock(status_code=200, headers={})
    calls = []

    async def fake_get(url, headers=None, **kwargs):
        calls.append((url, dict(headers or {}), kwargs))
        return redirect if len(calls) == 1 else final

    monkeypatch.setattr(crawl_helpers, "async_requests_get", fake_get)
    result = asyncio.run(crawl_helpers._async_get_public_https(
        "https://files.example/file.bin", {"Cookie": "secret", "Authorization": "token", "Accept": "*/*"},
    ))
    assert result is final
    assert calls[1][0] == "https://cdn.example/file.bin"
    assert "Cookie" not in calls[1][1] and "Authorization" not in calls[1][1]
    assert calls[1][1]["Accept"] == "*/*"
    assert calls[1][2]["allow_redirects"] is False
    redirect.close.assert_called_once()


def test_public_download_redirect_rejects_private_target(backend_main, monkeypatch):
    monkeypatch.setattr(crawl_helpers.socket, "getaddrinfo", Mock(side_effect=[
        [(2, 1, 6, "", ("93.184.216.34", 443))],
        [(2, 1, 6, "", ("127.0.0.1", 443))],
    ]))
    redirect = Mock(status_code=302, headers={"Location": "https://localhost/private"})
    get = AsyncMock(return_value=redirect)
    monkeypatch.setattr(crawl_helpers, "async_requests_get", get)
    with pytest.raises(ValueError, match="非公网"):
        asyncio.run(crawl_helpers._async_get_public_https("https://files.example/file.bin"))
    assert get.await_count == 1
    redirect.close.assert_called_once()


def test_ffmpeg_path_requires_absolute_file(backend_main, tmp_path, monkeypatch):
    executable = tmp_path / "ffmpeg.exe"
    executable.write_bytes(b"fake")
    monkeypatch.setenv("ZSXQ_FFMPEG_PATH", str(executable))
    assert backend_main._resolve_ffmpeg_path() == str(executable)
    monkeypatch.setenv("ZSXQ_FFMPEG_PATH", "ffmpeg.exe")
    with pytest.raises(FileNotFoundError):
        backend_main._resolve_ffmpeg_path()


def test_auto_backfill_inherits_parent_group_lease(backend_main, monkeypatch):
    # 任务日志的实现已搬到 task_runtime，patch 目标必须指向实现所在模块（打 main 会打空）。
    monkeypatch.setattr(task_runtime, "log_task_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(backend_main, "_shutdown_event", threading.Event())
    parent_id = backend_main.create_task("crawl_historical", "parent", "667788")
    entered = threading.Event()
    release = threading.Event()

    def run_backfill(*_args):
        entered.set()
        release.wait(2)

    monkeypatch.setattr(image_routes, "run_image_backfill_task", run_backfill)
    child_id = image_routes.trigger_auto_image_backfill("667788", source_task_id=parent_id, limit=1)
    try:
        assert entered.wait(2)
        child_done = backend_main._task_worker_events[child_id]
        assert backend_main._active_group_tasks["667788"] == child_id
        task_runtime._release_group_task(parent_id)
        assert backend_main._active_group_tasks["667788"] == child_id
        with pytest.raises(HTTPException):
            backend_main.create_task("collect_files", "conflict", "667788")
    finally:
        release.set()
        assert child_done.wait(2)
        backend_main.current_tasks.pop(child_id, None)
        backend_main.current_tasks.pop(parent_id, None)
