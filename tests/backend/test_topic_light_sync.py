#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""已入库话题轻量同步与图片永久跳过测试。"""

import os
from tests.tmp_utils import temporary_directory
import unittest
from datetime import datetime, timedelta, timezone

from backend.image_blob_store import (
    clear_skip_marks,
    list_pending_images_with_topic,
    mark_image_failure,
    migrate_images_columns,
)
from backend.zsxq_database import ZSXQDatabase

try:  # 爬虫依赖 loguru 等运行包，缺失时跳过批次级用例
    from backend.zsxq_interactive_crawler import ZSXQInteractiveCrawler
except ModuleNotFoundError:  # pragma: no cover - 精简环境
    ZSXQInteractiveCrawler = None  # type: ignore

TOPIC_ID = 123456789012345678
IMAGE_OLD = 111111111111
IMAGE_NEW = 222222222222


def _topic(text, likes, comments, images, create_time='2026-11-01T10:00:00.000+0800'):
    return {
        'topic_id': TOPIC_ID,
        'type': 'talk',
        'title': '',
        'create_time': create_time,
        'likes_count': likes,
        'comments_count': comments,
        'group': {'group_id': 999, 'name': '测试群'},
        'talk': {
            'owner': {'user_id': 1, 'name': '作者'},
            'text': text,
            'images': images,
        },
        'show_comments': [
            {
                'comment_id': 7001,
                'owner': {'user_id': 2, 'name': '读者'},
                'text': '内嵌评论',
                'create_time': '2026-11-01T11:00:00.000+0800',
            }
        ],
        'user_specific': {},
    }


def _image(image_id, url):
    return {
        'image_id': image_id,
        'type': 'jpeg',
        'thumbnail': {'url': url + '-thumb'},
        'large': {'url': url + '-large'},
        'original': {'url': url, 'size': 1000},
    }


class TopicLightSyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = temporary_directory()
        self.db = ZSXQDatabase(os.path.join(self.tmp.name, 'topics.db'))

    def tearDown(self):
        self.db.conn.close()
        self.tmp.cleanup()

    def test_existing_topic_keeps_body_and_syncs_stats_and_images(self):
        self.db.import_topic_data(
            _topic('旧正文', 5, 10, [_image(IMAGE_OLD, 'https://x/old.jpg?e=100')])
        )
        self.db.conn.commit()

        result = self.db.sync_existing_topic(
            _topic(
                '新正文',
                99,
                12,
                [
                    _image(IMAGE_OLD, 'https://x/old.jpg?e=999'),
                    _image(IMAGE_NEW, 'https://x/new.jpg?e=999'),
                ],
            )
        )
        self.db.conn.commit()

        self.assertTrue(result['found'])
        self.assertTrue(result['comments_grew'])
        self.assertEqual((result['comments_before'], result['comments_after']), (10, 12))

        self.db.cursor.execute('SELECT text FROM talks WHERE topic_id = ?', (TOPIC_ID,))
        self.assertEqual(self.db.cursor.fetchone()[0], '旧正文')

        # 轻量同步补齐统计字段（点赞数随同步更新），正文仍保留历史版本
        self.db.cursor.execute(
            'SELECT likes_count, comments_count FROM topics WHERE topic_id = ?', (TOPIC_ID,)
        )
        self.assertEqual(self.db.cursor.fetchone(), (99, 12))

        self.db.cursor.execute('SELECT original_url FROM images WHERE image_id = ?', (IMAGE_OLD,))
        self.assertTrue(self.db.cursor.fetchone()[0].endswith('e=999'))

        self.db.cursor.execute('SELECT COUNT(*) FROM images WHERE image_id = ?', (IMAGE_NEW,))
        self.assertEqual(self.db.cursor.fetchone()[0], 1)

    def test_sync_missing_topic_reports_not_found(self):
        result = self.db.sync_existing_topic(_topic('正文', 0, 0, []))
        self.assertFalse(result['found'])


class ImageSkipMarkTest(unittest.TestCase):
    def setUp(self):
        self.conn = __import__('sqlite3').connect(':memory:')
        self.conn.execute(
            'CREATE TABLE images (image_id INTEGER PRIMARY KEY, original_url TEXT, topic_id INTEGER)'
        )
        migrate_images_columns(self.conn)
        for image_id in (1, 2):
            self.conn.execute(
                'INSERT INTO images (image_id, original_url, topic_id) VALUES (?, ?, ?)',
                (image_id, 'https://x/%d.jpg' % image_id, TOPIC_ID),
            )
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def _pending(self):
        return [row[0] for row in list_pending_images_with_topic(self.conn, limit=10, skip_marked=True)]

    def test_failure_marks_skip_only_after_limit(self):
        self.assertEqual(self._pending(), [1, 2])
        self.assertFalse(mark_image_failure(self.conn, 1, 3, '2026-11-28T00:00:00'))
        self.assertFalse(mark_image_failure(self.conn, 1, 3, '2026-11-28T00:00:00'))
        self.assertEqual(self._pending(), [1, 2])
        self.assertTrue(mark_image_failure(self.conn, 1, 3, '2026-11-28T00:00:00'))
        self.assertEqual(self._pending(), [2])

    def test_clear_skip_marks_restores_pending(self):
        mark_image_failure(self.conn, 1, 1, '2026-11-28T00:00:00')
        self.assertEqual(self._pending(), [2])
        self.assertEqual(clear_skip_marks(self.conn), 1)
        self.assertEqual(self._pending(), [1, 2])


@unittest.skipIf(ZSXQInteractiveCrawler is None, '缺少 loguru 等运行依赖')
class LightSyncWindowTest(unittest.TestCase):
    """轻量同步窗口：只同步最近 N 天的话题，更早的完全跳过。"""

    def setUp(self):
        self.tmp = temporary_directory()
        self.crawler = ZSXQInteractiveCrawler(
            cookie='test-cookie',
            group_id='999',
            db_path=os.path.join(self.tmp.name, 'topics.db'),
            log_callback=lambda message: None,
        )

    def tearDown(self):
        self.crawler.db.conn.close()
        self.tmp.cleanup()

    @staticmethod
    def _create_time(days_ago):
        moment = datetime.now(timezone(timedelta(hours=8))) - timedelta(days=days_ago)
        return moment.strftime('%Y-%m-%dT%H:%M:%S.000+0800')

    def _payload(self, comments_count, days_ago):
        return {
            'succeeded': True,
            'resp_data': {
                'topics': [
                    _topic('正文', 1, comments_count, [], create_time=self._create_time(days_ago))
                ]
            },
        }

    def test_topic_inside_window_is_synced(self):
        self.crawler.store_batch_data(self._payload(3, 1))
        stats = self.crawler.store_batch_data(
            self._payload(4, 1), light_sync=True, light_sync_days=5
        )
        self.assertEqual(stats['skipped_topics'], 1)
        self.assertEqual(stats['stale_topics'], 0)

    def test_topic_outside_window_is_skipped(self):
        self.crawler.store_batch_data(self._payload(3, 30))
        stats = self.crawler.store_batch_data(
            self._payload(4, 30), light_sync=True, light_sync_days=5
        )
        self.assertEqual(stats['stale_topics'], 1)
        self.assertEqual(stats['skipped_topics'], 0)

        self.crawler.db.cursor.execute(
            'SELECT comments_count FROM topics WHERE topic_id = ?', (TOPIC_ID,)
        )
        self.assertEqual(self.crawler.db.cursor.fetchone()[0], 3)


if __name__ == '__main__':
    unittest.main()
