# -*- coding: utf-8 -*-
"""账号群列表缓存的共享与并发探测回归测试。

背景：首页 `/api/groups` 与账号群组检测原本各自探测同一个 Cookie，
Cookie 失效时首屏要等 N 次 1~10s 的网络往返（冷启动曾达 3.8s）。
这里约束两点：
1. 同一 Cookie 的探测结果在 TTL 内共用，只发一次网络请求；
2. 多账号探测并发执行，耗时接近单个账号而非累加。
"""

from backend import crawl_routes
from backend import group_catalog  # 群列表拉取实现已搬到 group_catalog（第十五刀）
import importlib
import os
import time

import pytest
from backend import crawler_registry  # noqa: E402


@pytest.fixture(scope="module")
def backend_main(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("groups_fetch_cache")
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


@pytest.fixture(autouse=True)
def _clean_caches(backend_main):
    group_catalog.clear_home_groups_cache()
    crawler_registry.clear_account_detect_cache()
    yield
    group_catalog.clear_home_groups_cache()
    crawler_registry.clear_account_detect_cache()


def test_home_and_detection_share_one_fetch(backend_main, monkeypatch):
    """首页与账号检测读同一 Cookie，只能有一次真实网络请求。"""
    calls = []

    def fake_fetch(cookie):
        calls.append(cookie)
        return [{"group_id": 1001, "name": "群A"}]

    monkeypatch.setattr(group_catalog, "fetch_groups_from_api", fake_fetch)
    monkeypatch.setattr(
        crawler_registry, "_get_all_account_sources",
        lambda: [{"id": "acc_1", "name": "账号1", "cookie": "cookie-1"}],
    )
    # 账号探测会自己写告警，日志在本模块（crawler_registry）里
    monkeypatch.setattr(crawler_registry, "log_warning", lambda msg, **kw: None)

    backend_main.fetch_home_groups("cookie-1")
    crawl_routes.build_account_group_detection()
    backend_main.fetch_home_groups("cookie-1")

    assert calls == ["cookie-1"]


def test_failure_is_negatively_cached(backend_main, monkeypatch):
    """失败结果在负缓存期内不再发请求，且能先命中过期的成功结果再失败。"""
    calls = []

    def failing_fetch(cookie):
        calls.append(cookie)
        raise RuntimeError("API返回失败: code=401, Unauthorized")

    monkeypatch.setattr(group_catalog, "fetch_groups_from_api", failing_fetch)

    for _ in range(3):
        with pytest.raises(RuntimeError):
            backend_main.fetch_home_groups("cookie-401")

    assert len(calls) == 1


def test_force_refresh_bypasses_cache(backend_main, monkeypatch):
    calls = []

    def fake_fetch(cookie):
        calls.append(cookie)
        return [{"group_id": 1001, "name": "群A"}]

    monkeypatch.setattr(group_catalog, "fetch_groups_from_api", fake_fetch)

    backend_main.fetch_home_groups("cookie-1")
    backend_main.fetch_home_groups("cookie-1", force_refresh=True)
    backend_main.fetch_home_groups("cookie-1")

    assert len(calls) == 2


def test_clear_cache_forces_refetch(backend_main, monkeypatch):
    calls = []

    def fake_fetch(cookie):
        calls.append(cookie)
        return [{"group_id": 1001, "name": "群A"}]

    monkeypatch.setattr(group_catalog, "fetch_groups_from_api", fake_fetch)

    backend_main.fetch_home_groups("cookie-1")
    group_catalog.clear_home_groups_cache()
    backend_main.fetch_home_groups("cookie-1")

    assert len(calls) == 2


def test_empty_cookie_returns_empty_without_request(backend_main, monkeypatch):
    calls = []

    def fake_fetch(cookie):
        calls.append(cookie)
        return []

    monkeypatch.setattr(group_catalog, "fetch_groups_from_api", fake_fetch)
    assert backend_main.fetch_home_groups("") == []
    assert calls == []


def test_multiple_accounts_are_probed_concurrently(backend_main, monkeypatch):
    """两个 0.5s 的探测应接近 0.5s，而不是累加为 1s。"""
    delay = 0.5

    def slow_fetch(cookie):
        time.sleep(delay)
        return [{"group_id": int(cookie[-1]), "name": cookie}]

    accounts = [
        {"id": "acc_1", "name": "账号1", "cookie": "cookie-1"},
        {"id": "acc_2", "name": "账号2", "cookie": "cookie-2"},
    ]
    monkeypatch.setattr(group_catalog, "fetch_groups_from_api", slow_fetch)
    monkeypatch.setattr(crawler_registry, "_get_all_account_sources", lambda: accounts)
    monkeypatch.setattr(backend_main, "log_warning", lambda msg, **kw: None)

    started = time.time()
    mapping = crawl_routes.build_account_group_detection(force_refresh=True)
    elapsed = time.time() - started

    assert set(mapping) == {"1", "2"}
    assert elapsed < delay * 1.8, f"探测未并发，耗时 {elapsed:.2f}s"


def test_group_ownership_follows_account_order(backend_main, monkeypatch):
    """同一个群被多个账号覆盖时，仍归属靠前的账号（与串行语义一致）。"""
    def fake_fetch(cookie):
        return [{"group_id": 777, "name": "共享群"}]

    accounts = [
        {"id": "acc_first", "name": "第一个", "cookie": "cookie-first"},
        {"id": "acc_second", "name": "第二个", "cookie": "cookie-second"},
    ]
    monkeypatch.setattr(group_catalog, "fetch_groups_from_api", fake_fetch)
    monkeypatch.setattr(crawler_registry, "_get_all_account_sources", lambda: accounts)
    monkeypatch.setattr(backend_main, "log_warning", lambda msg, **kw: None)

    mapping = crawl_routes.build_account_group_detection(force_refresh=True)

    assert mapping["777"]["id"] == "acc_first"