#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""导入合并逻辑测试。"""

import os
import sqlite3
import tempfile
import unittest

from backend.import_merge import merge_file_db, merge_group, merge_topic_db


class ImportMergeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _create_topic_db(self, path, topics, comments):
        conn = sqlite3.connect(path)
        conn.executescript(
            """
            CREATE TABLE groups (group_id TEXT PRIMARY KEY, name TEXT, topics_count INTEGER DEFAULT 0);
            CREATE TABLE users (user_id TEXT PRIMARY KEY, name TEXT);
            CREATE TABLE topics (topic_id TEXT PRIMARY KEY, group_id TEXT, title TEXT);
            CREATE TABLE comments (comment_id TEXT PRIMARY KEY, topic_id TEXT, text TEXT);
            CREATE TABLE tags (tag_id TEXT PRIMARY KEY, group_id TEXT, name TEXT);
            """
        )
        conn.executemany(
            "INSERT INTO topics (topic_id, group_id, title) VALUES (?,?,?)", topics
        )
        conn.executemany(
            "INSERT INTO comments (comment_id, topic_id, text) VALUES (?,?,?)", comments
        )
        conn.commit()
        conn.close()

    def _create_file_db(self, path, files, relations):
        conn = sqlite3.connect(path)
        conn.executescript(
            """
            CREATE TABLE groups (group_id TEXT PRIMARY KEY, name TEXT);
            CREATE TABLE users (user_id TEXT PRIMARY KEY, name TEXT);
            CREATE TABLE topics (topic_id TEXT PRIMARY KEY, group_id TEXT, title TEXT);
            CREATE TABLE files (
                file_id TEXT PRIMARY KEY, file_name TEXT,
                download_status TEXT, local_path TEXT, download_time TEXT
            );
            CREATE TABLE file_topic_relations (
                id INTEGER PRIMARY KEY AUTOINCREMENT, file_id TEXT, topic_id TEXT
            );
            """
        )
        conn.executemany(
            "INSERT INTO files (file_id, file_name, download_status, local_path, download_time) "
            "VALUES (?,?,?,?,?)",
            files,
        )
        conn.executemany(
            "INSERT INTO file_topic_relations (file_id, topic_id) VALUES (?,?)", relations
        )
        conn.commit()
        conn.close()

    def test_merge_topic_db_inserts_missing_and_keeps_existing(self):
        src = os.path.join(self.root, "src_topics.db")
        dst = os.path.join(self.root, "dst_topics.db")
        self._create_topic_db(
            src,
            [("t1", "g1", "old-title-from-import"), ("t2", "g1", "new-topic")],
            [("c1", "t1", "old-comment"), ("c2", "t2", "new-comment")],
        )
        self._create_topic_db(
            dst,
            [("t1", "g1", "local-title")],
            [("c1", "t1", "local-comment")],
        )
        report = {}
        new_topic_ids = merge_topic_db(src, dst, "g1", report)

        self.assertEqual(new_topic_ids, {"t2"})
        conn = sqlite3.connect(dst)
        self.assertEqual(
            conn.execute("SELECT title FROM topics WHERE topic_id='t1'").fetchone()[0],
            "local-title",
        )
        self.assertEqual(
            conn.execute("SELECT title FROM topics WHERE topic_id='t2'").fetchone()[0],
            "new-topic",
        )
        self.assertEqual(
            conn.execute("SELECT text FROM comments WHERE comment_id='c1'").fetchone()[0],
            "local-comment",
        )
        self.assertEqual(
            conn.execute("SELECT text FROM comments WHERE comment_id='c2'").fetchone()[0],
            "new-comment",
        )
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM topics").fetchone()[0], 2)
        conn.close()

    def test_merge_file_db_preserves_local_download_state(self):
        src = os.path.join(self.root, "src_files.db")
        dst = os.path.join(self.root, "dst_files.db")
        self._create_file_db(
            src,
            [
                ("f1", "a.pdf", "pending", "/import/a.pdf", ""),
                ("f2", "b.pdf", "pending", "/import/b.pdf", ""),
            ],
            [("f1", "t1"), ("f2", "t2")],
        )
        self._create_file_db(
            dst,
            [("f1", "a.pdf", "completed", "/local/a.pdf", "2026-11-20")],
            [("f1", "t1")],
        )
        report = {}
        merge_file_db(src, dst, {"t2"}, report)

        conn = sqlite3.connect(dst)
        self.assertEqual(
            conn.execute(
                "SELECT download_status, local_path FROM files WHERE file_id='f1'"
            ).fetchone(),
            ("completed", "/local/a.pdf"),
        )
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM files").fetchone()[0], 2
        )
        relations = conn.execute(
            "SELECT file_id, topic_id FROM file_topic_relations ORDER BY file_id"
        ).fetchall()
        self.assertEqual(relations, [("f1", "t1"), ("f2", "t2")])
        conn.close()

    def test_merge_group_copies_missing_assets(self):
        gid = "123"
        src_group = os.path.join(self.root, "src", gid)
        dst_group = os.path.join(self.root, "dst", gid)
        os.makedirs(os.path.join(src_group, "downloads"))
        os.makedirs(os.path.join(dst_group, "downloads"))
        with open(os.path.join(src_group, "downloads", "new.pdf"), "wb") as fh:
            fh.write(b"new")
        with open(os.path.join(dst_group, "downloads", "exist.pdf"), "wb") as fh:
            fh.write(b"local")

        report = merge_group(src_group, dst_group, gid)
        self.assertEqual(report["assets"]["copied"], 1)
        self.assertEqual(report["assets"]["skipped_existing"], 0)
        self.assertTrue(os.path.exists(os.path.join(dst_group, "downloads", "new.pdf")))
        with open(os.path.join(dst_group, "downloads", "exist.pdf"), "rb") as fh:
            self.assertEqual(fh.read(), b"local")


if __name__ == "__main__":
    unittest.main()
