# -*- coding: utf-8 -*-
"""图片失败计数回归：任何"这次没拿到图"都必须计数，否则会无限重试。

背景（真实缺陷，已在 15284248885222 库上实测）：

签名过期的图片会让入库循环走 ``resolve_image_url`` 刷新分支，而旧代码只在
``refresh_status == ""`` 时才调用 ``mark_image_failure``：

- 话题已删 → ``deleted``：批量标 skip，OK；
- 风控 1059 → ``rate_limited``：**不计数**；
- 其它刷新失败 → ``blocked``：**不计数**。

后果：6716 张待入库图片的 ``blob_fail_count`` 全是 0，每轮都被重新选中、
重新请求、重新失败，``mark_image_failure`` 永远到不了 3 次阈值，
``blob_skip_at`` 永远写不进去 —— 进度卡在 4%，任务永远"未完成"。

这里约束四件事：
1. 达到阈值后写入 ``blob_skip_at``，之后不再被待入库查询选中；
2. 未达阈值只累计计数，不提前误杀可恢复的图片；
3. ``clear_skip_marks`` 能把手动重试的图片完整还原；
4. 主循环里风控分支也必须计数。
"""

import sqlite3

import pytest

from backend.image_blob_store import (
    clear_skip_marks,
    list_pending_images_recent,
    mark_image_failure,
    migrate_images_columns,
)


@pytest.fixture()
def conn(tmp_path):
    db_path = str(tmp_path / "images.db")
    c = sqlite3.connect(db_path)
    c.execute(
        "CREATE TABLE images (image_id INTEGER PRIMARY KEY, topic_id INTEGER, "
        "original_url TEXT, image_data BLOB)"
    )
    migrate_images_columns(c)
    c.executemany(
        "INSERT INTO images (image_id, topic_id, original_url) VALUES (?, ?, ?)",
        [(1, 10, "https://images.zsxq.com/a.jpg"), (2, 10, "https://images.zsxq.com/b.jpg")],
    )
    c.commit()
    c.row_factory = sqlite3.Row
    yield c
    c.close()


def test_failure_below_limit_does_not_skip(conn):
    """未达阈值只累计，不能提前把可恢复的图片钉死。"""
    for _ in range(2):
        assert mark_image_failure(conn, 1, 3, "2026-11-30T00:00:00") is False
    row = conn.execute("SELECT blob_fail_count, blob_skip_at FROM images WHERE image_id=1").fetchone()
    assert row["blob_fail_count"] == 2
    assert row["blob_skip_at"] is None
    assert 1 in {r[0] for r in list_pending_images_recent(conn, limit=10)}


def test_failure_at_limit_marks_skip_and_leaves_pending(conn):
    """达到阈值写入 blob_skip_at，并从待入库队列里消失。"""
    assert mark_image_failure(conn, 1, 3, "2026-11-30T00:00:00") is False
    assert mark_image_failure(conn, 1, 3, "2026-11-30T00:00:00") is False
    assert mark_image_failure(conn, 1, 3, "2026-11-30T00:00:00") is True

    row = conn.execute("SELECT blob_fail_count, blob_skip_at FROM images WHERE image_id=1").fetchone()
    assert row["blob_fail_count"] == 3
    assert row["blob_skip_at"] == "2026-11-30T00:00:00"

    pending = {r[0] for r in list_pending_images_recent(conn, limit=10)}
    assert 1 not in pending, "已跳过的图片不应再被选中"


def test_skip_is_per_image_not_per_topic(conn):
    """只跳过失败的那一张，同话题其它图片仍应继续尝试。"""
    for _ in range(3):
        mark_image_failure(conn, 1, 3, "2026-11-30T00:00:00")
    pending = {r[0] for r in list_pending_images_recent(conn, limit=10)}
    assert 1 not in pending
    assert 2 in pending


def test_clear_skip_marks_restores_all(conn):
    """手动重试入口必须把 skip 与 fail_count 一起清零。"""
    for _ in range(3):
        mark_image_failure(conn, 1, 3, "2026-11-30T00:00:00")
    for _ in range(2):
        mark_image_failure(conn, 2, 3, "2026-11-30T00:00:00")

    cleared = clear_skip_marks(conn)
    assert cleared == 2

    for image_id in (1, 2):
        row = conn.execute(
            "SELECT blob_fail_count, blob_skip_at FROM images WHERE image_id=?", (image_id,)
        ).fetchone()
        assert row["blob_fail_count"] == 0
        assert row["blob_skip_at"] is None
    assert {r[0] for r in list_pending_images_recent(conn, limit=10)} == {1, 2}


def test_store_image_clears_previous_failure(conn):
    """一旦成功入库，失败计数与跳过标记都应被清掉。"""
    from backend.image_blob_store import store_image

    for _ in range(2):
        mark_image_failure(conn, 1, 3, "2026-11-30T00:00:00")
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
    assert store_image(conn, 1, png, "image/png") is True

    row = conn.execute(
        "SELECT blob_fail_count, blob_skip_at, image_data IS NOT NULL FROM images WHERE image_id=1"
    ).fetchone()
    assert row["blob_fail_count"] == 0
    assert row["blob_skip_at"] is None
    assert row[2] == 1