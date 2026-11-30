#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""待入库部分索引测试：幂等建立、被 count/列表查询命中、旧库降级。

索引只服务于 ``image_data IS NULL AND URL 非空 AND blob_skip_at IS NULL``
这一条件；一旦 WHERE 与查询写法漂移，SQLite 会退回全表扫，性能收益归零。
"""

import sqlite3
import unittest

from backend.image_blob_store import (
    _pending_index_name,
    _pending_url_expression,
    ensure_image_indexes,
    has_column,
    list_pending_images_recent,
    migrate_images_columns,
)


def _make_conn(with_blob_columns=True):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE topics (topic_id TEXT PRIMARY KEY, create_time TEXT)")
    conn.execute(
        "CREATE TABLE images (image_id INTEGER PRIMARY KEY, topic_id TEXT, "
        "original_url TEXT, large_url TEXT, thumbnail_url TEXT)"
    )
    if with_blob_columns:
        migrate_images_columns(conn)
    return conn


def _index_names(conn):
    return {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
    }


def _query_plan(conn, sql, params=()):
    # 第 4 列是 EXPLAIN QUERY PLAN 的 detail，含 "USING INDEX xxx"
    return [row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + sql, params)]


def _seed(conn, count, skipped_ratio=0.25, stored_ratio=0.1):
    """灌入足够多的行，让计划器有理由选择索引（小表会直接全表扫）。"""
    rows = []
    for i in range(1, count + 1):
        bucket = i % 100
        skipped = "2026-11-01T00:00:00" if bucket < skipped_ratio * 100 else None
        rows.append((i, f"t-{i % 50}", f"https://example.com/{i}.png", skipped))
    conn.executemany(
        "INSERT INTO images (image_id, topic_id, original_url, blob_skip_at) "
        "VALUES (?, ?, ?, ?)",
        rows,
    )
    stored = [i for i in range(1, count + 1) if i % int(1 / stored_ratio) == 0]
    conn.executemany(
        "UPDATE images SET image_data = X'00' WHERE image_id = ?",
        [(i,) for i in stored],
    )
    # topics 必须有数据：LEFT JOIN 到空表时计划器会直接全表扫，测不到索引
    conn.executemany(
        "INSERT OR IGNORE INTO topics (topic_id, create_time) VALUES (?, ?)",
        [(f"t-{k}", f"2026-11-{k % 28 + 1:02d}T10:00:00") for k in range(50)],
    )
    conn.commit()


def _count_pending_sql(conn):
    """与 backend/main.py 的 _count_pending_images 同口径的统计 SQL。"""
    url_expr = _pending_url_expression(conn, "images", alias="i")
    where = ["i.image_data IS NULL", f"({url_expr}) IS NOT NULL", f"({url_expr}) != ''"]
    if has_column(conn, "images", "blob_skip_at"):
        where.append("i.blob_skip_at IS NULL")
    return f"SELECT COUNT(*) FROM images i WHERE {' AND '.join(where)}"


def _expected_pending(count, skipped_ratio=0.25, stored_ratio=0.1):
    """按 _seed 的规则用纯 Python 算期望待入库数（不复用被测 SQL）。"""
    step = int(1 / stored_ratio)
    pending = 0
    for i in range(1, count + 1):
        if i % 100 < skipped_ratio * 100:
            continue
        if i % step == 0:
            continue
        pending += 1
    return pending


class PendingIndexTest(unittest.TestCase):
    def test_migration_creates_pending_index_once(self):
        conn = _make_conn()
        name = _pending_index_name("images")
        self.assertIn(name, _index_names(conn))
        # 幂等：再调一次不重复建，也不报错
        self.assertFalse(ensure_image_indexes(conn, "images"))
        self.assertEqual(sum(1 for n in _index_names(conn) if n == name), 1)
        # 二次迁移同样不应重建
        migrate_images_columns(conn)
        self.assertFalse(ensure_image_indexes(conn, "images"))
        conn.close()

    def test_count_query_uses_partial_index(self):
        conn = _make_conn()
        _seed(conn, 2000)
        plan = _query_plan(conn, _count_pending_sql(conn))
        self.assertTrue(
            any(_pending_index_name("images") in line for line in plan),
            f"统计未命中待入库索引: {plan}",
        )
        conn.close()

    def test_pending_list_uses_partial_index(self):
        conn = _make_conn()
        _seed(conn, 2000)
        url_expr = _pending_url_expression(conn, "images", alias="i")
        # 与 list_pending_images_recent 的实际 SQL 同形（按话题时间倒序）。
        # 注意不能改写成 ORDER BY i.image_id DESC：image_id 就是 rowid，
        # 计划器会直接反向扫主表，那条路径本来就最快，测不到索引。
        sql = (
            "SELECT i.image_id, COALESCE(t.create_time, '') FROM images i "
            "LEFT JOIN topics t ON t.topic_id = i.topic_id "
            f"WHERE i.image_data IS NULL AND ({url_expr}) IS NOT NULL "
            f"AND ({url_expr}) != '' AND i.blob_skip_at IS NULL "
            "ORDER BY COALESCE(t.create_time, '') DESC, i.image_id DESC LIMIT 50"
        )
        plan = _query_plan(conn, sql)
        self.assertTrue(
            any(_pending_index_name("images") in line for line in plan),
            f"待入库列表未命中待入库索引: {plan}",
        )
        # 索引不改变结果口径：仍按新话题优先返回待入库图片
        rows = list_pending_images_recent(conn, limit=10)
        self.assertEqual(len(rows), 10)
        self.assertEqual(len({row[0] for row in rows}), 10)
        self.assertEqual(
            conn.execute(_count_pending_sql(conn)).fetchone()[0],
            _expected_pending(2000),
        )
        conn.close()

    def test_index_skipped_when_blob_columns_absent(self):
        conn = _make_conn(with_blob_columns=False)
        self.assertNotIn(_pending_index_name("images"), _index_names(conn))
        # 旧库缺 blob_skip_at：不建索引，但绝不抛错阻断启动
        self.assertFalse(ensure_image_indexes(conn, "images"))
        conn.close()

    def test_index_key_columns_fall_back_without_topic_id(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE images (image_id INTEGER PRIMARY KEY, original_url TEXT)")
        migrate_images_columns(conn)
        sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name=?", (_pending_index_name("images"),)
        ).fetchone()[0]
        self.assertNotIn("topic_id", sql)
        self.assertIn("image_id DESC", sql)
        self.assertIn("image_data IS NULL", sql)
        conn.close()

    def test_index_name_follows_table(self):
        conn = _make_conn()
        conn.execute(
            "CREATE TABLE images_archive (image_id INTEGER PRIMARY KEY, topic_id TEXT, "
            "original_url TEXT, image_data BLOB, blob_skip_at TEXT)"
        )
        self.assertTrue(ensure_image_indexes(conn, "images_archive"))
        self.assertIn(_pending_index_name("images_archive"), _index_names(conn))
        self.assertIn(
            "idx_images_archive_pending", _pending_index_name("images_archive")
        )
        # 三库同构：索引名按表名区分，不冲突
        self.assertNotEqual(
            _pending_index_name("images"), _pending_index_name("images_archive")
        )
        conn.close()


if __name__ == "__main__":
    unittest.main()