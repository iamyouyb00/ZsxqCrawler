# -*- coding: utf-8 -*-
"""[runtime] 后台刷新参数：解析、校验、持久化与出网闸门。

这些参数决定"页面多久刷一次""后台探测多久出网一次"，是治 1059 限流的面板开关。
默认值必须与历史写死的常量一致（60/30/300/30 秒），否则升级后行为会静默变化。
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from backend import request_gate, settings_routes
from backend.runtime_settings import (
    RUNTIME_SETTING_DEFAULTS,
    invalidate_runtime_settings_cache,
    parse_runtime_settings,
)


def test_defaults_match_historical_constants():
    defaults = parse_runtime_settings(None)
    assert defaults == RUNTIME_SETTING_DEFAULTS
    assert defaults["groups_cache_ttl"] == 60
    assert defaults["groups_failure_ttl"] == 30
    assert defaults["account_detect_ttl"] == 300
    assert defaults["account_detect_failure_ttl"] == 30
    assert defaults["share_request_gate"] is False
    assert defaults["ui_pause_when_hidden"] is True


def test_invalid_values_fall_back_to_defaults():
    parsed = parse_runtime_settings({
        "ui_revision_active_interval": "abc",
        "groups_cache_ttl": -5,
        "share_request_gate": "false",
        "ui_pause_when_hidden": "no",
    })
    assert parsed["ui_revision_active_interval"] == RUNTIME_SETTING_DEFAULTS["ui_revision_active_interval"]
    assert parsed["groups_cache_ttl"] == RUNTIME_SETTING_DEFAULTS["groups_cache_ttl"]
    assert parsed["share_request_gate"] is False
    assert parsed["ui_pause_when_hidden"] is False, 'bool("no") 不能被当成 True'


def test_active_interval_cannot_exceed_idle():
    parsed = parse_runtime_settings({
        "ui_revision_active_interval": 60000,
        "ui_revision_idle_interval": 20000,
    })
    assert parsed["ui_revision_active_interval"] == RUNTIME_SETTING_DEFAULTS["ui_revision_active_interval"]
    assert parsed["ui_revision_idle_interval"] == RUNTIME_SETTING_DEFAULTS["ui_revision_idle_interval"]


def test_endpoint_rejects_out_of_range():
    with pytest.raises(HTTPException) as exc:
        settings_routes.update_runtime_settings({"groups_cache_ttl": 999999})
    assert exc.value.status_code == 400


def test_endpoint_persists_and_rereads():
    payload = dict(RUNTIME_SETTING_DEFAULTS)
    payload.update({
        "ui_revision_idle_interval": 45000,
        "groups_cache_ttl": 120,
        "share_request_gate": True,
    })
    result = settings_routes.update_runtime_settings(payload)
    assert result["success"] is True
    assert result["settings"]["groups_cache_ttl"] == 120

    invalidate_runtime_settings_cache()
    reread = settings_routes.get_runtime_settings()
    assert reread["ui_revision_idle_interval"] == 45000
    assert reread["groups_cache_ttl"] == 120
    assert reread["share_request_gate"] is True

    # 复原，避免影响后续用例（同一 pytest 进程共用临时数据目录）
    settings_routes.update_runtime_settings(dict(RUNTIME_SETTING_DEFAULTS))
    invalidate_runtime_settings_cache()


def test_gate_degrades_when_wait_exceeds_timeout():
    request_gate.reset()
    request_gate.note_request()  # 模拟"刚刚有一次出网"
    # 间隔 10 秒、只肯等 0.05 秒：拿不到就放行（返回 False），绝不阻塞
    assert request_gate.wait_for_turn(10.0, 0.05) is False
    assert request_gate.last_request_at() > 0


def test_first_call_after_reset_passes_immediately():
    request_gate.reset()
    assert request_gate.wait_for_turn(10.0, 1.0) is True, "闸门空闲时不该让第一请求白等"
    assert request_gate.wait_for_turn(0.0, 1.0) is True
