#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""话题图片链接刷新的真实错误码分类回归测试。"""

import unittest
from unittest.mock import patch

import requests

from backend.image_routes import _collect_image_urls_from_node, _fetch_topic_image_urls, _topic_refresh_failure_detail


class _Response:
    def __init__(self, payload=None, status_code=200, json_error=None):
        self.status_code = status_code
        self._payload = payload
        self._json_error = json_error

    def json(self):
        if self._json_error is not None:
            raise self._json_error
        return self._payload


class TopicImageRefreshTest(unittest.TestCase):
    @patch("backend.image_routes.retry_wait_seconds", return_value=0)
    @patch("backend.image_routes.requests.get")
    def test_real_1059_is_rate_limited_for_int_and_string_codes(self, get, _wait):
        for code in (1059, "1059"):
            with self.subTest(code=code):
                get.reset_mock()
                get.return_value = _Response(
                    {"succeeded": False, "code": code, "error": "blocked"}
                )
                result = _fetch_topic_image_urls("123", "cookie")
                self.assertEqual(result.status, "rate_limited")
                self.assertEqual(result.http_status, 200)
                self.assertEqual(result.error_code, 1059)
                self.assertEqual(result.error_type, "APIError")
                # 1059 是瞬时风控：一次命中不能直接判失败，必须重试到上限
                self.assertGreater(get.call_count, 1)

    @patch("backend.image_routes.retry_wait_seconds", return_value=0)
    @patch("backend.image_routes.requests.get")
    def test_1059_then_success_recovers_in_same_refresh(self, get, _wait):
        get.side_effect = [
            _Response({"succeeded": False, "code": 1059, "error": "blocked"}),
            _Response(
                {
                    "succeeded": True,
                    "resp_data": {"topic": {"talk": {"images": [
                        {"image_id": 7, "original": {"url": "https://x/a"}}
                    ]}}},
                }
            ),
        ]
        result = _fetch_topic_image_urls("123", "cookie")
        self.assertEqual(result.status, "")
        self.assertEqual(result.urls, {"7": "https://x/a"})
        self.assertEqual(get.call_count, 2)

    @patch("backend.image_routes.retry_wait_seconds", return_value=0)
    @patch("backend.image_routes.requests.get")
    def test_1059_retry_is_bounded_by_global_limit(self, get, _wait):
        from backend.zsxq_retry import GLOBAL_API_MAX_RETRIES

        get.return_value = _Response({"succeeded": False, "code": 1059})
        result = _fetch_topic_image_urls("123", "cookie")
        self.assertEqual(result.status, "rate_limited")
        self.assertEqual(get.call_count, GLOBAL_API_MAX_RETRIES)

    @patch("backend.image_routes.requests.get")
    def test_banned_author_code_is_treated_as_gone(self, get):
        # 1011 = 主题/评论创建者已被拉黑，作者永久不可用，等同于话题已删
        get.return_value = _Response({"succeeded": False, "code": 1011})
        result = _fetch_topic_image_urls("123", "cookie")
        self.assertEqual(result.status, "deleted")
        self.assertEqual(result.error_code, 1011)
        # 永久错误不重试
        self.assertEqual(get.call_count, 1)

    @patch("backend.image_routes.requests.get")
    def test_deleted_code_is_normalized(self, get):
        get.return_value = _Response({"succeeded": False, "code": "1007"})
        result = _fetch_topic_image_urls("123", "cookie")
        self.assertEqual(result.status, "deleted")
        self.assertEqual(result.error_code, 1007)

    @patch("backend.image_routes.requests.get")
    def test_other_business_code_is_not_reported_as_1059(self, get):
        get.return_value = _Response({"succeeded": False, "code": 403})
        result = _fetch_topic_image_urls("123", "cookie")
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.error_code, 403)
        self.assertNotIn("1059", _topic_refresh_failure_detail(result))

    @patch("backend.image_routes.requests.get")
    def test_http_error_preserves_status(self, get):
        get.return_value = _Response(status_code=401)
        result = _fetch_topic_image_urls("123", "cookie")
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.http_status, 401)
        self.assertEqual(result.error_type, "HTTP 401")

    @patch("backend.image_routes.retry_wait_seconds", return_value=0)
    @patch("backend.image_routes.requests.get")
    def test_timeout_preserves_exception_type(self, get, _wait):
        get.side_effect = requests.Timeout("timeout")
        result = _fetch_topic_image_urls("123", "cookie")
        # 超时是系统级临时故障：先退避重试，耗尽后必须可与"内容级失败"区分，
        # 否则调用方会把它计入单图失败、满 3 次就把可救回的图永久跳过。
        self.assertEqual(result.status, "transient")
        self.assertIsNone(result.http_status)
        self.assertEqual(result.error_type, "Timeout")

    @patch("backend.image_routes.retry_wait_seconds", return_value=0)
    @patch("backend.image_routes.requests.get")
    def test_invalid_json_and_payload_are_not_rate_limited(self, get, _wait):
        get.return_value = _Response(json_error=ValueError("invalid json"))
        result = _fetch_topic_image_urls("123", "cookie")
        # 坏 JSON 可能是网关抖动（无 HTTP 状态），按临时故障重试耗尽后为 transient
        self.assertEqual(result.status, "transient")
        self.assertEqual(result.error_type, "ValueError")

        get.return_value = _Response({"succeeded": True, "resp_data": {}})
        result = _fetch_topic_image_urls("123", "cookie")
        # 200 + 缺 topic 同样不可信（可能是拦截页），按临时故障处理
        self.assertEqual(result.status, "transient")
        self.assertEqual(result.error_type, "InvalidPayload")

    @patch("backend.image_routes.requests.get")
    def test_success_collects_large_url_when_original_is_missing(self, get):
        get.return_value = _Response(
            {
                "succeeded": True,
                "resp_data": {
                    "topic": {
                        "talk": {
                            "images": [
                                {
                                    "image_id": 9,
                                    "original": {"url": ""},
                                    "large": {"url": "https://x/large"},
                                    "thumbnail": {"url": "https://x/thumb"},
                                }
                            ]
                        }
                    }
                },
            }
        )
        result = _fetch_topic_image_urls("123", "cookie")
        self.assertEqual(result.status, "")
        self.assertEqual(result.urls, {"9": "https://x/large"})

    def test_collector_handles_nested_comments_and_blank_original(self):
        urls = {}
        _collect_image_urls_from_node(
            {
                "show_comments": [
                    {
                        "images": [
                            {
                                "image_id": 10,
                                "original": {"url": ""},
                                "thumbnail": {"url": "https://x/thumb"},
                            }
                        ]
                    }
                ]
            },
            urls,
        )
        self.assertEqual(urls, {"10": "https://x/thumb"})


if __name__ == "__main__":
    unittest.main()
