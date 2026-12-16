# -*- coding: utf-8 -*-
"""采集/下载参数链路修复的回归测试。

覆盖六项修复：
P0-1 任务参数落库（task_params 表）并可跨重启读取
P0-2 skipped 计入统计、不再被总数漏掉
P1-3 下载节奏设置持久化到 config.toml 并对下载器生效
P1-4 下载节流只由调用方执行一次（不再双重等待）
P2-5 前端不再用真值判断丢参数（在 frontend 测试中覆盖）
P2-6 非法时间格式直接拒绝，而不是静默退化成默认区间
"""

from backend import crawl_routes
from backend import runtime_state  # 任务表/日志元数据的唯一真值在 runtime_state
from backend import task_api_routes  # 任务详情端点的实现已搬到 task_api_routes（第十四刀）
from backend import db_path_manager
import importlib
import os
import sqlite3

import pytest


@pytest.fixture(scope="module")
def backend_main(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("task_params_fix")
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


# ---------------- P0-1 参数落库 ----------------


def test_task_params_table_is_created(backend_main):
    from backend import task_params_store

    conn = sqlite3.connect(db_path_manager.get_db_path_manager().get_config_db_path())
    try:
        task_params_store.ensure_schema(conn)
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
    finally:
        conn.close()
    assert "task_params" in tables


def test_save_and_load_task_params(backend_main):
    from backend import task_params_store

    ok = task_params_store.save_task_params(
        "task_params_demo_1",
        "download_files",
        params={"sort_by": "create_time", "last_days": 7, "collect_mode": "range"},
        group_id="123456",
        group_ids=["123456"],
    )
    assert ok is True

    record = task_params_store.get_task_params("task_params_demo_1")
    assert record is not None
    assert record["task_type"] == "download_files"
    assert record["group_id"] == "123456"
    assert record["params"]["last_days"] == 7
    assert record["params"]["collect_mode"] == "range"


def test_create_task_persists_params_and_task_can_be_read_after_restart(backend_main, monkeypatch):
    """重启后 current_tasks 为空，仍应能从 /api/tasks/{id} 读到参数。"""
    monkeypatch.setattr(backend_main, "_spawn_task_worker", lambda *a, **k: None)
    backend_main._active_group_tasks.clear()

    task_id = backend_main.create_task(
        "crawl_time_range",
        "按时间区间爬取",
        "987654321",
        params={"startTime": "2026-11-01", "lastDays": 3, "perPage": 50},
    )

    # 模拟重启：清空内存态（参数表不动）
    backend_main.current_tasks.clear()
    runtime_state.task_log_metadata.clear()

    detail = task_api_routes.get_task(task_id)
    assert detail["task_id"] == task_id
    assert detail["params"]["lastDays"] == 3
    assert detail["params"]["perPage"] == 50
    assert detail["group_id"] == "987654321"


def test_create_task_without_params_does_not_write_row(backend_main, monkeypatch):
    monkeypatch.setattr(backend_main, "_spawn_task_worker", lambda *a, **k: None)
    backend_main._active_group_tasks.clear()

    task_id = backend_main.create_task("misc_no_params", "无参数任务", "555")
    from backend import task_params_store

    assert task_params_store.get_task_params(task_id) is None


def test_pydantic_model_params_are_json_serializable(backend_main):
    """传模型对象也应能落库（内部统一转 dict）。"""
    from backend import task_params_store
    # 文件域已搬到 file_routes（第十刀）
    from backend.file_routes import FileDownloadRequest

    ok = task_params_store.save_task_params(
        "task_params_demo_model",
        "download_files",
        params=FileDownloadRequest(sort_by="create_time", last_days=5, collect_mode="range"),
        group_id="1",
    )
    assert ok is True
    record = task_params_store.get_task_params("task_params_demo_model")
    assert record["params"]["last_days"] == 5
    assert record["params"]["sort_by"] == "create_time"


def test_delete_task_params(backend_main):
    from backend import task_params_store

    task_params_store.save_task_params("task_del_a", "t", params={"a": 1})
    task_params_store.save_task_params("task_del_b", "t", params={"a": 2})
    removed = task_params_store.delete_task_params(["task_del_a", "task_del_b"])
    assert removed == 2
    assert task_params_store.get_task_params("task_del_a") is None


# ---------------- P0-2 skipped 统计 ----------------


def test_skipped_counts_as_downloaded(backend_main, tmp_path, monkeypatch):
    """skipped 表示本地已有完整文件，必须计入 downloaded，总数才能对上。"""
    from backend.zsxq_file_database import ZSXQFileDatabase

    db_path = str(tmp_path / "files_stats.db")
    db = ZSXQFileDatabase(db_path)
    rows = [
        (1, "a.txt", 10, "completed"),
        (2, "b.txt", 10, "skipped"),
        (3, "c.txt", 10, "pending"),
        (4, "d.txt", 10, "failed"),
    ]
    for file_id, name, size, status in rows:
        db.cursor.execute(
            "INSERT INTO files (file_id, name, size, download_status) VALUES (?, ?, ?, ?)",
            (file_id, name, size, status),
        )
    db.conn.commit()
    db.close()

    from backend import file_routes

    monkeypatch.setattr(file_routes, "_open_local_files_db", lambda gid: ZSXQFileDatabase(db_path))
    stats = file_routes.get_file_stats("1")["download_stats"]

    assert stats["total_files"] == 4
    assert stats["downloaded"] == 2  # completed + skipped
    assert stats["pending"] == 1
    assert stats["failed"] == 1
    assert stats["skipped"] == 1
    # 四类之和必须等于总数
    assert stats["downloaded"] + stats["pending"] + stats["failed"] == stats["total_files"]


def test_batch_skip_writes_completed_status(backend_main):
    """批量下载遇到「文件已存在」时应与单文件下载一致，写 completed。"""
    import inspect

    import backend.zsxq_file_downloader as dl

    source = inspect.getsource(dl.ZSXQFileDownloader.download_files_from_database)
    assert "download_status = 'completed'" in source
    # 不再写 skipped 状态
    assert "download_status = 'skipped'" not in source


# ---------------- P1-4 不再双重节流 ----------------


def test_download_file_does_not_sleep_internally(backend_main):
    """download_file 成功后不应自己休眠，节流只由调用方执行一次。"""
    import inspect

    import backend.zsxq_file_downloader as dl

    source = inspect.getsource(dl.ZSXQFileDownloader.download_file)
    assert "_apply_download_intervals" not in source
    assert "self._apply_download_intervals()" not in source


def test_download_interval_helper_removed_or_unused():
    import backend.zsxq_file_downloader as dl

    # 双节流的核心是 download_file 内部调用；helper 本身可以保留但不应再被调用
    assert not hasattr(dl.ZSXQFileDownloader, "_apply_download_intervals")


# ---------------- P1-3 下载节奏跟随配置 ----------------


def test_downloader_reads_pacing_from_config_when_not_given(backend_main, tmp_path, monkeypatch):
    from backend.zsxq_file_downloader import ZSXQFileDownloader

    monkeypatch.setattr(
        "backend.zsxq_file_downloader.load_crawl_settings",
        lambda *a, **k: {
            "crawl_interval_min": 2.0,
            "crawl_interval_max": 5.0,
            "long_sleep_interval_min": 60.0,
            "long_sleep_interval_max": 120.0,
            "pages_per_batch": 15,
            "light_sync_days": 5,
            "download_interval_min": 7.0,
            "download_interval_max": 9.0,
            "download_files_per_batch": 3,
        },
    )

    downloader = ZSXQFileDownloader(
        cookie="c=1",
        group_id="1",
        db_path=str(tmp_path / "d.db"),
        download_dir=str(tmp_path),
    )
    try:
        assert downloader.download_interval_min == 7.0
        assert downloader.download_interval_max == 9.0
        assert downloader.files_per_batch == 3
        assert downloader.long_delay_interval == 3
        # 长休眠范围同样来自配置
        assert downloader.long_sleep_interval_min == 60.0
        assert downloader.long_sleep_interval_max == 120.0
    finally:
        downloader.file_db.close()


def test_explicit_intervals_override_config(tmp_path, monkeypatch):
    from backend.zsxq_file_downloader import ZSXQFileDownloader

    monkeypatch.setattr(
        "backend.zsxq_file_downloader.load_crawl_settings",
        lambda *a, **k: {
            "download_interval_min": 7.0,
            "download_interval_max": 9.0,
            "download_files_per_batch": 3,
            "long_sleep_interval_min": 60.0,
            "long_sleep_interval_max": 120.0,
            "crawl_interval_min": 2.0, "crawl_interval_max": 5.0,
            "pages_per_batch": 15, "light_sync_days": 5,
        },
    )

    downloader = ZSXQFileDownloader(
        cookie="c=1",
        group_id="1",
        db_path=str(tmp_path / "d2.db"),
        download_dir=str(tmp_path),
        download_interval=1.5,
        long_sleep_interval=20.0,
        files_per_batch=2,
    )
    try:
        # 显式给出固定间隔时进入固定模式
        assert downloader.use_random_interval is False
        assert downloader.download_interval == 1.5
        assert downloader.files_per_batch == 2
    finally:
        downloader.file_db.close()


def test_long_delay_attributes_exist():
    """adjust_settings 里会读 long_delay_min/max，必须真实存在。"""
    import inspect

    import backend.zsxq_file_downloader as dl

    init_source = inspect.getsource(dl.ZSXQFileDownloader.__init__)
    assert "self.long_delay_min" in init_source
    assert "self.long_delay_max" in init_source


# ---------------- P2-6 时间格式校验 ----------------


def test_invalid_time_format_is_rejected(backend_main):
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        crawl_routes.CrawlTimeRangeRequest(startTime="2026/11/01 8点")


def test_valid_time_formats_accepted(backend_main):
    for value in ("2026-11-01", "2026-11-01T08:00", "2026-11-01T08:00:00+08:00"):
        request = crawl_routes.CrawlTimeRangeRequest(startTime=value)
        assert request.startTime == value


def test_empty_time_becomes_none(backend_main):
    assert crawl_routes.CrawlTimeRangeRequest(startTime="   ").startTime is None
