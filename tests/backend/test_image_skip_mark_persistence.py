"""跳过标记必须真的落库：写库失败不能被当成"已跳过"。

背景（真实事故）
----------------
群 `15284248885222` 的一轮图片入库日志报「已处理 326，入库 2，跳过 324」，但库里只有
169 行 `blob_skip_at`。原因是 `mark_images_unrecoverable()` 把
「SQLite 写失败」和「本来就没有待标记的行」都返回 0，调用方照样 `skipped += 1`：

- 日志虚报跳过数；
- 那批「算了跳过但没标上」的图片仍留在待入库集合，下一轮会把已确认的死链再请求一遍，
  白耗请求配额、还会再次触发 1059 风控。

修法是把返回值改成三态：`>=0` 成功（值即行数）、`SKIP_MARK_FAILED(-1)` 写库失败。
本文件锁住这三态与连接调优，避免以后又被合回"一个 0 走天下"。
"""

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.image_blob_store import (  # noqa: E402
    SKIP_MARK_FAILED,
    mark_images_unrecoverable,
    tune_sqlite_conn,
)

SCHEMA = """
CREATE TABLE images (
    image_id INTEGER PRIMARY KEY,
    topic_id INTEGER,
    original_url TEXT,
    image_data BLOB,
    blob_skip_at TEXT,
    blob_fail_count INTEGER DEFAULT 0
)
"""


def _make_db(tmp_path) -> str:
    path = tmp_path / "zsxq_topics_test.db"
    conn = sqlite3.connect(str(path))
    conn.executescript(SCHEMA)
    conn.executemany(
        "INSERT INTO images (image_id, topic_id, original_url) VALUES (?, ?, ?)",
        [
            (1, 100, "https://images.zsxq.com/a.jpg"),
            (2, 100, "https://images.zsxq.com/b.jpg"),
            (3, 200, "https://images.zsxq.com/c.jpg"),
        ],
    )
    conn.commit()
    conn.close()
    return str(path)


def _marked_ids(path: str):
    conn = sqlite3.connect(path)
    try:
        return {
            r[0]
            for r in conn.execute("SELECT image_id FROM images WHERE blob_skip_at IS NOT NULL")
        }
    finally:
        conn.close()


def test_topic_mark_returns_row_count_and_persists(tmp_path):
    path = _make_db(tmp_path)
    conn = sqlite3.connect(path)
    try:
        marked = mark_images_unrecoverable(conn, "2026-12-02T08:34:14", topic_id=100)
    finally:
        conn.close()

    assert marked == 2, "话题级标记应返回受影响行数，而不是布尔值"
    assert _marked_ids(path) == {1, 2}


def test_zero_rows_is_success_not_failure(tmp_path):
    """没有可标记的行是正常情况，必须返回 0 而非 -1。

    注意：重复标记同一行会再返回 1（UPDATE 幂等，`WHERE` 只要求未入库），
    所以"0 行"要用不存在的 image_id 构造。
    """
    path = _make_db(tmp_path)
    conn = sqlite3.connect(path)
    try:
        first = mark_images_unrecoverable(conn, "2026-12-02T08:34:14", image_id=1)
        missing = mark_images_unrecoverable(conn, "2026-12-02T08:34:14", image_id=999)
    finally:
        conn.close()

    assert first == 1
    assert missing == 0
    assert missing != SKIP_MARK_FAILED


def test_locked_db_returns_sentinel_and_marks_nothing(tmp_path):
    """另一个连接持写锁时，标记必须报告失败（-1），且确实没有落库。"""
    path = _make_db(tmp_path)
    holder = sqlite3.connect(path)
    holder.execute("BEGIN IMMEDIATE")
    holder.execute("UPDATE images SET blob_fail_count = 0 WHERE image_id = 3")

    conn = sqlite3.connect(path, timeout=0.05)
    try:
        result = mark_images_unrecoverable(conn, "2026-12-02T08:34:14", topic_id=100)
    finally:
        conn.close()
        holder.rollback()
        holder.close()

    assert result == SKIP_MARK_FAILED, "写锁冲突必须返回失败哨兵，不能静默返回 0"
    assert _marked_ids(path) == set(), "失败的标记不能留下半成品"


def test_mark_succeeds_after_lock_released(tmp_path):
    """锁释放后重试能正常标记，说明失败不影响后续轮次。"""
    path = _make_db(tmp_path)
    holder = sqlite3.connect(path)
    holder.execute("BEGIN IMMEDIATE")
    holder.execute("UPDATE images SET blob_fail_count = 0 WHERE image_id = 3")

    conn = sqlite3.connect(path, timeout=0.05)
    try:
        first = mark_images_unrecoverable(conn, "2026-12-02T08:34:14", topic_id=100)
        holder.rollback()
        holder.close()
        holder = None
        second = mark_images_unrecoverable(conn, "2026-12-02T08:34:14", topic_id=100)
    finally:
        conn.close()
        if holder is not None:
            holder.close()

    assert first == SKIP_MARK_FAILED
    assert second == 2
    assert _marked_ids(path) == {1, 2}


def test_tune_sqlite_conn_sets_wal_and_busy_timeout(tmp_path):
    path = _make_db(tmp_path)
    conn = sqlite3.connect(path)
    try:
        tuned = tune_sqlite_conn(conn, busy_timeout_ms=1234)
        assert tuned is conn
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 1234
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    finally:
        conn.close()


def test_stored_image_is_never_marked(tmp_path):
    """已有 BLOB 的图片不进标记集合：避免把已入库的图重算成"跳过"。"""
    path = _make_db(tmp_path)
    conn = sqlite3.connect(path)
    try:
        conn.execute("UPDATE images SET image_data = ? WHERE image_id = 1", (b"\xff\xd8\xffx",))
        conn.commit()
        marked = mark_images_unrecoverable(conn, "2026-12-02T08:34:14", topic_id=100)
    finally:
        conn.close()

    assert marked == 1
    assert _marked_ids(path) == {2}


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
