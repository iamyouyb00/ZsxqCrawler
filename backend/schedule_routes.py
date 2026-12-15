"""定时调度域：定时设置读写、立即执行、跳过当前时段、定时轮次任务。

从 main.py 搬出（第七刀 3/3）。ScheduleManager 单例仍然由 main 的 lifespan 创建与停止，
这里通过注入的 `get_schedule_manager()` 取（每次调用都读 main 当前值，重启/重建后不会拿到旧引用）；
其余依赖全部是独立模块的稳定函数。
"""

from __future__ import annotations

from typing import Any, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .crawler_registry import clear_account_detect_cache, get_cookie_for_group
from .db_path_manager import get_db_path_manager
from .logger_config import log_error, log_info, log_warning
from .runtime_state import current_tasks, file_downloader_instances
from .schedule_manager import (
    ScheduleSettings,
    ScheduleStatus,
    TimeWindow,
    load_schedule_settings,
    save_schedule_settings,
)
from .task_runtime import (
    _spawn_task_worker,
    add_task_log,
    create_task,
    get_active_task_ids,
    is_task_stopped,
    set_task_progress,
    update_task,
)
from .zsxq_interactive_crawler import ZSXQInteractiveCrawler

router = APIRouter()


class ScheduleWindowModel(BaseModel):
    start: str = Field(default="08:00", description="时间段开始 HH:MM")
    end: str = Field(default="22:00", description="时间段结束 HH:MM")


class ScheduleSettingsRequest(BaseModel):
    enabled: bool = Field(default=False, description="是否启用定时采集+下载")
    windows: List[ScheduleWindowModel] = Field(default_factory=list, description="每天的时间段列表")
    interval_min: int = Field(default=5, ge=1, le=1440, description="随机间隔最小值(分钟)")
    interval_max: int = Field(default=15, ge=1, le=1440, description="随机间隔最大值(分钟)")
    group_ids: List[str] = Field(default_factory=list, description="要定时的群组ID，空表示全部本地群")
    run_crawl: bool = Field(default=True, description="是否采集")
    run_download: bool = Field(default=True, description="是否下载")
    keep_logs: bool = Field(default=True, description="是否保留每次采集的日志")
    runs_per_window: int = Field(default=1, ge=1, le=100, description="每个时段采集次数")
    catch_up_missed_windows: bool = Field(
        default=True,
        description="启动时补跑当天已错过且未执行过的时段",
    )



@router.get("/api/settings/schedule")
def get_schedule_settings():
    """获取定时采集+下载配置与运行状态"""
    try:
        if get_schedule_manager() is None:
            settings = load_schedule_settings()
            return {"settings": settings.to_dict(), "status": ScheduleStatus().to_dict()}
        return {
            "settings": get_schedule_manager().settings().to_dict(),
            "status": get_schedule_manager().status().to_dict(),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取定时配置失败: {str(e)}")


@router.post("/api/settings/schedule")
def update_schedule_settings(request: ScheduleSettingsRequest):
    """保存定时采集+下载配置（独立文件，立即生效）"""
    try:
        settings = ScheduleSettings(
            enabled=request.enabled,
            windows=[TimeWindow(start=w.start, end=w.end) for w in request.windows],
            interval_min=request.interval_min,
            interval_max=request.interval_max,
            group_ids=[str(gid).strip() for gid in request.group_ids if str(gid).strip()],
            run_crawl=request.run_crawl,
            run_download=request.run_download,
            keep_logs=request.keep_logs,
            runs_per_window=request.runs_per_window,
            catch_up_missed_windows=request.catch_up_missed_windows,
        )
        if get_schedule_manager():
            saved = get_schedule_manager().update_settings(settings)
        else:
            save_schedule_settings(settings)
            saved = settings.to_dict()
        return {"message": "定时配置已保存", "success": True, "settings": saved}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"保存定时配置失败: {str(e)}")


@router.post("/api/schedule/run-now")
def run_schedule_now():
    """立即执行一次定时采集+下载（用于测试/手动触发）"""
    active = get_active_task_ids()
    if active:
        raise HTTPException(status_code=409, detail=f"存在正在运行的任务，请先停止: {', '.join(active)}")
    settings = get_schedule_manager().settings() if get_schedule_manager() else load_schedule_settings()
    group_ids = _scheduled_target_groups(settings)
    if not group_ids:
        raise HTTPException(status_code=400, detail="没有可处理的本地群组")
    task_id = create_task(
        "scheduled_cycle", "手动触发生成定时采集+下载",
        str(group_ids[0]) if len(group_ids) == 1 else f"{len(group_ids)} 个群组",
        group_ids=[str(gid) for gid in group_ids],
    )
    _spawn_task_worker(
        task_id, run_scheduled_cycle_task, task_id, group_ids, settings.run_crawl,
        settings.run_download, "手动触发", False,
    )
    return {"task_id": task_id, "message": "定时任务已创建", "success": True}


@router.post("/api/schedule/skip-current")
def skip_current_schedule_session():
    """停止当日当前时段的定时采集（下一时段自动恢复）。"""
    try:
        if get_schedule_manager() is None:
            raise HTTPException(status_code=400, detail="定时调度器未启动")
        skipped = get_schedule_manager().skip_current_session()
        if not skipped:
            raise HTTPException(status_code=400, detail="当前不在定时时段内")
        return {"success": True, "window": skipped, "message": f"已停止本时段采集（{skipped}，当日有效）"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"停止本时段采集失败: {str(e)}")


def _scheduled_target_groups(settings: ScheduleSettings) -> List[str]:
    """解析定时任务要处理的群组：优先用配置列表，否则用全部本地群。"""
    if settings.group_ids:
        return list(settings.group_ids)
    return [str(gid) for gid in scan_local_groups()]


def run_scheduled_cycle_task(task_id: str, group_ids: List[str], run_crawl: bool, run_download: bool,
                             window: str = "手动触发", report_to_schedule: bool = True,
                             session_key: str = "") -> None:
    """定时一轮：按顺序对每个群组执行采集与下载（复用现成任务执行体）。

    report_to_schedule=False 用于手动触发，避免污染定时时段的成功次数与排期。
    session_key 非空时，任务完成后回报调度器该时段实例已执行，防止启动补跑重复触发。
    """
    run_lines: List[str] = []
    current_group: Optional[str] = None
    crawl_attempted = False
    crawl_advanced = False

    def emit(message: str) -> None:
        run_lines.append(message)
        # 多群任务共用 task_id，日志按当前处理的群组落盘，便于社群任务日志按群筛选
        add_task_log(task_id, message, group_id=current_group)

    completed_groups = 0
    failed_items = 0
    try:
        update_task(task_id, "running", "定时任务开始执行")
        set_task_progress(task_id, percent=0.0, current=0, total=len(group_ids), unit="个群组")
        emit(f"⏰ 定时任务开始（{window}），共 {len(group_ids)} 个群组")
        for group_id in group_ids:
            current_group = str(group_id)
            if is_task_stopped(task_id):
                emit("🛑 定时任务已停止")
                return
            emit(f"⏰ 定时处理群组 {group_id}")

            if run_crawl:
                if is_task_stopped(task_id):
                    return
                emit(f"  ├ 采集最新记录 (群组 {group_id})")
                capture_topic_time_baseline(task_id, group_id)
                try:
                    # 定时任务触发时强制刷新账号检测，避免使用启动时 DNS 故障留下的失效 Cookie 映射
                    cookie = get_cookie_for_group(group_id, force_refresh=True)
                    if not cookie or cookie == "your_cookie_here":
                        raise ValueError("未找到可用 Cookie，请在账号中心或调试测试页更新")
                    path_manager = get_db_path_manager()
                    db_path = path_manager.get_topics_db_path(group_id)
                    crawler = ZSXQInteractiveCrawler(
                        cookie, group_id, db_path,
                        lambda message: emit(f"  [采集] {message}"),
                    )
                    crawler.stop_check_func = lambda: is_task_stopped(task_id)
                    result = crawler.crawl_latest_until_complete()
                    if getattr(crawler, "auth_failed", False):
                        # 认证失败：清掉失效映射缓存，让本时段下一次触发重新检测账号
                        clear_account_detect_cache()
                        failed_items += 1
                        emit(f"  └ ❌ {crawler.auth_error or 'Cookie 认证失败'}，本轮采集中止")
                    elif (result or {}).get("errors", 0):
                        failed_items += 1
                        emit(f"  └ ❌ 采集出现 {result['errors']} 项错误，本轮视为失败")
                    else:
                        crawl_attempted = True
                        new_topics = (result or {}).get("new_topics", 0)
                        emit(
                            f"  └ 采集完成：新增 {new_topics}，更新 {result.get('updated_topics', 0)}"
                        )
                        progress_warning = check_topic_time_progress(task_id, group_id)
                        trigger_crawl_image_backfill(group_id, source_task_id=task_id, log_callback=emit)
                        topic_time_after = (current_tasks.get(task_id) or {}).get("topic_time_after") or ""
                        if (new_topics > 0 or not progress_warning) and topic_time_reached_window(
                            topic_time_after, window
                        ):
                            crawl_advanced = True
                        elif new_topics > 0:
                            emit("  ⏳ 新增话题仍早于当前时段（补到的是历史话题），本时段继续重试")
                except Exception as exc:
                    failed_items += 1
                    emit(f"  └ ❌ 采集失败: {exc}")

            if run_download:
                if is_task_stopped(task_id):
                    return
                emit(f"  ├ 收集并下载文件 (群组 {group_id})")
                try:
                    # 先增量收集文件列表，再下载待下载文件
                    cookie = get_cookie_for_group(group_id)
                    from .zsxq_file_downloader import ZSXQFileDownloader

                    path_manager = get_db_path_manager()
                    db_path = path_manager.get_files_db_path(group_id)
                    downloader = ZSXQFileDownloader(cookie, group_id, db_path)
                    downloader.log_callback = lambda message: emit(f"  [下载] {message}")
                    downloader.stop_check_func = lambda: is_task_stopped(task_id)
                    file_downloader_instances[task_id] = downloader
                    try:
                        downloader.collect_incremental_files()
                        if not is_task_stopped(task_id):
                            result = downloader.download_files_from_database(status_filter='pending')
                            emit(f"  └ 下载完成：{result}")
                    finally:
                        if task_id in file_downloader_instances:
                            del file_downloader_instances[task_id]
                except Exception as exc:
                    failed_items += 1
                    emit(f"  └ ❌ 下载失败: {exc}")

            completed_groups += 1
            set_task_progress(
                task_id,
                percent=round(completed_groups * 100.0 / max(len(group_ids), 1), 1),
                current=completed_groups,
                total=len(group_ids),
                unit="个群组",
            )

        result_summary = f"完成 {completed_groups}/{len(group_ids)} 个群组"
        if failed_items:
            result_summary += f"，{failed_items} 项失败"
            emit(f"❌ 定时任务失败：{result_summary}")
            if get_schedule_manager() and report_to_schedule:
                get_schedule_manager().report_run_result(False, window, result_summary, run_lines, session_key=session_key)
            update_task(task_id, "failed", f"定时任务失败：{result_summary}")
        else:
            emit(f"✅ 定时任务完成：{result_summary}")
            empty_run = bool(run_crawl and crawl_attempted and not crawl_advanced)
            if empty_run:
                emit("↻ 本轮未采集到新话题，本时段不消耗采集次数，将在随机间隔后重试")
            if get_schedule_manager() and report_to_schedule:
                get_schedule_manager().report_run_result(True, window, result_summary, run_lines,
                                                    empty_run=empty_run, session_key=session_key)
            update_task(task_id, "completed", "定时任务完成")
    except Exception as e:
        if not is_task_stopped(task_id):
            add_task_log(task_id, f"❌ 定时任务失败: {e}")
            update_task(task_id, "failed", f"定时任务失败: {e}")
            if get_schedule_manager() and report_to_schedule:
                get_schedule_manager().report_run_result(
                    False, window, f"失败: {e}", run_lines + [f"❌ 定时任务失败: {e}"],
                    session_key=session_key,
                )


def trigger_scheduled_cycle(settings: ScheduleSettings, window_key: str, session_key: str = "") -> str:
    """调度器回调：创建后台任务执行一轮定时采集+下载。

    返回空字符串表示已启动；返回非空字符串表示本次未能启动的原因（供调度器
    记录到采集日志并按短间隔重试，而不是静默跳过整段窗口）。
    session_key 用于把「该时段实例已执行」回报给调度器，避免启动补跑重复触发。
    """
    active = get_active_task_ids()
    if active:
        reason = f"已有活跃任务（{', '.join(active)}）"
        log_warning(f"定时任务跳过：{reason}")
        return reason
    group_ids = _scheduled_target_groups(settings)
    if not group_ids:
        reason = "没有可处理的本地群组"
        log_warning(f"定时任务跳过：{reason}")
        return reason
    if not settings.run_crawl and not settings.run_download:
        reason = "采集与下载均未启用"
        log_warning(f"定时任务跳过：{reason}")
        return reason
    task_id = create_task(
        "scheduled_cycle",
        f"定时采集+下载（{window_key}，{len(group_ids)} 个群组）",
        str(group_ids[0]) if len(group_ids) == 1 else f"{len(group_ids)} 个群组",
        group_ids=[str(gid) for gid in group_ids],
    )
    log_info(f"⏰ 创建定时任务 {task_id}：采集={settings.run_crawl} 下载={settings.run_download}")
    try:
        _spawn_task_worker(
            task_id, run_scheduled_cycle_task, task_id, group_ids, settings.run_crawl,
            settings.run_download, window_key, True, session_key,
        )
    except Exception as exc:
        log_error(f"定时任务启动失败: {exc}", exception=exc)
        return f"定时任务启动失败: {exc}"
    return ""


# ---------------------------------------------------------------------------
# main 侧能力注入
# 六项都属于「其它域的实现细节」：定时单例由 main 的 lifespan 持有，时间窗判定与基线
# 采集属于采集域，群扫描与图片回填是群列表/图片域入口。未注入时调用直接抛 RuntimeError。
# ---------------------------------------------------------------------------


def _not_configured(name: str):
    def _raise(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"schedule_routes 尚未 configure()：{name} 未注入")

    return _raise


get_schedule_manager = _not_configured("get_schedule_manager")
topic_time_reached_window = _not_configured("topic_time_reached_window")
capture_topic_time_baseline = _not_configured("capture_topic_time_baseline")
check_topic_time_progress = _not_configured("check_topic_time_progress")
scan_local_groups = _not_configured("scan_local_groups")
trigger_crawl_image_backfill = _not_configured("trigger_crawl_image_backfill")


def configure(
    *,
    get_schedule_manager: Any,
    topic_time_reached_window: Any,
    capture_topic_time_baseline: Any,
    check_topic_time_progress: Any,
    scan_local_groups: Any,
    trigger_crawl_image_backfill: Any,
) -> None:
    """把 main 侧六项能力绑进本模块（幂等，重复调用以最后一次为准）。"""
    globals()["get_schedule_manager"] = get_schedule_manager
    globals()["topic_time_reached_window"] = topic_time_reached_window
    globals()["capture_topic_time_baseline"] = capture_topic_time_baseline
    globals()["check_topic_time_progress"] = check_topic_time_progress
    globals()["scan_local_groups"] = scan_local_groups
    globals()["trigger_crawl_image_backfill"] = trigger_crawl_image_backfill
