# -*- coding: utf-8 -*-
"""启动补跑错过的时段：应用在窗口之外启动时，当天错过的时段应补一次。"""

import asyncio
from datetime import datetime, timedelta

import pytest

from backend import schedule_manager
from backend.schedule_manager import ScheduleManager, ScheduleSettings, TimeWindow


@pytest.fixture()
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ZSXQ_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(schedule_manager, "get_data_dir", lambda: str(tmp_path))
    return tmp_path


def _settings(windows, *, catch_up=True, runs_per_window=1):
    return ScheduleSettings(
        enabled=True,
        windows=[TimeWindow(start=s, end=e) for s, e in windows],
        group_ids=["15284248885222"],
        catch_up_missed_windows=catch_up,
        runs_per_window=runs_per_window,
    )


def _manager(fired, settings, *, now):
    """构造一个把“当前时间”固定住的调度器，触发器只记录调用。"""
    manager = ScheduleManager(trigger=lambda s, key, session_key="": fired.append(key) or "")
    manager._settings = settings
    # 关掉随机等待，让常规调度逻辑可预测
    manager._random_delay = lambda: timedelta(0)
    return manager


def _run(manager, monkeypatch, now):
    """在固定时间点跑一次评估。"""
    real_datetime = schedule_manager.datetime

    class _Frozen(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(schedule_manager, "datetime", _Frozen)
    asyncio.run(manager._evaluate_once())


def _freeze(monkeypatch, now):
    """把模块内 datetime 固定住（构造调度器时也要冻结，否则时段键会被跨天裁剪）。"""
    real_datetime = schedule_manager.datetime

    class _Frozen(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(schedule_manager, "datetime", _Frozen)


def test_missed_window_is_caught_up_when_app_starts_late(data_dir, monkeypatch):
    """21:02 启动、窗口是 08:00-09:00 与 15:00-17:00：应补跑当天错过的全部时段。"""
    fired = []
    settings = _settings([("08:00", "09:00"), ("15:00", "17:00")])
    manager = _manager(fired, settings, now=None)
    now = datetime(2026, 11, 29, 21, 2)

    _run(manager, monkeypatch, now)

    # 每次评估只补一个时段，避免并发抢群锁
    assert len(fired) == 1
    assert fired[0] in ("08:00-09:00", "15:00-17:00")

    # 状态里记录了补跑结果，便于前端提示与排障
    assert manager.status().catch_up_windows


def test_catch_up_runs_once_per_process(data_dir, monkeypatch):
    """补跑只做一次，不应每 20 秒评估都重复触发。"""
    fired = []
    settings = _settings([("08:00", "09:00")])
    manager = _manager(fired, settings, now=None)
    now = datetime(2026, 11, 29, 21, 2)

    _run(manager, monkeypatch, now)
    first = len(fired)
    _run(manager, monkeypatch, now)
    _run(manager, monkeypatch, now)

    assert len(fired) == first, "补跑重复触发"


def test_no_catch_up_inside_active_window(data_dir, monkeypatch):
    """正处于窗口内时不触发补跑，交给常规调度按间隔执行。"""
    fired = []
    settings = _settings([("08:00", "23:00")])
    manager = _manager(fired, settings, now=None)
    now = datetime(2026, 11, 29, 21, 2)

    _run(manager, monkeypatch, now)

    assert fired == []


def test_catch_up_can_be_disabled(data_dir, monkeypatch):
    fired = []
    settings = _settings([("08:00", "09:00")], catch_up=False)
    manager = _manager(fired, settings, now=None)

    _run(manager, monkeypatch, datetime(2026, 11, 29, 21, 2))

    assert fired == []
    assert manager.status().catch_up_windows == []


def test_skipped_session_is_not_caught_up(data_dir, monkeypatch):
    """用户手动停掉的时段实例，补跑时必须跳过。"""
    fired = []
    settings = _settings([("08:00", "09:00")])
    manager = _manager(fired, settings, now=None)
    now = datetime(2026, 11, 29, 21, 2)

    manager._skipped_sessions.add("08:00-09:00@2026-11-29")
    _run(manager, monkeypatch, now)

    assert fired == []


def test_midnight_spanning_window_counts_as_missed(data_dir, monkeypatch):
    """跨午夜时段（22:00-06:00）在 21:00 尚未开始，不算错过。"""
    fired = []
    settings = _settings([("22:00", "06:00")])
    manager = _manager(fired, settings, now=None)

    _run(manager, monkeypatch, datetime(2026, 11, 29, 21, 0))

    assert fired == []


def test_missed_sessions_ordering_is_by_end_time(data_dir):
    """多个错过的时段按结束时间升序补跑，先错过的先补。"""
    settings = _settings([("15:00", "17:00"), ("08:00", "09:00")])
    manager = ScheduleManager(trigger=lambda s, key: "")
    manager._settings = settings

    missed = manager._missed_sessions(settings, datetime(2026, 11, 29, 21, 2))

    labels = [entry[0].start for entry in missed]
    assert labels == ["08:00", "15:00"]


def test_catch_up_flag_is_persisted_in_toml(data_dir):
    """新开关必须出现在 schedule.toml 中，否则用户无法确认是否生效。"""
    settings = _settings([("08:00", "09:00")], catch_up=False)
    schedule_manager.save_schedule_settings(settings)

    content = (data_dir / "schedule.toml").read_text(encoding="utf-8")
    assert "catch_up_missed_windows = false" in content

    loaded = schedule_manager.load_schedule_settings()
    assert loaded.catch_up_missed_windows is False

def test_catch_up_not_repeated_after_restart(data_dir, monkeypatch):
    """补跑过的时段实例必须落盘：重启后不能再补一次。

    回归的是实测故障：3 分钟内重启两次，同一个 08:00-09:00 被补采两次，
    每次都打一组平台请求，附带两次 1059。
    """
    settings = _settings([("08:00", "09:00")])
    now = datetime(2026, 11, 29, 21, 2)
    _freeze(monkeypatch, now)

    fired = []
    manager = ScheduleManager(trigger=lambda s, key, session_key="": fired.append(key) or "")
    manager._settings = settings
    manager._random_delay = lambda: timedelta(0)
    asyncio.run(manager._evaluate_once())
    assert fired == ["08:00-09:00"]

    # 模拟进程重启：重新构造调度器，历史从磁盘读回
    restarted = []
    manager2 = ScheduleManager(trigger=lambda s, key, session_key="": restarted.append(key) or "")
    manager2._settings = settings
    manager2._random_delay = lambda: timedelta(0)
    asyncio.run(manager2._evaluate_once())

    assert restarted == [], "重启后又重复补跑了已执行的时段"
    history = schedule_manager.load_run_history()
    assert "08:00-09:00@2026-11-29" in (history.get("fired_sessions") or [])


def test_fired_session_keys_are_pruned_by_date(data_dir):
    """时段实例键只保留今天/昨天/明天，日期与无法解析的旧键都要被裁掉。"""
    kept = schedule_manager.prune_session_keys(
        {
            "08:00-09:00@2026-11-29",
            "08:00-09:00@2026-11-28",
            "08:00-09:00@2026-11-20",
            "bad-key-without-date",
        },
        datetime(2026, 11, 29, 21, 2),
    )
    assert kept == {"08:00-09:00@2026-11-29", "08:00-09:00@2026-11-28"}


def test_window_ended_while_busy_is_caught_up_after_task_finishes(data_dir, monkeypatch):
    """窗口内一直被活跃任务占用、到点结束也没跑成：任务释放后应继续补跑，而不是等重启。"""
    calls = []
    state = {"busy": True}

    def trigger(settings, key, session_key=""):
        calls.append(key)
        return "已有活跃任务（task_2_1796190421）" if state["busy"] else ""

    settings = _settings([("15:00", "17:00")])
    manager = ScheduleManager(trigger=trigger)
    manager._settings = settings
    manager._random_delay = lambda: timedelta(0)

    # 17:02 时段已结束，启动补跑被占用
    _run(manager, monkeypatch, datetime(2026, 11, 29, 17, 2))
    assert calls == ["15:00-17:00"]
    assert manager.status().catch_up_pending is True

    # 重试间隔内不重复触发
    _run(manager, monkeypatch, datetime(2026, 11, 29, 17, 2, 20))
    assert len(calls) == 1

    # 任务结束，过了补跑重试间隔后自动补上
    state["busy"] = False
    _run(manager, monkeypatch, datetime(2026, 11, 29, 17, 8))
    assert calls[-1] == "15:00-17:00"
    assert manager.status().catch_up_windows
