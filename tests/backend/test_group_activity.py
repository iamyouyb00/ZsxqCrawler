# -*- coding: utf-8 -*-
"""群活跃度看板回归。

锁住四件事：
1. 时间窗只统计窗口内的话题（窗口外的一条都不能混进来）；
2. 月度序列按窗口补洞、空月给 0，前端不用自己补；
3. 周几/小时分布与 create_time 一致（这是唯一需要解析时间的部分）；
4. 连续天数与核心作者口径正确，且读者名来自本地 `users` 表。
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from backend import group_routes
from backend.zsxq_database import ZSXQDatabase

GROUP_ID = 888


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.000+0800")


@pytest.fixture()
def activity_db(tmp_path, monkeypatch):
    path = str(tmp_path / "zsxq_topics_888.db")
    db = ZSXQDatabase(path)
    conn = db.conn
    today = datetime.now().replace(minute=0, second=0, microsecond=0)

    rows = [
        # 今天与昨天、前天：连续 3 天
        (1001, today.replace(hour=9)),
        (1002, today.replace(hour=9)),
        (1003, today - timedelta(days=1)),
        (1004, today - timedelta(days=2)),
        # 窗口外（400 天前），必须被排除
        (1005, today - timedelta(days=400)),
    ]
    for topic_id, moment in rows:
        conn.execute(
            "INSERT INTO topics(topic_id, group_id, type, title, create_time, digested, "
            "likes_count, comments_count) VALUES (?,?,?,?,?,?,?,?)",
            (topic_id, GROUP_ID, "talk", f"话题{topic_id}", _stamp(moment),
             1 if topic_id == 1001 else 0, 3, 2),
        )
        conn.execute(
            "INSERT INTO talks(topic_id, owner_user_id, text) VALUES (?,?,?)",
            (topic_id, 42 if topic_id != 1002 else 43, "正文"),
        )
    conn.execute("INSERT INTO users(user_id, name) VALUES (42, '主要作者')")
    conn.execute("INSERT INTO users(user_id, name) VALUES (43, '次要作者')")
    conn.commit()
    db.close()

    def _open(group_id: str, readonly: bool = False):
        return ZSXQDatabase(path, readonly=readonly)

    monkeypatch.setattr(group_routes, "_open_local_topics_db", _open)
    return path


def test_activity_window_excludes_old_topics(activity_db):
    data = group_routes.get_group_activity(GROUP_ID, 30)
    assert data["summary"]["topics"] == 4
    assert data["summary"]["active_days"] == 3
    # 400 天前那条不能出现在任何一天里
    assert sum(item["topics"] for item in data["by_month"]) == 4


def test_activity_month_series_is_contiguous(activity_db):
    for days in (7, 30, 365):
        data = group_routes.get_group_activity(GROUP_ID, days)
        months = [item["month"] for item in data["by_month"]]
        assert months == sorted(months), "月份必须升序"
        assert len(months) == len(set(months)), "月份不能重复"
        assert months[-1] == datetime.now().strftime("%Y-%m"), "最后一个月必须是当月"
        assert sum(item["topics"] for item in data["by_month"]) == data["summary"]["topics"]


def test_activity_weekday_and_hour_follow_create_time(activity_db):
    data = group_routes.get_group_activity(GROUP_ID, 30)
    assert sum(data["by_weekday"]) == data["summary"]["topics"]
    assert sum(data["by_hour"]) == data["summary"]["topics"]
    # 固定小时 9 的条数必须与插入数据一致；不能写死 2（运行时刻本身就是 9 点时，
    # 昨天/前天的两条也会落在 9 点，写死会在每天 9 点误报）
    expected_at_9 = 2 + (2 if datetime.now().hour == 9 else 0)
    assert data["by_hour"][9] == expected_at_9, "9 点话题数与 create_time 一致"


def test_activity_streak_and_authors(activity_db):
    data = group_routes.get_group_activity(GROUP_ID, 30)
    assert data["summary"]["longest_streak"] == 3
    assert data["summary"]["current_streak"] == 3
    authors = {item["name"]: item["topics"] for item in data["top_authors"]}
    assert authors["主要作者"] == 3
    assert authors["次要作者"] == 1
    assert data["summary"]["digest_ratio"] == pytest.approx(0.25)
    # (3+2)*4 帖 / 4 帖 = 5
    assert data["summary"]["interaction_per_topic"] == pytest.approx(5.0)