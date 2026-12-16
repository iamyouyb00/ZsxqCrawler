"""任务框架：任务生命周期、日志窗口、SSE 广播、后台线程/协程登记、出网并发闸。

从 main.py 抽出的骨架层（第七刀 1/3）。此前每个业务域搬走时都要把「任务五件套」当依赖
注入，注入关系反复反向；抽成本模块后各域直接 import 稳定函数即可。

状态容器不在这里新建：任务表、日志窗口、组任务互斥、后台线程登记、出网事件全部定义在
runtime_state.py，本模块与 main 引用的是同一批对象，不会出现「两份可变状态」。
仍然住在 main 的两项能力（专栏时间进度校验、群缓存失效）用 configure() 注入。
"""

from __future__ import annotations

import asyncio
import re
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

from . import crawler_registry
from . import outbound_queue
from .logger_config import (
    list_task_log_files,
    log_error,
    log_info,
    log_task_event,
    log_warning,
    read_task_log_file,
    redact_sensitive,
)
from .runtime_settings import load_runtime_settings
from .runtime_state import (
    MAX_RETAINED_FINISHED_TASKS,
    RESTORED_TASK_LOG_LIMIT,
    TASK_LOG_MEMORY_LIMIT,
    _GROUP_EXCLUSIVE_TASK_TYPES,
    _active_group_tasks,
    _background_asyncio_task_ids,
    _background_asyncio_tasks,
    _background_threads,
    _background_threads_lock,
    _group_mutations_in_progress,
    _shutdown_event,
    _task_worker_events,
    bump_data_revision,
    current_tasks,
    next_task_sequence,
    file_downloader_instances,
    task_log_metadata,
    task_log_offsets,
    task_log_sequences,
    task_logs,
    task_pause_events,
    task_state_lock,
    task_stop_flags,
)
from .task_params_store import save_task_params
from .validators import validate_group_id
from .zsxq_interactive_crawler import load_config


def _runtime_settings() -> Dict[str, Any]:
    """读取 [runtime] 段（进程内 2 秒缓存，由 runtime_settings 负责）。"""
    return load_runtime_settings(load_config)


def create_task(
    task_type: str,
    description: str,
    group_id: Optional[str] = None,
    group_ids: Optional[List[str]] = None,
    reserve_groups: bool = True,
    params: Optional[Dict[str, Any]] = None,
) -> str:
    """创建新任务；同群采集/下载任务原子互斥，返回 409 而非静默并发。

    `params` 为该任务的完整请求参数（可传 Pydantic 模型或 dict）。它会被写入
    配置库的 `task_params` 表，使重启后仍能回答「上次用的什么参数」。
    """
    normalized_group_id: Optional[str] = None
    if group_id is not None:
        raw_group_id = str(group_id)
        # 定时多群任务使用显示文案；真实群组 ID 必须通过 group_ids 校验并登记。
        if task_type == "scheduled_cycle" and re.fullmatch(r"\d+ 个群组", raw_group_id):
            normalized_group_id = raw_group_id
        else:
            normalized_group_id = validate_group_id(raw_group_id)

    normalized_group_ids: List[str] = []
    if group_ids is not None:
        normalized_group_ids = list(dict.fromkeys(validate_group_id(item) for item in group_ids))

    exclusive_group_ids = normalized_group_ids or (
        [normalized_group_id]
        if task_type in _GROUP_EXCLUSIVE_TASK_TYPES
        and normalized_group_id
        and normalized_group_id.isascii()
        and normalized_group_id.isdigit()
        else []
    )

    all_group_ids = list(dict.fromkeys(normalized_group_ids + exclusive_group_ids))
    if not reserve_groups:
        exclusive_group_ids = []

    with task_state_lock:
        if _shutdown_event.is_set():
            raise HTTPException(status_code=503, detail="服务正在关闭，无法创建新任务")
        if (
            normalized_group_id in _group_mutations_in_progress
            or "*" in _group_mutations_in_progress
            or any(group in _group_mutations_in_progress for group in all_group_ids)
        ):
            raise HTTPException(status_code=409, detail="本地数据正在删除或重置，请稍后重试")
        for exclusive_group_id in exclusive_group_ids:
            active_task_id = _active_group_tasks.get(exclusive_group_id)
            if active_task_id:
                active_task = current_tasks.get(active_task_id) or {}
                if active_task.get("status") in {"pending", "running", "paused", "stopping"}:
                    raise HTTPException(
                        status_code=409,
                        detail=f"群组 {exclusive_group_id} 已有正在执行的任务: {active_task_id}",
                    )
                _active_group_tasks.pop(exclusive_group_id, None)

        task_seq = next_task_sequence()
        task_id = f"task_{task_seq}_{int(datetime.now().timestamp())}"
        current_tasks[task_id] = {
            "task_id": task_id,
            "type": task_type,
            "status": "pending",
            "message": description,
            "group_id": normalized_group_id,
            "result": None,
            "progress": None,
            "created_at": datetime.now(),
            "updated_at": datetime.now(),
            "started_at": None,
        }
        if all_group_ids:
            current_tasks[task_id]["group_ids"] = all_group_ids
        # 参数同时进内存与数据库：内存供本次运行查询，数据库供重启后追溯
        if params is not None:
            current_tasks[task_id]["params"] = params
        task_logs[task_id] = []
        task_log_sequences[task_id] = 0
        task_stop_flags[task_id] = False
        pause_event = threading.Event()
        pause_event.set()  # set=运行中；clear=已暂停
        task_pause_events[task_id] = pause_event
        if reserve_groups:
            for exclusive_group_id in exclusive_group_ids:
                _active_group_tasks[exclusive_group_id] = task_id
        else:
            # 采集完成后自动入库复用父任务的群租约，避免父任务退出后出现并发空窗。
            for group in all_group_ids:
                owner_id = _active_group_tasks.get(group)
                owner = current_tasks.get(owner_id, {})
                if owner_id and owner.get("status") in {"pending", "running", "paused", "stopping"}:
                    if group in {str(item) for item in (owner.get("group_ids") or [])}:
                        _active_group_tasks[group] = task_id

    # 参数落库放在锁外：SQLite 写入不应延长任务状态锁的持有时间
    if params is not None:
        try:
            save_task_params(
                task_id,
                task_type,
                params=params,
                group_id=normalized_group_id,
                group_ids=all_group_ids,
            )
        except Exception as exc:
            log_warning(f"写入任务参数失败: task_id={task_id}, error={exc}")

    add_task_log(task_id, f"任务创建: {description}")
    return task_id


_PROGRESS_PAGE_RE = re.compile(r"页面\s*(\d+)\s*/\s*(\d+)")


_PROGRESS_DOWNLOAD_RE = re.compile(r"【\s*(\d+)\s*/\s*(\d+)\s*】")


_PROGRESS_DOWNLOAD_SEQUENTIAL_RE = re.compile(r"【第\s*(\d+)\s*个文件】")


_PROGRESS_PAGE_ONLY_RE = re.compile(r"(?:检查)?页面\s*(\d+)")


def set_task_progress(
    task_id: str,
    *,
    percent: Optional[float] = None,
    current: Optional[int] = None,
    total: Optional[int] = None,
    unit: str = "",
) -> None:
    """显式设置任务进度（用于按阶段/群组分摊进度的任务，如多群定时任务）。"""
    task = current_tasks.get(task_id)
    if not task:
        return
    task["progress"] = {
        "percent": percent,
        "current": current,
        "total": total,
        "unit": unit,
    }


def _update_task_progress_from_log(task_id: str, log_message: str) -> None:
    """从任务日志中解析进度并写入 current_tasks，供前端渲染真实进度条。

    爬虫按 `页面 3/10`、`检查页面 3`（无限爬取无总量）输出，
    下载器按 `【3/10】`、`【第3个文件】` 输出；无法确定总量时 percent 为 None。
    多群定时任务有自己的按群进度，跳过页面级解析以免进度倒退。
    """
    task = current_tasks.get(task_id)
    if not task or task.get("status") in ("completed", "failed", "cancelled"):
        return
    # 多群定时任务由 run_scheduled_cycle_task 按“已完成群组数”上报，避免每群从页面 1 重新计数
    if task.get("type") == "scheduled_cycle":
        return

    message = str(log_message)
    current: Optional[int] = None
    total: Optional[int] = None
    unit = ""

    match = _PROGRESS_PAGE_RE.search(message)
    if match:
        current, total, unit = int(match.group(1)), int(match.group(2)), "页"
    else:
        match = _PROGRESS_DOWNLOAD_RE.search(message)
        if match:
            current, total, unit = int(match.group(1)), int(match.group(2)), "个文件"
        else:
            match = _PROGRESS_DOWNLOAD_SEQUENTIAL_RE.search(message)
            if match:
                current, unit = int(match.group(1)), "个文件"
            else:
                match = _PROGRESS_PAGE_ONLY_RE.search(message)
                if match:
                    current, unit = int(match.group(1)), "页"

    if current is None or current <= 0:
        return

    previous = task.get("progress") or {}
    # 重试/无限爬取日志不带总量时沿用已知总量，避免进度条回退成不确定态
    if total is None and previous.get("total") and previous.get("unit") == unit:
        total = int(previous["total"])

    # 同一阶段内进度只允许前进；单位变化（如采集页→下载文件）视为新阶段，允许重新计数
    previous_current = previous.get("current")
    if previous_current is not None and previous.get("unit") == unit and current < int(previous_current):
        return

    percent = round(min(100.0, current * 100.0 / total), 1) if total and total > 0 else None
    task["progress"] = {
        "percent": percent,
        "current": current,
        "total": total,
        "unit": unit,
    }


def add_task_log(task_id: str, log_message: str, group_id: Optional[str] = None):
    """添加任务日志；group_id 用于覆盖落盘归属（多群任务按当前处理的群记录）。"""
    log_message = redact_sensitive(log_message)
    timestamp = datetime.now().strftime("%H:%M:%S")
    formatted_log = f"[{timestamp}] {log_message}"
    with task_state_lock:
        logs = task_logs.setdefault(task_id, [])
        logs.append(formatted_log)
        # 绝对序号 = 该任务累计写入条数（内存可能已被裁剪，不能用 len(logs) 推算）
        task_log_sequences[task_id] = task_log_sequences.get(task_id, 0) + 1
        task_info = current_tasks.get(task_id, {})
        _update_task_progress_from_log(task_id, log_message)
        _trim_task_log_memory_locked(task_id)

    log_level = _infer_task_log_level(log_message)
    try:
        log_task_event(
            task_id,
            log_message,
            level=log_level,
            group_id=group_id if group_id is not None else task_info.get("group_id"),
            task_type=task_info.get("type"),
        )
    except Exception as exc:
        # 任务日志落盘失败不能影响任务本身，错误仍尽量写入全局日志。
        log_error(f"写入任务日志失败: task_id={task_id}, error={exc}", exception=exc)

    # SSE 当前采用有界轮询，保留扩展点供后续主动广播。
    broadcast_log(task_id, formatted_log)


def _restore_task_logs_from_disk(days: int = 7, limit: int = 500) -> None:
    """启动时从磁盘恢复最近任务日志，避免重启后历史日志与历史入口全部为空。

    每个任务只载入最后 `RESTORED_TASK_LOG_LIMIT` 条，避免历史日志把内存撑满；
    `task_log_sequences` 记录该任务的真实总条数，SSE 仍按绝对序号续传。
    """
    restored = 0
    try:
        for task_id, _path, mtime in list_task_log_files(days=days, limit=limit):
            if task_logs.get(task_id):
                continue
            entries = read_task_log_file(task_id, days=days)
            if not entries:
                continue

            task_logs[task_id] = []
            task_log_sequences[task_id] = 0
            for entry in entries[-RESTORED_TASK_LOG_LIMIT:]:
                ts = entry.get("timestamp", "")
                short_ts = ts[11:19] if len(ts) >= 19 else datetime.fromtimestamp(mtime).strftime("%H:%M:%S")
                task_logs[task_id].append(f"[{short_ts}] {entry['message']}")
            task_log_sequences[task_id] = len(entries)

            metadata = next(
                (entry for entry in entries if entry.get("group_id") not in (None, "", "-")),
                None,
            ) or entries[0]
            created_at = datetime.fromtimestamp(mtime)
            for entry in entries:
                raw_ts = entry.get("timestamp", "")
                if len(raw_ts) >= 19:
                    try:
                        created_at = datetime.strptime(raw_ts[:19], "%Y-%m-%d %H:%M:%S")
                        break
                    except ValueError:
                        continue
            task_log_metadata[task_id] = {
                "task_id": task_id,
                "type": metadata.get("task_type") if metadata.get("task_type") != "-" else None,
                "group_id": metadata.get("group_id") if metadata.get("group_id") != "-" else None,
                "status": "unknown",
                "created_at": created_at,
                "message": f"历史任务日志（{len(entries)} 条）",
            }
            restored += 1
    except Exception as exc:
        log_warning(f"恢复历史任务日志失败: {exc}")
    if restored:
        log_info(f"已从磁盘恢复 {restored} 个任务的历史日志")


_COUNTED_FAILURE_PATTERN = re.compile(
    r"(?:失败|错误|failed)\s*[:：='\"]{0,3}\s*(\d+)", re.IGNORECASE
)

# 「正在重试」的过程播报：``⚠️ 命中全局重试错误码 1059，等待2秒后重试 (第1/10次)``
# 含「错误」二字，但它是过程信息不是终态失败。判据是「重试次数不是终态表述」：
# 命中全局重试 / 等待 N 秒后重试 / 重试成功 / 第 x/y 次。
_RETRY_PROGRESS_PATTERN = re.compile(
    r"(?:命中全局重试|等待\s*\d+\s*秒?\s*后\s*重试|重试成功|第\s*\d+\s*/\s*\d+\s*次)",
    re.IGNORECASE,
)


def _infer_task_log_level(log_message: str) -> str:
    """根据任务日志内容推断日志级别，便于错误文件聚合。

    两类「看着像错误、其实是正常收尾」的行必须放行：

    - 统计行里的 0：``已处理 50，入库 50，失败 0``、``{'failed': 0, ...}``
      这类完成汇总含 ``失败/错误/failed`` 字样，只有计数 > 0 才算错误；
    - 「本轮没采到新话题」：``采集完成，但本地最新话题时间未推进……请检查``
      含「异常」二字，但平台本来就可能没有新帖，记为 WARNING 即可。

    否则正常跑完的任务会把错误日志刷满，真故障反而被淹没。
    """
    message = str(log_message)
    lowered = message.lower()
    counted_failures = [int(count) for count in _COUNTED_FAILURE_PATTERN.findall(message)]
    only_zero_counts = bool(counted_failures) and all(count == 0 for count in counted_failures)

    has_error = any(marker in message for marker in ("❌", "traceback"))
    soft_error = any(marker in message for marker in ("异常", "失败", "错误")) or any(
        marker in lowered for marker in ("failed", "error")
    )
    if not has_error and soft_error:
        has_error = not only_zero_counts
    if has_error and any(marker in message for marker in ("未推进", "未获取到新话题")):
        has_error = False
    # 「重试过程播报」不是终态失败：1059 等待重试那类行会被上面判成软错误，
    # 但它只是节流过程，记 ERROR 会让 error.log 被正常任务刷满。
    # 带 ❌ / traceback 的仍按真错误处理。
    if (
        has_error
        and _RETRY_PROGRESS_PATTERN.search(message)
        and "❌" not in message
        and "traceback" not in lowered
    ):
        has_error = False
    if has_error:
        return "ERROR"
    # 重试最终成功是正常路径（``✅ 全局重试成功: 第2次尝试…``），
    # 不能因为含「重试」二字就长期挂在 WARNING 里。
    if "重试成功" in message:
        return "INFO"
    if any(marker in message for marker in ("⚠️", "警告", "重试")) or any(
        marker in lowered for marker in ("warning", "retry")
    ):
        return "WARNING"
    return "INFO"


def broadcast_log(task_id: str, log_message: str):
    """广播日志到SSE连接"""
    # 这个函数现在主要用于存储日志，实际的SSE广播在stream端点中实现
    pass


def _trim_task_log_memory_locked(task_id: str) -> None:
    """把单任务的内存日志裁剪到尾部窗口（调用方需持有 task_state_lock）。

    完整日志仍由 `log_task_event` 落到磁盘（`output/logs/tasks/<task_id>.log`）。
    裁剪掉的前缀条数记录在 `task_log_offsets` 里，SSE 用「偏移 + 下标」还原绝对序号，
    因此裁剪不会造成重复或跳号。
    """
    logs = task_logs.get(task_id)
    if logs is None or len(logs) <= TASK_LOG_MEMORY_LIMIT:
        return
    overflow = len(logs) - TASK_LOG_MEMORY_LIMIT
    del logs[:overflow]
    task_log_offsets[task_id] = task_log_offsets.get(task_id, 0) + overflow


def _log_absolute_range(task_id: str) -> Tuple[List[str], int]:
    """返回 (内存中的日志窗口, 窗口首条的绝对序号-1)。调用方需持有 task_state_lock。"""
    logs = list(task_logs.get(task_id, []))
    return logs, task_log_offsets.get(task_id, 0)


def _retire_finished_tasks_locked() -> None:
    """终态任务太多时，把最老的从内存移出（历史日志仍可从磁盘恢复）。调用方需持有 task_state_lock。"""
    if len(current_tasks) <= MAX_RETAINED_FINISHED_TASKS:
        return
    finished = [
        (str(task.get("updated_at") or task.get("created_at") or ""), task_id)
        for task_id, task in current_tasks.items()
        if task.get("status") in {"completed", "failed", "cancelled"}
    ]
    overflow = len(current_tasks) - MAX_RETAINED_FINISHED_TASKS
    for _stamp, task_id in sorted(finished)[:max(overflow, 0)]:
        current_tasks.pop(task_id, None)


_TASK_RESULT_UNSET = object()


def update_task(
    task_id: str,
    status: str,
    message: str,
    result: Any = _TASK_RESULT_UNSET,
):
    """更新任务状态；stopping 只能收敛为 cancelled，避免停止后僵尸复活。"""
    with task_state_lock:
        task = current_tasks.get(task_id)
        if not task:
            return
        # 任何状态更新都是回收终态任务的时机，避免 current_tasks 长期只增不减
        _retire_finished_tasks_locked()
        previous_status = task.get("status")
        if previous_status in {"completed", "failed", "cancelled"}:
            return
        if previous_status == "stopping" and status in {"completed", "failed"}:
            status = "cancelled"
            message = "任务已被用户停止"
        if previous_status == "stopping" and status not in {"cancelled", "stopping"}:
            return

        now = datetime.now()
        updates: Dict[str, Any] = {
            "status": status,
            "message": message,
            "updated_at": now,
        }
        if result is not _TASK_RESULT_UNSET:
            updates["result"] = result
        if status == "running" and not task.get("started_at"):
            updates["started_at"] = now
        task.update(updates)

        if status == "completed":
            progress = dict(task.get("progress") or {})
            progress["percent"] = 100.0
            if progress.get("total"):
                progress["current"] = progress["total"]
            task["progress"] = progress

        if status in {"completed", "failed", "cancelled"}:
            # 终态任务只保留最近若干个，避免长跑后 current_tasks 无限增长
            _retire_finished_tasks_locked()

    if status in {"completed", "failed", "cancelled"}:
        # 任务收尾意味着数据可能已写入（采集/下载/入库/导入的分批提交都会留下数据），
        # 推进修订号让概览页"变了才刷"，空闲时不再周期性拉统计。
        bump_data_revision()

    add_task_log(task_id, f"状态更新: {message}")


def complete_crawl_task(
    task_id: str,
    group_id: str,
    message: str,
    result: Optional[Dict[str, Any]] = None,
) -> None:
    """统一收口采集任务完成状态，并把最新话题时间检查结果写入任务结果。

    有话题整体回滚（``errors > 0``）时不能只说「完成」：调用方以前无条件标记
    completed，用户看到「采集完成」，实际有话题没入库，属于观测缺口。这里把
    失败条数写进任务结果与消息，前端据此提示「可重试」。
    """
    warning = check_topic_time_progress(task_id, group_id)
    task = current_tasks.get(task_id, {})
    merged_result = dict(result or {})
    merged_result["latest_topic_time_before"] = task.get("topic_time_before")
    merged_result["latest_topic_time_after"] = task.get("topic_time_after")
    errors = 0
    try:
        errors = int(merged_result.get("errors") or 0)
    except (TypeError, ValueError):
        errors = 0
    if errors > 0:
        merged_result["partial"] = True
        merged_result["errors"] = errors
        message = f"{message}（⚠️ {errors} 条未入库，可重试）"
    try:
        rate_limited = int(merged_result.get("rate_limited") or 0)
    except (TypeError, ValueError):
        rate_limited = 0
    if rate_limited > 0:
        merged_result["partial"] = True
        merged_result["rate_limited"] = rate_limited
        message = f"{message}（⚠️ {rate_limited} 条受平台风控未完成，稍后重试）"
    try:
        comment_errors = int(merged_result.get("comment_errors") or 0)
    except (TypeError, ValueError):
        comment_errors = 0
    if comment_errors > 0:
        merged_result["partial"] = True
        merged_result["comment_errors"] = comment_errors
        message = f"{message}（⚠️ {comment_errors} 条话题评论未抓全，稍后同步会自动补采）"
    try:
        gap_skips = int(merged_result.get("gap_skips") or 0)
    except (TypeError, ValueError):
        gap_skips = 0
    if gap_skips > 0:
        merged_result["partial"] = True
        merged_result["gap_skips"] = gap_skips
        message = f"{message}（⚠️ 跳过了 {gap_skips} 个时间段，建议按时间范围补采）"
    if warning:
        merged_result["latest_topic_warning"] = warning
        message = f"{message}（⚠️ 最新话题时间未推进）"
    update_task(task_id, "completed", message, merged_result)


def stop_task(task_id: str) -> bool:
    """请求停止任务；工作线程退出或宽限期结束后才标记 cancelled。"""
    with task_state_lock:
        task = current_tasks.get(task_id)
        if not task:
            return False
        if task.get("status") == "stopping":
            return True
        if task.get("status") not in {"pending", "running", "paused"}:
            return False
        task_stop_flags[task_id] = True
        task["status"] = "stopping"
        task["message"] = "任务正在停止"
        task["updated_at"] = datetime.now()
        pause_event = task_pause_events.get(task_id)
        if pause_event is not None:
            pause_event.set()
        crawler = crawler_registry.get_crawler_instance()
        downloader = file_downloader_instances.get(task_id)

    add_task_log(task_id, "🛑 收到停止请求，正在停止任务...")
    if crawler:
        try:
            crawler.set_stop_flag()
        except Exception as exc:
            log_warning(f"停止任务 {task_id} 爬虫失败: {exc}")
    if downloader:
        try:
            downloader.set_stop_flag()
        except Exception as exc:
            log_warning(f"停止任务 {task_id} 下载器失败: {exc}")

    threading.Thread(
        target=_finalize_stopped_task_after_grace,
        args=(task_id,),
        daemon=True,
        name=f"task-stop-{task_id}",
    ).start()
    return True


def _finalize_stopped_task_after_grace(task_id: str, grace_seconds: float = 15.0) -> None:
    """停止宽限期兜底；正常路径由工作线程的终态更新提前收敛。"""
    deadline = time.monotonic() + grace_seconds
    while time.monotonic() < deadline and not _shutdown_event.is_set():
        with task_state_lock:
            task = current_tasks.get(task_id)
            if not task or task.get("status") != "stopping":
                return
        time.sleep(0.2)
    update_task(task_id, "cancelled", "任务已被用户停止")


def is_task_stopped(task_id: str) -> bool:
    """检查停止状态；暂停时阻塞等待继续或停止。"""
    with task_state_lock:
        task = current_tasks.get(task_id)
        if task and task.get("status") in {"stopping", "cancelled"}:
            return True
        if task_stop_flags.get(task_id, False):
            return True
        event = task_pause_events.get(task_id)

    if event is not None:
        while not event.is_set():
            with task_state_lock:
                task = current_tasks.get(task_id)
                if task_stop_flags.get(task_id, False):
                    return True
                if task and task.get("status") in {"stopping", "cancelled"}:
                    return True
            event.wait(timeout=0.3)
    return False


def pause_task(task_id: str) -> bool:
    """暂停运行中的任务（在下一个检查点生效）。"""
    with task_state_lock:
        task = current_tasks.get(task_id)
        if not task or task.get("status") not in ("pending", "running"):
            return False
        event = task_pause_events.get(task_id)
        if event is None:
            event = threading.Event()
            event.set()
            task_pause_events[task_id] = event
        event.clear()
    update_task(task_id, "paused", "任务已暂停")
    add_task_log(task_id, "⏸️ 任务已暂停，将在检查点等待继续")
    return True


def resume_task(task_id: str) -> bool:
    """继续已暂停的任务；与停止请求在同一把锁内完成状态判断。"""
    with task_state_lock:
        task = current_tasks.get(task_id)
        if not task or task.get("status") != "paused" or task_stop_flags.get(task_id, False):
            return False
        event = task_pause_events.get(task_id)
        if event is None:
            event = threading.Event()
            task_pause_events[task_id] = event
        event.set()
        task["status"] = "running"
        task["message"] = "任务已继续"
        task["updated_at"] = datetime.now()
    add_task_log(task_id, "▶️ 任务已继续")
    return True


def get_active_task_ids() -> List[str]:
    with task_state_lock:
        return [
            task_id
            for task_id, task in current_tasks.items()
            if task.get("status") in {"pending", "running", "paused", "stopping"}
        ]


def _release_group_task(task_id: str) -> None:
    with task_state_lock:
        task = current_tasks.get(task_id, {})
        group_ids = {str(item) for item in (task.get("group_ids") or [])}
        group_id = task.get("group_id")
        if group_id and str(group_id).isascii() and str(group_id).isdigit():
            group_ids.add(str(group_id))
        for exclusive_group_id in group_ids:
            if _active_group_tasks.get(exclusive_group_id) == task_id:
                _active_group_tasks.pop(exclusive_group_id, None)
    # 采集/下载/入库任务结束往往改变了群目录内容，让其占用统计下次重新计算
    invalidate_group_storage_cache()


def _background_task_done(task: asyncio.Task) -> None:
    _background_asyncio_tasks.discard(task)
    task_id = _background_asyncio_task_ids.pop(task, None)
    if task_id:
        _release_group_task(task_id)
        if task.cancelled():
            update_task(task_id, "cancelled", "后台任务已取消")
            return
        error = task.exception()
        if error is not None:
            log_error(f"后台协程异常: {error}", exception=error)
            update_task(task_id, "failed", f"后台任务执行失败: {error}")


def _spawn_background_task(coroutine, task_id: Optional[str] = None) -> bool:
    """登记后台协程；返回是否成功启动，关闭或启动失败时不留残留状态。"""
    if _shutdown_event.is_set():
        coroutine.close()
        if task_id:
            update_task(task_id, "cancelled", "服务正在关闭，任务未启动")
            _release_group_task(task_id)
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        def runner():
            if _shutdown_event.is_set():
                coroutine.close()
                if task_id:
                    update_task(task_id, "cancelled", "服务正在关闭，任务未启动")
                return
            try:
                asyncio.run(coroutine)
            except asyncio.CancelledError:
                if task_id:
                    update_task(task_id, "cancelled", "后台任务已取消")
            except Exception as exc:
                log_error(f"后台任务异常: {exc}", exception=exc)
                if task_id:
                    update_task(task_id, "failed", f"后台任务执行失败: {exc}")
            finally:
                with _background_threads_lock:
                    _background_threads.discard(threading.current_thread())
                if task_id:
                    _release_group_task(task_id)

        thread = threading.Thread(target=runner, daemon=True, name="zsxq-background")
        with _background_threads_lock:
            _background_threads.add(thread)
        try:
            thread.start()
        except Exception:
            coroutine.close()
            with _background_threads_lock:
                _background_threads.discard(thread)
            if task_id:
                update_task(task_id, "failed", "后台任务线程启动失败")
                _release_group_task(task_id)
            raise
        return True

    try:
        task = loop.create_task(coroutine)
    except Exception:
        coroutine.close()
        if task_id:
            update_task(task_id, "failed", "后台任务创建失败")
            _release_group_task(task_id)
        raise
    _background_asyncio_tasks.add(task)
    if task_id:
        _background_asyncio_task_ids[task] = task_id
    task.add_done_callback(_background_task_done)
    return True


_OUTBOUND_TASK_TYPES = frozenset({
    "crawl_all",
    "crawl_historical",
    "crawl_incremental",
    "crawl_latest_until_complete",
    "crawl_time_range",
    "columns_fetch",
    "digest_fetch",
    "collect_files",
    "image_backfill",
    "image_repair",
    "favorites_fetch",
    "topic_image_save",
})


def _spawn_task_worker(task_id: str, target, *args) -> None:
    """将同步业务任务登记为可等待、可停止的守护线程。

    出网类后台任务在真正开跑前先取「平台并发名额」（`[runtime] max_platform_tasks`，
    默认 1）：采集 + 下载 + 图片入库 + 收藏补采同时跑时，单路都礼貌、合起来正好把
    账号压进 1059。排队期间任务状态是 pending，消息写明在等什么，用户可随时停止。
    """
    if _shutdown_event.is_set():
        update_task(task_id, "cancelled", "服务正在关闭，任务未启动")
        _release_group_task(task_id)
        raise HTTPException(status_code=503, detail="服务正在关闭，无法创建新任务")
    done = threading.Event()
    _task_worker_events[task_id] = done

    def runner() -> None:
        acquired_slot = False
        try:
            task_type = str((current_tasks.get(task_id) or {}).get("type") or "")
            if task_type in _OUTBOUND_TASK_TYPES:
                limit = int(_runtime_settings().get("max_platform_tasks") or 1)
                if outbound_queue.held_count() >= limit:
                    update_task(
                        task_id,
                        "pending",
                        f"等待其他任务释放平台资源（同时最多 {limit} 个出网任务，避免并发触发限流）",
                    )
                acquired_slot = outbound_queue.acquire(
                    task_id,
                    task_type,
                    limit,
                    should_stop=lambda: is_task_stopped(task_id),
                )
                if not acquired_slot:
                    update_task(task_id, "cancelled", "排队等待平台资源期间被停止")
                    return
            target(*args)
        except Exception as exc:
            log_error(f"任务工作线程异常: task_id={task_id}, error={exc}", exception=exc)
            update_task(task_id, "failed", f"任务执行失败: {exc}")
        finally:
            if acquired_slot:
                outbound_queue.release(task_id)
            with task_state_lock:
                task = current_tasks.get(task_id, {})
                if task.get("status") in {"pending", "running", "paused", "stopping"}:
                    task["status"] = "cancelled"
                    task["message"] = "任务工作线程已退出"
                    task["updated_at"] = datetime.now()
            _release_group_task(task_id)
            with _background_threads_lock:
                _background_threads.discard(threading.current_thread())
            _task_worker_events.pop(task_id, None)
            done.set()

    thread = None
    try:
        thread = threading.Thread(target=runner, daemon=True, name=f"zsxq-{task_id}")
        with _background_threads_lock:
            _background_threads.add(thread)
        thread.start()
    except Exception:
        done.set()
        _task_worker_events.pop(task_id, None)
        if thread is not None:
            with _background_threads_lock:
                _background_threads.discard(thread)
        update_task(task_id, "failed", "任务线程启动失败")
        _release_group_task(task_id)
        raise


def _ensure_no_active_group_task(group_id: str) -> None:
    """删除数据前拒绝活跃任务，并预留删除期，防止检查后立刻启动新任务。"""
    global _group_mutations_in_progress
    normalized = validate_group_id(group_id)
    with task_state_lock:
        if _shutdown_event.is_set():
            raise HTTPException(status_code=503, detail="服务正在关闭")
        blocking = [
            task_id for task_id, task in current_tasks.items()
            if (
                str(task.get("group_id")) == normalized
                or normalized in {str(item) for item in (task.get("group_ids") or [])}
            )
            and task.get("status") in {"pending", "running", "paused", "stopping"}
        ]
        if blocking:
            raise HTTPException(status_code=409, detail=f"群组 {normalized} 有正在执行的任务，请先停止并等待任务退出")
        _group_mutations_in_progress.add(normalized)


# ---------------------------------------------------------------------------
# main 侧能力注入
#
# 两项都属于「其它域的实现细节」，搬过来会把专栏域与群列表域的依赖一起拖进骨架层：
#   - check_topic_time_progress：采集任务收尾时判断「本轮有没有采到新时间的话题」
#   - invalidate_group_storage_cache：群被增删改后让 main 侧的群体积/列表缓存失效
# 未注入时调用直接抛 RuntimeError，不会静默跑空实现。
# ---------------------------------------------------------------------------


def _not_configured(name: str):
    def _raise(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"task_runtime 尚未 configure()：{name} 未注入")

    return _raise


check_topic_time_progress = _not_configured("check_topic_time_progress")
invalidate_group_storage_cache = _not_configured("invalidate_group_storage_cache")


def configure(
    *,
    check_topic_time_progress: Any,
    invalidate_group_storage_cache: Any,
) -> None:
    """把 main 侧两项能力绑进本模块（幂等，重复调用以最后一次为准）。"""
    globals()["check_topic_time_progress"] = check_topic_time_progress
    globals()["invalidate_group_storage_cache"] = invalidate_group_storage_cache
