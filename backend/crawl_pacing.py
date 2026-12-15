#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一的爬取节奏配置。

所有会发请求的任务（话题采集、评论补抓、文件收集、图片入库）都从这里取间隔，
数据来源是 config.toml 的 [crawl] 段，与「采集中心 → 采集设置」面板一致：

    [crawl]
    crawl_interval_min = 5.0      # 每次请求后的随机等待下限（秒）
    crawl_interval_max = 10.0     # 上限（秒）
    long_sleep_interval_min = 300 # 每批请求后的长休眠下限（秒）
    long_sleep_interval_max = 600 # 上限（秒）
    pages_per_batch = 10          # 多少「页」请求后长休眠
    light_sync_days = 5           # 增量采集的轻量同步窗口（天）

图片/文件任务没有「页」的概念，按 1 页 = REQUESTS_PER_PAGE 个请求折算，
与话题采集默认 20 条/页保持一致。
"""

from __future__ import annotations

import os
import random
from typing import Any, Callable, Dict, Optional

from . import request_gate

# 配置项默认值（系统设置面板与服务端共用的唯一出处）
CRAWL_SETTING_DEFAULTS: Dict[str, Any] = {
    "crawl_interval_min": 5.0,
    "crawl_interval_max": 10.0,
    "long_sleep_interval_min": 300.0,
    "long_sleep_interval_max": 600.0,
    "pages_per_batch": 10,
    "light_sync_days": 5,
    # 手动/定时采集是否自动把图片写入数据库；默认按需保存。
    "auto_save_images": False,
    # 文件下载节奏：此前只存在于内存单例里，重启即丢且对 Web 下载任务无效。
    # 统一放进 [crawl]，让「采集中心 → 下载设置」真正作用于后台下载任务。
    "download_interval_min": 15.0,
    "download_interval_max": 30.0,
    "download_files_per_batch": 10,
}

# 配置项允许范围：越界视为非法，回退默认值
CRAWL_SETTING_LIMITS: Dict[str, tuple] = {
    "crawl_interval_min": (0.1, 60.0),
    "crawl_interval_max": (0.1, 60.0),
    "long_sleep_interval_min": (60.0, 7200.0),
    "long_sleep_interval_max": (60.0, 7200.0),
    "pages_per_batch": (5, 50),
    "light_sync_days": (1, 365),
    "download_interval_min": (1.0, 300.0),
    "download_interval_max": (1.0, 600.0),
    "download_files_per_batch": (1, 100),
}

# 下载节奏相关键（下载器与设置面板共用，避免两处各写一份默认值）
DOWNLOAD_SETTING_KEYS = (
    "download_interval_min",
    "download_interval_max",
    "long_sleep_interval_min",
    "long_sleep_interval_max",
    "download_files_per_batch",
)

# 图片/文件类任务按多少请求折算 1 页
REQUESTS_PER_PAGE = 20


def parse_bool_setting(value: Any, default: bool = False) -> bool:
    """严格解析布尔配置，避免 bool("false") 被当成开启。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off", ""}:
            return False
    return default


def parse_crawl_settings(stored: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """把 [crawl] 段的原始值规整成合法配置，非法项回退默认值。"""
    stored = stored or {}
    result: Dict[str, Any] = {}
    for key, default in CRAWL_SETTING_DEFAULTS.items():
        raw_value = stored.get(key, default)
        if isinstance(default, bool):
            result[key] = parse_bool_setting(raw_value, default)
            continue
        try:
            value = type(default)(raw_value)
        except (TypeError, ValueError):
            value = default
        low, high = CRAWL_SETTING_LIMITS[key]
        if not low <= value <= high:
            value = default
        result[key] = value

    # 区间上下限颠倒时整体回退，避免出现负数等待
    if result["crawl_interval_min"] >= result["crawl_interval_max"]:
        result["crawl_interval_min"] = CRAWL_SETTING_DEFAULTS["crawl_interval_min"]
        result["crawl_interval_max"] = CRAWL_SETTING_DEFAULTS["crawl_interval_max"]
    if result["long_sleep_interval_min"] >= result["long_sleep_interval_max"]:
        result["long_sleep_interval_min"] = CRAWL_SETTING_DEFAULTS["long_sleep_interval_min"]
        result["long_sleep_interval_max"] = CRAWL_SETTING_DEFAULTS["long_sleep_interval_max"]
    if result["download_interval_min"] >= result["download_interval_max"]:
        result["download_interval_min"] = CRAWL_SETTING_DEFAULTS["download_interval_min"]
        result["download_interval_max"] = CRAWL_SETTING_DEFAULTS["download_interval_max"]
    return result


def read_config_file() -> Optional[Dict[str, Any]]:
    """轻量读取 config.toml（不依赖 loguru），失败返回 None。

    路径优先级与 crawler.load_config 一致：数据目录 → 当前目录 → 上两级。
    """
    try:
        try:
            import tomllib  # Python 3.11+
        except ImportError:  # pragma: no cover - 老版本 Python
            import tomli as tomllib  # type: ignore
    except ImportError:  # pragma: no cover - 没有 TOML 解析库
        return None

    candidates = []
    data_dir = (os.getenv("ZSXQ_DATA_DIR") or "").strip()
    if data_dir:
        candidates.append(os.path.join(data_dir, "config.toml"))
    candidates.extend(["config.toml", "../config.toml", "../../config.toml"])

    for path in candidates:
        if not path or not os.path.exists(path):
            continue
        try:
            with open(path, "rb") as fh:
                return tomllib.load(fh)
        except Exception:
            continue
    return None


def load_crawl_settings(
    loader: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """读取系统设置里的 [crawl] 配置；loader 用于复用调用方已有的配置文件定位逻辑。"""
    config: Optional[Dict[str, Any]] = None
    if loader is not None:
        try:
            config = loader()
        except Exception:
            config = None
    if not isinstance(config, dict):
        config = read_config_file()
    if not isinstance(config, dict):
        return parse_crawl_settings(None)
    section = config.get("crawl")
    return parse_crawl_settings(section if isinstance(section, dict) else None)


class CrawlPacer:
    """按系统设置给请求节流：每次请求前等待，每满一批再长休眠。"""

    def __init__(self, settings: Optional[Dict[str, Any]] = None) -> None:
        self.settings = settings or parse_crawl_settings(None)
        self.request_count = 0

    @property
    def interval_min(self) -> float:
        return float(self.settings["crawl_interval_min"])

    @property
    def interval_max(self) -> float:
        return float(self.settings["crawl_interval_max"])

    @property
    def long_sleep_min(self) -> float:
        return float(self.settings["long_sleep_interval_min"])

    @property
    def long_sleep_max(self) -> float:
        return float(self.settings["long_sleep_interval_max"])

    @property
    def pages_per_batch(self) -> int:
        return int(self.settings["pages_per_batch"])

    def next_delay(self, historical: bool = False) -> float:
        """单次请求后的随机等待（秒）。历史采集与默认逻辑一样取同区间。

        顺带登记一次"刚刚出网"：`[runtime] share_request_gate` 打开时，
        后台探测会据此给采集让路（只让最小间隔，不把本函数后的长休眠算进去）。
        """
        request_gate.note_request()
        return random.uniform(self.interval_min, self.interval_max)

    def long_sleep_delay(self) -> float:
        """长休眠时长（秒）。"""
        return random.uniform(self.long_sleep_min, self.long_sleep_max)

    def requests_before_long_sleep(self) -> int:
        """多少个请求算「一批」（图片/文件任务按 20 请求/页折算）。"""
        return max(self.pages_per_batch * REQUESTS_PER_PAGE, 1)

    def should_long_sleep(self) -> bool:
        """登记一次请求，返回本次是否该长休眠。"""
        self.request_count += 1
        return self.request_count % self.requests_before_long_sleep() == 0

    def describe(self) -> str:
        return (
            f"请求间隔 {self.interval_min:g}-{self.interval_max:g} 秒，"
            f"每 {self.requests_before_long_sleep()} 次请求长休眠 "
            f"{self.long_sleep_min / 60:.1f}-{self.long_sleep_max / 60:.1f} 分钟"
        )
