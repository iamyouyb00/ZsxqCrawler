# -*- coding: utf-8 -*-
"""话题刷新遇到系统性故障时，不能把可救回的图片永久判死。

背景（真实缺陷，已在 15284248885222 库上复现）：

入库时签名过期的图片要走「刷新话题详情拿新签名」。旧实现只对 code=1059
重试，网络异常 / HTTP 5xx / 429 / 坏 JSON 一律立刻返回 ``blocked``。
这两个后果互相叠加：

1. 一次瞬时抖动就丢掉一张**本来完全可下载**的图片；
2. ``blocked`` 又会被调用方累计成「单图失败」，满 3 次写入 blob_skip_at。

实测：一次约 50 秒的系统性抖动烧掉 60 次失败、3 轮熔断停跑；事后重放这
60 张，刷新结果全是 ``deleted(1007)`` 或成功 —— 它们根本不是"坏图"。

这里约束：
1. 网络异常、HTTP 429/5xx 属于**系统级临时故障**，必须在一次刷新内退避重试，
   重试成功即拿到签名，不能直接判失败；
2. 真正的内容级失败（4xx、坏 JSON、无效 payload）保持原语义，立即返回；
3. 即使重试耗尽仍是系统级故障，状态必须可区分（``transient``），
   调用方据此只计数、绝不写 blob_skip_at。
"""

import unittest
from unittest.mock import patch

import requests

from backend.image_routes import _fetch_topic_image_urls


class _Response:
    def __init__(self, payload=None, status_code=200, json_error=None):
        self.status_code = status_code
        self._payload = payload
        self._json_error = json_error

    def json(self):
        if self._json_error is not None:
            raise self._json_error
        return self._payload


_TOPIC_OK = {
    "succeeded": True,
    "resp_data": {"topic": {"talk": {"images": [
        {"image_id": 7, "original": {"url": "https://x/a"}}
    ]}}},
}


class TopicRefreshTransientTest(unittest.TestCase):
    @patch("backend.image_routes.retry_wait_seconds", return_value=0)
    @patch("backend.image_routes.requests.get")
    def test_network_error_then_success_recovers(self, get, _wait):
        get.side_effect = [
            requests.ConnectionError("connection reset"),
            _Response(_TOPIC_OK),
        ]
        result = _fetch_topic_image_urls("123", "cookie")
        self.assertEqual(result.status, "")
        self.assertEqual(result.urls, {"7": "https://x/a"})
        self.assertEqual(get.call_count, 2)

    @patch("backend.image_routes.retry_wait_seconds", return_value=0)
    @patch("backend.image_routes.requests.get")
    def test_server_error_then_success_recovers(self, get, _wait):
        get.side_effect = [_Response(status_code=503), _Response(_TOPIC_OK)]
        result = _fetch_topic_image_urls("123", "cookie")
        self.assertEqual(result.status, "")
        self.assertEqual(result.urls, {"7": "https://x/a"})

    @patch("backend.image_routes.retry_wait_seconds", return_value=0)
    @patch("backend.image_routes.requests.get")
    def test_too_many_requests_is_retried(self, get, _wait):
        get.side_effect = [_Response(status_code=429), _Response(_TOPIC_OK)]
        result = _fetch_topic_image_urls("123", "cookie")
        self.assertEqual(result.status, "")
        self.assertEqual(get.call_count, 2)

    @patch("backend.image_routes.retry_wait_seconds", return_value=0)
    @patch("backend.image_routes.requests.get")
    def test_exhausted_transient_is_reported_as_transient(self, get, _wait):
        get.side_effect = requests.Timeout("timeout")
        result = _fetch_topic_image_urls("123", "cookie")
        self.assertEqual(result.status, "transient")
        self.assertGreater(get.call_count, 1)

    @patch("backend.image_routes.retry_wait_seconds", return_value=0)
    @patch("backend.image_routes.requests.get")
    def test_client_error_is_not_retried(self, get, _wait):
        # 4xx 是请求本身的问题（URL/权限），重试没有意义
        get.return_value = _Response(status_code=404)
        result = _fetch_topic_image_urls("123", "cookie")
        self.assertEqual(result.status, "blocked")
        self.assertEqual(get.call_count, 1)

    @patch("backend.image_routes.requests.get")
    def test_deleted_is_still_not_retried(self, get, _wait=None):
        get.return_value = _Response({"succeeded": False, "code": 1007})
        result = _fetch_topic_image_urls("123", "cookie")
        self.assertEqual(result.status, "deleted")
        self.assertEqual(get.call_count, 1)


if __name__ == "__main__":
    unittest.main()