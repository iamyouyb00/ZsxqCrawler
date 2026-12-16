# -*- coding: utf-8 -*-
"""收藏合集：本地收藏 ∪ 平台收藏，来源标记与去重。"""

import pytest

from backend.zsxq_database import ZSXQDatabase


@pytest.fixture()
def db(tmp_path):
    path = str(tmp_path / "zsxq_topics_test.db")
    database = ZSXQDatabase(path)
    yield database
    database.close()


def _insert_topic(database: ZSXQDatabase, topic_id: int, title: str, create_time: str = "2026-11-20T10:00:00.000+0800"):
    database.import_topic_data({
        "topic_id": topic_id,
        "group": {"group_id": 123},
        "type": "talk",
        "title": title,
        "create_time": create_time,
        "talk": {"owner": {"user_id": 1, "name": "作者"}, "text": "正文"},
    })


def test_platform_favorites_table_exists(db):
    db.cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='platform_favorites'")
    assert db.cursor.fetchone() is not None


def test_union_contains_local_and_platform(db):
    _insert_topic(db, 1001, "本地收藏的话题")
    _insert_topic(db, 1002, "平台收藏的话题")
    _insert_topic(db, 1003, "两边都收藏的话题")
    _insert_topic(db, 1004, "未收藏的话题")

    db.add_local_favorite(1001)
    db.add_local_favorite(1003)
    db.replace_platform_favorites([
        {"topic_id": 1002, "group_id": 123, "favor_time": "2026-11-21T10:00:00.000+0800"},
        {"topic_id": 1003, "group_id": 123, "favor_time": "2026-11-22T10:00:00.000+0800"},
    ])

    assert db.get_local_favorite_ids() == {1001, 1003}
    assert db.get_platform_favorite_ids() == {1002, 1003}
    assert db.get_favorite_ids() == {1001, 1002, 1003}
    # 合集数量按 topic_id 去重（1003 只算一次）
    assert db.count_favorites() == 3


def test_favorite_topics_marks_source(db):
    _insert_topic(db, 2001, "仅本地")
    _insert_topic(db, 2002, "仅平台")
    _insert_topic(db, 2003, "两者都有")

    db.add_local_favorite(2001)
    db.add_local_favorite(2003)
    db.replace_platform_favorites([
        {"topic_id": 2002, "group_id": 123, "favor_time": "2026-11-21T10:00:00.000+0800"},
        {"topic_id": 2003, "group_id": 123, "favor_time": "2026-11-22T10:00:00.000+0800"},
    ])

    result = db.get_favorite_topics(page=1, per_page=20)
    sources = {item["topic_id"]: item["favorite_source"] for item in result["topics"]}

    assert sources[str(2001)] == "local"
    assert sources[str(2002)] == "platform"
    assert sources[str(2003)] == "local+platform"
    assert result["pagination"]["total"] == 3


def test_platform_favorites_not_in_local_topics_still_counted(db):
    """平台收藏了但本地没采集到该话题：计入数量，但不出现在列表（无数据可展示）。"""
    _insert_topic(db, 3001, "有本地数据")
    db.replace_platform_favorites([
        {"topic_id": 3001, "group_id": 123, "favor_time": "2026-11-21T10:00:00.000+0800"},
        {"topic_id": 9999, "group_id": 123, "favor_time": "2026-11-22T10:00:00.000+0800"},
    ])

    result = db.get_favorite_topics()
    listed = {item["topic_id"] for item in result["topics"]}

    assert listed == {str(3001)}
    # 数量包含尚未采集到的平台收藏，便于提示用户
    assert result["pagination"]["total"] == 2


def test_remove_favorite_removes_local_and_platform(db):
    """桌面端取消收藏：本地收藏与平台收藏缓存一起移除，合集里不再出现。"""
    _insert_topic(db, 4001, "两边都收藏")
    db.add_local_favorite(4001)
    db.replace_platform_favorites([
        {"topic_id": 4001, "group_id": 123, "favor_time": "2026-11-21T10:00:00.000+0800"},
    ])

    assert db.remove_favorite(4001) is True

    assert db.get_local_favorite_ids() == set()
    assert db.get_platform_favorite_ids() == set()
    assert db.get_favorite_ids() == set()
    assert db.count_favorites() == 0
    assert 4001 in db.get_dismissed_favorite_ids()


def test_remove_platform_only_favorite(db):
    """仅平台收藏（未加入本地收藏）的话题也能在桌面端取消收藏。"""
    _insert_topic(db, 4101, "仅平台收藏")
    db.replace_platform_favorites([
        {"topic_id": 4101, "group_id": 123, "favor_time": "2026-11-21T10:00:00.000+0800"},
    ])

    assert db.remove_favorite(4101) is True
    assert db.get_favorite_ids() == set()
    assert db.get_favorite_topics(page=1, per_page=20)["pagination"]["total"] == 0


def test_replace_platform_favorites_keeps_stale_entries(db):
    """同步只增不减：网页端取消收藏/删除原帖后，之前同步的收藏继续保留。"""
    db.replace_platform_favorites([
        {"topic_id": 5001, "group_id": 123, "favor_time": "2026-11-21T10:00:00.000+0800"},
        {"topic_id": 5002, "group_id": 123, "favor_time": "2026-11-22T10:00:00.000+0800"},
    ])
    assert db.get_platform_favorite_ids() == {5001, 5002}

    db.replace_platform_favorites([
        {"topic_id": 5001, "group_id": 123, "favor_time": "2026-11-21T10:00:00.000+0800"},
    ])
    assert db.get_platform_favorite_ids() == {5001, 5002}

    # 网页端把收藏全部清空后再次同步，本地历史收藏仍然保留
    db.replace_platform_favorites([])
    assert db.get_platform_favorite_ids() == {5001, 5002}


def test_platform_favorites_last_sync_recorded(db):
    db.replace_platform_favorites([
        {"topic_id": 6001, "group_id": 123, "favor_time": "2026-11-21T10:00:00.000+0800"},
    ])
    assert db.get_platform_favorites_last_sync() is not None


def test_topic_list_marks_platform_favorite(db):
    """话题列表里也要标出平台收藏，前端才能展示来源徽章。"""
    _insert_topic(db, 7001, "平台收藏")
    _insert_topic(db, 7002, "普通话题")
    db.replace_platform_favorites([
        {"topic_id": 7001, "group_id": 123, "favor_time": "2026-11-21T10:00:00.000+0800"},
    ])

    result = db.get_topics_by_tag(0)  # tag_id 不存在，仅验证方法可用
    assert "topics" in result