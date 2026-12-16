# -*- coding: utf-8 -*-
"""收藏同步遇 1059 必须回 429（不是 502），且绝不改动本地缓存。

历史现象：用户连点两次「同步平台收藏」，第二次平台回 1059 → 接口 502，
前端把它当「后端挂了」；更糟的是首屏就撞冷却时会返回「同步成功 0 条」，
看起来像平台收藏被清空。两条路径都必须在写库之前拦下。
"""

import pytest
from fastapi import HTTPException

from backend import favorites_routes, rate_limit_guard


@pytest.fixture(autouse=True)
def _reset_rate_limit():
    rate_limit_guard.reset()
    yield
    rate_limit_guard.reset()


@pytest.fixture()
def configured(monkeypatch):
    """装配收藏域依赖；任何写库尝试都视为失败。"""

    def _fail_write(*_args, **_kwargs):
        raise AssertionError("冷却/1059 时不得写库")

    favorites_routes.configure(
        open_local_topics_db=_fail_write,
        build_stealth_headers=lambda _cookie: {},
        note_rate_limit=rate_limit_guard.mark_1059,
        wait_or_stop=lambda *_a, **_k: True,
        create_task=lambda *_a, **_k: "task_x",
        update_task=lambda *_a, **_k: None,
        add_task_log=lambda *_a, **_k: None,
        is_task_stopped=lambda *_a, **_k: False,
        complete_crawl_task=lambda *_a, **_k: None,
        spawn_task_worker=lambda *_a, **_k: None,
        trigger_crawl_image_backfill=lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "backend.crawler_registry.get_cookie_for_group", lambda *_a, **_k: "a=1; b=2"
    )
    return favorites_routes


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def test_1059_returns_429_and_keeps_cache(configured, monkeypatch):
    monkeypatch.setattr(
        configured.requests,
        "get",
        lambda *_a, **_k: _Resp(
            {"succeeded": False, "code": 1059, "error_message": "请求过于频繁"}
        ),
    )

    with pytest.raises(HTTPException) as exc:
        configured.sync_platform_favorites(123)

    assert exc.value.status_code == 429
    assert "1059" in str(exc.value.detail)
    assert "未改动本地缓存" in str(exc.value.detail)
    assert rate_limit_guard.wait_seconds() > 0


def test_cooldown_before_first_page_returns_429(configured, monkeypatch):
    rate_limit_guard.mark_1059("test")

    def _must_not_request(*_args, **_kwargs):
        raise AssertionError("冷却期内不得再请求平台")

    monkeypatch.setattr(configured.requests, "get", _must_not_request)

    with pytest.raises(HTTPException) as exc:
        configured.sync_platform_favorites(123)

    assert exc.value.status_code == 429
    assert "冷却" in str(exc.value.detail)