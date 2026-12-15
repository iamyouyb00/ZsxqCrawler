# -*- coding: utf-8 -*-
"""设置域路由（从 `backend/main.py` 拆分出的第二个 APIRouter 域）。

拆出原因与 `license_routes.py` 相同：main.py 万行级，设置面板相关的读写散在
文件中部多处，改一个参数要在几处跳。本域只依赖 `crawl_pacing` /
`runtime_settings` / `config_writer` / `rate_limit_guard`，不碰任务状态与数据库连接，
因此可以整块搬走。

`/api/settings/crawler` 与 `/api/settings/downloader` 需要常驻爬虫实例（`get_crawler_safe()`），
那是 main 的进程级单例，抽它要连带账号探测与 Cookie 自愈。这里用
:func:`configure` 注入，避免为了四个路由把整条账号链路一起搬走。

约定：写配置一律走 `config_writer.update_config_section()`，它按段改行并保留
人工注释；不要改成整文件序列化。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import rate_limit_guard
from .config_writer import get_writable_config_path, read_config_text, upsert_toml_value
from .crawl_pacing import (
    CRAWL_SETTING_DEFAULTS,
    CRAWL_SETTING_LIMITS,
    load_crawl_settings,
    parse_bool_setting,
    parse_crawl_settings,
)
from .logger_config import log_warning
from .runtime_settings import (
    RUNTIME_SETTING_DEFAULTS,
    RUNTIME_SETTING_LIMITS,
    invalidate_runtime_settings_cache,
    parse_runtime_settings,
)
from .zsxq_interactive_crawler import load_config

router = APIRouter(prefix="/api", tags=["settings"])

# 爬虫实例获取器由 main 在装配时注入（见 configure）。
_get_crawler_safe: Optional[Callable[[], Any]] = None


def configure(*, get_crawler_safe: Callable[[], Any]) -> None:
    """注入「安全取爬虫实例」的能力；在 ``app.include_router`` 前调用一次。"""
    global _get_crawler_safe
    _get_crawler_safe = get_crawler_safe


def _crawler_safe() -> Any:
    if _get_crawler_safe is None:
        raise RuntimeError("settings_routes 未配置 get_crawler_safe，请先调用 configure()")
    return _get_crawler_safe()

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


# ---------------------------------------------------------------------------
# 爬虫与下载器节奏设置（依赖常驻爬虫实例，取实例的能力由 configure 注入）
# ---------------------------------------------------------------------------

class CrawlerSettingsRequest(BaseModel):
    min_delay: float = Field(default=2.0, ge=0.5, le=10.0)
    max_delay: float = Field(default=5.0, ge=1.0, le=20.0)
    long_delay_interval: int = Field(default=15, ge=5, le=100)
    timestamp_offset_ms: int = Field(default=1, ge=0, le=1000)
    debug_mode: bool = Field(default=False)


class DownloaderSettingsRequest(BaseModel):
    """下载节奏设置。

    字段名保留旧名以兼容前端，但语义与 `config.toml [crawl]` 一一对应：
    - `download_interval_min/max` ↔ `download_interval_min/max`
    - `long_delay_min/max`         ↔ `long_sleep_interval_min/max`
    - `long_delay_interval`        ↔ `download_files_per_batch`

    保存后写入 config.toml，重启不丢，且对后台下载任务真正生效。
    """
    download_interval_min: float = Field(default=15.0, ge=1.0, le=300.0)
    download_interval_max: float = Field(default=30.0, ge=1.0, le=600.0)
    long_delay_interval: int = Field(default=10, ge=1, le=100)
    long_delay_min: float = Field(default=180.0, ge=10.0, le=3600.0)
    long_delay_max: float = Field(default=300.0, ge=10.0, le=3600.0)


@router.get("/settings/crawler")
def get_crawler_settings():
    """获取爬虫设置"""
    try:
        crawler = _crawler_safe()
        if not crawler:
            # 未初始化时也要给一份与 CRAWL_SETTING_DEFAULTS 一致的默认，不能另写一套字面量
            return {
                "min_delay": CRAWL_SETTING_DEFAULTS["crawl_interval_min"],
                "max_delay": CRAWL_SETTING_DEFAULTS["crawl_interval_max"],
                "long_delay_interval": CRAWL_SETTING_DEFAULTS["pages_per_batch"],
                "timestamp_offset_ms": 1,
                "debug_mode": False
            }

        return {
            "min_delay": crawler.min_delay,
            "max_delay": crawler.max_delay,
            "long_delay_interval": crawler.long_delay_interval,
            "timestamp_offset_ms": crawler.timestamp_offset_ms,
            "debug_mode": crawler.debug_mode
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取爬虫设置失败: {str(e)}")


@router.post("/settings/crawler")
def update_crawler_settings(request: CrawlerSettingsRequest):
    """更新爬虫设置"""
    try:
        crawler = _crawler_safe()
        if not crawler:
            raise HTTPException(status_code=404, detail="爬虫未初始化")

        # 验证设置
        if request.min_delay >= request.max_delay:
            raise HTTPException(status_code=400, detail="最小延迟必须小于最大延迟")

        # 更新设置
        crawler.min_delay = request.min_delay
        crawler.max_delay = request.max_delay
        crawler.long_delay_interval = request.long_delay_interval
        crawler.timestamp_offset_ms = request.timestamp_offset_ms
        crawler.debug_mode = request.debug_mode

        return {
            "message": "爬虫设置已更新",
            "settings": {
                "min_delay": crawler.min_delay,
                "max_delay": crawler.max_delay,
                "long_delay_interval": crawler.long_delay_interval,
                "timestamp_offset_ms": crawler.timestamp_offset_ms,
                "debug_mode": crawler.debug_mode
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"更新爬虫设置失败: {str(e)}")


def _download_settings_from_config() -> Dict[str, Any]:
    """从 config.toml [crawl] 读下载节奏，并映射成设置面板的字段名。"""
    settings = load_crawl_settings(load_config)
    return {
        "download_interval_min": settings["download_interval_min"],
        "download_interval_max": settings["download_interval_max"],
        "long_delay_interval": settings["download_files_per_batch"],
        "long_delay_min": settings["long_sleep_interval_min"],
        "long_delay_max": settings["long_sleep_interval_max"],
    }


def _crawl_section_values() -> Dict[str, Any]:
    """读取 [crawl] 原始值（仅返回本次允许写入的键）。"""
    config = load_config() or {}
    stored = config.get("crawl", {}) or {}
    return {key: stored.get(key, CRAWL_SETTING_DEFAULTS[key]) for key in CRAWL_SETTING_DEFAULTS}


@router.get("/settings/downloader")
def get_downloader_settings():
    """获取文件下载器设置（以 config.toml [crawl] 为准）。"""
    try:
        return _download_settings_from_config()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取下载器设置失败: {str(e)}")


@router.post("/settings/downloader")
def update_downloader_settings(request: DownloaderSettingsRequest):
    """更新文件下载器设置并持久化到 config.toml 的 [crawl] 段。"""
    try:
        if request.download_interval_min >= request.download_interval_max:
            raise HTTPException(status_code=400, detail="最小下载间隔必须小于最大下载间隔")
        if request.long_delay_min >= request.long_delay_max:
            raise HTTPException(status_code=400, detail="最小长休眠时间必须小于最大长休眠时间")

        values = dict(_crawl_section_values())
        values["download_interval_min"] = float(request.download_interval_min)
        values["download_interval_max"] = float(request.download_interval_max)
        values["download_files_per_batch"] = int(request.long_delay_interval)
        values["long_sleep_interval_min"] = float(request.long_delay_min)
        values["long_sleep_interval_max"] = float(request.long_delay_max)

        # 区间交叉校验（与 /api/settings/crawl 同一套规则）
        if values["long_sleep_interval_min"] >= values["long_sleep_interval_max"]:
            raise HTTPException(status_code=400, detail="最小长休眠时间必须小于最大长休眠时间")

        normalized = parse_crawl_settings(values)

        config_path = get_writable_config_path()
        config_content = read_config_text(config_path)
        for key in CRAWL_SETTING_DEFAULTS:
            config_content = upsert_toml_value(config_content, "crawl", key, normalized[key])
        with open(config_path, "w", encoding="utf-8") as f:
            f.write(config_content)

        # 同步到常驻下载器实例（若已初始化），让交互式路径也看到新值
        crawler = _crawler_safe()
        if crawler:
            try:
                downloader = crawler.get_file_downloader()
                downloader.download_interval_min = normalized["download_interval_min"]
                downloader.download_interval_max = normalized["download_interval_max"]
                downloader.long_delay_interval = normalized["download_files_per_batch"]
                downloader.files_per_batch = normalized["download_files_per_batch"]
                downloader.long_sleep_interval_min = normalized["long_sleep_interval_min"]
                downloader.long_sleep_interval_max = normalized["long_sleep_interval_max"]
            except Exception as exc:
                log_warning(f"同步下载器实例设置失败: {exc}")

        return {
            "message": "下载器设置已更新并保存到 config.toml",
            "settings": {
                "download_interval_min": normalized["download_interval_min"],
                "download_interval_max": normalized["download_interval_max"],
                "long_delay_interval": normalized["download_files_per_batch"],
                "long_delay_min": normalized["long_sleep_interval_min"],
                "long_delay_max": normalized["long_sleep_interval_max"],
            },
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"更新下载器设置失败: {str(e)}")