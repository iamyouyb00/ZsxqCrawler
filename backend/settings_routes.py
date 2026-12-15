# -*- coding: utf-8 -*-
"""设置域路由（从 `backend/main.py` 拆分出的第二个 APIRouter 域）。

拆出原因与 `license_routes.py` 相同：main.py 万行级，设置面板相关的读写散在
文件中部（约 9200 行与 10300 行两处），改一个参数要在两处跳。本域只依赖
`crawl_pacing` / `runtime_settings` / `config_writer` / `rate_limit_guard`，
不碰任务状态、数据库连接与采集实例，因此可以整块搬走。

**不在本域的路由**：`/api/settings/crawler` 与 `/api/settings/downloader` 依赖
常驻爬虫实例（`get_crawler_safe()`），那是 main 的进程级单例，抽出它要连带
账号探测与 Cookie 自愈，属于另一刀，暂时留在 main。

约定：写配置一律走 `config_writer.update_config_section()`，它按段改行并保留
人工注释；不要改成整文件序列化。
"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, HTTPException

from . import rate_limit_guard
from .config_writer import get_writable_config_path, read_config_text, upsert_toml_value
from .crawl_pacing import (
    CRAWL_SETTING_DEFAULTS,
    CRAWL_SETTING_LIMITS,
    parse_bool_setting,
    parse_crawl_settings,
)
from .runtime_settings import (
    RUNTIME_SETTING_DEFAULTS,
    RUNTIME_SETTING_LIMITS,
    invalidate_runtime_settings_cache,
    parse_runtime_settings,
)
from .zsxq_interactive_crawler import load_config

router = APIRouter(prefix="/api", tags=["settings"])

# 采集设置字段的中文名；取值范围统一取自 CRAWL_SETTING_LIMITS
_CRAWL_SETTING_LABELS = {
    "crawl_interval_min": "最小爬取间隔（秒）",
    "crawl_interval_max": "最大爬取间隔（秒）",
    "long_sleep_interval_min": "最小长休眠（秒）",
    "long_sleep_interval_max": "最大长休眠（秒）",
    "pages_per_batch": "每批页数",
    "light_sync_days": "轻量同步天数",
    "auto_save_images": "采集完成后自动入库图片（单次最多 300 张）",
}

# 后台刷新参数的中文名（报错文案用）
_RUNTIME_SETTING_LABELS = {
    "ui_pause_when_hidden": "窗口隐藏时暂停轮询",
    "ui_revision_active_interval": "活跃时指纹间隔（毫秒）",
    "ui_revision_idle_interval": "空闲时指纹间隔（毫秒）",
    "ui_tasks_active_interval": "活跃时任务列表间隔（毫秒）",
    "ui_tasks_idle_interval": "空闲时任务列表间隔（毫秒）",
    "groups_cache_ttl": "账号群列表缓存（秒）",
    "groups_failure_ttl": "账号群失败负缓存（秒）",
    "account_detect_ttl": "账号探测缓存（秒）",
    "account_detect_failure_ttl": "账号探测负缓存（秒）",
    "user_refresh_cooldown": "手动同步冷却（秒）",
    "share_request_gate": "探测与采集共用出网闸门",
    "gate_min_interval": "闸门最小间隔（秒）",
    "gate_wait_timeout": "闸门最长等待（秒）",
    "max_platform_tasks": "同时运行的后台出网任务数",
}


def _coerce_settings(payload: Dict[str, Any], defaults: Dict[str, Any], limits: Dict[str, Any],
                     labels: Dict[str, str]) -> Dict[str, Any]:
    """按默认值的类型强转、再逐项校验范围。类型或范围不对一律 400。"""
    values: Dict[str, Any] = {}
    for key, default in defaults.items():
        raw_value = payload.get(key, default)
        if isinstance(default, bool):
            values[key] = parse_bool_setting(raw_value, default)
            continue
        try:
            values[key] = type(default)(raw_value)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail=f"{key} 不是有效数值")

    for key, (low, high) in limits.items():
        if not low <= values[key] <= high:
            raise HTTPException(
                status_code=400,
                detail=f"{labels.get(key, key)}需在 {low:g}~{high:g} 之间",
            )
    return values


@router.get("/settings/crawl")
def get_crawl_settings():
    """获取话题爬取设置（从 config.toml 的 [crawl] 读取）"""
    try:
        config = load_config() or {}
        stored = config.get("crawl", {}) or {}
        return parse_crawl_settings(stored)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取爬取设置失败: {str(e)}")


@router.post("/settings/crawl")
def update_crawl_settings(settings: dict):
    """更新话题爬取设置并持久化到 config.toml 的 [crawl] 段"""
    try:
        values = _coerce_settings(
            settings or {},
            dict(CRAWL_SETTING_DEFAULTS),
            CRAWL_SETTING_LIMITS,
            _CRAWL_SETTING_LABELS,
        )
        if values["crawl_interval_min"] >= values["crawl_interval_max"]:
            raise HTTPException(status_code=400, detail="最小爬取间隔必须小于最大爬取间隔")
        if values["long_sleep_interval_min"] >= values["long_sleep_interval_max"]:
            raise HTTPException(status_code=400, detail="最小长休眠时间必须小于最大长休眠时间")

        config_path = get_writable_config_path()
        config_content = read_config_text(config_path)
        for key, value in values.items():
            config_content = upsert_toml_value(config_content, "crawl", key, value)
        with open(config_path, "w", encoding="utf-8") as f:
            f.write(config_content)

        return {"success": True, "message": "爬取设置已更新", "settings": values}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"更新爬取设置失败: {str(e)}")


@router.get("/settings/runtime")
def get_runtime_settings():
    """读取后台刷新与探测的时间参数（config.toml 的 [runtime]）。"""
    try:
        config = load_config() or {}
        stored = config.get("runtime", {}) or {}
        return parse_runtime_settings(stored)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取后台刷新设置失败: {str(e)}")


@router.post("/settings/runtime")
def update_runtime_settings(settings: dict):
    """更新后台刷新参数并持久化到 config.toml 的 [runtime] 段（保存后立即生效）。"""
    try:
        values = _coerce_settings(
            settings or {},
            dict(RUNTIME_SETTING_DEFAULTS),
            RUNTIME_SETTING_LIMITS,
            _RUNTIME_SETTING_LABELS,
        )
        if values["ui_revision_active_interval"] > values["ui_revision_idle_interval"]:
            raise HTTPException(status_code=400, detail="活跃时的指纹间隔不能大于空闲间隔")
        if values["ui_tasks_active_interval"] > values["ui_tasks_idle_interval"]:
            raise HTTPException(status_code=400, detail="活跃时的任务列表间隔不能大于空闲间隔")

        config_path = get_writable_config_path()
        config_content = read_config_text(config_path)
        for key, value in values.items():
            config_content = upsert_toml_value(config_content, "runtime", key, value)
        with open(config_path, "w", encoding="utf-8") as f:
            f.write(config_content)

        # 进程内缓存立刻失效：保存完下一次请求就按新节奏跑，不需要重启
        invalidate_runtime_settings_cache()
        return {"success": True, "message": "后台刷新设置已更新", "settings": values}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"更新后台刷新设置失败: {str(e)}")


@router.get("/runtime/rate-limit")
def get_rate_limit_state():
    """账号级风控冷却快照：是否在冷却、剩余秒数、累计命中次数与来源。

    只读、不触发任何平台请求，供调试页/日志排查「为什么这段时间不发请求」。
    """
    return rate_limit_guard.state()