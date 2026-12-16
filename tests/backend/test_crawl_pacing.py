#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""爬取节奏配置测试：所有任务共用 [crawl] 段的间隔设置。"""

import unittest

from backend.crawl_pacing import (
    CRAWL_SETTING_DEFAULTS,
    REQUESTS_PER_PAGE,
    CrawlPacer,
    parse_crawl_settings,
)


class ParseCrawlSettingsTest(unittest.TestCase):
    def test_missing_section_uses_defaults(self):
        self.assertEqual(parse_crawl_settings(None), CRAWL_SETTING_DEFAULTS)
        self.assertEqual(parse_crawl_settings({}), CRAWL_SETTING_DEFAULTS)

    def test_auto_save_images_defaults_to_false(self):
        self.assertIs(CRAWL_SETTING_DEFAULTS["auto_save_images"], False)
        self.assertIs(parse_crawl_settings({})["auto_save_images"], False)

    def test_auto_save_images_parses_boolean_strings_strictly(self):
        self.assertIs(parse_crawl_settings({"auto_save_images": "false"})["auto_save_images"], False)
        self.assertIs(parse_crawl_settings({"auto_save_images": "true"})["auto_save_images"], True)
        self.assertIs(parse_crawl_settings({"auto_save_images": "0"})["auto_save_images"], False)
        self.assertIs(parse_crawl_settings({"auto_save_images": "1"})["auto_save_images"], True)

    def test_custom_values_are_kept(self):
        settings = parse_crawl_settings(
            {
                "crawl_interval_min": 3,
                "crawl_interval_max": "9",
                "long_sleep_interval_min": 120,
                "long_sleep_interval_max": 600,
                "pages_per_batch": 10,
                "light_sync_days": 7,
            }
        )
        self.assertEqual(settings["crawl_interval_min"], 3.0)
        self.assertEqual(settings["crawl_interval_max"], 9.0)
        self.assertEqual(settings["pages_per_batch"], 10)
        self.assertEqual(settings["light_sync_days"], 7)

    def test_invalid_or_out_of_range_falls_back(self):
        settings = parse_crawl_settings(
            {
                "crawl_interval_min": "abc",
                "crawl_interval_max": 999,
                "pages_per_batch": 0,
                "light_sync_days": -3,
            }
        )
        for key in ("crawl_interval_min", "crawl_interval_max", "pages_per_batch", "light_sync_days"):
            self.assertEqual(settings[key], CRAWL_SETTING_DEFAULTS[key], key)

    def test_reversed_range_falls_back(self):
        settings = parse_crawl_settings({"crawl_interval_min": 10, "crawl_interval_max": 3})
        self.assertLess(settings["crawl_interval_min"], settings["crawl_interval_max"])


class CrawlPacerTest(unittest.TestCase):
    def test_delays_follow_settings(self):
        pacer = CrawlPacer(parse_crawl_settings({"crawl_interval_min": 2, "crawl_interval_max": 2.5}))
        for _ in range(5):
            self.assertGreaterEqual(pacer.next_delay(), 2.0)
            self.assertLessEqual(pacer.next_delay(), 2.5)

    def test_long_sleep_every_batch(self):
        pacer = CrawlPacer(parse_crawl_settings({"pages_per_batch": 5}))
        self.assertEqual(pacer.requests_before_long_sleep(), 5 * REQUESTS_PER_PAGE)
        flags = [pacer.should_long_sleep() for _ in range(pacer.requests_before_long_sleep())]
        self.assertEqual([i for i, flag in enumerate(flags) if flag], [len(flags) - 1])

    def test_long_sleep_delay_within_range(self):
        pacer = CrawlPacer(
            parse_crawl_settings({"long_sleep_interval_min": 100, "long_sleep_interval_max": 101})
        )
        delay = pacer.long_sleep_delay()
        self.assertGreaterEqual(delay, 100.0)
        self.assertLessEqual(delay, 101.0)


if __name__ == '__main__':
    unittest.main()
