# -*- coding: utf-8 -*-
"""平台收藏同步只增不减：网页端删除/取消收藏后，本地已同步的收藏依然保留。

口径（2026-12-16 起）：
1. 同步网页收藏时只新增/刷新，不删除本地已有条目（翻页不完整、平台回包变少、
   平台清空收藏都一样不删）；
2. 之前从网页同步过的收藏，原帖/原收藏在网页端被删除后本地继续保留；
3. 桌面端可主动取消收藏：从本地收藏 ∪ 平台收藏中移除并写黑名单，后续同步不会加回；
4. 再次手动收藏会清掉黑名单，允许同步重新纳入。
"""

import pytest

from backend.zsxq_database import ZSXQDatabase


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


def test_complete_sync_never_removes_old_entries(db):
    """平台只返回 1 条（哪怕判定为完整收敛）时，本地 6 条也不得减少。"""
    db.replace_platform_favorites(_items([11, 12, 13, 14, 15, 16]))
    result = db.replace_platform_favorites(_items([11]), complete=True)

    assert result["removed"] == 0
    assert result["guarded"] is False
    assert db.get_platform_favorite_ids() == {11, 12, 13, 14, 15, 16}


def test_small_cache_not_shrunk(db):
    """缓存本来就少时，同步也只增不减（网页端取消收藏不影响本地）。"""
    db.replace_platform_favorites(_items([21, 22]))
    result = db.replace_platform_favorites(_items([21]), complete=True)

    assert result["removed"] == 0
    assert db.get_platform_favorite_ids() == {21, 22}


def test_empty_complete_keeps_cache(db):
    """网页端收藏被清空（空页收敛）时，本地已同步的收藏继续保留。"""
    db.replace_platform_favorites(_items([31, 32, 33, 34, 35, 36]))
    result = db.replace_platform_favorites([], complete=True)

    assert result["removed"] == 0
    assert db.get_platform_favorite_ids() == {31, 32, 33, 34, 35, 36}


def test_result_shape(db):
    result = db.replace_platform_favorites(_items([41]), complete=True)
    assert set(result) == {"written", "removed", "completed", "guarded"}
    assert result["written"] == 1
    assert result["removed"] == 0
    assert result["completed"] is True


def test_dismissed_favorite_not_readded_on_sync(db):
    """桌面端取消收藏后，后续同步不会把该话题重新加回。"""
    db.replace_platform_favorites(_items([51, 52]))
    db.add_local_favorite(52)
    assert db.remove_favorite(51) is True
    assert db.remove_favorite(52) is True

    assert db.get_platform_favorite_ids() == set()
    assert db.get_local_favorite_ids() == set()
    assert db.get_dismissed_favorite_ids() == {51, 52}

    result = db.replace_platform_favorites(_items([51, 52, 53]), complete=True)
    assert result["written"] == 1
    assert db.get_platform_favorite_ids() == {53}


def test_add_local_favorite_clears_dismissal(db):
    """再次手动收藏会清掉黑名单，之后同步可以正常保留/写入该话题。"""
    db.replace_platform_favorites(_items([61]))
    db.remove_favorite(61)
    db.add_local_favorite(61)

    assert 61 not in db.get_dismissed_favorite_ids()
    db.replace_platform_favorites(_items([61]), complete=True)
    assert db.get_platform_favorite_ids() == {61}
    assert db.get_local_favorite_ids() == {61}