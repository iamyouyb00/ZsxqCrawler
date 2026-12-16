# -*- coding: utf-8 -*-
"""临时故障（1059 风控）不得把可恢复的图片永久判死。

背景（真实缺陷，已在 15284248885222 复现）：

图片入库主循环对「签名过期 → 刷新话题详情」这条路径，只让
``refresh_status == ""`` 的失败计入 ``mark_image_failure``。补上计数后
测试发现：**1059（平台临时风控）也会累计到阈值并写入 blob_skip_at**，
于是本来完全可下载的图片被永久跳过：

    第 1 次 1059 → fail=1 skip=None
    第 2 次 1059 → fail=2 skip=None
    第 3 次 1059 → fail=3 skip=<时间>   ← 可恢复的图被判死

风控会自己恢复，所以「永久跳过」只能由**内容级**不可恢复（话题已删 1007、
作者被拉黑 1011、详情里没有这张图）触发，不能由临时故障触发。

这里约束：
1. ``mark_skip=False`` 只累计计数、永不写 blob_skip_at；
2. 临时故障后图片仍在待入库队列里，风控恢复后还能继续尝试；
3. 一旦真正下载成功，失败计数被清零，不把历史 1059 算进阈值；
4. 内容级不可恢复仍走 ``mark_images_unrecoverable``，立即永久跳过。
"""

import sqlite3

import pytest

from backend.image_blob_store import (
    list_pending_images_recent,
    mark_image_failure,
    mark_images_unrecoverable,
    migrate_images_columns,
    store_image,
)


@pytest.fixture()
def conn(tmp_path):
    c = sqlite3.connect(str(tmp_path / "images.db"))
    c.execute(
        "CREATE TABLE images (image_id INTEGER PRIMARY KEY, topic_id INTEGER, "
        "original_url TEXT, image_data BLOB)"
    )
    migrate_images_columns(c)
    c.execute(
        "INSERT INTO images (image_id, topic_id, original_url) "
        "VALUES (1, 10, 'https://images.zsxq.com/a.jpg')"
    )
    c.commit()
    c.row_factory = sqlite3.Row
    yield c
    c.close()


def _state(conn, image_id=1):
    row = conn.execute(
        "SELECT blob_fail_count, blob_skip_at FROM images WHERE image_id=?", (image_id,)
    ).fetchone()
    return row["blob_fail_count"], row["blob_skip_at"]


def _is_pending(conn, image_id=1):
    return image_id in {r[0] for r in list_pending_images_recent(conn, limit=20)}


def test_transient_failure_never_skips_even_at_threshold(conn):
    """连续 3 次 1059 也不能写 blob_skip_at。"""
    for i in range(1, 4):
        assert mark_image_failure(
            conn, 1, 3, "2026-11-30T00:00:00", mark_skip=False
        ) is False, "第 %d 次临时故障不应标记跳过" % i

    fail_count, skipped = _state(conn)
    assert fail_count == 3, "计数仍应累计（用于观测）"
    assert skipped is None, "临时故障绝不能写 blob_skip_at"
    assert _is_pending(conn), "风控恢复后这张图必须仍可继续尝试"


def test_transient_failure_beyond_threshold_still_not_skipped(conn):
    """超过阈值也只涨计数，永久跳过必须由内容级判定触发。"""
    for _ in range(10):
        assert mark_image_failure(
            conn, 1, 3, "2026-11-30T00:00:00", mark_skip=False
        ) is False
    fail_count, skipped = _state(conn)
    assert fail_count == 10
    assert skipped is None
    assert _is_pending(conn)


def test_success_after_transient_failures_resets_counter(conn):
    """风控恢复后下载成功，历史 1059 不能把计数留到下一轮。"""
    for _ in range(5):
        mark_image_failure(conn, 1, 3, "2026-11-30T00:00:00", mark_skip=False)
    assert _state(conn)[0] == 5

    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
    assert store_image(conn, 1, png, "image/png") is True

    fail_count, skipped = _state(conn)
    assert fail_count == 0
    assert skipped is None


def test_content_level_gone_still_marks_immediately(conn):
    """话题已删/图片不存在属永久不可恢复，仍应立即跳过。"""
    marked = mark_images_unrecoverable(conn, "2026-11-30T00:00:00", topic_id=10)
    assert marked == 1
    assert not _is_pending(conn), "不可恢复的图不应再排队重试"


def test_permanent_failure_path_still_skips_at_limit(conn):
    """可重试的内容级失败（默认 mark_skip=True）到阈值仍要跳过，避免无限重试。"""
    assert mark_image_failure(conn, 1, 3, "2026-11-30T00:00:00") is False
    assert mark_image_failure(conn, 1, 3, "2026-11-30T00:00:00") is False
    assert mark_image_failure(conn, 1, 3, "2026-11-30T00:00:00") is True
    assert _state(conn)[1] is not None
    assert not _is_pending(conn)