"""定时采集+下载调度器。

配置独立存于 <数据目录>/schedule.toml，避免与 config.toml 的整文件覆盖互相干扰。
调度器作为常驻 asyncio 任务运行，在 configured 的多个时间段内按随机间隔触发回调。
"""

from __future__ import annotations

import os
import random
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, time, timedelta
from typing import Any, Callable, Dict, List, Optional

try:
    import tomllib
except ImportError:  # Python 3.10 及以下
    import tomli as tomllib  # type: ignore

from .packaged_path import get_data_dir


@dataclass
class TimeWindow:
    start: str = "08:00"
    end: str = "22:00"

    def normalized(self) -> "TimeWindow":
        return TimeWindow(start=_normalize_hhmm(self.start), end=_normalize_hhmm(self.end))

    def to_dict(self) -> Dict[str, str]:
        return {"start": self.start, "end": self.end}


@dataclass
class ScheduleSettings:
    enabled: bool = False
    windows: List[TimeWindow] = field(default_factory=lambda: [TimeWindow()])
    interval_min: int = 5
    interval_max: int = 15
    group_ids: List[str] = field(default_factory=list)
    run_crawl: bool = True
    run_download: bool = True

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["windows"] = [w.to_dict() for w in self.windows]
        return data


@dataclass
class ScheduleStatus:
    running: bool = False
    active_window: Optional[str] = None
    next_run_at: Optional[str] = None
    last_run_at: Optional[str] = None
    runs_today: int = 0
    last_message: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _normalize_hhmm(value: str) -> str:
    text = str(value or "").strip()
    if len(text) == 4 and text.isdigit():
        return f"{text[:2]}:{text[2:]}"
    return text


def _parse_hhmm(value: str) -> Optional[time]:
    text = _normalize_hhmm(value)
    try:
        hour, minute = text.split(":")
        h, m = int(hour), int(minute)
        if 0 <= h <= 23 and 0 <= m <= 59:
            return time(hour=h, minute=m)
    except (ValueError, AttributeError):
        return None
    return None


def _escape_toml_string(value: str) -> str:
    return (
        str(value)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
    )


def get_schedule_config_path() -> str:
    return os.path.join(get_data_dir(), "schedule.toml")


def load_schedule_settings() -> ScheduleSettings:
    path = get_schedule_config_path()
    if not os.path.isfile(path):
        return ScheduleSettings()
    try:
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
    except Exception:
        return ScheduleSettings()
    section = raw.get("schedule") or {}

    windows: List[TimeWindow] = []
    for item in section.get("windows") or []:
        if isinstance(item, dict):
            windows.append(
                TimeWindow(
                    start=_normalize_hhmm(item.get("start", "08:00")),
                    end=_normalize_hhmm(item.get("end", "22:00")),
                )
            )
    if not windows:
        windows = [TimeWindow()]

    def as_bool(key: str, default: bool) -> bool:
        value = section.get(key, default)
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {"1", "true", "yes", "on"}

    def as_int(key: str, default: int) -> int:
        try:
            return int(section.get(key, default))
        except (TypeError, ValueError):
            return default

    group_ids = section.get("group_ids") or []
    if isinstance(group_ids, str):
        group_ids = [group_ids]

    return ScheduleSettings(
        enabled=as_bool("enabled", False),
        windows=windows,
        interval_min=as_int("interval_min", 5),
        interval_max=as_int("interval_max", 15),
        group_ids=[str(item).strip() for item in group_ids if str(item).strip()],
        run_crawl=as_bool("run_crawl", True),
        run_download=as_bool("run_download", True),
    )


def save_schedule_settings(settings: ScheduleSettings) -> None:
    path = get_schedule_config_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    min_val = max(1, min(settings.interval_min, settings.interval_max))
    max_val = max(min_val, settings.interval_max)
    lines = [
        "# 定时采集+下载配置（由应用设置界面生成）",
        "[schedule]",
        f"enabled = {'true' if settings.enabled else 'false'}",
        f"interval_min = {min_val}",
        f"interval_max = {max_val}",
        f"run_crawl = {'true' if settings.run_crawl else 'false'}",
        f"run_download = {'true' if settings.run_download else 'false'}",
        "group_ids = [" + ", ".join(f'"{_escape_toml_string(str(g))}"' for g in settings.group_ids) + "]",
        "",
    ]
    for window in settings.windows:
        normalized = window.normalized()
        lines.extend(
            [
                "[[schedule.windows]]",
                f'start = "{_escape_toml_string(normalized.start)}"',
                f'end = "{_escape_toml_string(normalized.end)}"',
                "",
            ]
        )
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


class ScheduleManager:
    """常驻调度器：在时间段内按随机分钟间隔触发回调。"""

    def __init__(self, trigger: Callable[[ScheduleSettings, str], Any], logger: Optional[Callable[[str], None]] = None):
        self._trigger = trigger
        self._log = logger or (lambda message: None)
        self._settings = load_schedule_settings()
        self._status = ScheduleStatus()
        self._lock = threading.Lock()
        self._task: Optional[Any] = None
        self._stop_event: Optional[Any] = None
        self._next_run_by_window: Dict[str, datetime] = {}
        self._runs_date = datetime.now().date()

    def settings(self) -> ScheduleSettings:
        with self._lock:
            return ScheduleSettings(
                enabled=self._settings.enabled,
                windows=[TimeWindow(w.start, w.end) for w in self._settings.windows],
                interval_min=self._settings.interval_min,
                interval_max=self._settings.interval_max,
                group_ids=list(self._settings.group_ids),
                run_crawl=self._settings.run_crawl,
                run_download=self._settings.run_download,
            )

    def status(self) -> ScheduleStatus:
        with self._lock:
            return ScheduleStatus(**asdict(self._status))

    def update_settings(self, settings: ScheduleSettings) -> Dict[str, Any]:
        settings.interval_min = max(1, min(settings.interval_min, settings.interval_max))
        settings.interval_max = max(settings.interval_min, settings.interval_max)
        settings.windows = [w.normalized() for w in settings.windows]
        save_schedule_settings(settings)
        with self._lock:
            self._settings = settings
            self._next_run_by_window.clear()
            self._status.last_message = "配置已更新"
        return settings.to_dict()

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        import asyncio

        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._loop(), name="schedule-manager")

    async def stop(self) -> None:
        if self._stop_event:
            self._stop_event.set()
        if self._task:
            try:
                await self._task
            except Exception:
                pass
        self._task = None
        self._stop_event = None

    def _current_window(self, now: datetime) -> Optional[TimeWindow]:
        current = now.time().replace(second=0, microsecond=0)
        for raw in self._settings.windows:
            window = raw.normalized()
            start = _parse_hhmm(window.start)
            end = _parse_hhmm(window.end)
            if not start or not end:
                continue
            if start <= end:
                if start <= current < end:
                    return window
            else:  # 跨午夜，例如 22:00-06:00
                if current >= start or current < end:
                    return window
        return None

    def _random_delay(self) -> timedelta:
        minimum = max(1, self._settings.interval_min)
        maximum = max(minimum, self._settings.interval_max)
        return timedelta(minutes=random.randint(minimum, maximum))

    async def _loop(self) -> None:
        import asyncio

        assert self._stop_event is not None
        self._log("定时调度器已启动")
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=20)
                break
            except asyncio.TimeoutError:
                pass

            try:
                settings = self.settings()
                with self._lock:
                    self._status.running = settings.enabled
                if not settings.enabled:
                    with self._lock:
                        self._status.active_window = None
                        self._status.next_run_at = None
                        self._next_run_by_window.clear()
                    continue

                now = datetime.now()
                if now.date() != self._runs_date:
                    self._runs_date = now.date()
                    with self._lock:
                        self._status.runs_today = 0

                window = self._current_window(now)
                if not window:
                    with self._lock:
                        self._status.active_window = None
                        self._status.next_run_at = None
                        self._next_run_by_window.clear()
                    continue

                key = f"{window.start}-{window.end}"
                should_fire = False
                with self._lock:
                    self._status.active_window = key
                    next_run = self._next_run_by_window.get(key)
                    if next_run is None:
                        next_run = now + self._random_delay()
                        self._next_run_by_window[key] = next_run
                    elif next_run <= now:
                        should_fire = True
                        next_run = now + self._random_delay()
                        self._next_run_by_window[key] = next_run
                    self._status.next_run_at = next_run.isoformat(timespec="seconds")

                if should_fire:
                    await self._fire(settings, key, now)
            except Exception as exc:
                self._log(f"定时调度异常: {exc}")

        self._log("定时调度器已停止")

    async def _fire(self, settings: ScheduleSettings, window_key: str, now: datetime) -> None:
        with self._lock:
            self._status.last_run_at = now.isoformat(timespec="seconds")
            self._status.last_message = f"触发定时任务（{window_key}）"
        self._log(f"⏰ 定时触发：{window_key}，间隔范围 {settings.interval_min}-{settings.interval_max} 分钟")
        try:
            result = self._trigger(settings, window_key)
            if hasattr(result, "__await__"):
                await result
        except Exception as exc:
            with self._lock:
                self._status.last_message = f"触发失败: {exc}"
            self._log(f"❌ 定时触发失败: {exc}")

    def mark_run(self) -> None:
        with self._lock:
            self._status.runs_today += 1
