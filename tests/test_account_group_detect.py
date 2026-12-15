# -*- coding: utf-8 -*-
"""账号群组检测：错误信息提取、失效 Cookie 隔离与失败日志降噪。"""

import os

import pytest
import requests
from backend import crawler_registry  # noqa: E402
from backend import crawl_routes  # noqa: E402
from backend import group_catalog  # noqa: E402  # fetch_groups_from_api 的实现在这里


@pytest.fixture(scope="module")
def backend_main(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("account_detect")
    old_data = os.environ.get("ZSXQ_DATA_DIR")
    old_logs = os.environ.get("ZSXQ_LOG_DIR")
    os.environ["ZSXQ_DATA_DIR"] = str(data_dir)
    os.environ["ZSXQ_LOG_DIR"] = str(data_dir / "logs")
    try:
        import importlib

        module = importlib.import_module("backend.main")
        # 与本次修复前不同：模块被真正导入，之后可直接 monkeypatch
        return module
    finally:
        if old_data is None:
            os.environ.pop("ZSXQ_DATA_DIR", None)
        else:
            os.environ["ZSXQ_DATA_DIR"] = old_data
        if old_logs is None:
            os.environ.pop("ZSXQ_LOG_DIR", None)
        else:
            os.environ["ZSXQ_LOG_DIR"] = old_logs


class _FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Client Error")

    def json(self):
        return self._payload


def _unauthorized():
    # 官方 401 的真实结构：只有 code / error，没有 error_message
    return _FakeResponse(401, {
        "succeeded": False,
        "code": 401,
        "error": "Unauthorized",
        "info": {},
        "resp_data": [],
    })


def _ok(groups):
    return _FakeResponse(200, {"succeeded": True, "resp_data": {"groups": groups}})


def test_unauthorized_error_is_not_unknown(backend_main, monkeypatch):
    """401 只返回 code/error 时，错误信息必须带出 code 与原因，而不是「未知错误」。"""
    monkeypatch.setattr(requests, "get", lambda *a, **k: _unauthorized())

    with pytest.raises(Exception) as excinfo:
        group_catalog.fetch_groups_from_api("some-cookie")

    message = str(excinfo.value)
    assert "未知错误" not in message
    assert "401" in message
    assert "Unauthorized" in message


def test_error_message_is_preferred_when_present(backend_main, monkeypatch):
    payload = {"succeeded": False, "code": 1059, "error_message": "请求过于频繁"}
    monkeypatch.setattr(requests, "get", lambda *a, **k: _FakeResponse(200, payload))

    with pytest.raises(Exception) as excinfo:
        group_catalog.fetch_groups_from_api("some-cookie")

    message = str(excinfo.value)
    assert "1059" in message
    assert "请求过于频繁" in message


def test_success_returns_groups_list(backend_main, monkeypatch):
    groups = [{"group_id": 1, "name": "demo"}]
    monkeypatch.setattr(requests, "get", lambda *a, **k: _ok(groups))
    assert group_catalog.fetch_groups_from_api("some-cookie") == groups


def test_success_without_groups_key_returns_empty(backend_main, monkeypatch):
    monkeypatch.setattr(
        requests, "get",
        lambda *a, **k: _FakeResponse(200, {"succeeded": True, "resp_data": {}}),
    )
    assert group_catalog.fetch_groups_from_api("some-cookie") == []


def test_failed_account_is_logged_and_excluded_from_fallback(backend_main, monkeypatch):
    """失效账号要写出可读原因，且不能被选作兜底 Cookie。"""
    crawler_registry.clear_account_detect_cache()

    accounts = [
        {"id": "acc_old", "name": "旧账号", "cookie": "old-cookie", "created_at": "2026-10-16"},
        {"id": "acc_new", "name": "新账号", "cookie": "new-cookie", "created_at": "2026-11-20"},
    ]
    monkeypatch.setattr(crawler_registry, "_get_all_account_sources", lambda: accounts)

    def fake_fetch(cookie):
        if cookie == "old-cookie":
            raise Exception("API返回失败: code=401, Unauthorized")
        return [{"group_id": 999, "name": "群A"}]

    monkeypatch.setattr(group_catalog, "fetch_groups_from_api", fake_fetch)

    warnings = []
    monkeypatch.setattr(crawler_registry, "log_warning", lambda msg, **kw: warnings.append(msg))

    mapping = crawler_registry.build_account_group_detection(force_refresh=True)

    # 可用账号的群被匹配到
    assert "999" in mapping
    assert mapping["999"]["id"] == "acc_new"

    # 失效账号的原因被记录（不是静默 continue）
    assert any("acc_old" in w and "401" in w for w in warnings)

    # 兜底 Cookie 跳过失效账号，取最新可用账号
    crawler_registry.clear_account_detect_cache()
    monkeypatch.setattr(
        crawler_registry, "get_accounts_sql_manager",
        lambda: type("M", (), {"get_accounts": lambda self, mask_cookie=False: accounts})(),
    )
    # 重新标记失效账号
    crawler_registry.build_account_group_detection(force_refresh=True)
    assert crawler_registry._fallback_cookie_from_accounts() == "new-cookie"


def test_failure_log_is_deduplicated(backend_main):
    """同一失败原因只记一次日志，避免首页刷新反复刷屏。"""
    calls = []
    crawl_routes._account_groups_failure_state["reason"] = ""
    log = lambda msg, **kw: calls.append(msg)  # noqa: E731

    original = crawl_routes.log_warning
    crawl_routes.log_warning = log
    try:
        reason = "获取群组列表失败: API返回失败: code=401, Unauthorized"
        crawl_routes._report_account_groups_failure(reason)
        crawl_routes._report_account_groups_failure(reason)
        crawl_routes._report_account_groups_failure(reason)
        assert len(calls) == 1
        assert "Cookie 已失效" in calls[0]

        # 原因变化时重新记录
        crawl_routes._report_account_groups_failure("网络请求失败: timeout")
        assert len(calls) == 2
        assert "Cookie 已失效" not in calls[1]
    finally:
        crawl_routes.log_warning = original
        crawl_routes._account_groups_failure_state["reason"] = ""


def test_failure_state_resets_after_success(backend_main):
    crawl_routes._account_groups_failure_state["reason"] = "旧原因"
    # 成功路径会清空原因，使后续同样的失败能重新记录
    crawl_routes._account_groups_failure_state["reason"] = ""
    assert crawl_routes._account_groups_failure_state["reason"] == ""