"""任务与日志域：任务列表/详情/停止-暂停-继续、日志历史、单任务日志与 SSE 日志流、数据修订号。

第十四刀从 `backend/main.py` 搬出（11 个对象、228 行正文）。**零注入**：
任务表、日志窗口、SSE 连接表、组任务租约全部来自 `runtime_state`，任务生命周期函数来自
`task_runtime`，日志文件读取来自 `logger_config`，图片入库进度来自 `image_backfill_progress`
——全是独立模块，本模块直接 import，因此没有 `configure()`。

口径与前几刀一致：本模块**不 import backend.main**；测试侧 patch 目标要打
`backend.task_api_routes.X`，打 `backend.main` 只会改别名、内部调用不受影响。

注意：两条图片相关的薄路由（话题图片状态、旧版代理别名）没有搬到这里，而是归位到
`image_routes`（第八刀起的图片域），本刀一起完成。
"""
from . import image_backfill_progress
from .logger_config import log_warning, read_task_log_file
from .runtime_state import (
    current_tasks,
    get_data_revision,
    sse_connections,
    task_log_metadata,
    task_log_offsets,
    task_log_sequences,
    task_logs,
    task_pause_events,
    task_state_lock,
    task_stop_flags,
)
from .task_params_store import delete_task_params, get_task_params
from .task_runtime import _log_absolute_range, add_task_log, pause_task, resume_task, stop_task
from fastapi import APIRouter
from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse
from typing import Optional
import asyncio
import json

router = APIRouter()

@router.get("/api/overview/revision")
def get_overview_revision():
    """概览页指纹：数据修订号 + 活跃任务数。

    前端每轮先打这个"不碰数据库"的微秒级接口：`revision` 没变说明本地数据没动，
    就不必再拉 `/api/database/stats` 和逐群统计——这是治"空闲也整夜空转"的关键。
    """
    with task_state_lock:
        active = sum(
            1
            for task in current_tasks.values()
            if task.get("status") in {"pending", "running", "paused", "stopping"}
        )
    return {"revision": get_data_revision(), "active_tasks": active}


@router.get("/api/tasks")
def get_tasks():
    """获取所有任务状态"""
    return list(current_tasks.values())


@router.get("/api/tasks/{task_id}")
def get_task(task_id: str):
    """获取特定任务状态；重启后从 task_params 表恢复参数，状态由日志元数据兜底。"""
    task = current_tasks.get(task_id)
    if task is None:
        # 重启后内存里没有该任务：用磁盘恢复的元数据 + 参数表拼一份只读结果
        meta = task_log_metadata.get(task_id)
        params_record = get_task_params(task_id)
        if not meta and not params_record:
            raise HTTPException(status_code=404, detail="任务不存在")
        task = dict(meta or {})
        task.setdefault("task_id", task_id)
        task.setdefault("status", "unknown")
        task.setdefault("result", None)
        task.setdefault("progress", None)
        if params_record:
            task.setdefault("type", params_record.get("task_type"))
            task.setdefault("group_id", params_record.get("group_id"))
            task["params"] = params_record.get("params") or {}
            task["params_created_at"] = params_record.get("created_at")
        return task

    # 运行中的任务若内存里没有 params（例如由旧代码创建），回落到数据库
    if not task.get("params"):
        params_record = get_task_params(task_id)
        if params_record:
            task["params"] = params_record.get("params") or {}
    return task


def mark_image_backfill_stopped(task_id: str) -> Optional[str]:
    """用户主动停止图片入库时写 stopped，返回群组 ID（非图片任务返回 None）。

    和异常中断区分开：崩溃/关窗保留 running，下次启动自动续跑；用户点了「停止」
    就该真的停下来，否则下次开软件又自己继续请求那几千张图。
    """
    task = current_tasks.get(task_id) or {}
    if task.get("type") != "image_backfill":
        return None
    group_id = str(task.get("group_id") or "")
    if not group_id.isdigit():
        return None
    if image_backfill_progress.mark_stopped(group_id):
        add_task_log(
            task_id,
            "⏹️ 已记录为手动停止：下次启动不会自动续跑，需要时再点一次「图片入库」",
        )
        return group_id
    return None


@router.post("/api/tasks/{task_id}/stop")
def stop_task_api(task_id: str):
    """停止任务"""
    if stop_task(task_id):
        mark_image_backfill_stopped(task_id)
        return {"message": "任务停止请求已发送", "task_id": task_id}
    else:
        raise HTTPException(status_code=404, detail="任务不存在或无法停止")


@router.post("/api/tasks/{task_id}/pause")
def pause_task_api(task_id: str):
    """暂停任务（在下一个检查点生效）"""
    if pause_task(task_id):
        return {"message": "任务暂停请求已发送", "task_id": task_id}
    raise HTTPException(status_code=400, detail="任务不存在或当前状态不可暂停")


@router.post("/api/tasks/{task_id}/resume")
def resume_task_api(task_id: str):
    """继续已暂停的任务"""
    if resume_task(task_id):
        return {"message": "任务已继续", "task_id": task_id}
    raise HTTPException(status_code=400, detail="任务不存在或当前状态不可继续")


@router.get("/api/task-logs/history")
def get_task_log_history():
    """列出所有有日志的任务（含历史任务），按创建时间倒序，供查看历史日志。"""
    items = []
    for task_id, logs in task_logs.items():
        if not logs:
            continue
        # 重启后 current_tasks 为空，使用从磁盘恢复的元数据
        task = current_tasks.get(task_id) or task_log_metadata.get(task_id) or {}
        items.append({
            "task_id": task_id,
            "type": task.get("type"),
            "message": task.get("message"),
            "status": task.get("status"),
            "group_id": task.get("group_id"),
            "group_ids": task.get("group_ids"),
            "created_at": task.get("created_at"),
            "started_at": task.get("started_at"),
            "log_count": len(logs),
            "has_params": bool(task.get("params")) or get_task_params(task_id) is not None,
        })
    items.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
    return {"tasks": items}


@router.delete("/api/task-logs/history")
def clear_task_log_history():
    """清除历史任务日志：只清除已完成/失败/停止任务的日志，保留运行中/等待中任务的日志。"""
    with task_state_lock:
        removable = [
            task_id for task_id, logs in task_logs.items()
            if (current_tasks.get(task_id, {}).get("status") in
                ("completed", "failed", "cancelled"))
            or task_id not in current_tasks
        ]
        cleared_tasks = len(removable)
        cleared_logs = 0
        for task_id in removable:
            cleared_logs += len(task_logs.get(task_id, []))
            task_logs.pop(task_id, None)
            task_log_metadata.pop(task_id, None)
            task_log_offsets.pop(task_id, None)
            task_log_sequences.pop(task_id, None)
            # 同时清理关联的停止标志/暂停事件，避免内存泄漏
            task_stop_flags.pop(task_id, None)
            task_pause_events.pop(task_id, None)
    # 参数记录一并清掉，避免 task_params 表里留下无法对应日志的孤儿行
    if removable:
        try:
            delete_task_params(removable)
        except Exception as exc:
            log_warning(f"清理任务参数失败: {exc}")
    return {"cleared_tasks": cleared_tasks, "cleared_logs": cleared_logs}


@router.get("/api/tasks/{task_id}/logs")
def get_task_logs(task_id: str):
    """获取任务日志（含历史任务；内存中无记录时按磁盘日志兜底）"""
    logs = task_logs.get(task_id)
    if not logs:
        entries = read_task_log_file(task_id)
        if not entries:
            raise HTTPException(status_code=404, detail="任务不存在或无日志")
        logs = []
        for entry in entries:
            ts = entry.get("timestamp", "")
            short_ts = ts[11:19] if len(ts) >= 19 else ""
            logs.append(f"[{short_ts}] {entry['message']}" if short_ts else entry["message"])

    return {
        "task_id": task_id,
        "logs": logs
    }


@router.get("/api/tasks/{task_id}/stream")
async def stream_task_logs(task_id: str, request: Request):
    """SSE 增量日志；使用单调事件 ID 支持 Last-Event-ID 重连去重。"""
    terminal_statuses = {"completed", "failed", "cancelled"}

    async def event_stream():
        connection = object()
        sse_connections.setdefault(task_id, []).append(connection)
        try:
            try:
                last_event_id = int(request.headers.get("Last-Event-ID", "0"))
            except (TypeError, ValueError):
                last_event_id = 0
            last_event_id = max(0, last_event_id)

            with task_state_lock:
                logs, offset = _log_absolute_range(task_id)
                task = dict(current_tasks.get(task_id) or {})
            # 客户端曾经看过的日志可能已被内存窗口裁掉，从这里能取到的第一条开始续传
            for sequence in range(max(last_event_id, offset) + 1, offset + len(logs) + 1):
                payload = {"type": "log", "message": logs[sequence - offset - 1], "id": sequence}
                yield f"id: {sequence}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
            last_event_id = max(last_event_id, offset + len(logs))

            if task:
                payload = {"type": "status", "status": task.get("status"), "message": task.get("message", "")}
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
            elif not logs:
                yield "data: {\"type\":\"status\",\"status\":\"unknown\",\"message\":\"任务不存在\"}\n\n"

            while task:
                await asyncio.sleep(0.5)
                with task_state_lock:
                    logs, offset = _log_absolute_range(task_id)
                    task = dict(current_tasks.get(task_id) or {})
                for sequence in range(max(last_event_id, offset) + 1, offset + len(logs) + 1):
                    payload = {"type": "log", "message": logs[sequence - offset - 1], "id": sequence}
                    yield f"id: {sequence}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                last_event_id = max(last_event_id, offset + len(logs))

                if not task:
                    break
                payload = {"type": "status", "status": task.get("status"), "message": task.get("message", "")}
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                if task.get("status") in terminal_statuses:
                    # 终态日志可能在线程收尾时追加，短暂排空后再关闭。
                    await asyncio.sleep(0.1)
                    with task_state_lock:
                        final_logs, final_offset = _log_absolute_range(task_id)
                    for sequence in range(max(last_event_id, final_offset) + 1, final_offset + len(final_logs) + 1):
                        payload = {"type": "log", "message": final_logs[sequence - final_offset - 1], "id": sequence}
                        yield f"id: {sequence}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    break
                yield "data: {\"type\":\"heartbeat\"}\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            connections = sse_connections.get(task_id)
            if connections is not None:
                if connection in connections:
                    connections.remove(connection)
                if not connections:
                    sse_connections.pop(task_id, None)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
