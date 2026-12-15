"""定时采集+下载调度器。

配置独立存于 <数据目录>/schedule.toml，避免与 config.toml 的整文件覆盖互相干扰。
调度器作为常驻 asyncio 任务运行，在 configured 的多个时间段内按随机间隔触发回调。
"""

from __future__ import annotations

import json
import os
import random
import threading
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

# 面板最多展示的采集日志条数（超出后丢弃最旧的，防止文件无限增长）
MAX_RUN_LOGS = 100
# 采集日志保留天数，超过该天数的日志自动清理
LOG_RETENTION_DAYS = 7
# 被活跃任务占用等“跳过”场景的重试间隔（秒）：短间隔重试，避免长任务吃掉整段窗口
SKIP_RETRY_SECONDS = 120
# 时段已结束但一次都没跑成时的补跑重试间隔（秒）：图片入库等长任务可能横跨整个时段，
# 任务释放后应立即补跑，而不是等到下次启动
CATCH_UP_RETRY_SECONDS = 300
# 失败记录最多保留的日志行数，避免反复失败把记录文件撑大
FAILURE_LOG_LINES = 20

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
    keep_logs: bool = True
    runs_per_window: int = 1
    # 启动时补跑错过的时段：应用长期关闭后重新打开，若当天已错过的时间段
    # 尚未执行过，则立即补一次，而不是等下一个窗口。
    catch_up_missed_windows: bool = True

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["windows"] = [w.to_dict() for w in self.windows]
        return data


@dataclass
class RunLog:
    """一次定时采集的记录，与次数一一对应。"""

    at: str
    window: str = ""
    result: str = ""
    lines: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ScheduleStatus:
    running: bool = False
    active_window: Optional[str] = None
    next_run_at: Optional[str] = None
    last_run_at: Optional[str] = None
    runs_today: int = 0
    runs_total: int = 0
    last_message: str = ""
    session_runs: int = 0
    session_done: bool = False
    session_skipped: bool = False
    # 启动补跑：记录本次启动补跑了哪些时段（供前端提示与排障）
    catch_up_windows: List[str] = field(default_factory=list)
    catch_up_pending: bool = False
    logs: List[RunLog] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["logs"] = [log.to_dict() for log in self.logs]
        return data


def _parse_log_at(value: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(value))
    except (ValueError, TypeError):
        return None


def prune_expired_logs(logs: List[RunLog], now: Optional[datetime] = None) -> List[RunLog]:
    """丢弃超过保留期的采集日志；时间无法解析的记录按过期处理。"""
    reference = now or datetime.now()
    cutoff = reference - timedelta(days=LOG_RETENTION_DAYS)
    kept: List[RunLog] = []
    for log in logs:
        at = _parse_log_at(log.at)
        if at is None or at.replace(tzinfo=None) < cutoff.replace(tzinfo=None):
            continue
        kept.append(log)
    return kept[-MAX_RUN_LOGS:]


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


def get_run_history_path() -> str:
    return os.path.join(get_data_dir(), "schedule_runs.json")


def prune_session_keys(keys: Any, now: Optional[datetime] = None) -> set:
    """只保留今天/昨天/明天的时段实例键（形如 ``08:00-09:00@2026-12-15``）。

    时段实例键带日期，跨天后旧实例自动失效；这里做裁剪，避免记录文件无限增长。
    无法解析日期的键按过期处理。
    """
    reference = (now or datetime.now()).date()
    keep_days = {
        (reference - timedelta(days=1)).isoformat(),
        reference.isoformat(),
        (reference + timedelta(days=1)).isoformat(),
    }
    kept: set = set()
    for item in keys or []:
        key = str(item)
        _label, _sep, day = key.rpartition("@")
        if day in keep_days:
            kept.add(key)
    return kept


def load_run_history() -> Dict[str, Any]:
    """读取采集次数与日志；文件不存在或损坏时返回空结构。"""
    path = get_run_history_path()
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_run_history(data: Dict[str, Any]) -> None:
    path = get_run_history_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


def load_schedule_settings() -> ScheduleSettings:
    path = get_schedule_config_path()
    if not os.path.isfile(path):
        settings = ScheduleSettings()
        # 首次运行时直接落盘一份完整配置，避免出现「文件存在但缺字段」的半成品
        try:
            save_schedule_settings(settings)
        except Exception:
            pass
        return settings
    try:
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
    except Exception:
        return ScheduleSettings()
    section = raw.get("schedule") or {}
    if not isinstance(section, dict):
        section = {}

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

    settings = ScheduleSettings(
        enabled=as_bool("enabled", False),
        windows=windows,
        interval_min=as_int("interval_min", 5),
        interval_max=as_int("interval_max", 15),
        group_ids=[str(item).strip() for item in group_ids if str(item).strip()],
        run_crawl=as_bool("run_crawl", True),
        run_download=as_bool("run_download", True),
        keep_logs=as_bool("keep_logs", True),
        runs_per_window=max(1, as_int("runs_per_window", 1)),
        catch_up_missed_windows=as_bool("catch_up_missed_windows", True),
    )

    # 老版本写出的 schedule.toml 会缺少后来新增的字段（例如 runs_per_window），
    # 读取时虽有默认值兜底，但文件里看不到该配置，用户也没法判断「到底生效了没」。
    # 这里检测缺失键并回写一份完整配置，让磁盘内容与默认行为保持一致。
    missing = _missing_schedule_keys(section)
    if missing:
        try:
            save_schedule_settings(settings)
        except Exception as exc:
            # 回写失败不影响本次读取结果，只记录原因
            print(f"⚠️ 补全 schedule.toml 失败: {exc}")

    return settings


# schedule.toml 中应出现的全部标量键（windows 单独处理）
_SCHEDULE_SCALAR_KEYS = (
    "enabled", "interval_min", "interval_max", "run_crawl", "run_download",
    "keep_logs", "runs_per_window", "catch_up_missed_windows", "group_ids",
)


def _missing_schedule_keys(section: Dict[str, Any]) -> List[str]:
    """返回 schedule.toml 中缺失的键名（不含 windows）。"""
    return [key for key in _SCHEDULE_SCALAR_KEYS if key not in section]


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
        f"keep_logs = {'true' if settings.keep_logs else 'false'}",
        f"runs_per_window = {max(1, settings.runs_per_window)}",
        f"catch_up_missed_windows = {'true' if settings.catch_up_missed_windows else 'false'}",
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
        # 重启后立即反映持久化的启用状态与采集历史，避免前端在首个调度周期前显示“已停止”
        history = load_run_history()
        today = datetime.now().date().isoformat()
        history_date = str(history.get("date") or "")
        logs: List[RunLog] = []
        for item in (history.get("logs") or [])[:MAX_RUN_LOGS]:
            if isinstance(item, dict):
                logs.append(
                    RunLog(
                        at=str(item.get("at") or ""),
                        window=str(item.get("window") or ""),
                        result=str(item.get("result") or ""),
                        lines=[str(line) for line in (item.get("lines") or [])],
                    )
                )
        logs = prune_expired_logs(logs)
        # 已手动停止的时段实例（含日期），重启后仍保持跳过，次日新实例自动失效
        self._skipped_sessions = set(str(item) for item in (history.get("skipped_sessions") or []))
        self._status = ScheduleStatus(
            running=self._settings.enabled,
            runs_today=int(history.get("runs_today", 0)) if history_date == today else 0,
            runs_total=int(history.get("runs_total", 0)),
            logs=logs,
        )
        self._lock = threading.Lock()
        self._task: Optional[Any] = None
        self._stop_event: Optional[Any] = None
        self._next_run_by_window: Dict[str, datetime] = {}
        self._active_session_key: Optional[str] = None
        # 本次进程内已经触发过的时段实例（含启动补跑），用于避免重复补跑。
        # 必须从历史恢复：否则每次重启都会把当天已跑完的时段再补一遍
        # （实测重启两次 → 同一 08:00-09:00 被重复采集两次，附带两次平台 1059）。
        self._fired_sessions: set = prune_session_keys(history.get("fired_sessions"))
        # 已记录过“跳过”的时段实例，避免短间隔重试时刷屏采集日志
        self._skip_logged_sessions: set = set()
        self._runs_date = datetime.now().date()
        # 启动补跑只做一次：进程生命周期内不再重复补
        self._catch_up_done = False
        # 下一次允许尝试补跑的时间；None 表示本次评估即可检查
        self._catch_up_next_at: Optional[datetime] = None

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
                keep_logs=self._settings.keep_logs,
                runs_per_window=self._settings.runs_per_window,
                catch_up_missed_windows=self._settings.catch_up_missed_windows,
            )

    def status(self) -> ScheduleStatus:
        with self._lock:
            return ScheduleStatus(
                running=self._status.running,
                active_window=self._status.active_window,
                next_run_at=self._status.next_run_at,
                last_run_at=self._status.last_run_at,
                runs_today=self._status.runs_today,
                runs_total=self._status.runs_total,
                last_message=self._status.last_message,
                session_runs=self._status.session_runs,
                session_done=self._status.session_done,
                session_skipped=self._status.session_skipped,
                catch_up_windows=list(self._status.catch_up_windows),
                catch_up_pending=self._status.catch_up_pending,
                logs=[RunLog(**asdict(log)) for log in self._status.logs],
            )

    def update_settings(self, settings: ScheduleSettings) -> Dict[str, Any]:
        settings.interval_min = max(1, min(settings.interval_min, settings.interval_max))
        settings.interval_max = max(settings.interval_min, settings.interval_max)
        settings.runs_per_window = max(1, settings.runs_per_window)
        settings.windows = [w.normalized() for w in settings.windows]
        save_schedule_settings(settings)
        with self._lock:
            self._settings = settings
            self._next_run_by_window.clear()
            self._active_session_key = None
            self._status.session_runs = 0
            self._status.session_done = False
            self._status.last_message = "配置已更新"
        return settings.to_dict()

    def skip_current_session(self) -> Optional[str]:
        """停止当前时段当日采集（用户手动）。返回被跳过的时段描述，非时段内返回 None。

        跳过的时段实例含日期标识，重启后仍有效，次日新时段自动恢复。
        """
        now = datetime.now()
        window = self._current_window(now)
        if not window:
            return None
        session_key = self._window_session_key(window, now)
        key = f"{window.start}-{window.end}"
        with self._lock:
            self._skipped_sessions.add(session_key)
            self._active_session_key = session_key
            self._status.active_window = key
            self._status.session_skipped = True
            self._status.session_done = True
            self._status.next_run_at = None
            self._status.last_message = f"已停止本时段采集（{key}，当日有效）"
            self._append_log_locked(
                RunLog(at=now.isoformat(timespec="seconds"), window=key, result="⏹ 已手动停止本时段")
            )
            self._persist_history_locked()
        self._log(f"⏹ 手动停止本时段采集：{key}")
        return key

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        import asyncio

        # 启动时把清理后的日志写回磁盘，确保一周外的记录被真正删除
        with self._lock:
            self._status.logs = prune_expired_logs(self._status.logs)
            self._persist_history_locked()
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

    def _window_session_key(self, window: TimeWindow, now: datetime) -> str:
        """时段实例标识：同一时段每天一次；跨午夜时段用其起始日区分。"""
        start = _parse_hhmm(window.start)
        end = _parse_hhmm(window.end)
        day = now.date()
        if start and end and start > end and now.time() < end:
            # 处于跨午夜时段的“下半段”（次日凌晨），归属前一天的时段实例
            day = day - timedelta(days=1)
        return f"{window.start}-{window.end}@{day.isoformat()}"

    def _window_bounds(self, window: TimeWindow, day: date) -> Optional[Tuple[datetime, datetime]]:
        """返回该时段在指定日期的 (开始, 结束) 绝对时间；跨午夜时结束落在次日。"""
        start = _parse_hhmm(window.start)
        end = _parse_hhmm(window.end)
        if not start or not end:
            return None
        begin = datetime.combine(day, start)
        finish = datetime.combine(day, end)
        if finish <= begin:
            # 跨午夜：结束时间推到次日（start == end 视为整段 24 小时）
            finish += timedelta(days=1)
        return begin, finish

    def _missed_sessions(
        self, settings: ScheduleSettings, now: datetime
    ) -> List[Tuple[TimeWindow, str, datetime, datetime]]:
        """找出“今天已经开始且已经整体结束、但从未执行过”的时段实例。

        返回 (window, session_key, 开始时间, 结束时间)。

        只判断“今天”的时段实例：
        - 跨午夜时段（如 22:00-06:00）在凌晨属于昨天的实例，此时它仍在进行中
          （结束时间 > now），不会被当成错过；到了晚上 22:00 之后是今天的新实例，
          同样还没结束。因此不需要额外回看昨天，也就不会把昨天的时段重复补跑。
        - 尚未开始的时段（开始时间 > now）不算错过，它会在到达时由常规调度处理。
        """
        if not settings.catch_up_missed_windows:
            return []
        missed: List[Tuple[TimeWindow, str, datetime, datetime]] = []
        today = now.date()
        for raw in settings.windows:
            window = raw.normalized()
            bounds = self._window_bounds(window, today)
            if not bounds:
                continue
            begin, finish = bounds
            if begin > now or finish > now:
                # 尚未开始，或仍在进行中：交给常规调度在时段内处理
                continue
            session_key = f"{window.start}-{window.end}@{today.isoformat()}"
            if session_key in self._skipped_sessions:
                # 用户已手动停止该时段（当日），不补跑
                continue
            missed.append((window, session_key, begin, finish))
        # 按结束时间升序补跑，保证“先错过的先补”
        missed.sort(key=lambda item: item[3])
        return missed

    def _is_session_recorded_locked(self, session_key: str) -> bool:
        """本次进程内该时段实例是否已触发过（或已被手动跳过）。调用方需持有 self._lock。"""
        return session_key in self._fired_sessions or session_key in self._skipped_sessions

    def mark_session_fired(self, session_key: str) -> None:
        """外部（任务完成回调）确认某时段实例已执行，补跑逻辑不再重复处理。"""
        with self._lock:
            self._fired_sessions.add(session_key)

    def _random_delay(self) -> timedelta:
        minimum = max(1, self._settings.interval_min)
        maximum = max(minimum, self._settings.interval_max)
        return timedelta(minutes=random.randint(minimum, maximum))

    async def _loop(self) -> None:
        import asyncio

        assert self._stop_event is not None
        self._log("定时调度器已启动")
        first_pass = True
        while not self._stop_event.is_set():
            # 重启后先立即评估一次，让状态/时段/下次触发时间无需等待首个 20s 周期
            if first_pass:
                first_pass = False
            else:
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=20)
                    break
                except asyncio.TimeoutError:
                    pass

            try:
                await self._evaluate_once()
            except Exception as exc:
                self._log(f"定时调度异常: {exc}")

        self._log("定时调度器已停止")

    async def _evaluate_once(self) -> None:
        """执行一次调度评估：时段内按随机等待后采集一次，采集后本时段不再触发。"""
        settings = self.settings()
        with self._lock:
            self._status.running = settings.enabled
        if not settings.enabled:
            with self._lock:
                self._status.active_window = None
                self._status.next_run_at = None
                self._status.session_runs = 0
                self._status.session_done = False
                self._active_session_key = None
                self._next_run_by_window.clear()
            return

        now = datetime.now()
        if now.date() != self._runs_date:
            with self._lock:
                self._runs_date = now.date()
                self._status.runs_today = 0
                self._status.logs = prune_expired_logs(self._status.logs, now)
                # 清理过期的时段实例标记（跨午夜时段可能归属昨日，故保留今明两日）
                keep_days = {(now.date() - timedelta(days=1)).isoformat(), now.date().isoformat(), (now.date() + timedelta(days=1)).isoformat()}
                self._skipped_sessions = {
                    item for item in self._skipped_sessions
                    if any(item.endswith(f"@{day}") for day in keep_days)
                }
                self._skip_logged_sessions = {
                    item for item in self._skip_logged_sessions
                    if any(item.endswith(f"@{day}") for day in keep_days)
                }
                self._fired_sessions = prune_session_keys(self._fired_sessions, now)
                # 跨天后重新允许一次补跑，覆盖“应用连续运行但某时段整天未触发”
                self._catch_up_done = False
                self._catch_up_next_at = None
                self._status.catch_up_windows = []
                self._persist_history_locked()

        # 补跑已整体过去、且从未执行过的时段：
        # - 启动时（以及跨天后）立刻补一次，避免应用在时段外启动导致整天不采集；
        # - 时段内被长任务（如图片入库）占用、到点结束仍没跑成时，任务释放后按
        #   CATCH_UP_RETRY_SECONDS 继续重试，不再等到下次启动。
        if settings.catch_up_missed_windows:
            with self._lock:
                catch_up_due = self._catch_up_next_at is None or now >= self._catch_up_next_at
            if catch_up_due:
                catch_up_status = await self._catch_up_missed(settings, now)
                with self._lock:
                    if catch_up_status == "skipped":
                        self._catch_up_next_at = now + timedelta(seconds=CATCH_UP_RETRY_SECONDS)
                    elif catch_up_status == "none":
                        self._catch_up_next_at = None
                    else:
                        self._catch_up_next_at = now + timedelta(seconds=CATCH_UP_RETRY_SECONDS)

        window = self._current_window(now)
        if not window:
            with self._lock:
                self._status.active_window = None
                self._status.next_run_at = None
                self._status.session_runs = 0
                self._status.session_done = False
                self._active_session_key = None
                self._next_run_by_window.clear()
            return

        key = f"{window.start}-{window.end}"
        session_key = self._window_session_key(window, now)
        should_fire = False
        with self._lock:
            self._status.active_window = key
            # 进入新的时段实例（每天一次，跨午夜按起始日）：复位本时段采集进度
            if self._active_session_key != session_key:
                self._active_session_key = session_key
                self._next_run_by_window.clear()
                self._status.session_runs = 0
                self._status.session_done = False
                self._status.session_skipped = session_key in self._skipped_sessions
                self._status.next_run_at = None

            if self._status.session_skipped:
                # 本时段被手动停止（当日有效），不再采集
                self._status.next_run_at = None
                return

            if self._status.session_done:
                # 本时段已达到配置次数，停止本次采集，等待下一个时段自动复位
                self._status.next_run_at = None
                return

            next_run = self._next_run_by_window.get(session_key)
            if next_run is None:
                next_run = now + self._random_delay()
                self._next_run_by_window[session_key] = next_run
            elif next_run <= now:
                should_fire = True
            self._status.next_run_at = None if should_fire else next_run.isoformat(timespec="seconds")

        if should_fire:
            status = await self._fire(settings, key, now, session_key)
            with self._lock:
                if status == "started":
                    # 成功启动一次采集：累计本时段次数，未达配置次数则重新随机排期继续
                    self._status.session_runs += 1
                    target = max(1, settings.runs_per_window)
                    if self._status.session_runs >= target:
                        self._status.session_done = True
                        self._status.next_run_at = None
                    else:
                        self._next_run_by_window.pop(session_key, None)
                        self._status.next_run_at = None
                elif status == "skipped":
                    # 被活跃任务占用等：短间隔重试，避免长任务吃掉整段窗口
                    retry_at = now + timedelta(seconds=SKIP_RETRY_SECONDS)
                    self._next_run_by_window[session_key] = retry_at
                    self._status.next_run_at = retry_at.isoformat(timespec="seconds")
                else:
                    # 触发异常：本时段稍后重试，重新随机排期
                    self._next_run_by_window.pop(session_key, None)
                    self._status.next_run_at = None

    async def _catch_up_missed(self, settings: ScheduleSettings, now: datetime) -> str:
        """补跑今天已彻底过去、且尚未执行过的时段。

        返回 started / skipped / none，由调用方决定下一次检查时间：
        - started：本次起了一次补跑（其余错过的时段留到下一轮）；
        - skipped：被活跃任务占用或无可用群组，稍后按 CATCH_UP_RETRY_SECONDS 重试；
        - none：当前没有需要补跑的时段。

        每个时段实例是否已执行由 ``_fired_sessions``（进程内）与
        ``_skipped_sessions``（用户手动停止）共同判断。
        """
        if not settings.catch_up_missed_windows:
            return "none"

        with self._lock:
            self._status.catch_up_pending = False

        missed = self._missed_sessions(settings, now)
        if not missed:
            return "none"

        # 逐个补跑：同一时刻只补一个时段，避免同时起多个采集任务争抢群锁。
        for window, session_key, begin, _finish in missed:
            with self._lock:
                if self._is_session_recorded_locked(session_key):
                    continue
            label = f"{window.start}-{window.end}"
            status = await self._fire(settings, label, now, session_key)
            if status == "started":
                entry = f"{label}@{begin.date().isoformat()}"
                with self._lock:
                    self._fired_sessions.add(session_key)
                    if entry not in self._status.catch_up_windows:
                        self._status.catch_up_windows.append(entry)
                    self._status.last_message = f"已补跑错过的时段 {label}"
                    self._append_log_locked(
                        RunLog(
                            at=now.isoformat(timespec="seconds"),
                            window="补跑",
                            result="已补跑错过的时段：" + "、".join(self._status.catch_up_windows),
                        )
                    )
                    self._persist_history_locked()
                self._log(
                    f"⏰ 补跑错过的时段：{label}（原定 {begin.strftime('%H:%M')} 已结束），现在补采一次"
                )
                return "started"
            with self._lock:
                # 有活跃任务/无可用群组/触发异常：不标记已执行，交给调用方稍后重试
                self._status.catch_up_pending = True
            return "skipped"

        return "none"

    async def _fire(
        self,
        settings: ScheduleSettings,
        window_key: str,
        now: datetime,
        session_key: str = "",
    ) -> str:
        """触发一次采集；返回 started / skipped / failed 供调用方决定后续排期。"""
        self._log(f"⏰ 定时触发：{window_key}，间隔范围 {settings.interval_min}-{settings.interval_max} 分钟")
        try:
            result = self._trigger(settings, window_key, session_key)
            if hasattr(result, "__await__"):
                result = await result
            reason = ""
            if result is False:
                reason = "已有活跃任务或无可用群组"
            elif isinstance(result, str):
                reason = result.strip()
            if reason:
                self._note_skip(window_key, reason)
                return "skipped"
            with self._lock:
                self._status.last_run_at = now.isoformat(timespec="seconds")
                self._status.last_message = f"触发定时任务（{window_key}）"
            return "started"
        except Exception as exc:
            with self._lock:
                self._status.last_message = f"触发失败: {exc}"
            self._log(f"❌ 定时触发失败: {exc}")
            return "failed"

    def _note_skip(self, window_key: str, reason: str) -> None:
        """记录一次跳过：每个时段实例只写一条日志，避免短间隔重试刷屏。"""
        now = datetime.now()
        retry_minutes = max(1, SKIP_RETRY_SECONDS // 60)
        with self._lock:
            self._status.last_message = f"本时段跳过：{window_key}（{reason}），约 {retry_minutes} 分钟后重试"
            session_key = self._active_session_key or window_key
            if session_key not in self._skip_logged_sessions:
                self._skip_logged_sessions.add(session_key)
                self._append_log_locked(
                    RunLog(
                        at=now.isoformat(timespec="seconds"),
                        window=window_key,
                        result=f"⏸ 跳过：{reason}",
                    )
                )
                self._persist_history_locked()
        self._log(f"⏸ 定时任务跳过：{window_key}（{reason}）")

    def mark_run(
        self,
        window: str = "",
        result: str = "",
        lines: Optional[List[str]] = None,
    ) -> None:
        """记录一次采集完成：总/今日次数 +1，开启保留日志时追加一条对应记录。"""
        now = datetime.now()
        with self._lock:
            if now.date() != self._runs_date:
                self._runs_date = now.date()
                self._status.runs_today = 0
            self._status.runs_today += 1
            self._status.runs_total += 1
            self._append_log_locked(
                RunLog(
                    at=now.isoformat(timespec="seconds"),
                    window=window,
                    result=result,
                    lines=list(lines or []),
                )
            )
            self._persist_history_locked()

    def _release_attempt_locked(self, message: str) -> None:
        """回滚本次时段计数并清除排期，让调度器重新随机排期。调用方须持有 self._lock。"""
        if self._status.session_runs > 0:
            self._status.session_runs -= 1
        self._status.session_done = False
        self._status.next_run_at = None
        session_key = self._active_session_key
        if session_key:
            self._next_run_by_window.pop(session_key, None)
        self._status.last_message = message

    def report_run_result(
        self,
        success: bool,
        window: str = "",
        result: str = "",
        lines: Optional[List[str]] = None,
        empty_run: bool = False,
        session_key: str = "",
    ) -> None:
        """任务执行完成回调。

        成功且有新增：计入本时段次数并持久化。
        空采（完成但最新话题时间未推进）：照常记录日志，但不消耗本时段次数，
        清除排期让调度器按随机间隔继续重试，直到窗口结束。
        失败：回滚本时段计数并保留重试机会。
        """
        if session_key:
            # 该时段实例已有执行结果：启动补跑不应再重复补跑它
            with self._lock:
                self._fired_sessions.add(session_key)
        if success:
            self.mark_run(window=window, result=result, lines=lines)
        else:
            with self._lock:
                self._release_attempt_locked(f"本时段采集失败，将重试：{window}")
                # 失败也写进采集记录：否则面板只显示“今日 0 次”，看不出失败原因
                self._append_log_locked(
                    RunLog(
                        at=datetime.now().isoformat(timespec="seconds"),
                        window=window,
                        result=f"❌ 失败：{result or '未完成'}",
                        lines=[str(line) for line in (lines or [])][-FAILURE_LOG_LINES:],
                    )
                )
                self._persist_history_locked()
            self._log(f"❌ 定时采集失败，保留本时段重试机会：{window}")
            return

        if not empty_run:
            return

        with self._lock:
            self._release_attempt_locked(f"本时段空采，未消耗次数，将按间隔重试：{window}")
        self._log(f"↻ 本时段空采，不消耗次数，按间隔继续重试：{window}")

    def _append_log_locked(self, log: RunLog) -> None:
        """追加一条采集记录（不改变今日/累计次数）。调用方须持有 self._lock。"""
        if not self._settings.keep_logs:
            return
        self._status.logs.append(log)
        self._status.logs = prune_expired_logs(self._status.logs)

    def _persist_history_locked(self) -> None:
        """在持有 self._lock 时把次数与日志写入磁盘。"""
        try:
            save_run_history(
                {
                    "date": self._runs_date.isoformat(),
                    "runs_today": self._status.runs_today,
                    "runs_total": self._status.runs_total,
                    "logs": [log.to_dict() for log in self._status.logs],
                    "skipped_sessions": sorted(self._skipped_sessions),
                    "fired_sessions": sorted(self._fired_sessions),
                }
            )
        except Exception as exc:
            self._log(f"保存采集记录失败: {exc}")
