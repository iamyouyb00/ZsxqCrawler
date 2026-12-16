#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""收藏域路由：本地收藏 + 平台收藏缓存 + 缺失正文补采。

从 ``backend/main.py`` 第六刀迁出。「收藏」在数据上有两个来源——
本地收藏（``topic_favorites``）与平台收藏（``platform_favorites`` 缓存），
两者按 topic_id 去重合并；平台侧是分页接口，单页 20 条，一整串连发必被 1059。

三条硬约束（改动前先读 ``AGENTS.md`` 1.10）：

1. **同步收藏时不拉正文**。一页 20 条就是 20 次详情请求，必然触发风控。正文由
   独立的 ``favorites_fetch`` 任务按采集节奏逐条补（本模块 ``fetch-missing``）。
2. **同步平台收藏只增不减**。网页端取消收藏或原帖被删除时，本地之前同步的收藏继续保留；
   同步只对新条目做增量 upsert（``replace_platform_favorites`` 永不 DELETE），翻页是否收敛
   只影响日志提示。用户主动在桌面端取消收藏走 ``DELETE /favorites/{topic_id}``：同时清掉
   ``topic_favorites`` 与 ``platform_favorites`` 并写 ``favorite_removals`` 黑名单，后续同步
   不会把取消过的话题重新加回。
3. **翻页之间要有最小间隔**，并在命中账号冷却时整轮让路（``rate_limit_guard``）。

main 侧能力全部用 :func:`configure` 注入，本模块不 ``import backend.main``：
打开本地库、隐蔽请求头、风速控、可中断等待，以及任务框架的五个入口。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

import requests
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import rate_limit_guard
from .db_path_manager import get_db_path_manager
from .logger_config import log_info, log_warning
from .zsxq_interactive_crawler import ZSXQInteractiveCrawler
from .zsxq_retry import normalize_error_code

router = APIRouter()


class FavoritesFetchRequest(BaseModel):
    """补采缺失收藏：一次补多少条（每条一次详情请求，走采集节流）。"""
    limit: Optional[int] = Field(default=50, ge=1, le=500, description="单轮最多补采条数")


# 收藏 = 本地收藏（topic_favorites）∪ 平台收藏（platform_favorites 缓存）。
# 本地收藏用于标记「本应用内收藏」；平台收藏来自知识星球 /v2/users/self/favorites。
# 平台收藏是分页接口，单页最多 20 条；最多翻这么多页，避免异常数据导致长循环。
FAVORITE_PAGE_SIZE = 20
MAX_FAVORITE_PAGES = 50
# 收藏翻页之间的最小间隔：一页 20 条，连翻 10 页就是一串连发请求
FAVORITE_PAGE_INTERVAL_SECONDS = 3.0
# 「补采缺失收藏」单轮最多补多少条（每条一次详情请求，走采集节流）
FAVORITES_FETCH_MAX_PER_RUN = 50


def _not_configured(name: str) -> Callable[..., Any]:
    def _raise(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError(f"favorites_routes 未配置 {name}，请先调用 configure()")
    return _raise


# main 侧注入的能力（未注入时调用会立刻抛 RuntimeError，不会静默跑空实现）
open_local_topics_db: Callable[..., Any] = _not_configured("open_local_topics_db")
build_stealth_headers: Callable[..., Dict[str, str]] = _not_configured("build_stealth_headers")
note_rate_limit: Callable[[str], None] = _not_configured("note_rate_limit")
wait_or_stop: Callable[..., bool] = _not_configured("wait_or_stop")
create_task: Callable[..., str] = _not_configured("create_task")
update_task: Callable[..., None] = _not_configured("update_task")
add_task_log: Callable[..., None] = _not_configured("add_task_log")
is_task_stopped: Callable[[str], bool] = _not_configured("is_task_stopped")
complete_crawl_task: Callable[..., None] = _not_configured("complete_crawl_task")
spawn_task_worker: Callable[..., None] = _not_configured("spawn_task_worker")
trigger_crawl_image_backfill: Callable[..., Any] = _not_configured("trigger_crawl_image_backfill")


def configure(
    *,
    open_local_topics_db: Callable[..., Any],
    build_stealth_headers: Callable[..., Dict[str, str]],
    note_rate_limit: Callable[[str], None],
    wait_or_stop: Callable[..., bool],
    create_task: Callable[..., str],
    update_task: Callable[..., None],
    add_task_log: Callable[..., None],
    is_task_stopped: Callable[[str], bool],
    complete_crawl_task: Callable[..., None],
    spawn_task_worker: Callable[..., None],
    trigger_crawl_image_backfill: Callable[..., Any],
) -> None:
    """装配 main 侧能力；在 ``app.include_router`` 之后、首请求之前调用一次。"""
    globals().update(
        open_local_topics_db=open_local_topics_db,
        build_stealth_headers=build_stealth_headers,
        note_rate_limit=note_rate_limit,
        wait_or_stop=wait_or_stop,
        create_task=create_task,
        update_task=update_task,
        add_task_log=add_task_log,
        is_task_stopped=is_task_stopped,
        complete_crawl_task=complete_crawl_task,
        spawn_task_worker=spawn_task_worker,
        trigger_crawl_image_backfill=trigger_crawl_image_backfill,
    )


@router.get("/api/groups/{group_id}/favorites/count")
def get_favorites_count(group_id: int):
    """获取收藏合计数量（本地 ∪ 平台，按话题去重）"""
    try:
        db = open_local_topics_db(str(group_id))
        try:
            total = db.count_favorites()
            local_count = db.count_local_favorites()
            platform_count = db.get_platform_favorite_count()
            last_sync = db.get_platform_favorites_last_sync()
        finally:
            db.close()
        return {
            "count": total,
            "local_count": local_count,
            "platform_count": platform_count,
            "platform_last_sync": last_sync,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取收藏数量失败: {str(e)}")


@router.get("/api/groups/{group_id}/favorites/topics")
def get_favorite_topics(group_id: int, page: int = 1, per_page: int = 20):
    """获取收藏话题列表（本地 ∪ 平台，按收藏时间倒序）"""
    try:
        db = open_local_topics_db(str(group_id))
        try:
            result = db.get_favorite_topics(page, per_page)
        finally:
            db.close()
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取收藏话题失败: {str(e)}")


@router.post("/api/groups/{group_id}/favorites/sync-platform")
def sync_platform_favorites(group_id: int):
    """从知识星球同步平台收藏到本地缓存。

    平台收藏可能包含本期未采集的话题，这里只缓存 topic_id / group_id / favor_time；
    展示时再与本地 topics 表 JOIN，因此"平台收藏但本地没有数据"的话题不会凭空出现。
    """
    from .crawler_registry import get_cookie_for_group

    try:
        cookie = get_cookie_for_group(str(group_id))
        if not cookie or cookie == "your_cookie_here":
            raise HTTPException(status_code=400, detail="未找到可用 Cookie，请先在账号管理中配置")

        headers = build_stealth_headers(cookie)
        items: List[Dict[str, Any]] = []
        begin_time = ""
        seen_topic_ids = set()
        # 翻页是否「正常收敛」：拿到不足一页或空页才算完整列表。
        # 被 1059 打断、整页重复、达到翻页上限都属于不完整，此时不能拿它覆盖缓存。
        fetch_complete = False
        # 分页拉取：接口用 begin_time 向后翻页，直到返回不足一页或重复
        for _page_index in range(MAX_FAVORITE_PAGES):
            # 翻页之间插最小间隔：一页 20 条、连翻 10 页就是一串连发请求，
            # 这正是收藏同步最容易踩 1059 的地方。
            if _page_index and rate_limit_guard.wait_seconds() <= 0:
                wait_or_stop(FAVORITE_PAGE_INTERVAL_SECONDS)
            if rate_limit_guard.should_defer():
                remaining = int(max(1, rate_limit_guard.wait_seconds()))
                log_warning(
                    f"平台收藏翻页遇到风控冷却，本次按不完整处理: group={group_id}, "
                    f"剩余冷却 {remaining} 秒"
                )
                if _page_index == 0:
                    # 首屏就撞上冷却：一条都没拉到，绝不能返回「同步成功 0 条」，
                    # 那会让用户以为平台收藏真被清空了。直接告诉前端还要等多久。
                    raise HTTPException(
                        status_code=429,
                        detail=(
                            f"平台风控冷却中，约 {remaining} 秒后再同步（本次未改动本地缓存）"
                        ),
                    )
                break
            params: Dict[str, Any] = {"count": FAVORITE_PAGE_SIZE}
            if begin_time:
                params["begin_time"] = begin_time
            try:
                response = requests.get(
                    "https://api.zsxq.com/v2/users/self/favorites",
                    headers=headers,
                    params=params,
                    timeout=30,
                )
            except requests.RequestException as exc:
                raise HTTPException(status_code=502, detail=f"请求平台收藏失败: {exc}")

            try:
                payload = response.json()
            except ValueError:
                raise HTTPException(status_code=502, detail="平台收藏接口返回非 JSON")

            if not isinstance(payload, dict) or not payload.get("succeeded"):
                code = payload.get("code") if isinstance(payload, dict) else None
                if normalize_error_code(code) == 1059:
                    note_rate_limit("favorites")
                    remaining = int(max(1, rate_limit_guard.wait_seconds()))
                    # 1059 是账号级风控，不是服务端故障：回 502 会让前端当「后端挂了」，
                    # 用户连点两次就会连吃两个 502。改成 429 + 明确的等待秒数。
                    raise HTTPException(
                        status_code=429,
                        detail=(
                            f"平台风控中（code=1059），约 {remaining} 秒后再同步；"
                            "本次未改动本地缓存"
                        ),
                    )
                text = (
                    payload.get("error_message")
                    or payload.get("error")
                    or payload.get("message")
                    or "未知原因"
                ) if isinstance(payload, dict) else "未知原因"
                if code in (401, 403):
                    raise HTTPException(
                        status_code=401,
                        detail=f"平台收藏需要重新登录（code={code}, {text}）",
                    )
                raise HTTPException(status_code=502, detail=f"平台收藏接口失败: code={code}, {text}")

            rate_limit_guard.mark_success()
            favorites = ((payload.get("resp_data") or {}) if isinstance(payload.get("resp_data"), dict) else {}).get("favorites") or []
            if not favorites:
                # 空页：平台明确表示没有更多（含"收藏已清空"），这是唯一能认定完整的空结果
                fetch_complete = True
                break

            page_new = 0
            oldest_time = ""
            for entry in favorites:
                if not isinstance(entry, dict):
                    continue
                topic = entry.get("topic") or {}
                topic_id = topic.get("topic_id")
                if topic_id in (None, ""):
                    continue
                topic_group = (topic.get("group") or {}).get("group_id")
                favor_time = str(entry.get("favor_time") or "")
                if favor_time:
                    if not oldest_time or favor_time < oldest_time:
                        oldest_time = favor_time
                if topic_id in seen_topic_ids:
                    continue
                seen_topic_ids.add(topic_id)
                page_new += 1
                # 只记录属于当前群组的收藏，避免把其他群的收藏写进本群库
                try:
                    topic_group_id = int(topic_group) if topic_group is not None else None
                except (TypeError, ValueError):
                    topic_group_id = None
                if topic_group_id is not None and str(topic_group_id) != str(group_id):
                    continue
                items.append({
                    "topic_id": topic_id,
                    "group_id": topic_group_id,
                    "favor_time": favor_time,
                })

            if len(favorites) < FAVORITE_PAGE_SIZE:
                fetch_complete = True
                break
            if page_new == 0:
                # 整页都是重复 id：分页没有推进，不能据此判定平台只有这些收藏
                break
            if not oldest_time or oldest_time == begin_time:
                break
            begin_time = oldest_time

        db = open_local_topics_db(str(group_id))
        try:
            sync_result = db.replace_platform_favorites(items, complete=fetch_complete)
            total = db.count_favorites()
            last_sync = db.get_platform_favorites_last_sync()
        finally:
            db.close()

        log_info(
            f"平台收藏同步完成: group={group_id}, 写入={sync_result['written']}, "
            f"移除={sync_result['removed']}（只增不减，本地历史收藏保留）, "
            f"翻页完整={sync_result['completed']}, 收藏合计={total}"
        )
        if not sync_result["completed"]:
            log_warning(
                f"平台收藏本次翻页未正常收敛（可能被风控打断），已保留原有缓存只做增量写入: "
                f"group={group_id}"
            )
        return {
            "success": True,
            "synced": sync_result["written"],
            "favorites_count": total,
            "platform_last_sync": last_sync,
            "complete": sync_result["completed"],
            "guarded": sync_result["guarded"],
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"同步平台收藏失败: {str(e)}")


@router.get("/api/groups/{group_id}/favorites/missing")
def get_missing_platform_favorites(group_id: int, limit: int = 200):
    """平台收藏里本地还没有正文的话题（只读本地库，不出网）。"""
    db = None
    try:
        db = open_local_topics_db(str(group_id), readonly=True)
        topic_ids = db.list_platform_favorites_missing_local(limit=limit)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"读取缺失收藏失败: {str(e)}")
    finally:
        if db is not None:
            db.close()
    return {"missing_count": len(topic_ids), "topic_ids": topic_ids}


@router.post("/api/groups/{group_id}/favorites/fetch-missing")
async def fetch_missing_platform_favorites(group_id: int, request: FavoritesFetchRequest = None):
    """按正常采集节奏，逐条把「平台有收藏、本地没正文」的话题补进来。

    不在同步收藏时顺手拉正文——那样一页 20 条就是 20 次详情请求，必被 1059 拦截。
    这里做成独立任务：走 crawler 的节流、命中冷却就整轮等待，逐条如实计数。
    """
    from .crawler_registry import get_cookie_for_group
    from .zsxq_retry import TOPIC_GONE_ERROR_CODES

    limit = (request.limit if request else FAVORITES_FETCH_MAX_PER_RUN)
    limit = max(1, min(int(limit or FAVORITES_FETCH_MAX_PER_RUN), 500))
    try:
        task_id = create_task(
            "favorites_fetch",
            f"补采缺失的平台收藏（最多 {limit} 条，群组: {group_id}）",
            group_id,
        )

        def run_favorites_fetch_task(task_id: str, group_id: str, limit: int):
            try:
                update_task(task_id, "running", "开始补采缺失的平台收藏...")

                def log_callback(message: str):
                    add_task_log(task_id, message)

                def stop_check() -> bool:
                    return is_task_stopped(task_id)

                cookie = get_cookie_for_group(group_id)
                if not cookie:
                    add_task_log(task_id, "❌ 未找到可用 Cookie，请先在账号管理中配置")
                    update_task(task_id, "failed", "未找到可用 Cookie")
                    return

                path_manager = get_db_path_manager()
                crawler = ZSXQInteractiveCrawler(
                    cookie, group_id, path_manager.get_topics_db_path(group_id), log_callback
                )
                crawler.stop_check_func = stop_check

                db = None
                try:
                    db = open_local_topics_db(str(group_id), readonly=True)
                    missing = db.list_platform_favorites_missing_local(limit=limit)
                finally:
                    if db is not None:
                        db.close()

                if not missing:
                    add_task_log(task_id, "✅ 平台收藏里的话题本地都已有正文，无需补采")
                    complete_crawl_task(task_id, group_id, "无需补采", {"new_topics": 0, "errors": 0})
                    return

                add_task_log(task_id, f"📋 需补采 {len(missing)} 条（按正常采集节奏逐条拉取）")
                headers = build_stealth_headers(cookie)
                ok = failed = skipped = comment_errors = rate_limited = 0

                for index, topic_id in enumerate(missing, 1):
                    if stop_check():
                        add_task_log(task_id, "🛑 任务已停止")
                        break
                    if rate_limit_guard.should_defer():
                        remaining = int(rate_limit_guard.wait_seconds())
                        add_task_log(
                            task_id, f"⏸ 平台限流冷却中，等待 {remaining} 秒后继续（第 {index}/{len(missing)} 条）"
                        )
                        if not rate_limit_guard.sleep_until_ready(should_stop=stop_check):
                            break

                    crawler.smart_delay()
                    try:
                        response = requests.get(
                            f"https://api.zsxq.com/v2/topics/{topic_id}", headers=headers, timeout=20
                        )
                        payload = response.json()
                    except Exception as exc:
                        failed += 1
                        add_task_log(task_id, f"⚠️ [{index}/{len(missing)}] 话题 {topic_id} 请求失败: {exc}")
                        continue

                    if not isinstance(payload, dict) or not payload.get("succeeded"):
                        code = normalize_error_code(payload.get("code")) if isinstance(payload, dict) else None
                        if code in TOPIC_GONE_ERROR_CODES:
                            skipped += 1
                            add_task_log(
                                task_id, f"⏭ [{index}/{len(missing)}] 话题 {topic_id} 已删除（code={code}），跳过"
                            )
                            continue
                        if code == 1059:
                            rate_limited += 1
                            note_rate_limit("favorites_fetch")
                            add_task_log(
                                task_id,
                                f"⚠️ [{index}/{len(missing)}] 话题 {topic_id} 命中风控，留待下一轮",
                            )
                            continue
                        failed += 1
                        add_task_log(
                            task_id, f"⚠️ [{index}/{len(missing)}] 话题 {topic_id} 平台返回失败（code={code}）"
                        )
                        continue

                    topic = (payload.get("resp_data") or {}).get("topic") or {}
                    if not topic:
                        failed += 1
                        add_task_log(task_id, f"⚠️ [{index}/{len(missing)}] 话题 {topic_id} 详情为空")
                        continue
                    rate_limit_guard.mark_success()

                    stats = crawler.store_batch_data(
                        {"succeeded": True, "resp_data": {"topics": [topic]}}
                    )
                    comment_errors += int(stats.get("comment_errors", 0) or 0)
                    if stats.get("errors"):
                        failed += 1
                        add_task_log(task_id, f"❌ [{index}/{len(missing)}] 话题 {topic_id} 入库失败（已整体回滚）")
                    elif stats.get("comment_errors"):
                        ok += 1
                        add_task_log(
                            task_id,
                            f"⚠️ [{index}/{len(missing)}] 话题 {topic_id} 已入库，但评论未抓全（已记待办下轮补采）",
                        )
                    else:
                        ok += 1
                        add_task_log(task_id, f"✅ [{index}/{len(missing)}] 话题 {topic_id} 已入库")

                if ok:
                    trigger_crawl_image_backfill(group_id, source_task_id=task_id, log_callback=log_callback)
                result = {
                    "new_topics": ok,
                    "updated_topics": 0,
                    "errors": failed,
                    "comment_errors": comment_errors,
                    "rate_limited": rate_limited,
                    "skipped": skipped,
                    "missing_before": len(missing),
                }
                complete_crawl_task(task_id, group_id, "缺失收藏补采完成", result)
            except Exception as e:
                if not is_task_stopped(task_id):
                    add_task_log(task_id, f"❌ 补采缺失收藏失败: {str(e)}")
                    update_task(task_id, "failed", f"补采失败: {str(e)}")

        spawn_task_worker(task_id, run_favorites_fetch_task, task_id, str(group_id), limit)
        return {"task_id": task_id, "message": "任务已创建，正在后台补采"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"创建补采任务失败: {str(e)}")


@router.post("/api/groups/{group_id}/favorites/{topic_id}")
def add_local_favorite(group_id: int, topic_id: int):
    """把话题加入本地收藏（仅写入本地数据库；若之前在桌面端取消过则移出黑名单）"""
    try:
        db = open_local_topics_db(str(group_id))
        try:
            db.cursor.execute(
                'SELECT COUNT(*) FROM topics WHERE topic_id = ? AND group_id = ?',
                (topic_id, group_id)
            )
            if db.cursor.fetchone()[0] == 0:
                raise HTTPException(status_code=404, detail="话题在该群组中不存在")

            db.add_local_favorite(topic_id)
            count = db.count_favorites()
            is_platform = topic_id in db.get_platform_favorite_ids()
        finally:
            db.close()

        return {
            "success": True,
            "topic_id": str(topic_id),
            "is_local_favorite": True,
            "is_platform_favorite": is_platform,
            "favorites_count": count,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"加入本地收藏失败: {str(e)}")


@router.delete("/api/groups/{group_id}/favorites/{topic_id}")
def remove_favorite(group_id: int, topic_id: int):
    """桌面端取消收藏：本地收藏与平台收藏缓存一起移除，并阻止下次同步重新加回。

    仅改本地数据库，不会去网页端取消收藏。
    """
    try:
        db = open_local_topics_db(str(group_id))
        try:
            db.remove_favorite(topic_id)
            count = db.count_favorites()
        finally:
            db.close()

        return {
            "success": True,
            "topic_id": str(topic_id),
            "is_local_favorite": False,
            "is_platform_favorite": False,
            "favorites_count": count,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"取消收藏失败: {str(e)}")
