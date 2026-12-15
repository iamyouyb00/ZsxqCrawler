# -*- coding: utf-8 -*-
"""账号级 1059 冷却、退避曲线与「部分入库失败必须可见」的回归。

背景：1059 是账号级风控，此前只有图片回填内部有熔断，采集/下载/收藏/页面探测
互不知情；同时 ``complete_crawl_task`` 无条件标记 completed，导致「采集完成但
有话题整体回滚」在界面上完全看不出来。这里锁住四件事：

1. ``rate_limit_guard`` 的冷却档位递增、成功衰减、用户动作不过冷却；
2. 冷却等待可被停止标志打断（否则「停止任务」会失效）；
3. ``retry_wait_seconds`` 单调不减且单次不超过 30 秒；
4. 采集任务带 ``errors`` 时消息里必须出现「条未入库」，页面出网缓存按 TTL 生效。
"""

import time
from unittest.mock import patch

from backend import rate_limit_guard
from backend.zsxq_retry import retry_wait_seconds


def _reset_guard():
    rate_limit_guard.reset()


def test_cooldown_steps_increase_and_cap():
    _reset_guard()
    applied = [rate_limit_guard.mark_1059("test") for _ in range(6)]
    assert applied == [60.0, 120.0, 300.0, 600.0, 600.0, 600.0]
    assert rate_limit_guard.should_defer() is True
    _reset_guard()


def test_success_decay_lowers_strike():
    _reset_guard()
    rate_limit_guard.mark_1059("a")
    rate_limit_guard.mark_1059("b")
    assert rate_limit_guard.state()["strikes"] == 2
    for _ in range(rate_limit_guard.SUCCESS_DECAY_STREAK):
        rate_limit_guard.mark_success()
    assert rate_limit_guard.state()["strikes"] == 1
    _reset_guard()


def test_should_defer_never_blocks_user_action():
    _reset_guard()
    rate_limit_guard.mark_1059("test")
    assert rate_limit_guard.should_defer() is True
    assert rate_limit_guard.should_defer(via_user=True) is False
    _reset_guard()


def test_sleep_until_ready_interrupts_on_stop():
    """冷却中的等待必须能被「停止」打断，不能睡满 10 分钟。"""
    _reset_guard()
    rate_limit_guard.mark_1059("test")
    started = time.monotonic()
    stopped = rate_limit_guard.sleep_until_ready(should_stop=lambda: True)
    assert stopped is False
    assert time.monotonic() - started < 2.0
    _reset_guard()


def test_cooling_state_reports_remaining():
    _reset_guard()
    rate_limit_guard.mark_1059("topic_detail")
    state = rate_limit_guard.state()
    assert state["cooling"] is True
    assert state["remaining_seconds"] > 0
    assert state["last_source"] == "topic_detail"
    _reset_guard()


def test_retry_wait_seconds_monotonic_and_capped():
    waits = [retry_wait_seconds(i) for i in range(12)]
    assert waits == sorted(waits), "退避曲线必须单调不减"
    assert max(waits) <= 30, "单次退避不超过 30 秒，否则停止按钮会长时间失效"
    assert waits[-1] >= 20, "10 次重试的累计等待要比原来（最多 10 秒）明显更长"


def test_complete_crawl_task_surfaces_partial_failure():
    """errors > 0 时任务消息必须写明「条未入库」，并标记 partial。"""
    from backend import main as backend_main
    from backend import task_runtime

    captured = {}

    def fake_update(task_id, status, message, result=None):
        captured.update({"status": status, "message": message, "result": result or {}})

    # complete_crawl_task 已搬到 task_runtime，它内部调用的是本模块全局，
    # 所以 patch 目标必须是 task_runtime（打 main 只改别名、不影响内部调用）。
    with patch.object(task_runtime, "check_topic_time_progress", return_value=None), patch.object(
        task_runtime, "update_task", side_effect=fake_update
    ):
        backend_main.complete_crawl_task("t-partial", "1", "增量爬取完成", {"errors": 3, "new_topics": 5})

    assert captured["status"] == "completed"
    assert "3 条未入库" in captured["message"]
    assert captured["result"].get("partial") is True


def test_page_outbound_cache_respects_ttl():
    # 页面出网缓存实现落在 crawl_helpers（main 只在启动时导入别名，第十三刀后 ruff 已清掉）
    from backend import crawl_helpers

    crawl_helpers.clear_page_outbound_cache()
    crawl_helpers._page_cache_put("group_info", "123", {"name": "A"})
    assert crawl_helpers._page_cache_get("group_info", "123", 60) == {"name": "A"}
    assert crawl_helpers._page_cache_get("group_info", "123", 0) is None
    crawl_helpers.clear_page_outbound_cache()