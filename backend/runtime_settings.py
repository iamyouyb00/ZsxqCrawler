# -*- coding: utf-8 -*-
"""后台刷新与探测的时间参数（config.toml 的 [runtime] 段）。

放在这里而不是散落在 main.py 的常量里，是因为这些值现在要能在
「采集中心 → 后台刷新与探测」面板里改，并且**不重启生效**。

    [runtime]
    ui_pause_when_hidden = true      # 窗口隐藏时暂停概览页轮询
    ui_revision_active_interval = 5000    # 有活跃任务时的指纹轮询间隔（毫秒）
    ui_revision_idle_interval = 30000     # 空闲时的指纹轮询间隔（毫秒）
    ui_tasks_active_interval = 5000       # 任务列表轮询（活跃）
    ui_tasks_idle_interval = 30000        # 任务列表轮询（空闲）
    groups_cache_ttl = 60            # 账号群列表成功缓存（秒）
    groups_failure_ttl = 30          # 账号群列表负缓存（秒）
    account_detect_ttl = 300         # 群→账号映射缓存（秒）
    account_detect_failure_ttl = 30  # 群→账号映射负缓存（秒）
    user_refresh_cooldown = 5        # 手动「同步账号信息」的最小间隔（秒）
    share_request_gate = false       # 探测是否与采集共用出网闸门
    gate_min_interval = 3.0          # 闸门最小间隔（秒），只含最小间隔、不含采集长休眠
    gate_wait_timeout = 3.0          # 探测最多为闸门等多久（秒），超时降级放行

默认值必须与原来写死在代码里的常量一致，否则升级后行为会静默变化：
`GROUPS_FETCH_CACHE_TTL_SECONDS=60`、`GROUPS_FETCH_FAILURE_TTL_SECONDS=30`、
`ACCOUNT_DETECT_TTL_SECONDS=300`、`ACCOUNT_DETECT_FAILURE_TTL_SECONDS=30`。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, Optional

from .crawl_pacing import parse_bool_setting, read_config_file

RUNTIME_SETTING_DEFAULTS: Dict[str, Any] = {
    "ui_pause_when_hidden": True,
    "ui_revision_active_interval": 5000,
    "ui_revision_idle_interval": 30000,
    "ui_tasks_active_interval": 5000,
    "ui_tasks_idle_interval": 30000,
    "groups_cache_ttl": 60,
    "groups_failure_ttl": 30,
    "account_detect_ttl": 300,
    "account_detect_failure_ttl": 30,
    "user_refresh_cooldown": 5,
    "share_request_gate": False,
    "gate_min_interval": 3.0,
    "gate_wait_timeout": 3.0,
    "max_platform_tasks": 1,
}

RUNTIME_SETTING_LIMITS: Dict[str, tuple] = {
    "ui_revision_active_interval": (2000, 60000),
    "ui_revision_idle_interval": (5000, 600000),
    "ui_tasks_active_interval": (2000, 60000),
    "ui_tasks_idle_interval": (5000, 600000),
    "groups_cache_ttl": (0, 3600),
    "groups_failure_ttl": (0, 3600),
    "account_detect_ttl": (0, 86400),
    "account_detect_failure_ttl": (0, 3600),
    "user_refresh_cooldown": (0, 120),
    "gate_min_interval": (0.5, 60.0),
    "gate_wait_timeout": (0.0, 30.0),
    "max_platform_tasks": (1, 4),
}

# 成对参数：活跃间隔不能大于空闲间隔，否则"空闲"反而更频繁
_INTERVAL_PAIRS = (
    ("ui_revision_active_interval", "ui_revision_idle_interval"),
    ("ui_tasks_active_interval", "ui_tasks_idle_interval"),
)

# 读文件有成本（轮询路径会频繁取参数），进程内缓存 2 秒足够跟上"保存后生效"
_SETTINGS_CACHE_TTL_SECONDS = 2.0
_settings_cache: Dict[str, Any] = {"value": None, "built_at": 0.0}
_settings_cache_lock = threading.Lock()


def parse_runtime_settings(stored: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """把 [runtime] 段的原始值规整成合法配置，非法项回退默认值。"""
    stored = stored or {}
    result: Dict[str, Any] = {}
    for key, default in RUNTIME_SETTING_DEFAULTS.items():
        raw_value = stored.get(key, default)
        if isinstance(default, bool):
            result[key] = parse_bool_setting(raw_value, default)
            continue
        try:
            value = type(default)(raw_value)
        except (TypeError, ValueError):
            value = default
        low, high = RUNTIME_SETTING_LIMITS[key]
        if not low <= value <= high:
            value = default
        result[key] = value

    for active_key, idle_key in _INTERVAL_PAIRS:
        if result[active_key] > result[idle_key]:
            result[active_key] = RUNTIME_SETTING_DEFAULTS[active_key]
            result[idle_key] = RUNTIME_SETTING_DEFAULTS[idle_key]
    return result


def load_runtime_settings(
    loader: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
    use_cache: bool = True,
) -> Dict[str, Any]:
    """读取 [runtime] 配置；默认带 2 秒进程内缓存。"""
    now_ts = time.time()
    if use_cache:
        with _settings_cache_lock:
            cached = _settings_cache.get("value")
            if cached is not None and now_ts - _settings_cache.get("built_at", 0.0) < _SETTINGS_CACHE_TTL_SECONDS:
                return dict(cached)

    config: Optional[Dict[str, Any]] = None
    if loader is not None:
        try:
            config = loader()
        except Exception:
            config = None
    if not isinstance(config, dict):
        config = read_config_file()
    section = None
    if isinstance(config, dict):
        raw_section = config.get("runtime")
        section = raw_section if isinstance(raw_section, dict) else None

    settings = parse_runtime_settings(section)
    if use_cache:
        with _settings_cache_lock:
            _settings_cache["value"] = dict(settings)
            _settings_cache["built_at"] = time.time()
    return settings


def invalidate_runtime_settings_cache() -> None:
    """保存设置后调用，让下一次读取立刻看到新值。"""
    with _settings_cache_lock:
        _settings_cache["value"] = None
        _settings_cache["built_at"] = 0.0