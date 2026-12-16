# -*- coding: utf-8 -*-
"""任务日志内存窗口与任务回收的回归测试。"""

import asyncio
import importlib
import os
from datetime import datetime, timedelta

import pytest
from starlette.requests import Request

# 任务日志级别的实现已搬到 task_runtime（第七刀 1/3），用例直接打实现模块。
import backend.task_runtime as task_runtime  # noqa: E402
import backend.runtime_state as runtime_state  # noqa: E402
import backend.task_api_routes as task_api_routes  # noqa: E402  # 日志流/历史清空的实现已搬到 task_api_routes（第十四刀）


@pytest.fixture(scope="module")
def backend_main(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("task_log_window")
    old_data = os.environ.get("ZSXQ_DATA_DIR")
    old_logs = os.environ.get("ZSXQ_LOG_DIR")
    os.environ["ZSXQ_DATA_DIR"] = str(data_dir)
    os.environ["ZSXQ_LOG_DIR"] = str(data_dir / "logs")
    try:
        module = importlib.import_module("backend.main")
        # 裁剪与回收的实现都在 task_runtime，窗口上限必须同时打在实现模块上才真正生效；
        # module 侧保留同名值供断言读取（口径与实现一致）。
        runtime = importlib.import_module("backend.task_runtime")
        runtime.TASK_LOG_MEMORY_LIMIT = 5
        module.TASK_LOG_MEMORY_LIMIT = 5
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


def _reset(module, task_id):
    with module.task_state_lock:
        module.current_tasks.pop(task_id, None)
        # 日志窗口 / 偏移 / 序号的唯一真值在 runtime_state（main 只剩别名）
        runtime_state.task_logs.pop(task_id, None)
        runtime_state.task_log_offsets.pop(task_id, None)
        runtime_state.task_log_sequences.pop(task_id, None)


def test_memory_window_keeps_tail_and_tracks_offset(backend_main):
    task_id = "window-test"
    try:
        for index in range(12):
            backend_main.add_task_log(task_id, f"line-{index}")
        with backend_main.task_state_lock:
            logs, offset = task_runtime._log_absolute_range(task_id)
        assert len(logs) <= backend_main.TASK_LOG_MEMORY_LIMIT
        assert offset == 12 - len(logs)
        # 最后一条仍在窗口内，最老的已被裁剪
        assert logs[-1].endswith("line-11")
        assert not any("line-0]" in item for item in logs)
        # 绝对序号仍等于累计写入条数
        assert runtime_state.task_log_sequences[task_id] == 12
    finally:
        _reset(backend_main, task_id)


def test_stream_uses_absolute_sequence_after_trimming(backend_main, monkeypatch):
    monkeypatch.setattr(task_runtime, "log_task_event", lambda *args, **kwargs: None)
    task_id = "stream-window-test"
    try:
        for index in range(12):
            backend_main.add_task_log(task_id, f"line-{index}")
        with backend_main.task_state_lock:
            backend_main.current_tasks[task_id] = {"status": "completed", "message": "done"}

        request = Request(
            {"type": "http", "method": "GET", "path": "/", "headers": [(b"last-event-id", b"0")]}
        )

        async def consume():
            response = await task_api_routes.stream_task_logs(task_id, request)
            return "".join([chunk async for chunk in response.body_iterator])

        body = asyncio.run(consume())
        # 只推送内存窗口内的日志，事件 ID 使用绝对序号（不重复、不回到 1）
        assert "line-0]" not in body
        assert "line-11" in body
        assert "id: 12" in body
    finally:
        _reset(backend_main, task_id)


def test_expired_task_states_are_retired(backend_main, monkeypatch):
    import backend.task_runtime as task_runtime

    monkeypatch.setattr(task_runtime, "log_task_event", lambda *args, **kwargs: None)
    # 回收逻辑在 task_runtime 里实现，patch 目标必须指向实现所在模块（打 main 会打空）。
    monkeypatch.setattr(task_runtime, "MAX_RETAINED_FINISHED_TASKS", 3)
    created = []
    try:
        for index in range(6):
            task_id = f"retire-{index}"
            created.append(task_id)
            with backend_main.task_state_lock:
                backend_main.current_tasks[task_id] = {
                    "task_id": task_id,
                    "status": "completed",
                    "message": "done",
                    "created_at": datetime(2026, 1, 1) + timedelta(minutes=index),
                    "updated_at": datetime(2026, 1, 1) + timedelta(minutes=index),
                }
            backend_main.update_task(task_id, "completed", "done")
            backend_main.update_task(f"retire-{index}", "completed", "done")
        retained = [item for item in created if item in backend_main.current_tasks]
        assert len(retained) <= 3
        # 最新创建的任务一定保留
        assert created[-1] in retained
    finally:
        for task_id in created:
            _reset(backend_main, task_id)


def test_clear_history_drops_offsets(backend_main):
    task_id = "clear-offsets"
    try:
        for index in range(8):
            backend_main.add_task_log(task_id, f"x-{index}")
        task_api_routes.clear_task_log_history()
        assert task_id not in runtime_state.task_logs
        assert task_id not in runtime_state.task_log_offsets
        assert task_id not in runtime_state.task_log_sequences
    finally:
        _reset(backend_main, task_id)


def test_summary_zero_failures_is_info(backend_main):
    """汇总行里的「失败 0」是正常收尾，不应写入错误日志。"""
    assert task_runtime._infer_task_log_level("[topics] 已处理 50，入库 50，失败 0") == "INFO"
    assert task_runtime._infer_task_log_level("处理完成，错误 0") == "INFO"
    # 有实际失败数量时仍判错误
    assert task_runtime._infer_task_log_level("[topics] 已处理 50，入库 48，失败 2") == "ERROR"
    assert task_runtime._infer_task_log_level("处理完成，错误=3") == "ERROR"
    # 无计数的失败/错误字样不能被吞掉
    assert task_runtime._infer_task_log_level("[topics] 处理失败: timeout") == "ERROR"
    assert task_runtime._infer_task_log_level("❌ 写入失败") == "ERROR"
    assert task_runtime._infer_task_log_level("failed to fetch") == "ERROR"
    assert task_runtime._infer_task_log_level("[images] 重试 1/3") == "WARNING"
    assert task_runtime._infer_task_log_level("[topics] 已处理 50，入库 50") == "INFO"


def test_success_summary_dict_is_not_error(backend_main):
    """下载完成汇总里的 {'failed': 0} 是正常收尾，不能当成错误。"""
    assert (
        task_runtime._infer_task_log_level(
            "  └ 下载完成：{'total_files': 0, 'downloaded': 0, 'skipped': 0, 'failed': 0, 'errors': 0}"
        )
        == "INFO"
    )
    assert (
        task_runtime._infer_task_log_level(
            "  └ 下载完成：{'total_files': 5, 'downloaded': 2, 'skipped': 0, 'failed': 3}"
        )
        == "ERROR"
    )


def test_retry_progress_line_is_warning(backend_main):
    """1059 重试过程播报含「错误」二字，但它是节流过程，不能写成 ERROR。"""
    assert (
        task_runtime._infer_task_log_level(
            "  [采集]    ⚠️ 命中全局重试错误码 1059，等待2秒后重试 (第1/10次)"
        )
        == "WARNING"
    )
    assert (
        task_runtime._infer_task_log_level("  [采集]    ✅ 全局重试成功: 第2次尝试获取到 20 个话题")
        == "INFO"
    )
    # 带 ❌ 的真失败仍必须是 ERROR
    assert task_runtime._infer_task_log_level("❌ 重试 3 次仍失败") == "ERROR"


def test_no_new_topic_round_is_warning(backend_main):
    """「时间未推进…请检查」含「异常」，但没新帖是正常现象，只记 WARNING。"""
    assert (
        task_runtime._infer_task_log_level(
            "⚠️ 本次采集完成，但本地最新话题时间未推进（仍为 2026-12-14T15:31:10.525+0800）；"
            "可能未获取到新话题或时间戳异常，请检查。"
        )
        == "WARNING"
    )