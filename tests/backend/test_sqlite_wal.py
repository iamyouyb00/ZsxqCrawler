#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SQLite 连接调优测试：WAL 模式让图片入库批量写不再阻塞读请求。"""

import os
import sqlite3
from tests.tmp_utils import temporary_directory
import unittest

from backend.image_blob_store import migrate_images_columns, tune_sqlite_conn
from backend.zsxq_columns_database import ZSXQColumnsDatabase
from backend.zsxq_database import ZSXQDatabase
from backend.zsxq_file_database import ZSXQFileDatabase


class TuneSqliteConnTest(unittest.TestCase):
    def test_wal_mode_on_file_db(self):
        with temporary_directory() as tmp:
            path = os.path.join(tmp, "topics.db")
            conn = tune_sqlite_conn(sqlite3.connect(path))
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertGreaterEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
            conn.close()

    def test_memory_db_falls_back_without_error(self):
        conn = sqlite3.connect(":memory:")
        tune_sqlite_conn(conn)  # 内存库不支持 WAL，必须静默保持原状
        self.assertIn(conn.execute("PRAGMA journal_mode").fetchone()[0], ("memory", "wal"))
        conn.close()

    def test_migrate_enables_wal(self):
        with temporary_directory() as tmp:
            path = os.path.join(tmp, "t.db")
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE images (image_id INTEGER PRIMARY KEY, original_url TEXT)")
            migrate_images_columns(conn)
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            conn.close()

    def test_database_managers_use_wal(self):
        with temporary_directory() as tmp:
            topics = ZSXQDatabase(os.path.join(tmp, "a.db"))
            files = ZSXQFileDatabase(os.path.join(tmp, "b.db"))
            columns = ZSXQColumnsDatabase(os.path.join(tmp, "c.db"))
            try:
                for db in (topics, files, columns):
                    self.assertEqual(db.conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            finally:
                topics.close()
                files.close()
                columns.close()


if __name__ == "__main__":
    unittest.main()
