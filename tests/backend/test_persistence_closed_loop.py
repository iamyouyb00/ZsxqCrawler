#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「爬取后必须落库」闭环回归：评论待办、轻量同步字段、嵌套回复、文章正文。"""

import os
import tempfile
import unittest

from tests.tmp_utils import temporary_directory

from backend.zsxq_database import ZSXQDatabase

try:  # 爬虫依赖 loguru 等运行包，缺失时跳过批次级用例
    from backend.zsxq_interactive_crawler import ZSXQInteractiveCrawler
except ModuleNotFoundError:  # pragma: no cover - 精简环境
    ZSXQInteractiveCrawler = None  # type: ignore

TOPIC_ID = 987654321098765432


def _topic(**overrides):
    data = {
        'topic_id': TOPIC_ID,
        'type': 'talk',
        'title': '标题',
        'create_time': '2026-12-15T10:00:00.000+0800',
        'likes_count': 1,
        'comments_count': 0,
        'reading_count': 3,
        'readers_count': 2,
        'digested': False,
        'sticky': False,
        'group': {'group_id': 999, 'name': '测试群'},
        'talk': {'owner': {'user_id': 1, 'name': '作者'}, 'text': '正文', 'images': []},
        'show_comments': [],
        'tags': [],
        'user_specific': {},
    }
    data.update(overrides)
    return data


class CommentPendingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = temporary_directory()
        self.db = ZSXQDatabase(os.path.join(self.tmp.name, 'topics.db'))

    def tearDown(self):
        self.db.conn.close()
        self.tmp.cleanup()

    def test_mark_clear_and_attempts(self):
        self.assertIsNone(self.db.get_comment_fetch_pending(TOPIC_ID))
        self.db.mark_comment_fetch_pending(TOPIC_ID, 50)
        self.db.conn.commit()
        self.assertEqual(self.db.get_comment_fetch_pending(TOPIC_ID), 50)
        self.db.mark_comment_fetch_pending(TOPIC_ID, 60)
        self.db.cursor.execute(
            'SELECT attempts, target_count FROM comment_fetch_pending WHERE topic_id = ?',
            (TOPIC_ID,),
        )
        self.assertEqual(self.db.cursor.fetchone(), (2, 60))
        self.db.clear_comment_fetch_pending(TOPIC_ID)
        self.assertIsNone(self.db.get_comment_fetch_pending(TOPIC_ID))

    def test_light_sync_updates_stats_flags_title_and_tags(self):
        self.db.import_topic_data(_topic(), atomic=True)
        self.db.conn.commit()

        payload = _topic(
            title='新标题',
            likes_count=88,
            comments_count=5,
            reading_count=777,
            readers_count=66,
            digested=True,
            sticky=True,
            talk={
                'owner': {'user_id': 1, 'name': '作者'},
                'text': '新正文 <e type="hashtag" hid="1" title="%E6%A0%87%E7%AD%BEA" />',
                'images': [],
            },
        )
        result = self.db.sync_existing_topic(payload)
        self.db.conn.commit()
        self.assertTrue(result['found'])

        self.db.cursor.execute(
            'SELECT title, likes_count, comments_count, reading_count, readers_count, digested, sticky '
            'FROM topics WHERE topic_id = ?',
            (TOPIC_ID,),
        )
        row = self.db.cursor.fetchone()
        self.assertEqual(row[:5], ('新标题', 88, 5, 777, 66))
        self.assertTrue(row[5])
        self.assertTrue(row[6])
        # 正文不随轻量同步覆盖
        self.db.cursor.execute('SELECT text FROM talks WHERE topic_id = ?', (TOPIC_ID,))
        self.assertEqual(self.db.cursor.fetchone()[0], '正文')
        # 标签补齐
        self.db.cursor.execute('SELECT COUNT(*) FROM topic_tags WHERE topic_id = ?', (TOPIC_ID,))
        self.assertEqual(self.db.cursor.fetchone()[0], 1)

    def test_light_sync_updates_extra_stats_and_preserves_when_absent(self):
        self.db.import_topic_data(_topic(), atomic=True)
        self.db.conn.commit()
        payload = _topic(
            tourist_likes_count=7,
            rewards_count=3,
            annotation='精选批注',
            user_specific={'liked': True, 'subscribed': True},
        )
        self.db.sync_existing_topic(payload)
        self.db.conn.commit()
        self.db.cursor.execute(
            'SELECT tourist_likes_count, rewards_count, annotation, user_liked, user_subscribed '
            'FROM topics WHERE topic_id = ?',
            (TOPIC_ID,),
        )
        self.assertEqual(self.db.cursor.fetchone(), (7, 3, '精选批注', 1, 1))

        # 字段缺失（如旧接口/精简响应）时保留库内旧值，不能被默认 0 覆盖
        self.db.sync_existing_topic(_topic())
        self.db.conn.commit()
        self.db.cursor.execute(
            'SELECT tourist_likes_count, rewards_count, annotation, user_liked, user_subscribed '
            'FROM topics WHERE topic_id = ?',
            (TOPIC_ID,),
        )
        self.assertEqual(self.db.cursor.fetchone(), (7, 3, '精选批注', 1, 1))

    def test_light_sync_preserves_all_stats_when_fields_absent(self):
        self.db.import_topic_data(
            _topic(
                comments_count=5,
                likes_count=9,
                reading_count=77,
                readers_count=6,
                digested=True,
                sticky=True,
            ),
            atomic=True,
        )
        self.db.cursor.execute(
            'UPDATE topics SET tourist_likes_count = 4, rewards_count = 2 WHERE topic_id = ?',
            (TOPIC_ID,),
        )
        self.db.conn.commit()

        result = self.db.sync_existing_topic({'topic_id': TOPIC_ID})
        self.db.conn.commit()
        self.assertTrue(result['found'])
        self.assertFalse(result['comments_grew'])
        self.assertEqual(result['comments_before'], 5)
        self.assertEqual(result['comments_after'], 5)
        self.db.cursor.execute(
            'SELECT comments_count, likes_count, tourist_likes_count, rewards_count, '
            'reading_count, readers_count, digested, sticky FROM topics WHERE topic_id = ?',
            (TOPIC_ID,),
        )
        self.assertEqual(
            self.db.cursor.fetchone(),
            (5, 9, 4, 2, 77, 6, 1, 1),
        )

    def test_light_sync_explicit_zero_and_false_clear_values(self):
        self.db.import_topic_data(
            _topic(
                comments_count=5,
                likes_count=9,
                reading_count=77,
                readers_count=6,
                digested=True,
                sticky=True,
            ),
            atomic=True,
        )
        self.db.conn.commit()

        result = self.db.sync_existing_topic({
            'topic_id': TOPIC_ID,
            'comments_count': 0,
            'likes_count': 0,
            'reading_count': 0,
            'readers_count': 0,
            'digested': False,
            'sticky': False,
        })
        self.db.conn.commit()
        self.assertTrue(result['found'])
        self.assertEqual(result['comments_after'], 0)
        self.db.cursor.execute(
            'SELECT comments_count, likes_count, reading_count, readers_count, digested, sticky '
            'FROM topics WHERE topic_id = ?',
            (TOPIC_ID,),
        )
        self.assertEqual(self.db.cursor.fetchone(), (0, 0, 0, 0, 0, 0))

    def test_show_comments_imports_nested_replies(self):
        comments = [{
            'comment_id': 1001,
            'owner': {'user_id': 2, 'name': '甲'},
            'text': '顶层',
            'create_time': '2026-11-01T11:00:00.000+0800',
            'images': [],
            'replied_comments': [{
                'comment_id': 1002,
                'parent_comment_id': 1001,
                'owner': {'user_id': 3, 'name': '乙'},
                'repliee': {'user_id': 2, 'name': '甲'},
                'text': '嵌套回复',
                'create_time': '2026-11-01T11:01:00.000+0800',
                'images': [],
            }],
        }]
        self.db.import_topic_data(_topic(show_comments=comments), atomic=True)
        self.db.conn.commit()
        self.db.cursor.execute(
            'SELECT comment_id, text, parent_comment_id FROM comments ORDER BY comment_id'
        )
        rows = self.db.cursor.fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1], (1002, '嵌套回复', 1001))
        self.db.cursor.execute('SELECT COUNT(*) FROM users WHERE user_id = 3')
        self.assertEqual(self.db.cursor.fetchone()[0], 1)

    def test_article_content_saved_and_preserved_on_reimport(self):
        article_topic = _topic(
            type='article',
            talk={
                'owner': {'user_id': 1, 'name': '作者'},
                'text': '',
                'images': [],
                'article': {
                    'title': '文章标题',
                    'article_id': 'a1',
                    'article_url': 'https://example.com/a',
                    'inline_article_url': 'https://example.com/a?inline=1',
                },
            },
        )
        self.db.import_topic_data(article_topic, atomic=True)
        self.db.conn.commit()
        self.assertTrue(self.db.save_article_content(TOPIC_ID, '# 正文 Markdown'))

        # 再次全量导入（payload 无 content）不能把已回写的正文冲掉
        self.db.import_topic_data(article_topic, atomic=True)
        self.db.conn.commit()
        detail = self.db.get_topic_detail(str(TOPIC_ID))
        self.assertEqual(detail['talk']['article']['content'], '# 正文 Markdown')


@unittest.skipIf(ZSXQInteractiveCrawler is None, '缺少 loguru 等运行依赖')
class CommentRetryLoopTest(unittest.TestCase):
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

    def _payload(self, comments_count, topic_id=TOPIC_ID):
        return {
            'succeeded': True,
            'resp_data': {
                'topics': [_topic(topic_id=topic_id, comments_count=comments_count)]
            },
        }

    def test_partial_comments_marked_pending_and_retried_even_without_growth(self):
        self.crawler.db.import_topic_data(_topic(comments_count=0), atomic=True)
        self.crawler.db.conn.commit()

        # 第一轮：看似抓到了部分评论，但实际半途失败 → 计 comment_errors + 记待办
        self.crawler.fetch_all_comments_with_status = (
            lambda topic_id, count: ([{'comment_id': 1, 'owner': {'user_id': 2, 'name': 'a'},
                                       'text': 'c1', 'create_time': '2026-11-01T11:00:00.000+0800'}], False)
        )
        stats = self.crawler.store_batch_data(self._payload(20), light_sync=True, light_sync_days=30)
        self.assertEqual(stats['comment_errors'], 1)
        self.assertIsNotNone(self.crawler.db.get_comment_fetch_pending(TOPIC_ID))
        # comments_count 已被轻量同步更新为 20，下一轮不会再有「增长」可依赖
        self.crawler.db.cursor.execute(
            'SELECT comments_count FROM topics WHERE topic_id = ?', (TOPIC_ID,)
        )
        self.assertEqual(self.crawler.db.cursor.fetchone()[0], 20)

        # 第二轮：comments_count 不再增长，但有待办 → 仍然重试并成功清除
        calls = []

        def complete(topic_id, count):
            calls.append(count)
            return ([{'comment_id': 2, 'owner': {'user_id': 2, 'name': 'a'},
                      'text': 'c2', 'create_time': '2026-11-01T11:05:00.000+0800'}], True)

        self.crawler.fetch_all_comments_with_status = complete
        stats2 = self.crawler.store_batch_data(self._payload(20), light_sync=True, light_sync_days=30)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(self.crawler.db.get_comment_fetch_pending(TOPIC_ID))
        self.assertEqual(stats2['comment_errors'], 0)

    def test_new_topic_partial_comment_counts_error(self):
        self.crawler.fetch_all_comments_with_status = lambda topic_id, count: ([], False)
        stats = self.crawler.store_batch_data(self._payload(20, topic_id=TOPIC_ID + 1))
        self.assertEqual(stats['new_topics'], 1)
        self.assertEqual(stats['comment_errors'], 1)
        self.assertIsNotNone(self.crawler.db.get_comment_fetch_pending(TOPIC_ID + 1))

    def test_rate_limit_exception_carries_previously_fetched_pages(self):
        from backend import rate_limit_guard
        from backend.zsxq_interactive_crawler import CommentFetchRateLimited

        calls = []

        def fake_fetch(topic_id, begin_time=None, count=30, via_user=False):
            calls.append((begin_time, via_user))
            if len(calls) == 1:
                return {'resp_data': {'comments': [
                    {
                        'comment_id': i + 1,
                        'owner': {'user_id': 1, 'name': 'a'},
                        'text': f'c{i + 1}',
                        'create_time': '2026-11-01T11:00:00.000+0800',
                    }
                    for i in range(30)
                ]}}
            raise rate_limit_guard.RateLimitExceeded(
                'crawler_comments', '平台限流（1059）', remaining_seconds=45
            )

        self.crawler.fetch_comments_safe = fake_fetch
        self.crawler.smart_delay = lambda *a, **k: None
        with self.assertRaises(CommentFetchRateLimited) as ctx:
            self.crawler.fetch_all_comments_with_status(TOPIC_ID, 50, via_user=True)
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(call[1] for call in calls))
        self.assertEqual(len(ctx.exception.partial_comments), 30)
        self.assertEqual(ctx.exception.remaining_seconds, 45)


class FileDatabaseQuestionAnswerTest(unittest.TestCase):
    def setUp(self):
        from backend.zsxq_file_database import ZSXQFileDatabase

        self.tmp = temporary_directory()
        self.db = ZSXQFileDatabase(os.path.join(self.tmp.name, 'files.db'))

    def tearDown(self):
        self.db.conn.close()
        self.tmp.cleanup()

    def test_question_answer_topic_persisted_with_media_and_users(self):
        payload = {
            'succeeded': True,
            'resp_data': {
                'files': [{
                    'file': {'file_id': 11, 'name': 'demo.pdf'},
                    'topic': {
                        'topic_id': 22,
                        'type': 'q&a',
                        'title': '',
                        'group': {'group_id': 33, 'name': '文件群'},
                        'question': {
                            'owner': {'user_id': 101, 'name': '提问者'},
                            'questionee': {'user_id': 102, 'name': '答主'},
                            'text': '问题正文',
                            'images': [{'image_id': 501, 'type': 'png', 'thumbnail': {'url': 't'}, 'large': {'url': 'l'}}],
                        },
                        'answer': {
                            'owner': {'user_id': 102, 'name': '答主'},
                            'text': '回答正文',
                            'files': [{'file_id': 12, 'name': 'answer.pdf'}],
                        },
                        'show_comments': [{
                            'comment_id': 7,
                            'owner': {'user_id': 103, 'name': '评论者'},
                            'text': '评论',
                            'images': [{'image_id': 502, 'type': 'png', 'thumbnail': {'url': 'tc'}, 'large': {'url': 'lc'}}],
                            'replied_comments': [{
                                'comment_id': 8,
                                'owner': {'user_id': 105, 'name': '回复者'},
                                'repliee': {'user_id': 103, 'name': '评论者'},
                                'text': '嵌套回复',
                                'parent_comment_id': 7,
                            }],
                        }],
                        'latest_likes': [{'owner': {'user_id': 104, 'name': '点赞者'}, 'create_time': '2026-12-15T10:00:00.000+0800'}],
                    },
                }]
            },
        }
        stats = self.db.import_file_response(payload)
        cur = self.db.cursor
        cur.execute('SELECT text, owner_user_id, questionee_user_id FROM questions WHERE topic_id = 22')
        q = cur.fetchone()
        self.assertEqual(q[0], '问题正文')
        cur.execute('SELECT text, owner_user_id FROM answers WHERE topic_id = 22')
        a = cur.fetchone()
        self.assertEqual(a[0], '回答正文')
        cur.execute('SELECT image_id, comment_id FROM images WHERE topic_id = 22 ORDER BY image_id')
        self.assertEqual([(r[0], r[1]) for r in cur.fetchall()], [(501, None), (502, 7)])
        cur.execute('SELECT file_id FROM topic_files WHERE topic_id = 22')
        self.assertEqual([r[0] for r in cur.fetchall()], [12])
        cur.execute('SELECT text FROM comments WHERE topic_id = 22 ORDER BY comment_id')
        self.assertEqual([r[0] for r in cur.fetchall()], ['评论', '嵌套回复'])
        self.assertEqual(stats['comments'], 2)
        self.assertEqual(stats['images'], 2)
        self.assertGreaterEqual(stats['users'], 5)
        # 重复导入不产生重复问答行
        self.db.import_file_response(payload)
        cur.execute('SELECT COUNT(*) FROM questions WHERE topic_id = 22')
        self.assertEqual(cur.fetchone()[0], 1)
        cur.execute('SELECT COUNT(*) FROM answers WHERE topic_id = 22')
        self.assertEqual(cur.fetchone()[0], 1)

    def test_reimport_solution_replaces_files_without_orphans(self):
        self.db.insert_solution(22, {
            'task_id': 5,
            'owner': {'user_id': 1, 'name': '答主'},
            'text': '旧方案',
            'files': [{'file_id': 9001, 'name': 'old.pdf'}],
        })
        self.db.insert_solution(22, {
            'task_id': 5,
            'owner': {'user_id': 1, 'name': '答主'},
            'text': '新方案',
            'files': [{'file_id': 9002, 'name': 'new.pdf'}],
        })
        cur = self.db.cursor
        cur.execute('SELECT text FROM solutions WHERE topic_id = 22 AND task_id = 5')
        self.assertEqual([r[0] for r in cur.fetchall()], ['新方案'])
        cur.execute('SELECT file_id FROM solution_files')
        self.assertEqual([r[0] for r in cur.fetchall()], [9002])


class ColumnsQuestionAnswerMediaTest(unittest.TestCase):
    def setUp(self):
        from backend.zsxq_columns_database import ZSXQColumnsDatabase

        self.tmp = temporary_directory()
        self.db = ZSXQColumnsDatabase(os.path.join(self.tmp.name, 'columns.db'))

    def tearDown(self):
        self.db.conn.close()
        self.tmp.cleanup()

    def test_question_answer_media_files_and_owners_persisted(self):
        topic = {
            'topic_id': 31,
            'type': 'q&a',
            'create_time': '2026-12-15T10:00:00.000+0800',
            'question': {
                'owner': {'user_id': 201, 'name': '提问者'},
                'text': '问题正文',
                'images': [{'image_id': 601, 'type': 'png', 'thumbnail': {'url': 't1'}, 'large': {'url': 'l1'}}],
            },
            'answer': {
                'owner': {'user_id': 202, 'name': '答主'},
                'text': '回答正文',
                'images': [{'image_id': 602, 'type': 'png', 'thumbnail': {'url': 't2'}, 'large': {'url': 'l2'}}],
                'files': [{'file_id': 71, 'name': 'answer.pdf'}],
            },
            'show_comments': [{
                'comment_id': 81,
                'owner': {'user_id': 203, 'name': '评论者'},
                'text': '一级评论',
                'images': [{'image_id': 603, 'type': 'png', 'thumbnail': {'url': 't3'}, 'large': {'url': 'l3'}}],
                'replied_comments': [{
                    'comment_id': 82,
                    'owner': {'user_id': 204, 'name': '回复者'},
                    'text': '二级回复',
                    'replied_comments': [{
                        'comment_id': 83,
                        'owner': {'user_id': 205, 'name': '再回复'},
                        'text': '三级回复',
                        'reply_comment_id': 82,
                    }],
                }],
            }],
        }
        self.db.insert_topic_detail(31, topic, raw_json='{}')
        cur = self.db.cursor
        cur.execute('SELECT full_text FROM topic_details WHERE topic_id = 31')
        self.assertEqual(cur.fetchone()[0], '回答正文')
        cur.execute('SELECT image_id, owner_type, comment_id FROM images WHERE topic_id = 31 ORDER BY image_id')
        self.assertEqual(
            [(r[0], r[1], r[2]) for r in cur.fetchall()],
            [(601, 'question', None), (602, 'answer', None), (603, 'comment', 81)],
        )
        cur.execute('SELECT file_id FROM files WHERE topic_id = 31')
        self.assertEqual([r[0] for r in cur.fetchall()], [71])
        cur.execute('SELECT owner_type, user_id FROM topic_owners WHERE topic_id = 31 ORDER BY owner_type')
        rows = dict(cur.fetchall())
        self.assertEqual(rows.get('question'), 201)
        self.assertEqual(rows.get('answer'), 202)
        cur.execute('SELECT comment_id, parent_comment_id FROM comments WHERE topic_id = 31 ORDER BY comment_id')
        self.assertEqual(
            [(r[0], r[1]) for r in cur.fetchall()],
            [(81, None), (82, 81), (83, 82)],
        )
        # 正文图片只返回 talk 图；问答图在 question/answer，评论图在评论列表，不能重复混入
        self.assertEqual(self.db.get_topic_images(31), [])
        comment_images = [img for c in self.db.get_topic_comments(31) for img in c.get('images', [])]
        self.assertEqual([img['image_id'] for img in comment_images], ['603'])


class FetchMoreCommentsPendingOnErrorTest(unittest.TestCase):
    def test_exception_marks_comment_pending(self):
        from unittest import mock
        import backend.topic_routes as topic_routes

        class FakeConn:
            def commit(self):
                pass

        class FakeDB:
            def __init__(self):
                self.conn = FakeConn()
                self.pending = []

            def get_topic_detail(self, topic_id):
                return {'comments_count': 20}

            def mark_comment_fetch_pending(self, topic_id, target):
                self.pending.append((topic_id, target))

        class FakeCrawler:
            def __init__(self):
                self.db = FakeDB()

            def fetch_all_comments_with_status(self, topic_id, count):
                raise RuntimeError('network down')

        fake = FakeCrawler()
        with mock.patch.object(topic_routes, 'get_crawler_for_group', return_value=fake):
            result = topic_routes.fetch_more_comments('123', '456')
        self.assertFalse(result['success'])
        self.assertFalse(result['complete'])
        self.assertEqual(fake.db.pending, [(123, 20)])


class RefreshTopicCommentPendingTest(unittest.TestCase):
    def test_refresh_comment_exception_marks_pending_and_reports_incomplete(self):
        import asyncio
        from unittest import mock
        import backend.topic_routes as topic_routes

        class FakeConn:
            def commit(self):
                pass

        class FakeDB:
            def __init__(self):
                self.conn = FakeConn()
                self.pending = []

            def import_topic_data(self, topic, atomic=False):
                return True

            def mark_comment_fetch_pending(self, topic_id, target):
                self.pending.append((topic_id, target))

        class FakeCrawler:
            def __init__(self):
                self.db = FakeDB()

            def get_stealth_headers(self):
                return {}

            def fetch_all_comments_with_status(self, topic_id, count):
                raise RuntimeError('comment api down')

        class FakeResponse:
            status_code = 200

            def json(self):
                return {
                    'succeeded': True,
                    'resp_data': {'topic': {'topic_id': 123, 'comments_count': 20, 'likes_count': 1}},
                }

        fake = FakeCrawler()
        with mock.patch.object(topic_routes, 'get_crawler_for_group', return_value=fake), \
                mock.patch.object(topic_routes, 'async_requests_get', new=mock.AsyncMock(return_value=FakeResponse())):
            result = asyncio.run(topic_routes.refresh_topic('123', '456'))
        self.assertTrue(result['success'])
        self.assertFalse(result['comments_complete'])
        self.assertEqual(fake.db.pending, [(123, 20)])


class TopicDatabaseNestedCommentsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = temporary_directory()
        self.db = ZSXQDatabase(os.path.join(self.tmp.name, 'topics.db'))

    def tearDown(self):
        self.db.conn.close()
        self.tmp.cleanup()

    def test_multi_level_replied_comments_and_reply_comment_id(self):
        comments = [{
            'comment_id': 91,
            'owner': {'user_id': 1, 'name': 'a'},
            'text': 'l1',
            'replied_comments': [{
                'comment_id': 92,
                'owner': {'user_id': 2, 'name': 'b'},
                'text': 'l2',
                'replied_comments': [{
                    'comment_id': 93,
                    'owner': {'user_id': 3, 'name': 'c'},
                    'text': 'l3',
                    'reply_comment_id': 92,
                }],
            }],
        }]
        self.db._import_comments(TOPIC_ID, comments)
        self.db.cursor.execute('SELECT COUNT(*) FROM users WHERE user_id IN (1, 2, 3)')
        self.assertEqual(self.db.cursor.fetchone()[0], 3)
        extra = [{
            'comment_id': 191,
            'owner': {'user_id': 1, 'name': 'a'},
            'text': 'l1',
            'replied_comments': [{
                'comment_id': 192,
                'owner': {'user_id': 2, 'name': 'b'},
                'text': 'l2',
                'replied_comments': [{
                    'comment_id': 193,
                    'owner': {'user_id': 3, 'name': 'c'},
                    'text': 'l3',
                    'reply_comment_id': 192,
                }],
            }],
        }]
        self.db.import_additional_comments(TOPIC_ID + 1, extra)
        for tid, base in ((TOPIC_ID, 91), (TOPIC_ID + 1, 191)):
            self.db.cursor.execute(
                'SELECT comment_id, parent_comment_id FROM comments WHERE topic_id = ? ORDER BY comment_id',
                (tid,),
            )
            self.assertEqual(
                [(r[0], r[1]) for r in self.db.cursor.fetchall()],
                [(base, None), (base + 1, base), (base + 2, base + 1)],
            )


class TopicSearchRemoveTest(unittest.TestCase):
    def test_remove_topic_drops_fts_row(self):
        from backend import topic_search

        tmp = temporary_directory()
        db = ZSXQDatabase(os.path.join(tmp.name, 'topics.db'))
        try:
            db.cursor.execute(
                "INSERT INTO topics (topic_id, group_id, type, title, create_time) "
                "VALUES (?, ?, 'talk', '测试', '2026-12-15T10:00:00.000+0800')",
                (TOPIC_ID, 999),
            )
            db.cursor.execute(
                "INSERT INTO talks (topic_id, owner_user_id, text) VALUES (?, 1, '评论增长测试')",
                (TOPIC_ID,),
            )
            db.conn.commit()
            self.assertTrue(topic_search.index_topic(db.conn, TOPIC_ID))
            db.conn.commit()
            self.assertEqual(topic_search.search_topic_ids(db.conn, '增长'), [str(TOPIC_ID)])
            self.assertTrue(topic_search.remove_topic(db.conn, TOPIC_ID))
            db.conn.commit()
            self.assertEqual(topic_search.search_topic_ids(db.conn, '增长'), [])
        finally:
            db.conn.close()
            tmp.cleanup()


if __name__ == '__main__':
    unittest.main()

class CompleteCrawlTaskRateLimitedTest(unittest.TestCase):
    def test_rate_limited_marks_partial_and_warns(self):
        from unittest import mock
        import backend.task_runtime as task_runtime

        with mock.patch.object(task_runtime, 'check_topic_time_progress', return_value=None), \
                mock.patch.object(task_runtime, 'update_task') as upd:
            task_runtime.complete_crawl_task(
                't1', '1', '缺失收藏补采完成', {'errors': 0, 'rate_limited': 2}
            )
        args = upd.call_args[0]
        self.assertEqual(args[1], 'completed')
        self.assertIn('2 条受平台风控未完成', args[2])
        self.assertTrue(args[3]['partial'])
        self.assertEqual(args[3]['rate_limited'], 2)


class ColumnsCommentsClosedLoopTest(unittest.TestCase):
    def test_normalize_comment_tree_keeps_deep_replies(self):
        import backend.columns_routes as columns_routes

        comments = [{
            'comment_id': 1,
            'owner': {'user_id': 1, 'name': 'a'},
            'text': 'l1',
            'replied_comments': [{
                'comment_id': 2,
                'owner': {'user_id': 2, 'name': 'b'},
                'text': 'l2',
                'replied_comments': [{
                    'comment_id': 3,
                    'owner': {'user_id': 3, 'name': 'c'},
                    'text': 'l3',
                    'reply_comment_id': 2,
                }],
            }],
        }]
        processed = columns_routes._normalize_comment_tree(comments)
        self.assertEqual(columns_routes._count_comment_tree(processed), 3)
        third = processed[0]['replied_comments'][0]['replied_comments'][0]
        self.assertEqual(third['comment_id'], 3)
        self.assertEqual(third['parent_comment_id'], 2)

    def test_columns_comments_1059_returns_429_and_registers_cooldown(self):
        import asyncio
        from unittest import mock
        from fastapi import HTTPException
        import backend.columns_routes as columns_routes

        class FakeResp:
            status_code = 200

            def json(self):
                return {'succeeded': False, 'code': 1059, 'resp_data': {'code': 1059}}

        with mock.patch.object(columns_routes, 'get_cookie_for_group', return_value='name=value; token=0123456789abcdef'), \
                mock.patch.object(columns_routes, 'build_stealth_headers', return_value={}), \
                mock.patch.object(columns_routes, 'async_requests_get', new=mock.AsyncMock(return_value=FakeResp())), \
                mock.patch.object(columns_routes, '_note_rate_limit') as note, \
                mock.patch.object(columns_routes.rate_limit_guard, 'wait_seconds', return_value=33):
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(columns_routes.get_column_topic_full_comments('1', '2'))
        self.assertEqual(ctx.exception.status_code, 429)
        self.assertIn('33', str(ctx.exception.detail))
        note.assert_called_once_with('columns_comments')

    def test_columns_comments_route_persists_deep_replies_and_counts_all(self):
        import asyncio
        from unittest import mock
        import backend.columns_routes as columns_routes

        class FakeResp:
            status_code = 200

            def json(self):
                return {
                    'succeeded': True,
                    'resp_data': {'comments': [{
                        'comment_id': 11,
                        'owner': {'user_id': 1, 'name': 'a'},
                        'text': 'l1',
                        'replied_comments': [{
                            'comment_id': 12,
                            'owner': {'user_id': 2, 'name': 'b'},
                            'text': 'l2',
                            'replied_comments': [{
                                'comment_id': 13,
                                'owner': {'user_id': 3, 'name': 'c'},
                                'text': 'l3',
                                'reply_comment_id': 12,
                            }],
                        }],
                    }]},
                }

        class FakeDB:
            def __init__(self):
                self.saved = None
                self.closed = False

            def import_comments(self, topic_id, comments):
                self.saved = (topic_id, comments)
                return 3

            def close(self):
                self.closed = True

        fake_db = FakeDB()
        with mock.patch.object(columns_routes, 'get_cookie_for_group', return_value='name=value; token=0123456789abcdef'), \
                mock.patch.object(columns_routes, 'build_stealth_headers', return_value={}), \
                mock.patch.object(columns_routes, 'async_requests_get', new=mock.AsyncMock(return_value=FakeResp())), \
                mock.patch.object(columns_routes, 'get_columns_db', return_value=fake_db), \
                mock.patch.object(columns_routes.rate_limit_guard, 'mark_success'):
            result = asyncio.run(columns_routes.get_column_topic_full_comments('1', '2'))
        self.assertEqual(result['total'], 3)
        self.assertTrue(fake_db.closed)
        topic_id, saved = fake_db.saved
        self.assertEqual(topic_id, 2)
        third = saved[0]['replied_comments'][0]['replied_comments'][0]
        self.assertEqual(third['comment_id'], 13)
        self.assertEqual(third['parent_comment_id'], 12)


class DeleteSingleTopicRevisionTest(unittest.TestCase):
    def test_delete_bumps_data_revision(self):
        from unittest import mock
        import backend.topic_routes as topic_routes

        class FakeCursor:
            rowcount = 1

            def execute(self, sql, params=None):
                self.last_sql = sql

            def fetchone(self):
                return (1,)

        class FakeConn:
            def commit(self):
                pass

            def rollback(self):
                pass

        class FakeDB:
            def __init__(self):
                self.cursor = FakeCursor()
                self.conn = FakeConn()

        class FakeCrawler:
            def __init__(self):
                self.db = FakeDB()

        fake = FakeCrawler()
        with mock.patch.object(topic_routes, 'get_crawler_for_group', return_value=fake), \
                mock.patch.object(topic_routes.topic_search, 'remove_topic', return_value=True), \
                mock.patch.object(topic_routes, 'bump_data_revision') as bump:
            result = topic_routes.delete_single_topic('123', '456')
        self.assertTrue(result['success'])
        bump.assert_called_once_with()


class AccountSelfRateLimitTest(unittest.TestCase):
    def test_fetch_self_raises_rate_limited_exception(self):
        from unittest import mock
        import backend.account_routes as account_routes

        class FakeResp:
            def raise_for_status(self):
                pass

            def json(self):
                return {'succeeded': False, 'code': 1059}

        with mock.patch.object(account_routes.requests, 'get', return_value=FakeResp()), \
                mock.patch.object(account_routes, '_note_rate_limit') as note, \
                mock.patch.object(account_routes.rate_limit_guard, 'wait_seconds', return_value=45):
            with self.assertRaises(account_routes.AccountSelfRateLimited) as ctx:
                account_routes._fetch_and_store_account_self('acc1', 'name=value; token=0123456789abcdef')
        self.assertEqual(ctx.exception.remaining_seconds, 45)
        note.assert_called_once_with('account_self')

    def test_refresh_account_self_returns_429_on_rate_limit(self):
        import asyncio
        from unittest import mock
        from fastapi import HTTPException
        import backend.account_routes as account_routes

        class FakeMgr:
            def get_account_by_id(self, account_id, mask_cookie=False):
                return {'id': account_id, 'cookie': 'name=value; token=0123456789abcdef'}

        exc = account_routes.AccountSelfRateLimited(45)
        with mock.patch.object(account_routes, 'get_accounts_sql_manager', return_value=FakeMgr()), \
                mock.patch.object(account_routes, '_fetch_and_store_account_self', side_effect=exc):
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(account_routes.refresh_account_self('acc1'))
        self.assertEqual(ctx.exception.status_code, 429)
        self.assertIn('45', str(ctx.exception.detail))


class ColumnsTopicMediaHelpersTest(unittest.TestCase):
    def test_iter_topic_images_collects_question_answer_and_nested_comments(self):
        import backend.columns_routes as columns_routes

        detail = {
            'talk': {'images': [{'image_id': 1}]},
            'question': {'images': [{'image_id': 2}, {'image_id': 1}]},
            'answer': {'images': [{'image_id': 3}]},
            'show_comments': [{
                'comment_id': 10,
                'images': [{'image_id': 4}],
                'replied_comments': [{
                    'comment_id': 11,
                    'images': [{'image_id': 5}],
                    'replied_comments': [{
                        'comment_id': 12,
                        'images': [{'image_id': 4}, {'image_id': 6}],
                    }],
                }],
            }],
        }
        ids = [img['image_id'] for img in columns_routes._iter_topic_images(detail)]
        self.assertEqual(ids, [1, 2, 3, 4, 5, 6])

    def test_iter_topic_files_collects_question_answer_voice_and_dedupes(self):
        import backend.columns_routes as columns_routes

        detail = {
            'talk': {'files': [{'file_id': 1}, {'file_id': 2}]},
            'content_voice': {'file_id': 3},
            'question': {'files': [{'file_id': 4}, {'file_id': 1}]},
            'answer': {'files': [{'file_id': 5}]},
        }
        ids = [f['file_id'] for f in columns_routes._iter_topic_files(detail)]
        self.assertEqual(ids, [1, 2, 3, 4, 5])


class AccountSelfNon200RateLimitTest(unittest.TestCase):
    def test_non_200_with_1059_body_still_maps_to_rate_limited(self):
        from unittest import mock
        import backend.account_routes as account_routes

        class FakeResp:
            status_code = 429

            def json(self):
                return {'succeeded': False, 'code': 1059}

            def raise_for_status(self):
                raise RuntimeError('429 Too Many Requests')

        with mock.patch.object(account_routes.requests, 'get', return_value=FakeResp()), \
                mock.patch.object(account_routes, '_note_rate_limit') as note, \
                mock.patch.object(account_routes.rate_limit_guard, 'wait_seconds', return_value=60):
            with self.assertRaises(account_routes.AccountSelfRateLimited) as ctx:
                account_routes._fetch_and_store_account_self('acc1', 'name=value; token=0123456789abcdef')
        self.assertEqual(ctx.exception.remaining_seconds, 60)
        note.assert_called_once_with('account_self')


class FileSolutionCleanupTest(unittest.TestCase):
    def test_reimport_reuses_solution_and_cleans_old_solution_files(self):
        from backend.zsxq_file_database import ZSXQFileDatabase

        tmp = temporary_directory()
        db = ZSXQFileDatabase(os.path.join(tmp.name, 'files.db'))
        try:
            cur = db.cursor
            cur.execute(
                "INSERT INTO solutions (topic_id, task_id, owner_user_id, text) VALUES (22, 5, 1, '旧方案')"
            )
            first_id = cur.lastrowid
            cur.execute(
                "INSERT INTO solution_files (solution_id, file_id, name) VALUES (?, 8001, 'a.pdf')",
                (first_id,),
            )
            cur.execute(
                "INSERT INTO solution_files (solution_id, file_id, name) VALUES (?, 8002, 'b.pdf')",
                (first_id,),
            )
            db.conn.commit()
            db.insert_solution(22, {
                'task_id': 5,
                'owner': {'user_id': 1, 'name': '答主'},
                'text': '新方案',
                'files': [{'file_id': 8003, 'name': 'c.pdf'}],
            })
            db.conn.commit()
            cur.execute('SELECT id, text FROM solutions WHERE topic_id = 22 AND task_id = 5')
            solutions = cur.fetchall()
            self.assertEqual(len(solutions), 1)
            self.assertEqual(solutions[0][0], first_id)
            self.assertEqual(solutions[0][1], '新方案')
            cur.execute('SELECT solution_id, file_id FROM solution_files')
            self.assertEqual(cur.fetchall(), [(first_id, 8003)])
        finally:
            db.conn.close()
            tmp.cleanup()


class FavoritesFetchRateLimitedTest(unittest.TestCase):
    def test_all_rate_limited_entries_reported_in_result(self):
        import asyncio
        from unittest import mock
        import backend.favorites_routes as fav
        import backend.crawler_registry as registry

        class FakeDB:
            def list_platform_favorites_missing_local(self, limit=200):
                return [444]

            def close(self):
                pass

        class FakeCrawler:
            def __init__(self, *args, **kwargs):
                pass

            def smart_delay(self):
                pass

        class FakePathManager:
            def get_topics_db_path(self, group_id):
                return 'fake.db'

        class FakeResp:
            def json(self):
                return {'succeeded': False, 'code': 1059}

        captured = {}

        def fake_complete(task_id, group_id, message, result):
            captured['message'] = message
            captured['result'] = result

        def fake_spawn(task_id, fn, *args):
            fn(*args)

        with mock.patch.object(fav, 'open_local_topics_db', return_value=FakeDB()), \
                mock.patch.object(fav, 'build_stealth_headers', return_value={}), \
                mock.patch.object(fav, 'note_rate_limit') as note, \
                mock.patch.object(fav, 'create_task', return_value='t1'), \
                mock.patch.object(fav, 'update_task'), \
                mock.patch.object(fav, 'add_task_log'), \
                mock.patch.object(fav, 'is_task_stopped', return_value=False), \
                mock.patch.object(fav, 'complete_crawl_task', side_effect=fake_complete), \
                mock.patch.object(fav, 'spawn_task_worker', side_effect=fake_spawn), \
                mock.patch.object(fav, 'trigger_crawl_image_backfill'), \
                mock.patch.object(fav, 'get_db_path_manager', return_value=FakePathManager()), \
                mock.patch.object(fav, 'ZSXQInteractiveCrawler', FakeCrawler), \
                mock.patch.object(fav.requests, 'get', return_value=FakeResp()), \
                mock.patch.object(fav.rate_limit_guard, 'should_defer', return_value=False), \
                mock.patch.object(registry, 'get_cookie_for_group', return_value='name=value; token=0123456789abcdef'):
            asyncio.run(fav.fetch_missing_platform_favorites(1, None))
        note.assert_called_once_with('favorites_fetch')
        self.assertEqual(captured['result']['rate_limited'], 1)
        self.assertEqual(captured['result']['errors'], 0)


class ColumnsCommentsPartialPersistTest(unittest.TestCase):
    def test_fetched_pages_saved_before_later_1059(self):
        import asyncio
        from unittest import mock
        from fastapi import HTTPException
        import backend.columns_routes as columns_routes

        page_comments = [{
            'comment_id': 100 + i,
            'owner': {'user_id': 1, 'name': 'a'},
            'text': f'c{i}',
            'create_time': '2026-12-15T10:00:00.000+0800',
        } for i in range(30)]

        class PageResp:
            status_code = 200
            text = ''

            def json(self):
                return {'succeeded': True, 'resp_data': {'comments': page_comments}}

        class LimitResp:
            status_code = 200
            text = ''

            def json(self):
                return {'succeeded': False, 'code': 1059, 'resp_data': {'code': 1059}}

        class FakeDB:
            def __init__(self):
                self.saved = None
                self.closed = False

            def import_comments(self, topic_id, comments):
                self.saved = (topic_id, comments)
                return len(comments)

            def close(self):
                self.closed = True

        fake_db = FakeDB()
        with mock.patch.object(columns_routes, 'get_cookie_for_group', return_value='name=value; token=0123456789abcdef'), \
                mock.patch.object(columns_routes, 'build_stealth_headers', return_value={}), \
                mock.patch.object(
                    columns_routes, 'async_requests_get',
                    new=mock.AsyncMock(side_effect=[PageResp(), LimitResp()]),
                ), \
                mock.patch.object(columns_routes, 'get_columns_db', return_value=fake_db), \
                mock.patch.object(columns_routes, '_note_rate_limit') as note, \
                mock.patch.object(columns_routes.rate_limit_guard, 'wait_seconds', return_value=30), \
                mock.patch.object(columns_routes.asyncio, 'sleep', new=mock.AsyncMock()):
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(columns_routes.get_column_topic_full_comments('1', '2'))
        self.assertEqual(ctx.exception.status_code, 429)
        self.assertTrue(fake_db.closed)
        self.assertEqual(fake_db.saved[0], 2)
        self.assertEqual(len(fake_db.saved[1]), 30)
        note.assert_called_once_with('columns_comments')


@unittest.skipIf(ZSXQInteractiveCrawler is None, '缺少 loguru 等运行依赖')
class CrawlerRateLimitRegistrationTest(unittest.TestCase):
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

    def test_comments_api_1059_marks_account_cooldown(self):
        from unittest import mock
        import backend.zsxq_interactive_crawler as crawler_mod

        class FakeResp:
            status_code = 200

            def json(self):
                return {'succeeded': False, 'code': 1059, 'error': 'rate limited'}

        self.crawler.get_stealth_headers = lambda: {}
        self.crawler.session = mock.Mock(get=mock.Mock(return_value=FakeResp()))
        with mock.patch.object(crawler_mod, 'should_retry_api_code', return_value=False), \
                mock.patch.object(crawler_mod.rate_limit_guard, 'mark_1059') as mark:
            result = self.crawler.fetch_comments_safe(123, count=30)
        self.assertIsNone(result)
        mark.assert_called_once_with('crawler_comments')

    def test_topics_api_1059_marks_account_cooldown(self):
        from unittest import mock
        import backend.zsxq_interactive_crawler as crawler_mod

        class FakeResp:
            status_code = 200
            headers = {}
            content = b'{}'

            def json(self):
                return {'succeeded': False, 'code': 1059, 'error': 'rate limited'}

        self.crawler.get_stealth_headers = lambda: {}
        self.crawler.smart_delay = lambda *args, **kwargs: None
        self.crawler.session = mock.Mock(get=mock.Mock(return_value=FakeResp()))
        with mock.patch.object(crawler_mod, 'should_retry_api_code', return_value=False), \
                mock.patch.object(crawler_mod.rate_limit_guard, 'mark_1059') as mark:
            result = self.crawler.fetch_topics_safe(scope='all', count=20)
        self.assertIsNone(result)
        mark.assert_called_once_with('crawler_topics')


class ColumnsFileRateLimitTest(unittest.TestCase):
    def test_download_url_1059_registers_cooldown(self):
        import asyncio
        from unittest import mock
        import backend.columns_routes as columns_routes

        class FakePathManager:
            def __init__(self, path):
                self.path = path

            def get_group_dir(self, group_id):
                return self.path

        class FakeResp:
            status_code = 200
            text = ''

            def json(self):
                return {'succeeded': False, 'code': 1059, 'error_message': 'rate limited'}

        tmp = temporary_directory()
        try:
            with mock.patch.object(columns_routes, 'get_db_path_manager', return_value=FakePathManager(tmp.name)), \
                    mock.patch.object(columns_routes, 'async_requests_get', new=mock.AsyncMock(return_value=FakeResp())), \
                    mock.patch.object(columns_routes, '_note_rate_limit') as note, \
                    mock.patch.object(columns_routes, 'should_retry_api_code', return_value=False):
                raised = False
                try:
                    asyncio.run(columns_routes._download_column_file(
                        '1', 555, 'a.pdf', 10, 22, None, {}, task_id=None
                    ))
                except Exception:
                    raised = True
                self.assertTrue(raised)
            note.assert_called_once_with('columns_file')
        finally:
            tmp.cleanup()


@unittest.skipIf(ZSXQInteractiveCrawler is None, '缺少 loguru 等运行依赖')
class CrawlerRateLimitSuccessTest(unittest.TestCase):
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

    def test_comments_api_success_marks_success(self):
        from unittest import mock
        import backend.zsxq_interactive_crawler as crawler_mod

        class FakeResp:
            status_code = 200

            def json(self):
                return {'succeeded': True, 'resp_data': {'comments': []}}

        self.crawler.get_stealth_headers = lambda: {}
        self.crawler.session = mock.Mock(get=mock.Mock(return_value=FakeResp()))
        with mock.patch.object(crawler_mod.rate_limit_guard, 'mark_success') as mark:
            result = self.crawler.fetch_comments_safe(123, count=30)
        self.assertTrue(result['succeeded'])
        mark.assert_called_once_with()

    def test_topics_api_success_marks_success(self):
        from unittest import mock
        import backend.zsxq_interactive_crawler as crawler_mod

        class FakeResp:
            status_code = 200
            content = b'{}'

            def json(self):
                return {'succeeded': True, 'resp_data': {'topics': []}}

        self.crawler.get_stealth_headers = lambda: {}
        self.crawler.smart_delay = lambda *args, **kwargs: None
        self.crawler.session = mock.Mock(get=mock.Mock(return_value=FakeResp()))
        with mock.patch.object(crawler_mod.rate_limit_guard, 'mark_success') as mark:
            result = self.crawler.fetch_topics_safe(scope='all', count=20)
        self.assertTrue(result['succeeded'])
        mark.assert_called_once_with()


class OrphanCommentVisibilityTest(unittest.TestCase):
    def test_topic_db_returns_orphan_comment_at_top_level(self):
        tmp = temporary_directory()
        db = ZSXQDatabase(os.path.join(tmp.name, 'topics.db'))
        try:
            comments = [{
                'comment_id': 5002,
                'parent_comment_id': 4999,
                'owner': {'user_id': 1, 'name': 'a'},
                'text': '孤儿回复',
                'create_time': '2026-12-15T10:00:00.000+0800',
            }]
            db.import_topic_data(_topic(show_comments=comments), atomic=True)
            db.conn.commit()
            detail = db.get_topic_detail(TOPIC_ID)
            ids = [c.get('comment_id') for c in detail.get('show_comments', [])]
            self.assertEqual(ids, [5002])
        finally:
            db.conn.close()
            tmp.cleanup()

    def test_columns_db_returns_orphan_comment_at_top_level(self):
        from backend.zsxq_columns_database import ZSXQColumnsDatabase

        tmp = temporary_directory()
        db = ZSXQColumnsDatabase(os.path.join(tmp.name, 'columns.db'))
        try:
            db.insert_topic_detail(31, {
                'topic_id': 31,
                'type': 'talk',
                'talk': {'owner': {'user_id': 1, 'name': 'a'}, 'text': '正文'},
                'show_comments': [{
                    'comment_id': 6002,
                    'parent_comment_id': 5999,
                    'owner': {'user_id': 2, 'name': 'b'},
                    'text': '孤儿回复',
                }],
            }, raw_json='{}')
            comments = db.get_topic_comments(31)
            self.assertEqual([c.get('comment_id') for c in comments], [6002])
        finally:
            db.conn.close()
            tmp.cleanup()


class FileDatabaseNestedCommentParentTest(unittest.TestCase):
    def test_nested_replies_get_parent_comment_id(self):
        from backend.zsxq_file_database import ZSXQFileDatabase

        tmp = temporary_directory()
        db = ZSXQFileDatabase(os.path.join(tmp.name, 'files.db'))
        try:
            inserted = db.insert_comments(41, [{
                'comment_id': 7001,
                'owner': {'user_id': 1, 'name': 'a'},
                'text': '父评论',
                'replied_comments': [{
                    'comment_id': 7002,
                    'owner': {'user_id': 2, 'name': 'b'},
                    'text': '子回复',
                    'replied_comments': [{
                        'comment_id': 7003,
                        'owner': {'user_id': 3, 'name': 'c'},
                        'text': '孙回复',
                    }],
                }],
            }])
            self.assertEqual(inserted, 3)
            rows = dict(db.cursor.execute(
                'SELECT comment_id, parent_comment_id FROM comments WHERE topic_id = ?', (41,)
            ).fetchall())
            self.assertIsNone(rows[7001])
            self.assertEqual(rows[7002], 7001)
            self.assertEqual(rows[7003], 7002)
        finally:
            db.conn.close()
            tmp.cleanup()


class FileCollectPartialVisibilityTest(unittest.TestCase):
    def test_collect_files_marks_partial_when_collect_errors(self):
        from unittest.mock import patch
        from backend import file_routes

        updates = []

        class FakeDownloader:
            last_collect_errors = 2

            def __init__(self, *_a, **_k):
                self.log_callback = None
                self.stop_check_func = None

            def collect_incremental_files(self):
                return {"total_files": 3, "new_files": 1}

        class FakePathManager:
            def get_files_db_path(self, _group_id):
                return os.path.join(tempfile.gettempdir(), "unused_files.db")

        with patch.object(file_routes, "create_task", return_value="task-partial"), \
             patch.object(file_routes, "update_task", side_effect=lambda *a, **k: updates.append(a)), \
             patch.object(file_routes, "add_task_log", lambda *a, **k: None), \
             patch.object(file_routes, "is_task_stopped", return_value=False), \
             patch.object(file_routes, "get_cookie_for_group", lambda *a, **k: "cookie"), \
             patch.object(file_routes, "_spawn_task_worker", lambda _tid, fn, *a, **k: fn(*a)), \
             patch("backend.zsxq_file_downloader.ZSXQFileDownloader", FakeDownloader), \
             patch("backend.db_path_manager.get_db_path_manager", return_value=FakePathManager()):
            file_routes.collect_files("123", mode="incremental")
        self.assertEqual(len(updates), 2)
        _, status, message, payload = updates[-1]
        self.assertEqual(status, "completed")
        self.assertIn("收集失败 2 次", message)
        self.assertTrue(payload.get("partial"))
        self.assertEqual(payload.get("errors"), 2)
        self.assertEqual(payload.get("collect_errors"), 2)


@unittest.skipIf(ZSXQInteractiveCrawler is None, '缺少 loguru 等运行依赖')
class CrawlerRateLimitCooldownWaitTest(unittest.TestCase):
    def test_wait_returns_after_cooldown_clears(self):
        from unittest import mock
        import backend.zsxq_interactive_crawler as crawler_mod

        tmp = temporary_directory()
        crawler = ZSXQInteractiveCrawler(
            cookie='test-cookie', group_id='999',
            db_path=os.path.join(tmp.name, 'topics.db'),
            log_callback=lambda message: None,
        )
        try:
            with mock.patch.object(crawler_mod.rate_limit_guard, 'wait_seconds', return_value=0.5), \
                    mock.patch.object(crawler_mod.rate_limit_guard, 'sleep_until_ready', return_value=True) as sleeper:
                self.assertTrue(crawler._wait_rate_limit_cooldown())
            sleeper.assert_called_once()
            self.assertEqual(sleeper.call_args.kwargs['should_stop'], crawler.is_stopped)
        finally:
            crawler.db.conn.close()
            tmp.cleanup()

    def test_wait_stops_when_stopped(self):
        from unittest import mock
        import backend.zsxq_interactive_crawler as crawler_mod

        tmp = temporary_directory()
        crawler = ZSXQInteractiveCrawler(
            cookie='test-cookie', group_id='999',
            db_path=os.path.join(tmp.name, 'topics.db'),
            log_callback=lambda message: None,
        )
        try:
            crawler.stop_check_func = lambda: True
            with mock.patch.object(crawler_mod.rate_limit_guard, 'wait_seconds', return_value=100), \
                    mock.patch.object(crawler_mod.rate_limit_guard, 'sleep_until_ready') as sleeper:
                self.assertFalse(crawler._wait_rate_limit_cooldown())
            sleeper.assert_not_called()
        finally:
            crawler.db.conn.close()
            tmp.cleanup()

    def test_wait_logs_once_for_full_cooldown(self):
        from unittest import mock
        import backend.zsxq_interactive_crawler as crawler_mod

        logs = []
        tmp = temporary_directory()
        crawler = ZSXQInteractiveCrawler(
            cookie='test-cookie', group_id='999',
            db_path=os.path.join(tmp.name, 'topics.db'),
            log_callback=logs.append,
        )
        try:
            logs.clear()
            with mock.patch.object(crawler_mod.rate_limit_guard, 'wait_seconds', return_value=600), \
                    mock.patch.object(crawler_mod.rate_limit_guard, 'sleep_until_ready', return_value=True):
                self.assertTrue(crawler._wait_rate_limit_cooldown())
            cooldown_logs = [m for m in logs if '1059 冷却中' in m]
            self.assertEqual(len(cooldown_logs), 1)
            self.assertIn('600', cooldown_logs[0])
        finally:
            crawler.db.conn.close()
            tmp.cleanup()

    def test_pre_request_cooldown_blocks_when_wait_interrupted(self):
        from unittest import mock
        import backend.zsxq_interactive_crawler as crawler_mod

        tmp = temporary_directory()
        crawler = ZSXQInteractiveCrawler(
            cookie='test-cookie', group_id='999',
            db_path=os.path.join(tmp.name, 'topics.db'),
            log_callback=lambda message: None,
        )
        try:
            crawler.get_stealth_headers = lambda: {}
            crawler.session = mock.Mock(get=mock.Mock())
            with mock.patch.object(crawler_mod.rate_limit_guard, 'should_defer', return_value=True), \
                    mock.patch.object(crawler, '_wait_rate_limit_cooldown', return_value=False):
                result = crawler.fetch_comments_safe(123, count=30)
            self.assertIsNone(result)
            crawler.session.get.assert_not_called()
        finally:
            crawler.db.conn.close()
            tmp.cleanup()

    def test_via_user_1059_fails_fast_without_retry(self):
        from unittest import mock
        import backend.zsxq_interactive_crawler as crawler_mod

        class FakeResp:
            status_code = 200

            def json(self):
                return {'succeeded': False, 'code': 1059, 'error': 'rate limited'}

        tmp = temporary_directory()
        crawler = ZSXQInteractiveCrawler(
            cookie='test-cookie', group_id='999',
            db_path=os.path.join(tmp.name, 'topics.db'),
            log_callback=lambda message: None,
        )
        try:
            crawler.get_stealth_headers = lambda: {}
            crawler.session = mock.Mock(get=mock.Mock(return_value=FakeResp()))
            with mock.patch.object(crawler_mod.rate_limit_guard, 'mark_1059') as mark:
                with self.assertRaises(crawler_mod.rate_limit_guard.RateLimitExceeded) as ctx:
                    crawler.fetch_comments_safe(123, count=30, via_user=True)
            self.assertEqual(crawler.session.get.call_count, 1)
            mark.assert_called_once_with('crawler_comments')
            self.assertEqual(ctx.exception.source, 'crawler_comments')
        finally:
            crawler.db.conn.close()
            tmp.cleanup()


class FileDownloaderRateLimitCooldownWaitTest(unittest.TestCase):
    def _new_downloader(self):
        from backend.zsxq_file_downloader import ZSXQFileDownloader

        downloader = object.__new__(ZSXQFileDownloader)
        downloader.stop_flag = False
        downloader.stop_check_func = None
        downloader.log = lambda _message: None
        return downloader

    def test_wait_returns_after_cooldown_clears(self):
        from unittest import mock
        import backend.zsxq_file_downloader as dl_mod

        downloader = self._new_downloader()
        with mock.patch.object(dl_mod.rate_limit_guard, 'wait_seconds', return_value=0.4), \
                mock.patch.object(dl_mod.rate_limit_guard, 'sleep_until_ready', return_value=True) as sleeper:
            self.assertTrue(downloader._wait_rate_limit_cooldown())
        sleeper.assert_called_once()
        self.assertEqual(sleeper.call_args.kwargs['should_stop'], downloader.check_stop)

    def test_wait_stops_when_stopped(self):
        from unittest import mock
        import backend.zsxq_file_downloader as dl_mod

        downloader = self._new_downloader()
        downloader.stop_flag = True
        with mock.patch.object(dl_mod.rate_limit_guard, 'wait_seconds', return_value=100), \
                mock.patch.object(dl_mod.rate_limit_guard, 'sleep_until_ready') as sleeper:
            self.assertFalse(downloader._wait_rate_limit_cooldown())
        sleeper.assert_not_called()

    def test_pre_request_cooldown_blocks_when_wait_interrupted(self):
        from unittest import mock
        import backend.zsxq_file_downloader as dl_mod
        from backend.zsxq_file_downloader import ZSXQFileDownloader

        tmp = temporary_directory()
        downloader = ZSXQFileDownloader('a=b', '123', db_path=os.path.join(tmp.name, 'files.db'),
                                        download_dir=tmp.name)
        try:
            downloader.session = mock.Mock(get=mock.Mock())
            with mock.patch.object(dl_mod.rate_limit_guard, 'should_defer', return_value=True), \
                    mock.patch.object(downloader, '_wait_rate_limit_cooldown', return_value=False):
                result = downloader.fetch_file_list()
            self.assertIsNone(result)
            downloader.session.get.assert_not_called()
        finally:
            downloader.close()
            tmp.cleanup()

    def test_via_user_1059_fails_fast_without_retry(self):
        from unittest import mock
        import backend.zsxq_file_downloader as dl_mod
        from backend.zsxq_file_downloader import ZSXQFileDownloader

        class FakeResp:
            status_code = 200
            text = ''

            def json(self):
                return {'succeeded': False, 'code': 1059, 'error_message': 'rate limited'}

        tmp = temporary_directory()
        downloader = ZSXQFileDownloader('a=b', '123', db_path=os.path.join(tmp.name, 'files.db'),
                                        download_dir=tmp.name)
        try:
            downloader.via_user = True
            downloader.smart_delay = lambda: None
            downloader.session = mock.Mock(get=mock.Mock(return_value=FakeResp()))
            with mock.patch.object(dl_mod.rate_limit_guard, 'mark_1059') as mark:
                with self.assertRaises(dl_mod.rate_limit_guard.RateLimitExceeded) as ctx:
                    downloader.get_download_url(456)
            self.assertEqual(downloader.session.get.call_count, 1)
            mark.assert_called_once_with('file_downloader_url')
            self.assertEqual(ctx.exception.source, 'file_downloader_url')
        finally:
            downloader.close()
            tmp.cleanup()

    def test_batch_stop_sentinel_does_not_count_as_failed(self):
        from unittest import mock
        from backend.zsxq_file_downloader import FileDownloadStopped, ZSXQFileDownloader

        tmp = temporary_directory()
        downloader = ZSXQFileDownloader('a=b', '123', db_path=os.path.join(tmp.name, 'files.db'),
                                        download_dir=tmp.name)
        try:
            downloader.file_db.cursor.execute(
                "INSERT INTO files (file_id, name, size, download_count, create_time, download_status) "
                "VALUES (?, ?, ?, ?, ?, 'pending')",
                (777, 'a.txt', 10, 0, '2026-12-16T00:00:00'),
            )
            downloader.file_db.conn.commit()
            downloader.log = lambda _message: None
            downloader.download_file = mock.Mock(side_effect=FileDownloadStopped('stopped'))
            stats = downloader.download_files_from_database(max_files=1)
            self.assertEqual(stats['failed'], 0)
            self.assertEqual(stats['downloaded'], 0)
            status = downloader.file_db.cursor.execute(
                "SELECT download_status FROM files WHERE file_id = 777"
            ).fetchone()[0]
            self.assertEqual(status, 'pending')
        finally:
            downloader.close()
            tmp.cleanup()

    def test_download_file_stop_raises_sentinel(self):
        from backend.zsxq_file_downloader import FileDownloadStopped, ZSXQFileDownloader

        tmp = temporary_directory()
        downloader = ZSXQFileDownloader('a=b', '123', db_path=os.path.join(tmp.name, 'files.db'),
                                        download_dir=tmp.name)
        try:
            downloader.stop_flag = True
            with self.assertRaises(FileDownloadStopped):
                downloader.download_file({'file': {'id': 1, 'name': 'a.txt', 'size': 1}})
        finally:
            downloader.close()
            tmp.cleanup()


class DigestFetchRateLimitWaitTest(unittest.TestCase):
    def test_digest_1059_waits_account_cooldown_before_retry(self):
        from unittest import mock
        from backend import group_routes

        responses = [
            mock.Mock(json=lambda: {"succeeded": False, "code": 1059, "info": "rate limited"}),
            mock.Mock(json=lambda: {"succeeded": True, "resp_data": {"topics": [{"topic_id": 1, "create_time": ""}]}}),
        ]

        class FakeCrawler:
            def __init__(self, *_a, **_k):
                self.stop_check_func = None

            def set_custom_intervals(self, **_k):
                pass

            def get_stealth_headers(self):
                return {}

            def store_batch_data(self, *_a, **_k):
                return {"new_topics": 1, "updated_topics": 0, "skipped_topics": 0, "errors": 0, "comment_errors": 0}

            def smart_delay(self):
                pass

        class FakePathManager:
            def get_topics_db_path(self, _gid):
                return os.path.join(tempfile.gettempdir(), "unused_topics.db")

        completed = []
        updates = []
        with mock.patch.object(group_routes, "create_task", return_value="t-dig"), \
             mock.patch.object(group_routes, "update_task", side_effect=lambda *a, **k: updates.append(a)), \
             mock.patch.object(group_routes, "add_task_log"), \
             mock.patch.object(group_routes, "is_task_stopped", return_value=False), \
             mock.patch.object(group_routes, "get_cookie_for_group", return_value="cookie"), \
             mock.patch.object(group_routes, "get_db_path_manager", return_value=FakePathManager()), \
             mock.patch.object(group_routes, "ZSXQInteractiveCrawler", FakeCrawler), \
             mock.patch.object(group_routes, "trigger_crawl_image_backfill"), \
             mock.patch.object(group_routes, "_note_rate_limit") as note, \
             mock.patch.object(group_routes, "complete_crawl_task", side_effect=lambda *a, **k: completed.append(a)), \
             mock.patch.object(group_routes.rate_limit_guard, "should_defer", return_value=False), \
             mock.patch.object(group_routes.rate_limit_guard, "sleep_until_ready", return_value=True) as waiter, \
             mock.patch.object(group_routes.requests, "get", side_effect=responses) as getter, \
             mock.patch.object(group_routes.asyncio, "to_thread", new=lambda fn, *a, **k: (fn(*a, **k), True)[1]), \
             mock.patch.object(group_routes, "_spawn_background_task", side_effect=lambda coro, **_k: True):
            group_routes.fetch_group_digests("123", group_routes.DigestFetchRequest())
        if not completed:
            self.fail(f"updates={updates!r} getter_calls={getter.call_count}")
        note.assert_called_once_with("digest_fetch")
        waiter.assert_called_once()
        self.assertEqual(getter.call_count, 2)
        self.assertEqual(len(completed), 1)

    def _run_digest_case(self, get_side_effect):
        from unittest import mock
        from backend import group_routes

        logs = []
        completed = []
        updates = []

        class FakeCrawler:
            def __init__(self, *_a, **_k):
                self.stop_check_func = None

            def set_custom_intervals(self, **_k):
                pass

            def get_stealth_headers(self):
                return {}

            def store_batch_data(self, *_a, **_k):
                return {
                    "new_topics": 1, "updated_topics": 0, "skipped_topics": 0,
                    "errors": 0, "comment_errors": 0,
                }

            def smart_delay(self):
                pass

        class FakePathManager:
            def get_topics_db_path(self, _gid):
                return "unused_topics.db"

        with mock.patch.object(group_routes, "create_task", return_value="t-dig"), \
             mock.patch.object(group_routes, "update_task",
                               side_effect=lambda *a, **k: updates.append(a)), \
             mock.patch.object(group_routes, "add_task_log",
                               side_effect=lambda _tid, msg: logs.append(msg)), \
             mock.patch.object(group_routes, "is_task_stopped", return_value=False), \
             mock.patch.object(group_routes, "get_cookie_for_group", return_value="cookie"), \
             mock.patch.object(group_routes, "get_db_path_manager",
                               return_value=FakePathManager()), \
             mock.patch.object(group_routes, "ZSXQInteractiveCrawler", FakeCrawler), \
             mock.patch.object(group_routes, "trigger_crawl_image_backfill"), \
             mock.patch.object(group_routes, "_note_rate_limit") as note, \
             mock.patch.object(group_routes, "complete_crawl_task",
                               side_effect=lambda *a, **k: completed.append(a)), \
             mock.patch.object(group_routes.rate_limit_guard, "should_defer", return_value=False), \
             mock.patch.object(group_routes.rate_limit_guard, "sleep_until_ready",
                               return_value=True) as waiter, \
             mock.patch.object(group_routes, "_interruptible_sleep", return_value=True), \
             mock.patch.object(group_routes.requests, "get",
                               side_effect=get_side_effect) as getter, \
             mock.patch.object(group_routes.asyncio, "to_thread",
                               new=lambda fn, *a, **k: (fn(*a, **k), True)[1]), \
             mock.patch.object(group_routes, "_spawn_background_task",
                               side_effect=lambda coro, **_k: True):
            group_routes.fetch_group_digests("123", group_routes.DigestFetchRequest())
        return {
            "logs": logs,
            "completed": completed,
            "updates": updates,
            "getter": getter,
            "waiter": waiter,
            "note": note,
        }

    def test_non_1059_failure_counts_once(self):
        from unittest import mock

        def fake_get(*_a, **_k):
            return mock.Mock(json=lambda: {
                "succeeded": False, "code": 400, "error": "bad request"
            })

        result = self._run_digest_case(fake_get)
        self.assertEqual(len(result["completed"]), 1)
        _task_id, _group_id, message, stats = result["completed"][0]
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(stats["failed_pages"], 1)
        self.assertEqual(result["getter"].call_count, 1)
        self.assertEqual(
            sum("获取精华主题失败" in line for line in result["logs"]), 1
        )
        self.assertIn("失败页 1", message)
        self.assertIn("异常 1 条", message)
        self.assertNotIn("异常 2 条", message)

    def test_request_exception_exhaustion_reports_exception_not_rate_limit(self):
        def fake_get(*_a, **_k):
            raise RuntimeError("network down")

        result = self._run_digest_case(fake_get)
        self.assertEqual(result["getter"].call_count, 5)
        _task_id, _group_id, _message, stats = result["completed"][0]
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(stats["failed_pages"], 1)
        joined = "\n".join(result["logs"])
        self.assertIn("连续 5 次请求异常", joined)
        self.assertNotIn("被风控拦截", joined)

    def test_1059_exhaustion_counts_once_and_waits_four_times(self):
        from unittest import mock

        def fake_get(*_a, **_k):
            return mock.Mock(json=lambda: {
                "succeeded": False, "code": 1059, "info": "rate limited"
            })

        result = self._run_digest_case(fake_get)
        self.assertEqual(result["getter"].call_count, 5)
        self.assertEqual(result["note"].call_count, 5)
        self.assertEqual(result["waiter"].call_count, 4)
        _task_id, _group_id, _message, stats = result["completed"][0]
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(stats["failed_pages"], 1)
        joined = "\n".join(result["logs"])
        self.assertIn("连续 5 次被风控拦截", joined)

    def test_non_dict_response_counted_as_single_api_failure(self):
        from unittest import mock

        def fake_get(*_a, **_k):
            return mock.Mock(json=lambda: [])

        result = self._run_digest_case(fake_get)
        self.assertEqual(result["getter"].call_count, 1)
        _task_id, _group_id, _message, stats = result["completed"][0]
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(stats["failed_pages"], 1)
        self.assertTrue(any("响应格式异常" in line for line in result["logs"]))

    def test_rate_limit_retry_success_not_counted_as_failure(self):
        from unittest import mock

        responses = [
            mock.Mock(json=lambda: {
                "succeeded": False, "code": 1059, "info": "rate limited"
            }),
            mock.Mock(json=lambda: {
                "succeeded": True,
                "resp_data": {
                    "topics": [{
                        "topic_id": 1,
                        "create_time": "2026-01-01T00:00:00",
                    }]
                },
            }),
        ]

        def fake_get(*_a, **_k):
            return responses.pop(0)

        result = self._run_digest_case(fake_get)
        self.assertEqual(result["getter"].call_count, 2)
        self.assertEqual(result["waiter"].call_count, 1)
        _task_id, _group_id, message, stats = result["completed"][0]
        self.assertEqual(stats["errors"], 0)
        self.assertEqual(stats["failed_pages"], 0)
        self.assertNotIn("失败页", message)


class RateLimitSleepOrderTest(unittest.TestCase):
    def test_sleep_checks_stop_before_zero_remaining(self):
        from unittest import mock
        from backend import rate_limit_guard

        with mock.patch.object(rate_limit_guard, 'wait_seconds', return_value=0):
            self.assertFalse(rate_limit_guard.sleep_until_ready(should_stop=lambda: True))
            self.assertTrue(rate_limit_guard.sleep_until_ready(should_stop=lambda: False))


class ManualCommentRateLimitResultTest(unittest.TestCase):
    def test_fetch_more_comments_returns_rate_limited_result(self):
        from unittest import mock
        import backend.topic_routes as topic_routes
        from backend import rate_limit_guard

        class FakeConn:
            def commit(self):
                pass

        class FakeDB:
            def __init__(self):
                self.conn = FakeConn()
                self.pending = []

            def get_topic_detail(self, topic_id):
                return {'comments_count': 20}

            def mark_comment_fetch_pending(self, topic_id, target):
                self.pending.append((topic_id, target))

        class FakeCrawler:
            def __init__(self):
                self.db = FakeDB()
                self.via_user = None

            def fetch_all_comments_with_status(self, topic_id, count, via_user=False):
                self.via_user = via_user
                raise rate_limit_guard.RateLimitExceeded(
                    'crawler_comments', remaining_seconds=42
                )

        fake = FakeCrawler()
        with mock.patch.object(topic_routes, 'get_crawler_for_group', return_value=fake):
            result = topic_routes.fetch_more_comments('123', '456')
        self.assertTrue(fake.via_user)
        self.assertFalse(result['success'])
        self.assertTrue(result['rate_limited'])
        self.assertIn('42', result['message'])
        self.assertEqual(fake.db.pending, [(123, 20)])


class ManualCommentPartialPersistTest(unittest.TestCase):
    @staticmethod
    def _partial_comments():
        return [
            {
                'comment_id': i + 1,
                'owner': {'user_id': 2, 'name': '甲'},
                'text': f'c{i + 1}',
                'create_time': '2026-11-01T11:00:00.000+0800',
            }
            for i in range(3)
        ]

    @staticmethod
    def _fakes(fail_import=False, fail_pending=False):
        import backend.topic_routes as topic_routes

        class FakeConn:
            def __init__(self):
                self.commits = 0
                self.rollbacks = 0

            def commit(self):
                self.commits += 1

            def rollback(self):
                self.rollbacks += 1

        class FakeCursor:
            def execute(self, *_a, **_k):
                pass

            def fetchone(self):
                return None

        class FakeDB:
            def __init__(self):
                self.conn = FakeConn()
                self.cursor = FakeCursor()
                self.imported = []
                self.pending = []
                self.fail_import = fail_import
                self.fail_pending = fail_pending

            def get_topic_detail(self, _tid):
                return {'comments_count': 50}

            def import_topic_data(self, _topic, atomic=False):
                return True

            def import_additional_comments(self, tid, comments):
                if self.fail_import:
                    raise RuntimeError('db locked')
                self.imported.append((tid, comments))

            def mark_comment_fetch_pending(self, tid, target):
                if self.fail_pending:
                    raise RuntimeError('pending locked')
                self.pending.append((tid, target))

            def clear_comment_fetch_pending(self, _tid):
                pass

        class FakeCrawler:
            def __init__(self):
                self.db = FakeDB()

            def get_stealth_headers(self):
                return {}

        return topic_routes, FakeCrawler

    def test_fetch_more_comments_persists_partial_comments(self):
        from unittest import mock
        from backend.zsxq_interactive_crawler import CommentFetchRateLimited

        partial = self._partial_comments()
        topic_routes, FakeCrawlerCls = self._fakes()
        fake = FakeCrawlerCls()

        def raise_limit(_tid, _count, via_user=False):
            fake.via_user = via_user
            raise CommentFetchRateLimited('crawler_comments', '平台限流（1059）', 45, partial)

        fake.fetch_all_comments_with_status = raise_limit
        with mock.patch.object(topic_routes, 'get_crawler_for_group', return_value=fake):
            result = topic_routes.fetch_more_comments('123', '456')
        self.assertTrue(fake.via_user)
        self.assertFalse(result['success'])
        self.assertTrue(result['rate_limited'])
        self.assertEqual(result['comments_fetched'], 3)
        self.assertIn('已先保存 3 条', result['message'])
        self.assertIn('45', result['message'])
        self.assertEqual(fake.db.imported, [(123, partial)])
        self.assertEqual(fake.db.pending, [(123, 50)])

    def test_refresh_topic_persists_partial_comments(self):
        import asyncio
        from unittest import mock
        from backend.zsxq_interactive_crawler import CommentFetchRateLimited

        partial = self._partial_comments()
        topic_routes, FakeCrawlerCls = self._fakes()
        fake = FakeCrawlerCls()

        def raise_limit(_tid, _count, via_user=False):
            self.assertTrue(via_user)
            raise CommentFetchRateLimited('crawler_comments', '平台限流（1059）', 45, partial)

        fake.fetch_all_comments_with_status = raise_limit

        class FakeResponse:
            status_code = 200

            def json(self):
                return {
                    'succeeded': True,
                    'resp_data': {
                        'topic': {'topic_id': 123, 'comments_count': 50, 'likes_count': 1}
                    },
                }

        with mock.patch.object(topic_routes, 'get_crawler_for_group', return_value=fake), \
                mock.patch.object(topic_routes, 'async_requests_get',
                                  new=mock.AsyncMock(return_value=FakeResponse())):
            result = asyncio.run(topic_routes.refresh_topic('123', '456'))
        self.assertTrue(result['success'])
        self.assertFalse(result['comments_complete'])
        self.assertTrue(result['comments_rate_limited'])
        self.assertEqual(result['comments_fetched'], 3)
        self.assertIn('已先保存 3 条', result['message'])
        self.assertEqual(fake.db.imported, [(123, partial)])
        self.assertEqual(fake.db.pending, [(123, 50)])

    def test_fetch_single_topic_persists_partial_comments(self):
        import asyncio
        from unittest import mock
        from backend.zsxq_interactive_crawler import CommentFetchRateLimited

        partial = self._partial_comments()
        topic_routes, FakeCrawlerCls = self._fakes()
        fake = FakeCrawlerCls()

        def raise_limit(_tid, _count, via_user=False):
            self.assertTrue(via_user)
            raise CommentFetchRateLimited('crawler_comments', '平台限流（1059）', 45, partial)

        fake.fetch_all_comments_with_status = raise_limit

        class FakeResponse:
            status_code = 200

            def json(self):
                return {
                    'succeeded': True,
                    'resp_data': {
                        'topic': {
                            'topic_id': 123,
                            'comments_count': 50,
                            'likes_count': 1,
                            'group': {'group_id': 456},
                        }
                    },
                }

        with mock.patch.object(topic_routes, 'get_crawler_for_group', return_value=fake), \
                mock.patch.object(topic_routes, 'async_requests_get',
                                  new=mock.AsyncMock(return_value=FakeResponse())):
            result = asyncio.run(topic_routes.fetch_single_topic('456', '123'))
        self.assertTrue(result['success'])
        self.assertFalse(result['comments_complete'])
        self.assertTrue(result['comments_rate_limited'])
        self.assertEqual(result['comments_fetched'], 3)
        self.assertIn('已先保存 3 条', result['message'])
        self.assertIn('45', result['message'])
        self.assertEqual(fake.db.imported, [(123, partial)])
        self.assertEqual(fake.db.pending, [(123, 50)])

    def test_partial_comment_save_failure_still_marks_pending(self):
        from unittest import mock
        from backend.zsxq_interactive_crawler import CommentFetchRateLimited

        partial = self._partial_comments()
        topic_routes, FakeCrawlerCls = self._fakes(fail_import=True)
        fake = FakeCrawlerCls()

        def raise_limit(_tid, _count, via_user=False):
            raise CommentFetchRateLimited('crawler_comments', '平台限流（1059）', 45, partial)

        fake.fetch_all_comments_with_status = raise_limit
        with mock.patch.object(topic_routes, 'get_crawler_for_group', return_value=fake):
            result = topic_routes.fetch_more_comments('123', '456')
        self.assertFalse(result['success'])
        self.assertEqual(result['comments_fetched'], 0)
        self.assertIn('落库失败', result['message'])
        self.assertIn('已记待办', result['message'])
        self.assertEqual(fake.db.imported, [])
        self.assertEqual(fake.db.pending, [(123, 50)])

    def test_partial_comment_pending_failure_not_reported_as_saved(self):
        from unittest import mock
        from backend.zsxq_interactive_crawler import CommentFetchRateLimited

        partial = self._partial_comments()
        topic_routes, FakeCrawlerCls = self._fakes(
            fail_import=True, fail_pending=True
        )
        fake = FakeCrawlerCls()

        def raise_limit(_tid, _count, via_user=False):
            raise CommentFetchRateLimited('crawler_comments', '平台限流（1059）', 45, partial)

        fake.fetch_all_comments_with_status = raise_limit
        with mock.patch.object(topic_routes, 'get_crawler_for_group', return_value=fake):
            result = topic_routes.fetch_more_comments('123', '456')
        self.assertFalse(result['success'])
        self.assertEqual(result['comments_fetched'], 0)
        self.assertIn('待办写入失败', result['message'])
        self.assertNotIn('已记待办', result['message'])


class ColumnTaskCancelledTest(unittest.TestCase):
    def test_crawl_log_cancelled_sets_end_time(self):
        from backend.zsxq_columns_database import ZSXQColumnsDatabase

        tmp = temporary_directory()
        db = ZSXQColumnsDatabase(os.path.join(tmp.name, 'columns.db'))
        try:
            log_id = db.start_crawl_log(1, 'full_fetch')
            db.update_crawl_log(log_id, status='cancelled', error_message='用户停止')
            status, end_time = db.cursor.execute(
                'SELECT status, end_time FROM crawl_log WHERE id = ?', (log_id,)
            ).fetchone()
            self.assertEqual(status, 'cancelled')
            self.assertTrue(end_time)
        finally:
            db.close()
            tmp.cleanup()

    def test_download_column_file_stop_raises_dedicated_exception(self):
        import asyncio
        from unittest import mock
        import backend.columns_routes as columns_routes

        class FakePathManager:
            def __init__(self, path):
                self.path = path

            def get_group_dir(self, group_id):
                return self.path

        tmp = temporary_directory()
        try:
            with mock.patch.object(columns_routes, 'get_db_path_manager', return_value=FakePathManager(tmp.name)), \
                    mock.patch.object(columns_routes, '_wait_rate_limit_cooldown',
                                      new=mock.AsyncMock(return_value=False)):
                with self.assertRaises(columns_routes.ColumnTaskStopped):
                    asyncio.run(columns_routes._download_column_file(
                        '1', 555, 'a.pdf', 10, 22, None, {}, task_id='stopped'
                    ))
        finally:
            tmp.cleanup()

    def test_fetch_columns_task_stop_marks_cancelled_without_completion(self):
        import asyncio
        from unittest import mock
        import backend.columns_routes as columns_routes

        class FakeDB:
            def __init__(self):
                self.crawl_log_updates = []
                self.closed = False

            def start_crawl_log(self, group_id, kind):
                return 1

            def update_crawl_log(self, log_id, **kwargs):
                self.crawl_log_updates.append(kwargs)

            def close(self):
                self.closed = True

        fake_db = FakeDB()
        task_updates = []
        logs = []
        with mock.patch.object(columns_routes, 'get_cookie_for_group', return_value='name=value; token=0123456789abcdef'), \
                mock.patch.object(columns_routes, 'build_stealth_headers', return_value={}), \
                mock.patch.object(columns_routes, 'get_columns_db', return_value=fake_db), \
                mock.patch.object(columns_routes, 'is_task_stopped', return_value=True), \
                mock.patch.object(columns_routes, 'update_task', side_effect=lambda *a, **k: task_updates.append(a)), \
                mock.patch.object(columns_routes, 'add_task_log', side_effect=lambda _tid, msg: logs.append(msg)), \
                mock.patch.object(columns_routes, 'trigger_crawl_image_backfill') as backfill:
            asyncio.run(columns_routes._fetch_columns_task(
                'task-stop', '1', columns_routes.ColumnsSettingsRequest()
            ))
        self.assertTrue(fake_db.closed)
        self.assertFalse(any(update[1] == 'completed' for update in task_updates))
        self.assertEqual(task_updates[-1][1], 'cancelled')
        self.assertEqual(fake_db.crawl_log_updates[-1]['status'], 'cancelled')
        self.assertFalse(any('专栏采集完成' in m for m in logs))
        backfill.assert_not_called()
