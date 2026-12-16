# -*- coding: utf-8 -*-
"""概览页指纹：数据修订号只在"数据真的可能变了"时推进。

背景：概览页曾经每 10 秒无条件拉一次数据库统计 + 最多 8 个群统计，
空闲时整夜空转（2026-12-14 实测 `/api/groups` 一天被调 2537 次）。
现在前端先问 `revision`，指纹没变就不刷新——所以"什么时候 +1"必须精确：
任务收尾、导入、删除、重置要 +1；`running` 之类的中间状态不能 +1，
否则每轮轮询都在刷新，等于没做优化。
"""

from __future__ import annotations

import pytest

from backend import main
from backend import runtime_state
from backend import task_api_routes  # 指纹端点的实现已搬到 task_api_routes（第十四刀）
from backend.runtime_state import bump_data_revision, get_data_revision


@pytest.fixture(autouse=True)
def _clean_tasks():
    """每个用例前后清空任务表，避免污染其它用例。"""
    with runtime_state.task_state_lock:
        runtime_state.current_tasks.clear()
    yield
    with runtime_state.task_state_lock:
        runtime_state.current_tasks.clear()


def _make_task(task_id: str = "t1") -> None:
    with runtime_state.task_state_lock:
        runtime_state.current_tasks[task_id] = {
            "task_id": task_id,
            "status": "running",
            "message": "开始",
            "created_at": "2026-12-15T10:00:00",
            "updated_at": "2026-12-15T10:00:00",
            "progress": {"current": 0, "total": 10, "percent": 0.0},
        }


def test_bump_is_monotonic():
    before = get_data_revision()
    after = bump_data_revision()
    assert after > before
    assert get_data_revision() == after


def test_running_does_not_bump_finished_does():
    _make_task()
    start = get_data_revision()

    main.update_task("t1", "running", "处理中")
    assert get_data_revision() == start, "running 不该推进修订号"

    main.update_task("t1", "completed", "采集完成")
    after_completed = get_data_revision()
    assert after_completed > start, "任务收尾必须推进修订号"

    # 终态任务再收到一次更新会直接 return，不能重复 +1
    main.update_task("t1", "completed", "重复更新")
    assert get_data_revision() == after_completed, "终态重复更新不该再推进"


def test_stopping_cannot_revive_and_bumps_once():
    _make_task()
    main.update_task("t1", "stopping", "用户请求停止")
    start = get_data_revision()
    main.update_task("t1", "completed", "被停止")
    task = runtime_state.current_tasks.get("t1") or {}
    assert task.get("status") == "cancelled"
    assert get_data_revision() > start


def test_overview_revision_endpoint_shape_and_active_count():
    _make_task("running-1")
    with runtime_state.task_state_lock:
        runtime_state.current_tasks["pending-1"] = {
            "task_id": "pending-1", "status": "pending", "message": "排队中",
        }
        runtime_state.current_tasks["done-1"] = {
            "task_id": "done-1", "status": "completed", "message": "完成",
        }

    payload = task_api_routes.get_overview_revision()
    assert set(payload) == {"revision", "active_tasks"}
    assert payload["revision"] == get_data_revision()
    assert payload["active_tasks"] == 2, "只统计 pending/running/paused/stopping"