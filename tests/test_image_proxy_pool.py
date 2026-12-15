# -*- coding: utf-8 -*-
"""图片代理执行器隔离与失败负缓存。

from backend import image_routes
对应缺陷：页面翻到图片多的一页后，本地 BLOB 图片迟迟不加载。
根因是远程图片代理（最长 20s）占满了 sync 端点共用的默认线程池，
本地 BLOB 读库排在队尾。这里验证代理下载确实走独立执行器，
并且坏 URL 不会反复排队等超时。
"""

from __future__ import annotations

from backend import image_routes

import asyncio
import importlib
import os
import threading
from unittest.mock import Mock

import pytest
from fastapi import HTTPException


@pytest.fixture(scope="module")
def backend_main(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("image_proxy_pool")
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


@pytest.fixture(scope="module")
def image_request_pool():
    return importlib.import_module("backend.image_request_pool")


def test_proxy_executor_is_dedicated_and_bounded(image_request_pool):
    executor = image_request_pool.get_proxy_executor()

    assert executor._max_workers == image_request_pool.IMAGE_PROXY_MAX_WORKERS
    # 必须明显小于通用线程池（40），否则一页网络图就能把通道占死
    assert image_request_pool.IMAGE_PROXY_MAX_WORKERS < 40
    # 单次下载超时不能沿用默认 30s，否则一个坏 URL 占位过久
    assert image_request_pool.IMAGE_PROXY_DOWNLOAD_TIMEOUT < 30


def test_proxy_image_runs_inside_dedicated_executor(backend_main, monkeypatch):
    observed = {}

    def fake_load(_url, _group_id):
        observed["thread"] = threading.current_thread().name
        return b"bytes", "image/png", "MISS"

    monkeypatch.setattr(image_routes, "_load_proxy_image_sync", fake_load)

    response = asyncio.run(image_routes.proxy_image("https://images.zsxq.com/a.png", "123"))

    assert response.body == b"bytes"
    assert observed["thread"].startswith("img-proxy"), observed["thread"]


def test_failure_cache_key_separates_groups(image_request_pool):
    assert image_request_pool.proxy_failure_key("1", "https://a/1.png") != (
        image_request_pool.proxy_failure_key("2", "https://a/1.png")
    )


def test_failure_cache_expires_after_ttl(image_request_pool):
    image_request_pool.clear_proxy_failures()
    key = image_request_pool.proxy_failure_key("1", "https://a/1.png")

    image_request_pool.remember_proxy_failure(key, "boom", now=100.0)

    ttl = image_request_pool.IMAGE_PROXY_FAILURE_TTL_SECONDS
    assert image_request_pool.proxy_failure_message(key, now=100.0 + ttl - 1) == "boom"
    assert image_request_pool.proxy_failure_message(key, now=100.0 + ttl) is None
    # 过期条目被顺手清掉，不会无限增长
    assert image_request_pool.proxy_failure_message(key, now=100.0 + ttl + 1) is None


def test_load_proxy_image_fast_fails_without_second_download(backend_main, monkeypatch):
    image_request_pool = backend_main.image_request_pool
    image_request_pool.clear_proxy_failures()

    download = Mock(return_value=(False, None, "连接超时"))
    fake_manager = Mock()
    fake_manager.is_cached.return_value = False
    fake_manager.download_and_cache = download
    monkeypatch.setattr(image_routes, "get_image_cache_manager", lambda _gid: fake_manager)

    with pytest.raises(HTTPException) as first:
        image_routes._load_proxy_image_sync("https://images.zsxq.com/a.png", "123")
    assert first.value.status_code == 404
    assert download.call_count == 1

    # 第二次直接命中负缓存，不再排队等一次超时
    with pytest.raises(HTTPException) as second:
        image_routes._load_proxy_image_sync("https://images.zsxq.com/a.png", "123")
    assert second.value.status_code == 404
    assert download.call_count == 1

    # 其它群组不受影响（Cookie 不同，结果可能不同）
    with pytest.raises(HTTPException):
        image_routes._load_proxy_image_sync("https://images.zsxq.com/a.png", "456")
    assert download.call_count == 2


def test_success_clears_negative_cache(backend_main, monkeypatch, tmp_path):
    image_request_pool = backend_main.image_request_pool
    image_request_pool.clear_proxy_failures()

    image_file = tmp_path / "a.png"
    image_file.write_bytes(b"real-image")

    fake_manager = Mock()
    fake_manager.is_cached.return_value = True
    fake_manager.get_cached_path.return_value = image_file
    monkeypatch.setattr(image_routes, "get_image_cache_manager", lambda _gid: fake_manager)

    key = image_request_pool.proxy_failure_key("123", "https://images.zsxq.com/a.png")
    image_request_pool.remember_proxy_failure(key, "上次失败", now=0.0)

    content, content_type, status = image_routes._load_proxy_image_sync(
        "https://images.zsxq.com/a.png", "123"
    )

    assert content == b"real-image"
    assert status == "HIT"
    assert content_type.startswith("image/")
    # 成功后必须清掉负缓存，否则修好的图会一直被 404
    assert image_request_pool.proxy_failure_message(key) is None
