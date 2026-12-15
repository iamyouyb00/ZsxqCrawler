# -*- coding: utf-8 -*-
"""本地优先快照：`include_remote=false` 与 `/api/groups/{id}/meta` 的回归测试。

背景：社群详情页原先只调 `/api/groups` 拿群信息，而该接口会做账号群组探测。
Cookie 失效时一次探测要 1~10s，点进社群就整页空白「请稍候」。
这里约束：
1. `include_remote=false` 只读本地，绝不触发任何网络请求；
2. `/api/groups/{id}/meta` 秒回本地元信息，也不触发账号探测；
3. 完整模式仍然包含网络群，行为不变。
"""

from backend import crawl_routes
from backend import group_routes
from backend import group_catalog  # 群列表/元信息实现在 group_catalog（第十五刀）
import importlib
import os

import pytest


@pytest.fixture(scope="module")
def backend_main(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("local_first")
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


def _forbid_network(backend_main, monkeypatch, calls):
    """任何上游探测都应该让测试失败。"""

    def fake_fetch(cookie):
        calls.append(cookie)
        raise AssertionError("本地优先路径不应发起网络请求")

    monkeypatch.setattr(group_catalog, "fetch_groups_from_api", fake_fetch)
    monkeypatch.setattr(crawl_routes, "build_account_group_detection", lambda **kw: calls.append("detect") or {})


def test_local_only_groups_never_hit_network(backend_main, monkeypatch):
    calls = []
    _forbid_network(backend_main, monkeypatch, calls)
    monkeypatch.setattr(crawl_routes, "get_cached_local_group_ids", lambda force_refresh=False: {111})
    monkeypatch.setattr(backend_main, "get_local_group_meta", lambda gid: {
        "group_id": gid, "name": f"本地群-{gid}", "type": "local", "source": "local",
    })
    monkeypatch.setattr(crawl_routes, "_group_storage_sizes_for", lambda ids, allow_walk=True: {})

    result = crawl_routes.get_groups(include_remote=False)

    assert calls == []
    assert result["local_only"] is True
    assert [g["group_id"] for g in result["groups"]] == [111]
    assert result["groups"][0]["source"] == "local"


def test_local_only_skips_storage_walk(backend_main, monkeypatch):
    """本地快照不应遍历目录统计占用（os.walk 在大群会上秒级）。"""
    seen = {}

    def fake_sizes(local_ids, allow_walk=True):
        seen["allow_walk"] = allow_walk
        return {int(gid): 0 for gid in local_ids}

    _forbid_network(backend_main, monkeypatch, [])
    monkeypatch.setattr(crawl_routes, "get_cached_local_group_ids", lambda force_refresh=False: {222})
    monkeypatch.setattr(backend_main, "get_local_group_meta", lambda gid: {"group_id": gid, "name": "x", "source": "local"})
    monkeypatch.setattr(crawl_routes, "_group_storage_sizes_for", fake_sizes)

    crawl_routes.get_groups(include_remote=False)

    assert seen["allow_walk"] is False


def test_full_mode_still_merges_remote_groups(backend_main, monkeypatch):
    """完整模式行为不变：网络群与本地群都返回，并标注为 account|local。"""
    calls = []

    def fake_fetch(cookie):
        calls.append(cookie)
        return [{"group_id": 333, "name": "网络群", "type": "pay"}]

    group_catalog.clear_home_groups_cache()
    monkeypatch.setattr(group_catalog, "fetch_groups_from_api", fake_fetch)
    monkeypatch.setattr(crawl_routes, "build_account_group_detection", lambda **kw: {})
    monkeypatch.setattr(crawl_routes, "get_primary_cookie", lambda: "cookie-1")
    monkeypatch.setattr(crawl_routes, "get_cached_local_group_ids", lambda force_refresh=False: {333})
    monkeypatch.setattr(crawl_routes, "_group_storage_sizes_for", lambda ids, allow_walk=True: {})
    monkeypatch.setattr(crawl_routes, "_persist_group_meta_local", lambda gid, info: None)

    result = crawl_routes.get_groups()

    assert calls == ["cookie-1"]
    assert result["local_only"] is False
    info = next(g for g in result["groups"] if g["group_id"] == 333)
    assert info["name"] == "网络群"
    assert info["source"] == "account|local"


def test_group_meta_endpoint_returns_local_data(backend_main, monkeypatch):
    _forbid_network(backend_main, monkeypatch, [])
    # 第十三刀后群元信息路由在 group_routes，patch 目标要打实现所在模块
    monkeypatch.setattr(group_routes, "get_local_group_meta", lambda gid: {
        "group_id": gid, "name": "秒开社群", "source": "local",
    })

    assert group_routes.get_group_meta_local_http("444")["name"] == "秒开社群"


def test_group_meta_endpoint_rejects_bad_id(backend_main):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as excinfo:
        group_routes.get_group_meta_local_http("not-a-number")
    assert excinfo.value.status_code == 400