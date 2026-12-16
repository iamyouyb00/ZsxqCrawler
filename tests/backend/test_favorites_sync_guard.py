# -*- coding: utf-8 -*-
"""平台收藏同步不能把「完整多条」硬覆盖成「限流回包的 1 条」。"""

import pytest

from backend.zsxq_database import PLATFORM_FAVORITE_SHRINK_MIN, ZSXQDatabase


@pytest.fixture()
def db(tmp_path):
    return ZSXQDatabase(str(tmp_path / "topics.db"))


def _items(ids):
    return [
        {
            "topic_id": tid,
            "group_id": 123,
            "favor_time": "2026-11-2%dT10:00:00.000+0800" % (i % 9),
        }
        for i, tid in enumerate(ids)
    ]


def test_incomplete_fetch_keeps_cached_rows(db):
    """翻页被风控打断（complete=False）时只增量写入，不删旧条目。"""
    db.replace_platform_favorites(_items([1, 2, 3, 4, 5, 6]))
    result = db.replace_platform_favorites(_items([7]), complete=False)

    assert result["written"] == 1
    assert result["completed"] is False
    assert db.get_platform_favorite_ids() == {1, 2, 3, 4, 5, 6, 7}


def test_shrink_guard_keeps_rows_when_platform_returns_one(db):
    """平台 succeeded=true 却只回 1 条时，不得把 6 条清成 1 条。"""
    db.replace_platform_favorites(_items([11, 12, 13, 14, 15, 16]))
    result = db.replace_platform_favorites(_items([11]), complete=True)

    assert result["guarded"] is True
    assert result["removed"] == 0
    assert db.get_platform_favorite_ids() == {11, 12, 13, 14, 15, 16}


def test_small_cache_still_replaces(db):
    """缓存本来就少（< 阈值）时，完整同步照常覆盖，取消收藏能反映出来。"""
    assert PLATFORM_FAVORITE_SHRINK_MIN >= 3
    db.replace_platform_favorites(_items([21, 22]))
    result = db.replace_platform_favorites(_items([21]), complete=True)

    assert result["guarded"] is False
    assert db.get_platform_favorite_ids() == {21}


def test_empty_complete_clears_cache(db):
    """平台确实清空收藏（空页收敛）时，缓存也要清空。"""
    db.replace_platform_favorites(_items([31, 32, 33, 34, 35, 36]))
    result = db.replace_platform_favorites([], complete=True)

    assert result["removed"] == 6
    assert db.get_platform_favorite_ids() == set()


def test_result_shape(db):
    result = db.replace_platform_favorites(_items([41]), complete=True)
    assert set(result) == {"written", "removed", "completed", "guarded"}
    assert result["written"] == 1
    assert result["completed"] is True