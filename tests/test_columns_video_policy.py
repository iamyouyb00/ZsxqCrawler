# -*- coding: utf-8 -*-
"""视频不再入库的回归测试。

产品决定（v1.0.0）：视频不下载、不写入 ``videos`` 表，只保留封面文件缓存。
这里锁两件事：

1. ``insert_topic_detail`` 遇到 talk.video 时不写 ``videos``；
2. 同一篇里的普通图片仍正常入库（封面/图片链路不受影响）。
"""

import sqlite3


def test_insert_topic_detail_does_not_persist_video(tmp_path):
    from backend.zsxq_columns_database import ZSXQColumnsDatabase

    db = ZSXQColumnsDatabase(str(tmp_path / "zsxq_columns_test.db"))
    try:
        topic = {
            "topic_id": 111,
            "type": "talk",
            "create_time": "2026-12-01T10:00:00.000+0800",
            "talk": {
                "text": "带视频的文章",
                "video": {
                    "video_id": 9,
                    "size": 1024,
                    "duration": 30,
                    "cover": {"url": "https://images.zsxq.com/cover.jpg", "width": 100, "height": 50},
                },
                "images": [
                    {
                        "image_id": 7,
                        "thumbnail": {"url": "https://images.zsxq.com/t.jpg"},
                        "large": {"url": "https://images.zsxq.com/l.jpg"},
                        "original": {"url": "https://images.zsxq.com/o.jpg"},
                    }
                ],
            },
        }

        assert db.insert_topic_detail(1, topic, raw_json="{}") == 111
        assert db.cursor.execute("SELECT COUNT(*) FROM videos").fetchone()[0] == 0
        assert db.cursor.execute("SELECT COUNT(*) FROM images").fetchone()[0] == 1
        # 详情本身仍要落库，视频只是不进 videos 表
        assert db.cursor.execute("SELECT COUNT(*) FROM topic_details").fetchone()[0] == 1
    finally:
        db.close()


def test_insert_video_helper_is_noop(tmp_path):
    from backend.zsxq_columns_database import ZSXQColumnsDatabase

    db = ZSXQColumnsDatabase(str(tmp_path / "zsxq_columns_test.db"))
    try:
        db._insert_video(111, {"video_id": 9, "size": 1024, "duration": 30, "cover": {"url": "https://x/y.jpg"}})
        db.conn.commit()
        assert db.cursor.execute("SELECT COUNT(*) FROM videos").fetchone()[0] == 0
    finally:
        db.close()


def test_videos_table_still_readable_for_legacy_rows(tmp_path):
    """旧库里已有的 videos 行不影响读取；新写入不再增加。"""
    from backend.zsxq_columns_database import ZSXQColumnsDatabase

    path = str(tmp_path / "zsxq_columns_test.db")
    db = ZSXQColumnsDatabase(path)
    db.close()

    legacy = sqlite3.connect(path)
    legacy.execute(
        "INSERT INTO videos (video_id, topic_id, size, duration, cover_url) VALUES (?, ?, ?, ?, ?)",
        (9, 111, 1024, 30, "https://images.zsxq.com/c.jpg"),
    )
    legacy.commit()
    legacy.close()

    db = ZSXQColumnsDatabase(path)
    try:
        assert len(db.get_topic_videos(111)) == 1
        db._insert_video(111, {"video_id": 10, "size": 1, "duration": 1, "cover": {"url": "https://x/y.jpg"}})
        db.conn.commit()
        assert db.cursor.execute("SELECT COUNT(*) FROM videos").fetchone()[0] == 1
    finally:
        db.close()
