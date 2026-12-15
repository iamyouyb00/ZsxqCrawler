# -*- coding: utf-8 -*-
"""群组列表缓存与事件循环不阻塞的回归测试。"""

import asyncio
import importlib
import os
import time

import pytest

from backend import crawl_routes
from backend import image_routes
from backend import topic_routes
from backend import runtime_state  # 本地群 ID 缓存的唯一真值在 runtime_state


@pytest.fixture(scope="module")
def backend_main(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("group_cache")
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


def test_local_group_scan_is_cached_within_ttl(backend_main, monkeypatch):
    calls = []

    def fake_scan(output_dir=None, limit=None):
        calls.append(1)
        runtime_state._local_groups_cache["ids"] = {1}
        runtime_state._local_groups_cache["scanned_at"] = time.time()
        return {1}

    monkeypatch.setattr(backend_main, "scan_local_groups", fake_scan)
    crawl_routes.LOCAL_GROUPS_CACHE_TTL_SECONDS = 60
    crawl_routes.get_cached_local_group_ids(force_refresh=True)
    crawl_routes.get_cached_local_group_ids()
    crawl_routes.get_cached_local_group_ids()
    assert len(calls) == 1


def test_local_group_scan_refreshes_after_ttl(backend_main, monkeypatch):
    calls = []

    def fake_scan(output_dir=None, limit=None):
        calls.append(1)
        runtime_state._local_groups_cache["ids"] = {1}
        runtime_state._local_groups_cache["scanned_at"] = time.time()
        return {1}

    monkeypatch.setattr(backend_main, "scan_local_groups", fake_scan)
    crawl_routes.LOCAL_GROUPS_CACHE_TTL_SECONDS = 60
    crawl_routes.get_cached_local_group_ids(force_refresh=True)
    runtime_state._local_groups_cache["scanned_at"] = time.time() - 120
    crawl_routes.get_cached_local_group_ids()
    assert len(calls) == 2


def test_cached_ids_cannot_be_mutated_by_caller(backend_main, monkeypatch):
    def fake_scan(output_dir=None, limit=None):
        runtime_state._local_groups_cache["ids"] = {1, 2}
        runtime_state._local_groups_cache["scanned_at"] = time.time()
        return {1, 2}

    monkeypatch.setattr(backend_main, "scan_local_groups", fake_scan)
    ids = crawl_routes.get_cached_local_group_ids(force_refresh=True)
    ids.clear()
    assert runtime_state._local_groups_cache["ids"] == {1, 2}


def test_storage_sizes_cached_until_invalidated(backend_main, monkeypatch):
    walks = []

    def fake_size(group_id):
        walks.append(group_id)
        return 1024

    monkeypatch.setattr(crawl_routes, "_get_group_storage_size", fake_size)
    # 第十二刀后缓存 dict 在两模块间共享同一身份：同一个对象挂两边，失效才互相可见。
    fresh_cache = {"built_at": 0.0, "sizes": {}}
    monkeypatch.setattr(backend_main, "_group_storage_cache", fresh_cache)
    monkeypatch.setattr(crawl_routes, "_group_storage_cache", fresh_cache)
    crawl_routes.GROUP_STORAGE_CACHE_TTL_SECONDS = 60

    first = crawl_routes._group_storage_sizes_for({1001, 1002})
    second = crawl_routes._group_storage_sizes_for({1001, 1002})
    assert first == {1001: 1024, 1002: 1024}
    assert second == first
    # 第二次命中缓存，不再遍历目录
    assert sorted(walks) == ["1001", "1002"]

    backend_main._invalidate_group_storage_cache()
    crawl_routes._group_storage_sizes_for({1001, 1002})
    assert len(walks) == 4


def test_async_group_routes_are_not_coroutines(backend_main):
    """路由改为同步 def 后由 FastAPI 线程池执行，避免同步 IO 卡住事件循环。"""
    for name in ("get_groups", "get_group_topics", "get_image_blob", "get_image_blob_stats", "get_local_image"):
        # 图片读取类路由在 image_routes（第八刀），话题分页在 topic_routes（第九刀），按归属模块取 handler。
        module = topic_routes if hasattr(topic_routes, name) else (
            image_routes if hasattr(image_routes, name) else (
                crawl_routes if hasattr(crawl_routes, name) else backend_main
            )
        )
        handler = getattr(module, name)
        assert not asyncio.iscoroutinefunction(handler), f"{name} still async"