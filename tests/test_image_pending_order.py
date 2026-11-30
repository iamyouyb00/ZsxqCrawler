#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""图片入库待处理列表排序测试：新话题优先，游标不重不漏。"""

import sqlite3
import unittest

from backend.image_blob_store import list_pending_images_recent, migrate_images_columns


def _make_conn(topics=True):
    conn = sqlite3.connect(":memory:")
    if topics:
        conn.execute("CREATE TABLE topics (topic_id TEXT PRIMARY KEY, create_time TEXT)")
    conn.execute(
        "CREATE TABLE images (image_id INTEGER PRIMARY KEY, topic_id TEXT, original_url TEXT)"
    )
    migrate_images_columns(conn)
    return conn


def _add(conn, image_id, topic_id, url="https://example.com/a.png", create_time=None, skipped=False):
    conn.execute(
        "INSERT INTO images (image_id, topic_id, original_url, blob_skip_at) VALUES (?, ?, ?, ?)",
        (image_id, topic_id, url, "2026-11-01T00:00:00" if skipped else None),
    )
    if create_time is not None:
        conn.execute(
            "INSERT OR REPLACE INTO topics (topic_id, create_time) VALUES (?, ?)",
            (topic_id, create_time),
        )


class PendingImagesRecentTest(unittest.TestCase):
    def test_newest_topic_first_regardless_of_image_id(self):
        conn = _make_conn()
        _add(conn, 900, "t-old", create_time="2021-05-01T10:00:00.000+0800")
        _add(conn, 100, "t-new", create_time="2026-11-28T14:57:00.000+0800")
        rows = list_pending_images_recent(conn, limit=10)
        self.assertEqual([row[0] for row in rows], [100, 900])
        self.assertEqual(rows[0][2], "t-new")
        conn.close()

    def test_cursor_iterates_all_without_duplicates(self):
        conn = _make_conn()
        # 同一话题多张图 + 不同话题交错，按 image_id 会打乱时间序
        _add(conn, 10, "t-a", create_time="2026-11-20T10:00:00.000+0800")
        _add(conn, 20, "t-a", create_time="2026-11-20T10:00:00.000+0800")
        _add(conn, 5, "t-b", create_time="2026-11-25T10:00:00.000+0800")
        _add(conn, 99, "t-c", create_time="2026-11-10T10:00:00.000+0800")

        seen = []
        after_create_time = ""
        after_image_id = 0
        while True:
            rows = list_pending_images_recent(
                conn,
                limit=2,
                after_create_time=after_create_time,
                after_image_id=after_image_id,
            )
            if not rows:
                break
            for image_id, _url, _topic_id, create_time in rows:
                seen.append(image_id)
                after_create_time = create_time
                after_image_id = image_id

        self.assertEqual(sorted(seen), [5, 10, 20, 99])
        self.assertEqual(len(seen), len(set(seen)))
        times = [row[3] for row in list_pending_images_recent(conn, limit=10)]
        self.assertEqual(times, sorted(times, reverse=True))
        self.assertEqual(seen[0], 5)
        conn.close()

    def test_skipped_and_stored_images_excluded(self):
        conn = _make_conn()
        _add(conn, 1, "t-a", create_time="2026-11-20T10:00:00.000+0800")
        _add(conn, 2, "t-a", create_time="2026-11-20T10:00:00.000+0800", skipped=True)
        _add(conn, 3, "t-a", url="", create_time="2026-11-20T10:00:00.000+0800")
        conn.execute("UPDATE images SET image_data = X'00' WHERE image_id = 1")
        self.assertEqual(list_pending_images_recent(conn, limit=10), [])
        conn.close()

    def test_topic_filter_only_returns_requested_topic(self):
        conn = _make_conn()
        _add(conn, 1, "11", create_time="2026-11-20T10:00:00.000+0800")
        _add(conn, 2, "22", create_time="2026-11-21T10:00:00.000+0800")
        rows = list_pending_images_recent(conn, limit=10, topic_id=11)
        self.assertEqual([row[0] for row in rows], [1])
        self.assertEqual(rows[0][2], "11")
        conn.close()

    def test_fallback_without_topics_table(self):
        conn = _make_conn(topics=False)
        _add(conn, 7, "t-a")
        _add(conn, 42, "t-b")
        rows = list_pending_images_recent(conn, limit=10)
        self.assertEqual([row[0] for row in rows], [42, 7])
        # 无时间列时按 image_id 倒序推进，游标同样不重不漏
        rows = list_pending_images_recent(conn, limit=1, after_image_id=42)
        self.assertEqual([row[0] for row in rows], [7])
        conn.close()


if __name__ == "__main__":
    unittest.main()
