# -*- coding: utf-8 -*-
"""`scripts/diagnostics/diag_rate_limit.py` 的口径测试：只解析文本，不碰网络与数据库。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "diagnostics" / "diag_rate_limit.py"


@pytest.fixture(scope="module")
def diag():
    spec = importlib.util.spec_from_file_location("diag_rate_limit", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    # dataclasses 通过 sys.modules 反查类型注解，必须先登记再执行模块
    sys.modules["diag_rate_limit"] = module
    spec.loader.exec_module(module)
    return module


def _line(clock: str, body: str) -> str:
    return f"2026-12-15 {clock}.000 | WARNING  | pid=1 thread=x | {body}\n"


def test_counts_only_real_1059_lines(diag):
    lines = [
        _line("08:00:01", "backend.main:build_account_group_detection:9977 - 账号群组检测失败: code=1059, 内部错误"),
        _line("08:00:02", "backend.main:foo:1 - 端口 1059 被占用"),  # 只是数字，不是风控
        _line("08:00:03", "logging:callHandlers:1762 - 1059 次请求"),  # 普通计数日志
        _line("08:00:04", "backend.main:bar:2 - 命中全局重试错误码 1059，等待退避"),
    ]
    report = diag.parse_lines(lines)
    assert report.total_lines == 4
    assert len(report.events) == 2
    assert {e.source for e in report.events} == {
        "main.build_account_group_detection",
        "main.bar",
    }


def test_clusters_split_by_gap(diag):
    lines = [
        _line("08:00:00", "backend.main:a:1 - code=1059"),
        _line("08:00:30", "backend.main:a:1 - code=1059"),
        _line("08:05:00", "backend.main:a:1 - code=1059"),
    ]
    report = diag.parse_lines(lines, cluster_gap=60)
    clusters = report.clusters(60)
    assert [len(c) for c in clusters] == [2, 1]


def test_counts_api_requests_and_activity_after_cluster(diag):
    lines = [
        _line("08:00:00", "backend.main:a:1 - code=1059"),
        _line("08:00:10", 'logging:callHandlers:1762 - "GET /api/groups?include_remote=true HTTP/1.1" 200'),
        _line("08:00:20", "backend.main:add_task_log:900 - [topics] 已处理 50，入库 2"),
        _line("08:05:00", 'logging:callHandlers:1762 - "GET /api/groups HTTP/1.1" 200'),
    ]
    report = diag.parse_lines(lines)
    detail = diag.cluster_activity(report, 60)
    assert len(detail) == 1
    assert detail[0]["api_requests_after"] == 1
    assert detail[0]["background_activity_after"] >= 1


def test_since_filter_keeps_only_later_lines(diag):
    lines = [
        _line("10:00:00", "backend.main:a:1 - code=1059"),
        _line("11:09:00", "backend.main:a:1 - code=1059"),
    ]
    kept = diag.filter_since(lines, "11:08")
    assert len(kept) == 1
    assert "11:09:00" in kept[0]


def test_summary_shape(diag):
    lines = [
        _line("08:00:00", "backend.main:a:1 - code=1059"),
        _line("09:00:00", "backend.main:b:1 - code=1059"),
    ]
    summary = diag.parse_lines(lines).summary()
    assert summary["events"] == 2
    assert summary["hours"]["2026-12-15 08"] == 1
    assert summary["biggest_cluster"] == 1


def test_same_second_mentions_count_once(diag):
    """一次 1059 会被冷却登记、检测失败、降级提示各写一行，只应算一次风控。"""
    lines = [
        _line("11:31:44", "backend.main:_note_rate_limit:1 - 平台风控 code=1059（来源 groups）：进入 60 秒账号级冷却"),
        _line("11:31:44", "backend.main:build_account_group_detection:2 - 账号群组检测失败: code=1059"),
        _line("11:31:45", "backend.main:_report_account_groups_failure:3 - 已降级为本地群集合: 平台限流中（code 1059）"),
    ]
    report = diag.parse_lines(lines)
    assert len(report.events) == 3
    assert len(report.unique_events()) == 2  # 11:31:44 算一次，11:31:45 算一次