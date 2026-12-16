#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""图片 URL 兜底与历史数据补齐回归测试。"""

import os
import sqlite3
from tests.tmp_utils import temporary_directory
import unittest

from backend.image_blob_store import (
    IMAGE_BLOB_SCHEMA_VERSION,
    backfill_missing_original_urls,
    list_pending_images,
    list_pending_images_recent,
    list_pending_images_with_topic,
    migrate_images_columns,
    preferred_image_url,
)
from backend.zsxq_columns_database import ZSXQColumnsDatabase
from backend.zsxq_database import ZSXQDatabase
from backend.zsxq_file_database import ZSXQFileDatabase


def _image_data(image_id, original_url="", large_url="", thumbnail_url=""):
    return {
        "image_id": image_id,
        "type": "jpeg",
        "original": {"url": original_url},
        "large": {"url": large_url},
        "thumbnail": {"url": thumbnail_url},
    }


class PreferredImageUrlTest(unittest.TestCase):
    def test_priority_and_blank_values(self):
        self.assertEqual(
            preferred_image_url(
                _image_data(1, "https://x/original", "https://x/large", "https://x/thumb")
            ),
            "https://x/original",
        )
        self.assertEqual(
            preferred_image_url(_image_data(1, "  ", "https://x/large", "https://x/thumb")),
            "https://x/large",
        )
        self.assertEqual(
            preferred_image_url(_image_data(1, "", "", "https://x/thumb")),
            "https://x/thumb",
        )
        self.assertEqual(preferred_image_url({"image_id": 1}), "")
        self.assertEqual(preferred_image_url(None), "")


class MissingUrlMigrationTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.execute(
            "CREATE TABLE images (image_id INTEGER PRIMARY KEY, original_url TEXT, "
            "large_url TEXT, thumbnail_url TEXT)"
        )

    def tearDown(self):
        self.conn.close()

    def test_backfill_is_idempotent_and_preserves_existing_original(self):
        self.conn.executemany(
            "INSERT INTO images VALUES (?, ?, ?, ?)",
            [
                (1, "", "https://x/large", "https://x/thumb"),
                (2, None, "", "https://x/thumb"),
                (3, "https://x/original", "https://x/large", ""),
            ],
        )
        self.conn.commit()

        self.assertEqual(backfill_missing_original_urls(self.conn), 2)
        self.assertEqual(backfill_missing_original_urls(self.conn), 0)
        rows = self.conn.execute(
            "SELECT original_url FROM images ORDER BY image_id"
        ).fetchall()
        self.assertEqual(
            rows,
            [
                ("https://x/large",),
                ("https://x/thumb",),
                ("https://x/original",),
            ],
        )

    def test_migrate_backfills_only_on_schema_version_change(self):
        self.conn.executemany(
            "INSERT INTO images VALUES (?, ?, ?, ?)",
            [(1, "", "https://x/large", "https://x/thumb")],
        )
        self.conn.commit()

        self.assertGreater(migrate_images_columns(self.conn), 0)
        self.assertEqual(
            self.conn.execute("PRAGMA user_version").fetchone()[0],
            IMAGE_BLOB_SCHEMA_VERSION,
        )
        self.assertEqual(
            self.conn.execute("SELECT original_url FROM images WHERE image_id=1").fetchone()[0],
            "https://x/large",
        )

        # 模拟版本未变后新增的历史脏数据：普通启动不应再次全表补齐。
        self.conn.execute("UPDATE images SET original_url='' WHERE image_id=1")
        self.conn.commit()
        self.assertEqual(migrate_images_columns(self.conn), 0)
        self.assertEqual(
            self.conn.execute("SELECT original_url FROM images WHERE image_id=1").fetchone()[0],
            "",
        )

    def test_failed_backfill_does_not_advance_schema_version(self):
        self.conn.executemany(
            "INSERT INTO images VALUES (?, ?, ?, ?)",
            [(1, None, "https://x/large", "")],
        )
        self.conn.execute(
            "CREATE TRIGGER fail_url_backfill BEFORE UPDATE OF original_url ON images "
            "BEGIN SELECT RAISE(ABORT, 'forced backfill failure'); END"
        )
        self.conn.commit()

        migrate_images_columns(self.conn)
        self.assertEqual(self.conn.execute("PRAGMA user_version").fetchone()[0], 0)

        self.conn.execute("DROP TRIGGER fail_url_backfill")
        self.conn.commit()
        migrate_images_columns(self.conn)
        self.assertEqual(
            self.conn.execute("PRAGMA user_version").fetchone()[0],
            IMAGE_BLOB_SCHEMA_VERSION,
        )
        self.assertEqual(
            self.conn.execute("SELECT original_url FROM images WHERE image_id=1").fetchone()[0],
            "https://x/large",
        )


class PendingUrlFallbackTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.execute("CREATE TABLE topics (topic_id TEXT PRIMARY KEY, create_time TEXT)")
        self.conn.execute(
            "CREATE TABLE images (image_id INTEGER PRIMARY KEY, topic_id TEXT, "
            "original_url TEXT, large_url TEXT, thumbnail_url TEXT, image_data BLOB, "
            "blob_skip_at TEXT)"
        )
        self.conn.executemany(
            "INSERT INTO images VALUES (?, ?, ?, ?, ?, NULL, NULL)",
            [
                (1, "t1", "", "https://x/large", ""),
                (2, "t1", None, "", "https://x/thumb"),
                (3, "t2", "", "", ""),
            ],
        )
        self.conn.execute(
            "INSERT INTO topics VALUES (?, ?)", ("t1", "2026-11-17T20:48:10.061+0800")
        )
        self.conn.execute(
            "INSERT INTO topics VALUES (?, ?)", ("t2", "2026-11-18T20:48:10.061+0800")
        )
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def test_all_pending_queries_use_fallback_urls(self):
        self.assertEqual(
            list_pending_images_recent(self.conn, limit=10),
            [
                (2, "https://x/thumb", "t1", "2026-11-17T20:48:10.061+0800"),
                (1, "https://x/large", "t1", "2026-11-17T20:48:10.061+0800"),
            ],
        )
        self.assertEqual(
            list_pending_images(self.conn, limit=10),
            [(1, "https://x/large"), (2, "https://x/thumb")],
        )
        self.assertEqual(
            list_pending_images_with_topic(self.conn, limit=10),
            [(1, "https://x/large", "t1"), (2, "https://x/thumb", "t1")],
        )


class DatabaseImportFallbackTest(unittest.TestCase):
    def test_topics_files_and_columns_store_fallback_url(self):
        with temporary_directory() as tmp:
            databases = [
                ZSXQDatabase(os.path.join(tmp, "topics.db")),
                ZSXQFileDatabase(os.path.join(tmp, "files.db")),
                ZSXQColumnsDatabase(os.path.join(tmp, "columns.db")),
            ]
            try:
                image = _image_data(1, large_url="https://x/large")
                databases[0]._upsert_image(10, image)
                databases[1].insert_images(10, [image])
                databases[2]._insert_image(10, image)
                for database in databases:
                    database.conn.commit()
                    row = database.cursor.execute(
                        "SELECT original_url FROM images WHERE image_id=1"
                    ).fetchone()
                    self.assertEqual(row[0], "https://x/large")
            finally:
                for database in databases:
                    database.conn.close()


if __name__ == "__main__":
    unittest.main()
