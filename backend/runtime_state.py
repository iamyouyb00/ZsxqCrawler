# -*- coding: utf-8 -*-
"""进程内运行时状态（任务登记、日志窗口、SSE 连接、后台线程登记）。

## 为什么单独一个模块

`backend/main.py` 曾经是 11k 行的单体：任务状态、路由、业务编排全在一个文件里。
任何新接口想读任务状态，都只能 `from backend import main`，于是耦合越来越紧。

这里把**纯内存、进程内共享**的状态集中起来：

- 任务登记表与日志窗口（`current_tasks` / `task_logs` / ...）；
- SSE 连接表与停止/暂停事件；
- 后台线程/asyncio 任务登记与关闭事件；
- 导入/导出进度快照；
- 数据修订号（`data_revision`）：供前端判断"数据有没有变"，没变就不刷新。

规则：

1. 只放**可变容器与锁**，不放业务函数——避免又长成一个 main.py；
2. 需要重新赋值（如 `crawler_instance`、`task_counter`）的标量仍留在 main.py，
   因为 `global x` 只能改本模块绑定，搬走会造成两份状态；
3. 新路由要读任务状态时从这里 import，不要再从 `backend.main` 拿。
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any, Dict, List

# 全局变量存储任务状态
current_tasks: Dict[str, Dict[str, Any]] = {}
task_state_lock = threading.Lock()
task_logs: Dict[str, List[str]] = {}
task_log_sequences: Dict[str, int] = {}
task_log_offsets: Dict[str, int] = {}

# 单个任务在内存中保留的日志上限；完整日志已按任务落盘到 output/logs/tasks，
# 内存只保留尾部窗口，避免长跑任务的列表无限增长。
TASK_LOG_MEMORY_LIMIT = 2000
# 任务终态后保留在 current_tasks 的数量上限（历史任务元数据来自磁盘）
MAX_RETAINED_FINISHED_TASKS = 200
# 从磁盘恢复的历史任务日志条数上限（与 TASK_LOG_MEMORY_LIMIT 保持一致）
RESTORED_TASK_LOG_LIMIT = TASK_LOG_MEMORY_LIMIT
# 从磁盘恢复的历史任务元数据（current_tasks 里没有这些任务，避免误显示为运行中）
task_log_metadata: Dict[str, Dict[str, Any]] = {}

import_progress: Dict[str, Any] = {
    "status": "idle",
    "percent": 0,
    "phase": "",
    "current": 0,
    "total": 0,
    "message": "",
}
import_progress_lock = threading.Lock()

export_state: Dict[str, Any] = {
    "status": "idle",
    "mode": "",
    "percent": 0,
    "phase": "",
    "message": "",
    "filename": "",
    "zip_path": None,
    "error": None,
}
export_state_lock = threading.Lock()


def set_export_state(**kwargs: Any) -> None:
    """更新导出进度快照（持锁，避免 SSE 读到半更新状态）。"""
    with export_state_lock:
        export_state.update(kwargs)


def set_import_progress(
    percent: int,
    phase: str,
    current: int = 0,
    total: int = 0,
    message: str = "",
    status: str = "running",
) -> None:
    """更新导入进度快照（百分比夹取到 0~100）。"""
    with import_progress_lock:
        import_progress.update({
            "status": status,
            "percent": max(0, min(100, int(percent))),
            "phase": phase,
            "current": current,
            "total": total,
            "message": message,
        })

# 数据修订号：任何会改变本地库内容的动作（采集/下载/入库/导入/删除/重置）完成后 +1。
# 前端把它当"指纹"：指纹没变就不再去拉 /api/database/stats 和逐群统计，
# 避免空闲时整夜用无意义的统计请求刷自己的后端。
# 进程内单调递增即可——前端只比较"和上次是否相同"，后端重启后归零也无害（首轮必刷新一次）。
data_revision: int = 0
data_revision_lock = threading.Lock()


def bump_data_revision(step: int = 1) -> int:
    """推进数据修订号并返回新值。"""
    global data_revision
    with data_revision_lock:
        data_revision += max(1, int(step))
        return data_revision


def get_data_revision() -> int:
    """读取当前数据修订号（不推进）。"""
    with data_revision_lock:
        return data_revision


sse_connections: Dict[str, List] = {}
task_stop_flags: Dict[str, bool] = {}
task_pause_events: Dict[str, threading.Event] = {}
file_downloader_instances: Dict[str, Any] = {}

# 同一群组的采集/下载任务必须串行，避免并发写 SQLite 和重复请求。
_GROUP_EXCLUSIVE_TASK_TYPES = {
    "crawl_historical", "crawl_all", "crawl_incremental", "crawl_latest_until_complete",
    "crawl_time_range", "collect_files", "download_files", "download_file", "download_single_file", "columns_fetch",
    "digest_fetch",
    "image_backfill", "image_repair", "topic_image_save",
    # 重建全文索引会大批量写同一个话题库，与采集/入库同群互斥，避免互相把对方
    # 顶成 database is locked。
    "rebuild_search_index",
}
_active_group_tasks: Dict[str, str] = {}
_group_mutations_in_progress: set = set()
_background_asyncio_tasks: set = set()
_background_asyncio_task_ids: Dict[asyncio.Task, str] = {}
_background_threads: set = set()
_task_worker_events: Dict[str, threading.Event] = {}
_background_threads_lock = threading.Lock()
_shutdown_event = threading.Event()

# 任务自增序号：create_task（task_runtime）与「重置全部数据」（main）都要动它，
# 所以唯一真值放在这里，两边都通过函数读写——各自持一个模块级 int 会在重置后分裂，
# 出现重复 task_id。
task_counter: int = 0

# 本地群 ID 缓存（目录扫描结果）。main 的群列表/概览与统计域都要读它，
# 各持一份 dict 会出现「清了一边、另一边还命中旧缓存」，所以唯一真值放这里。
_local_groups_cache: Dict[str, Any] = {
    "ids": set(),     # set[int]
    "scanned_at": 0.0,  # epoch 秒
}



def next_task_sequence() -> int:
    """取下一个任务序号（调用方需自行持有 task_state_lock 以保持顺序稳定）。"""
    global task_counter
    task_counter += 1
    return task_counter


def reset_task_sequence() -> None:
    """把任务序号归零（重置全部数据时调用）。"""
    global task_counter
    task_counter = 0
