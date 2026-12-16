"""群详情域：群信息、精华（digests）、群统计、断层候选、库信息、本地群元信息。

第十三刀从 `backend/main.py` 搬出（9 个对象、423 行正文）。只注入 1 项 main 侧能力：

| 注入项 | 为什么留在 main |
|--------|-----------------|
| `get_local_group_meta` | 本地群元信息读取被导入域、采集/群列表域（`crawl_routes`）与本域共用，main 侧还有调用点；各持一份会出现两套元信息口径 |

平台出网仍走 `crawl_helpers` 的页面缓存（`_page_cache_get/_put`，群信息 5 分钟 TTL，
`GROUP_INFO_CACHE_TTL_SECONDS` 随本域搬走），读路径不写库。未装配即抛 `RuntimeError`。
"""
from . import rate_limit_guard
from .crawl_helpers import (
    _note_rate_limit,
    _open_local_files_db,
    _open_local_topics_db,
    _page_cache_get,
    _page_cache_put,
)
from .crawler_registry import (
    cookie_is_known_invalid as _cookie_is_known_invalid,
    get_account_summary_for_group_auto,
    get_cookie_for_group,
)
from .db_path_manager import get_db_path_manager
from .image_routes import _interruptible_sleep, trigger_crawl_image_backfill
from .task_runtime import (
    _spawn_background_task,
    add_task_log,
    complete_crawl_task,
    create_task,
    is_task_stopped,
    update_task,
)
from .validators import validate_group_id, validate_pagination
from .zsxq_interactive_crawler import ZSXQInteractiveCrawler
from .zsxq_retry import normalize_error_code
from fastapi import APIRouter
from fastapi import HTTPException, Query
from pydantic import BaseModel, Field
from typing import Any, Dict
from typing import Optional
from datetime import datetime, timedelta
import asyncio
import requests

router = APIRouter()


# ---------------------------------------------------------------------------
# main 侧能力注入（未装配即抛 RuntimeError，避免静默跑空实现）
# ---------------------------------------------------------------------------
_DEPS: Dict[str, Any] = {}


def _not_configured(name: str):
    def _raise(*_args: Any, **_kwargs: Any):
        raise RuntimeError(f"group_routes.{name} 未装配：main 启动时需要 configure(...)")

    return _raise


get_local_group_meta: Any = _not_configured("get_local_group_meta")

class DigestFetchRequest(BaseModel):
    """精华主题采集设置。

    精华主题由平台侧标记（topic.digested=true），只能通过 ``scope=digests``
    读取；这里只需要节奏参数，复用与专栏采集一致的范围校验。
    """
    crawlIntervalMin: Optional[float] = Field(default=2.0, ge=1.0, le=60.0, description="采集间隔最小值(秒)")
    crawlIntervalMax: Optional[float] = Field(default=5.0, ge=1.0, le=60.0, description="采集间隔最大值(秒)")
    longSleepIntervalMin: Optional[float] = Field(default=30.0, ge=10.0, le=600.0, description="长休眠间隔最小值(秒)")
    longSleepIntervalMax: Optional[float] = Field(default=60.0, ge=10.0, le=600.0, description="长休眠间隔最大值(秒)")
    itemsPerBatch: Optional[int] = Field(default=10, ge=3, le=50, description="每批次处理数量")


GROUP_INFO_CACHE_TTL_SECONDS = 300.0


@router.get("/api/groups/{group_id}/meta")
def get_group_meta_local_http(group_id: str):
    """只读本地元信息（group_meta.json + 本地库），毫秒级，不触发任何账号探测。

    社群详情页冷启动先用它渲染标题/封面，再异步补充网络与统计信息，
    避免 Cookie 失效时首屏要等 1~10s 的账号探测。
    """
    try:
        gid = int(validate_group_id(group_id))
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="社群 ID 格式不正确")
    try:
        info = get_local_group_meta(gid)
        return info or {}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取本地社群信息失败: {str(e)}")


@router.get("/api/groups/{group_id}/info")
def get_group_info(group_id: str):
    """获取群组信息（带本地回退，避免401/500导致前端报错）。

    改为同步 def：内部有账号探测与同步网络请求，留在 async 里会阻塞事件循环。
    """
    try:
        # 本地回退数据构造（不访问官方API）
        def build_fallback(source: str = "fallback", note: str = None) -> dict:
            files_count = 0
            try:
                file_db = _open_local_files_db(group_id)
                try:
                    file_db.cursor.execute("SELECT COUNT(*) FROM files")
                    row = file_db.cursor.fetchone()
                    files_count = (row[0] or 0) if row else 0
                finally:
                    file_db.close()
            except Exception:
                files_count = 0

            try:
                gid = int(group_id)
            except Exception:
                gid = group_id

            result = {
                "group_id": gid,
                "name": f"群组 {group_id}",
                "description": "",
                "statistics": {"files": {"count": files_count}},
                "background_url": None,
                "account": get_account_summary_for_group_auto(group_id),
                "source": source,
            }
            if note:
                result["note"] = note
            return result

        # 5 分钟内的群详情直接用缓存，避免每次进群都打一次平台接口
        cached_info = _page_cache_get("group_info", group_id, GROUP_INFO_CACHE_TTL_SECONDS)
        if cached_info is not None:
            return dict(cached_info, source="cache")

        # 账号级 1059 冷却中：不发请求，直接本地回退
        if rate_limit_guard.should_defer():
            return build_fallback(note="rate_limited")

        # 自动匹配该群组所属账号，获取对应Cookie
        cookie = get_cookie_for_group(group_id)

        # 若没有可用 Cookie，直接返回本地回退，避免抛 400/500
        if not cookie:
            return build_fallback(note="no_cookie")

        # Cookie 已确认失效：跳过必然 401 的上游请求
        if _cookie_is_known_invalid(cookie):
            return build_fallback(note="cookie_invalid")

        # 调用官方接口
        url = f"https://api.zsxq.com/v2/groups/{group_id}"
        headers = {
            'Cookie': cookie,
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
        }

        response = requests.get(url, headers=headers, timeout=30)

        if response.status_code == 200:
            data = response.json()
            if data.get('succeeded'):
                group_data = data.get('resp_data', {}).get('group', {})
                rate_limit_guard.mark_success()
                info = {
                    "group_id": group_data.get('group_id'),
                    "name": group_data.get('name'),
                    "description": group_data.get('description'),
                    "statistics": group_data.get('statistics', {}),
                    "background_url": group_data.get('background_url'),
                    "account": get_account_summary_for_group_auto(group_id),
                    "source": "remote"
                }
                _page_cache_put("group_info", group_id, info)
                return dict(info)
            # 官方返回非 succeeded，也走回退
            if normalize_error_code(data.get('code')) == 1059:
                _note_rate_limit("group_info")
            return build_fallback(note="remote_response_failed")
        else:
            # 授权失败/权限不足 → 使用本地回退（200返回，减少前端告警）
            if response.status_code in (401, 403):
                return build_fallback(note=f"remote_api_{response.status_code}")
            # 其他状态码也回退
            return build_fallback(note=f"remote_api_{response.status_code}")

    except Exception:
        # 任何异常都回退为本地信息，避免 500
        return build_fallback(note="exception_fallback")


@router.get("/api/groups/{group_id}/digests")
def get_group_digests(group_id: str, page: int = 1, per_page: int = 20):
    """读取本群已入库的「精华主题」列表。

    精华由平台标记（``topics?scope=digests`` 的 ``digested=true``），
    这里只查本地库，不触发任何网络请求。
    """
    try:
        page, per_page = validate_pagination(page, per_page)
        db = _open_local_topics_db(group_id, readonly=True)
        try:
            result = db.get_digest_topics(group_id, page, per_page)
            total_digests = db.count_digest_topics(group_id)
        finally:
            db.close()
        return {
            "topics": result["topics"],
            "pagination": result["pagination"],
            "digest_count": total_digests,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取精华主题失败: {str(e)}")


@router.post("/api/groups/{group_id}/digests/fetch")
def fetch_group_digests(group_id: str, request: DigestFetchRequest):
    """采集本群的精华主题（后台任务）。

    走官方 ``scope=digests`` 逐页拉取，按 ``end_time`` 向前翻页；
    话题按常规链路入库（digested=true 随之落库），并复用图片入库与话题详情补抓。
    """
    try:
        task_id = create_task(
            "digest_fetch",
            f"采集精华主题 (群组: {group_id})",
            group_id,
            params=request.model_dump(),
        )

        def run_digest_task(task_id: str, group_id: str, settings: DigestFetchRequest) -> None:
            try:
                update_task(task_id, "running", "开始采集精华主题...")
                add_task_log(task_id, f"⭐ 开始采集群组 {group_id} 的精华主题")

                cookie = get_cookie_for_group(group_id)
                if not cookie:
                    update_task(task_id, "failed", "未找到可用 Cookie，请先配置账号")
                    add_task_log(task_id, "❌ 未找到可用 Cookie，请先配置账号")
                    return

                path_manager = get_db_path_manager()
                crawler = ZSXQInteractiveCrawler(
                    cookie, group_id, path_manager.get_topics_db_path(group_id),
                    lambda message: add_task_log(task_id, message),
                )
                crawler.stop_check_func = lambda: is_task_stopped(task_id)
                crawler.set_custom_intervals(
                    crawl_interval_min=settings.crawlIntervalMin,
                    crawl_interval_max=settings.crawlIntervalMax,
                    long_sleep_interval_min=settings.longSleepIntervalMin,
                    long_sleep_interval_max=settings.longSleepIntervalMax,
                )

                headers = crawler.get_stealth_headers()
                base_url = f"https://api.zsxq.com/v2/groups/{group_id}/topics"
                page_size = 20
                end_time = ""
                total_new = 0
                total_updated = 0
                total_skipped = 0
                total_errors = 0
                total_comment_errors = 0
                failed_pages = 0
                pages = 0
                # 精华总数通常远小于全量话题；这里用「本页少于 page_size」作为结束条件，
                # 并额外限制最大翻页数，避免平台异常时无限循环。
                max_pages = 200
                # 平台对 scope=digests 会间歇性返回 code 1059（实测同一请求重试即成功），
                # 因此按页面退避重试，而不是一遇风控就整轮放弃。
                max_page_retries = 5
                while pages < max_pages:
                    if is_task_stopped(task_id):
                        add_task_log(task_id, "🛑 任务已被用户停止")
                        return
                    # 账号级 1059 冷却：后台任务让路（用户可随时停止）
                    if rate_limit_guard.should_defer():
                        add_task_log(task_id, "⏳ 账号处于 1059 冷却中，等待冷却结束...")
                        if not rate_limit_guard.sleep_until_ready(
                            should_stop=lambda: is_task_stopped(task_id)
                        ):
                            add_task_log(task_id, "🛑 精华主题采集已停止")
                            return

                    url = f"{base_url}?scope=digests&count={page_size}"
                    if end_time:
                        url += f"&end_time={requests.utils.quote(end_time, safe='')}"

                    payload = None
                    last_failure = None
                    for attempt in range(max_page_retries):
                        if is_task_stopped(task_id):
                            add_task_log(task_id, "🛑 任务已被用户停止")
                            return
                        try:
                            response = requests.get(url, headers=headers, timeout=30)
                            payload = response.json()
                        except Exception as exc:
                            add_task_log(
                                task_id,
                                f"⚠️ 获取精华主题异常（第 {pages + 1} 页，"
                                f"第 {attempt + 1}/{max_page_retries} 次）: {exc}",
                            )
                            payload = None
                            last_failure = "exception"
                            if attempt < max_page_retries - 1:
                                if not _interruptible_sleep(task_id, 15 + attempt * 15):
                                    add_task_log(task_id, "🛑 精华主题采集已停止")
                                    return
                                continue
                            break

                        if not isinstance(payload, dict):
                            add_task_log(
                                task_id,
                                f"⚠️ 第 {pages + 1} 页响应格式异常（非 JSON 对象），停止翻页",
                            )
                            payload = None
                            last_failure = "api"
                            break

                        if payload.get("succeeded"):
                            rate_limit_guard.mark_success()
                            last_failure = None
                            break

                        code = payload.get("code")
                        detail_text = payload.get("info") or payload.get("error") or "未知错误"
                        if normalize_error_code(code) != 1059:
                            add_task_log(
                                task_id,
                                f"⚠️ 获取精华主题失败（code={code}）: {detail_text}",
                            )
                            last_failure = "api"
                            break

                        # 登记账号级冷却，让其它后台路径（探测/图片/收藏）同步让路
                        _note_rate_limit("digest_fetch")
                        last_failure = "rate_limited"
                        if attempt < max_page_retries - 1:
                            add_task_log(
                                task_id,
                                f"⚠️ 平台风控拦截（code 1059），"
                                f"等待冷却结束后重试（第 {attempt + 1}/{max_page_retries} 次）",
                            )
                            if not rate_limit_guard.sleep_until_ready(
                                should_stop=lambda: is_task_stopped(task_id)
                            ):
                                add_task_log(task_id, "🛑 精华主题采集已停止")
                                return
                            continue
                        add_task_log(
                            task_id,
                            f"⚠️ 平台风控拦截（code 1059），重试次数耗尽"
                            f"（第 {attempt + 1}/{max_page_retries} 次）",
                        )
                        break

                    if last_failure is not None:
                        total_errors += 1
                        failed_pages += 1
                        if last_failure == "rate_limited":
                            add_task_log(
                                task_id,
                                f"⚠️ 第 {pages + 1} 页连续 {max_page_retries} 次被风控拦截，停止翻页",
                            )
                        elif last_failure == "exception":
                            add_task_log(
                                task_id,
                                f"⚠️ 第 {pages + 1} 页连续 {max_page_retries} 次请求异常，停止翻页",
                            )
                        break

                    topics = (payload.get("resp_data") or {}).get("topics") or []
                    if not topics:
                        break
                    pages += 1

                    stats = crawler.store_batch_data(
                        {
                            "succeeded": True,
                            "resp_data": {
                                "topics": topics,
                                # 传空 user_specific，store_batch_data 只读 topics
                                "user_specific": {},
                            },
                        },
                        light_sync=False,
                    )
                    total_new += stats.get("new_topics", 0)
                    total_updated += stats.get("updated_topics", 0)
                    total_skipped += stats.get("skipped_topics", 0)
                    total_errors += stats.get("errors", 0)
                    total_comment_errors += stats.get("comment_errors", 0)
                    add_task_log(
                        task_id,
                        f"⭐ 第 {pages} 页：新增 {stats.get('new_topics', 0)}，"
                        f"更新 {stats.get('updated_topics', 0)}，本页共 {len(topics)} 条",
                    )

                    # 本页不足一页即认为已到末尾；满载时才需要再请求下一页
                    if len(topics) < page_size:
                        break
                    end_time = topics[-1].get("create_time") or ""
                    if not end_time:
                        break
                    crawler.smart_delay()
                    if is_task_stopped(task_id):
                        add_task_log(task_id, "🛑 精华主题采集已停止")
                        return

                if is_task_stopped(task_id):
                    return

                message = f"精华主题采集完成：新增 {total_new}，更新 {total_updated}，共 {pages} 页"
                if total_errors or total_comment_errors:
                    message += f"（失败页 {failed_pages}，异常 {total_errors} 条）"
                add_task_log(task_id, f"{'⚠️' if total_errors or total_comment_errors else '✅'} {message}")
                trigger_crawl_image_backfill(group_id, source_task_id=task_id)
                # 走统一收口：入库失败/评论未抓全会写进 partial 与消息，不再无条件 completed
                complete_crawl_task(task_id, group_id, message, {
                    "new_topics": total_new,
                    "updated_topics": total_updated,
                    "skipped_topics": total_skipped,
                    "errors": total_errors,
                    "comment_errors": total_comment_errors,
                    "failed_pages": failed_pages,
                    "pages": pages,
                })
            except Exception as e:
                if not is_task_stopped(task_id):
                    add_task_log(task_id, f"❌ 采集精华主题失败: {str(e)}")
                    update_task(task_id, "failed", f"采集精华主题失败: {str(e)}")

        if not _spawn_background_task(
            asyncio.to_thread(run_digest_task, task_id, group_id, request), task_id=task_id
        ):
            raise HTTPException(status_code=503, detail="服务正在关闭，精华采集任务未启动")

        return {"success": True, "task_id": task_id, "message": "精华主题采集任务已启动"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"启动精华主题采集失败: {str(e)}")


@router.get("/api/groups/{group_id}/stats")
def get_group_stats(group_id: int):
    """获取指定群组的统计信息"""
    try:
        db = _open_local_topics_db(str(group_id), readonly=True)
        cursor = db.cursor

        try:
            # 获取话题统计
            cursor.execute("SELECT COUNT(*) FROM topics WHERE group_id = ?", (group_id,))
            topics_count = cursor.fetchone()[0]

            # 获取用户统计 - 从talks表获取，因为topics表没有user_id字段
            cursor.execute("""
                SELECT COUNT(DISTINCT t.owner_user_id)
                FROM talks t
                JOIN topics tp ON t.topic_id = tp.topic_id
                WHERE tp.group_id = ?
            """, (group_id,))
            users_count = cursor.fetchone()[0]

            # 获取最新话题时间
            cursor.execute("SELECT MAX(create_time) FROM topics WHERE group_id = ?", (group_id,))
            latest_topic_time = cursor.fetchone()[0]

            # 获取最早话题时间
            cursor.execute("SELECT MIN(create_time) FROM topics WHERE group_id = ?", (group_id,))
            earliest_topic_time = cursor.fetchone()[0]

            # 获取总点赞数
            cursor.execute("SELECT SUM(likes_count) FROM topics WHERE group_id = ?", (group_id,))
            total_likes = cursor.fetchone()[0] or 0

            # 获取总评论数
            cursor.execute("SELECT SUM(comments_count) FROM topics WHERE group_id = ?", (group_id,))
            total_comments = cursor.fetchone()[0] or 0

            # 获取总阅读数
            cursor.execute("SELECT SUM(reading_count) FROM topics WHERE group_id = ?", (group_id,))
            total_readings = cursor.fetchone()[0] or 0

            # 本地已入库的精华话题数量（列表角标与空态判断用）
            digest_count = db.count_digest_topics(group_id)

            return {
                "group_id": group_id,
                "topics_count": topics_count,
                "digest_count": digest_count,
                "users_count": users_count,
                "latest_topic_time": latest_topic_time,
                "earliest_topic_time": earliest_topic_time,
                "total_likes": total_likes,
                "total_comments": total_comments,
                "total_readings": total_readings
            }
        finally:
            db.close()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取群组统计失败: {str(e)}")


@router.get("/api/groups/{group_id}/activity")
def get_group_activity(group_id: int, days: int = Query(90, ge=7, le=3650)):
    """群活跃度看板：话题量、互动、发帖时段分布与核心作者，全部来自本地库。

    **不产生任何平台请求**（这正是这个功能能放心开放的原因）：话题与互动指标直接扫
    `topics`/`comments`/`likes`，作者名取本地 `users` 表。`days` 上限 10 年，
    避免老库一次扫全表；`create_time` 是定宽 ISO 串，字典序即时间序，可以直接用
    `>= start_text` 走索引比较，不必在 SQL 里做日期函数（那会让索引失效）。
    """
    today = datetime.now().date()
    start_date = today - timedelta(days=days - 1)
    start_text = start_date.isoformat()
    try:
        db = _open_local_topics_db(str(group_id), readonly=True)
        try:
            topic_rows = db.conn.execute(
                "SELECT topic_id, create_time, digested, likes_count, comments_count "
                "FROM topics WHERE group_id = ? AND create_time >= ?",
                (group_id, start_text),
            ).fetchall()
            comment_total = db.conn.execute(
                "SELECT COUNT(*) FROM comments WHERE create_time >= ?", (start_text,)
            ).fetchone()[0] or 0
            author_rows = db.conn.execute(
                "SELECT tk.owner_user_id, COALESCE(u.name, ''), COUNT(*) AS c "
                "FROM talks tk "
                "JOIN topics t ON t.topic_id = tk.topic_id "
                "LEFT JOIN users u ON u.user_id = tk.owner_user_id "
                "WHERE t.group_id = ? AND t.create_time >= ? AND tk.owner_user_id IS NOT NULL "
                "GROUP BY tk.owner_user_id ORDER BY c DESC LIMIT 5",
                (group_id, start_text),
            ).fetchall()
        finally:
            db.close()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"统计群活跃度失败: {exc}")

    by_day: Dict[str, int] = {}
    by_weekday = [0] * 7
    by_hour = [0] * 24
    by_month: Dict[str, int] = {}
    digest_count = 0
    likes_total = 0
    comments_in_topics = 0

    for _topic_id, create_time, digested, likes_count, comments_count in topic_rows:
        digest_count += 1 if digested else 0
        likes_total += likes_count or 0
        comments_in_topics += comments_count or 0
        if not create_time:
            continue
        day_text = str(create_time)[:10]
        by_day[day_text] = by_day.get(day_text, 0) + 1
        by_month[day_text[:7]] = by_month.get(day_text[:7], 0) + 1
        try:
            moment = datetime.fromisoformat(str(create_time)[:19])
        except ValueError:
            continue
        by_weekday[moment.weekday()] += 1
        by_hour[moment.hour] += 1

    topic_total = len(topic_rows)
    active_days = len(by_day)
    busiest_date = ""
    busiest_count = 0
    for day_text, count in by_day.items():
        if count > busiest_count:
            busiest_date, busiest_count = day_text, count

    # 最长连续与当前连续：以「有话题发布的天」为标记，从今天往前数
    day_sequence = sorted(by_day)
    longest_streak = 0
    running = 0
    previous = None
    for day_text in day_sequence:
        current = datetime.fromisoformat(day_text).date()
        if previous is not None and (current - previous).days == 1:
            running += 1
        else:
            running = 1
        longest_streak = max(longest_streak, running)
        previous = current

    current_streak = 0
    if day_sequence:
        current_streak = 1
        cursor_day = datetime.fromisoformat(day_sequence[-1]).date()
        for day_text in reversed(day_sequence[:-1]):
            previous_day = datetime.fromisoformat(day_text).date()
            if (cursor_day - previous_day).days == 1:
                current_streak += 1
                cursor_day = previous_day
            else:
                break

    # 月度趋势：从窗口起点所在月补到今天，最多 12 个月，空月补 0（前端不用再补洞）
    month_keys = []
    month_cursor = today.replace(day=1)
    start_month = start_date.replace(day=1)
    while len(month_keys) < 12:
        month_keys.append(month_cursor.strftime("%Y-%m"))
        if month_cursor <= start_month:
            break
        month_cursor = (month_cursor - timedelta(days=1)).replace(day=1)
    month_keys.reverse()
    month_series = [
        {"month": month_key, "topics": by_month.get(month_key, 0)} for month_key in month_keys
    ]

    top_authors = []
    if topic_total:
        for user_id, name, count in author_rows:
            top_authors.append({
                "user_id": user_id,
                "name": name or str(user_id),
                "topics": count,
                "share": round(count / topic_total, 4),
            })

    return {
        "group_id": group_id,
        "days": days,
        "range": {"start": start_text, "end": today.isoformat()},
        "summary": {
            "topics": topic_total,
            "comments": comment_total,
            "comments_in_topics": comments_in_topics,
            "likes": likes_total,
            "active_days": active_days,
            "avg_topics_per_day": round(topic_total / max(active_days, 1), 2),
            "avg_topics_per_calendar_day": round(topic_total / days, 2),
            "busiest_day": {"date": busiest_date, "topics": busiest_count},
            "longest_streak": longest_streak,
            "current_streak": current_streak,
            "digest_ratio": round(digest_count / topic_total, 4) if topic_total else 0.0,
            "interaction_per_topic": round(
                (likes_total + comments_in_topics) / topic_total, 2
            ) if topic_total else 0.0,
        },
        "by_month": month_series,
        "by_weekday": by_weekday,
        "by_hour": by_hour,
        "top_authors": top_authors,
    }


@router.get("/api/groups/{group_id}/gap-candidates")
def get_group_gap_candidates(
    group_id: int,
    min_gap_hours: float = 72.0,
    max_gaps: int = 5,
    padding_hours: float = 12.0,
):
    """分析本地话题时间轴中的可疑断层，返回建议补全区间。"""
    db = None
    try:
        db = _open_local_topics_db(str(group_id), readonly=True)
        stats = db.get_timestamp_range_info()
        gaps = db.get_gap_candidates(
            max_gaps=max_gaps,
            min_gap_hours=min_gap_hours,
            padding_hours=padding_hours,
        )
        return {
            "group_id": group_id,
            "has_data": bool(stats.get("has_data")),
            "total_topics": int(stats.get("total_topics") or 0),
            "newest_timestamp": stats.get("newest_timestamp"),
            "oldest_timestamp": stats.get("oldest_timestamp"),
            "min_gap_hours": min_gap_hours,
            "max_gaps": max_gaps,
            "padding_hours": padding_hours,
            "gaps": gaps,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"分析群组断层失败: {str(e)}")
    finally:
        if db:
            db.close()


@router.get("/api/groups/{group_id}/database-info")
def get_group_database_info(group_id: int):
    """获取指定群组的数据库信息"""
    try:
        path_manager = get_db_path_manager()
        db_info = path_manager.get_database_info(str(group_id))

        return {
            "group_id": group_id,
            "database_info": db_info
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取数据库信息失败: {str(e)}")


def configure(
    *,
    get_local_group_meta: Any,
) -> None:
    """把 main 侧共用能力绑进本模块（幂等，重复调用以最后一次为准；晚绑定 lambda）。"""
    globals()["get_local_group_meta"] = get_local_group_meta
