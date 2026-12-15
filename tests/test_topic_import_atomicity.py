# -*- coding: utf-8 -*-
"""话题入库原子性回归：单条话题写入失败时必须整体回滚，且如实计入 errors。

背景（真实缺陷，已实测复现）：

``import_topic_data`` 从前把整段写入包在 ``try/except Exception`` 里，出错就
``print`` 后 ``return False``，**既不回滚也不上报**；而调用方 ``store_batch_data``
完全不看返回值，照样把话题计为“新增/更新”。后果：

- 库里留下“有 topics 行、但没有正文/图片/评论”的半成品话题；
- 任务显示“采集完成、新增 N”，用户看到的数据却是空的；
- ``errors`` 恒为 0，监控无法发现。

这里约束四件事：
1. ``atomic=True`` 失败时整体回滚，不留下任何半成品行；
2. ``store_batch_data`` 把失败如实计入 ``errors``，不再虚报成功；
3. 成功话题的统计口径不受影响；
4. 默认 ``atomic=False`` 仍保持“尽量写入”的旧语义，供单话题补采用。
"""

from unittest.mock import patch

import pytest

from backend.zsxq_database import ZSXQDatabase
from backend.zsxq_interactive_crawler import ZSXQInteractiveCrawler


def _topic(topic_id: int, title: str = "话题") -> dict:
    return {
        "topic_id": topic_id,
        "type": "talk",
        "create_time": "2026-01-01T00:00:00.000+0800",
        "title": title,
        "group": {"group_id": 999, "name": "测试群"},
        "talk": {
            "owner": {"user_id": 1, "name": "作者"},
            "text": "正文内容",
            "images": [{"image_id": 9001, "original": {"url": "https://images.zsxq.com/a.jpg"}}],
        },
        "show_comments": [
            {"comment_id": 8001, "text": "评论", "owner": {"user_id": 2, "name": "评论者"}, "images": []}
        ],
    }


@pytest.fixture()
def db(tmp_path):
    database = ZSXQDatabase(str(tmp_path / "topics.db"))
    yield database
    database.close()


def _counts(database):
    cur = database.conn
    return {
        t: cur.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0]
        for t in ("topics", "talks", "comments", "images")
    }


def test_atomic_import_success_writes_everything(db):
    assert db.import_topic_data(_topic(111), atomic=True) is True
    db.conn.commit()
    assert _counts(db) == {"topics": 1, "talks": 1, "comments": 1, "images": 1}


def test_atomic_import_failure_rolls_back_completely(db):
    """写入中途失败时不能留下“有话题没正文”的半成品。"""
    db.import_topic_data(_topic(111), atomic=True)
    db.conn.commit()
    before = _counts(db)

    with patch.object(ZSXQDatabase, "_upsert_talk", side_effect=RuntimeError("模拟字段解析失败")):
        ok = db.import_topic_data(_topic(222, "会失败的话题"), atomic=True)
    db.conn.commit()

    assert ok is False
    assert _counts(db) == before, "失败话题必须整体回滚"
    assert db.conn.execute(
        "SELECT 1 FROM topics WHERE topic_id=222"
    ).fetchone() is None, "不应残留 topics 行"


def test_store_batch_counts_failure_as_error(db, tmp_path):
    """失败话题计入 errors，且不能被算作新增/更新。"""
    crawler = ZSXQInteractiveCrawler("fake-cookie", "999", str(tmp_path / "topics.db"), lambda m: None)
    crawler.db = db

    with patch.object(ZSXQDatabase, "_upsert_talk", side_effect=RuntimeError("模拟失败")):
        stats = crawler.store_batch_data({"succeeded": True, "resp_data": {"topics": [_topic(222)]}})

    assert stats["errors"] == 1
    assert stats["new_topics"] == 0
    assert stats["updated_topics"] == 0


def test_store_batch_success_not_affected(db, tmp_path):
    crawler = ZSXQInteractiveCrawler("fake-cookie", "999", str(tmp_path / "topics.db"), lambda m: None)
    crawler.db = db
    stats = crawler.store_batch_data({"succeeded": True, "resp_data": {"topics": [_topic(333)]}})
    assert stats["errors"] == 0
    assert stats["new_topics"] == 1


def test_non_atomic_import_keeps_lenient_semantics(db):
    """默认（单话题补采）仍允许部分写入，不因一步失败丢掉整条话题。"""
    assert db.import_topic_data(_topic(444), atomic=False) is True
    db.conn.commit()
    assert db.conn.execute("SELECT COUNT(*) FROM topics WHERE topic_id=444").fetchone()[0] == 1


def test_store_batch_counts_platform_refusal_as_error(db, tmp_path):
    """平台返回未成功（1059/401/拦截页）不能再静默返回「新增 0」。"""
    logs = []
    crawler = ZSXQInteractiveCrawler("fake-cookie", "999", str(tmp_path / "topics.db"), logs.append)
    crawler.db = db

    stats = crawler.store_batch_data({"succeeded": False, "code": 1059, "error": "请求过于频繁"})

    assert stats["errors"] == 1, "平台拒绝必须计入 errors，否则任务会显示完成却没入库"
    assert stats["new_topics"] == 0
    assert any("1059" in line for line in logs), "日志里要能看到平台返回的业务码"


def test_empty_page_is_not_an_error(db, tmp_path):
    """空页只是「没有更多」，不能算失败，否则翻页结束会被误报成错误。"""
    crawler = ZSXQInteractiveCrawler("fake-cookie", "999", str(tmp_path / "topics.db"), lambda m: None)
    crawler.db = db

    stats = crawler.store_batch_data({"succeeded": True, "resp_data": {"topics": []}})

    assert stats["errors"] == 0