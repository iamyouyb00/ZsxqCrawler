# -*- coding: utf-8 -*-
"""独立图片入库执行器：不依赖后端服务，直接驱动入库循环直到跑完。

策略与主循环 run_image_backfill_task 一致，但：
- 不占群锁、不需要 FastAPI，可长时间后台跑；
- 每批落一次进度，可随时 Ctrl-C，下次重跑从断点继续；
- 风控（1059）只累计计数、绝不写 blob_skip_at；
- 话题已删/作者拉黑（1007/1011）与详情无此图，立即标记不可恢复。

用法:
    python scripts/run_image_backfill.py <group_id> [--max N] [--batch 50]

注意: 数据库与 config.toml 由 backend.db_path_manager 按数据目录解析，
与当前工作目录无关，可在任意目录启动。
"""
import argparse
import os
import sqlite3
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.image_blob_store import (
    fetch_url, looks_like_image, list_pending_images_recent,
    mark_image_failure, mark_images_unrecoverable, migrate_images_columns,
    update_image_url, backfill_from_bytes, tune_sqlite_conn, SKIP_MARK_FAILED,
)
from backend.main import (
    IMAGE_FAIL_MARK_LIMIT, IMAGE_REFRESH_BLOCK_LIMIT, IMAGE_BACKFILL_MAX_COOLDOWNS,
    _fetch_topic_image_urls, _image_url_expired, load_config,
    load_crawl_settings, get_db_path_manager,
)
from backend.crawl_pacing import CrawlPacer
from backend import image_backfill_progress as progress


def log(msg):
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


def _has_skip(conn):
    """旧库可能还没 blob_skip_at 列。"""
    try:
        return any(r[1] == "blob_skip_at" for r in conn.execute("PRAGMA table_info(images)"))
    except sqlite3.Error:
        return False


def _pending_count(db_paths):
    """统计可入库口径待处理数（有 URL 且未判不可恢复）。"""
    total = 0
    for _n, path in db_paths:
        if not path or not os.path.isfile(path):
            continue
        try:
            conn = sqlite3.connect(path, check_same_thread=False)
            total += conn.execute(
                "SELECT COUNT(*) FROM images WHERE image_data IS NULL "
                "AND blob_skip_at IS NULL" if _has_skip(conn) else
                "SELECT COUNT(*) FROM images WHERE image_data IS NULL"
            ).fetchone()[0]
            conn.close()
        except sqlite3.Error:
            pass
    return total


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("group_id")
    ap.add_argument("--max", type=int, default=0, help="最多处理多少张(0=不限)")
    ap.add_argument("--batch", type=int, default=50)
    ap.add_argument("--refresh-retry-wait", type=float, default=0.0,
                    help="刷新失败后的额外等待；默认 0 交给 CrawlPacer")
    args = ap.parse_args()

    group_id = args.group_id
    cookie = (load_config() or {}).get("auth", {}).get("cookie", "")
    pm = get_db_path_manager()
    db_paths = [
        ("topics", pm.get_topics_db_path(group_id)),
        ("files", pm.get_files_db_path(group_id)),
        ("columns", pm.get_columns_db_path(group_id)),
    ]
    pacer = CrawlPacer(load_crawl_settings(load_config))
    log("节流: %s" % pacer.describe())

    skipped_at = datetime.now().isoformat(timespec="seconds")
    total_stored = total_failed = total_deleted = total_missing = 0
    total_processed = 0
    cooldowns = 0
    consecutive_failures = 0
    blocked_topic_ids = set()
    stop = False
    t_start = time.time()

    # 与后端任务共用同一张进度表：界面能读进度，启动时也能自动续跑
    pending_at_start = _pending_count(db_paths)
    progress.mark_running(group_id, pending=pending_at_start)
    log("待入库(开始时)=%d，已写入进度表" % pending_at_start)

    for db_name, db_path in db_paths:
        if stop:
            break
        if not db_path or not os.path.isfile(db_path):
            continue
        conn = sqlite3.connect(db_path, check_same_thread=False, timeout=30)
        tune_sqlite_conn(conn)
        migrate_images_columns(conn)
        topic_cache = {}
        after_ct, after_iid = "", 0
        log("=== [%s] 开始 ===" % db_name)
        while not stop:
            pending = list_pending_images_recent(
                conn, limit=args.batch, after_create_time=after_ct,
                after_image_id=after_iid, skip_marked=True)
            if not pending:
                break
            batch = []
            for image_id, url, topic_id, ct in pending:
                after_ct, after_iid = ct, image_id
                if args.max and total_processed >= args.max:
                    stop = True
                    break

                raw = None
                ctype = ""
                if url and not _image_url_expired(url):
                    time.sleep(pacer.next_delay())
                    got = fetch_url(url, cookie=cookie)
                    if got and looks_like_image(got[0]):
                        raw, ctype = got

                refresh_status = ""
                fresh_url = ""
                if raw is None and topic_id:
                    if topic_id not in topic_cache:
                        time.sleep(pacer.next_delay())
                        topic_cache[topic_id] = _fetch_topic_image_urls(str(topic_id), cookie)
                        if args.refresh_retry_wait:
                            time.sleep(args.refresh_retry_wait)
                    r = topic_cache[topic_id]
                    refresh_status = r.status
                    if not r.status:
                        fresh_url = r.urls.get(str(image_id), "")
                    if fresh_url and fresh_url != url:
                        update_image_url(conn, image_id, fresh_url)
                        time.sleep(pacer.next_delay())
                        got = fetch_url(fresh_url, cookie=cookie)
                        if got and looks_like_image(got[0]):
                            raw, ctype = got

                if raw is not None:
                    batch.append((image_id, raw, ctype))
                    consecutive_failures = 0
                    blocked_topic_ids.clear()
                elif refresh_status == "deleted":
                    res = (
                        mark_images_unrecoverable(conn, skipped_at, topic_id=topic_id)
                        if topic_id
                        else mark_images_unrecoverable(conn, skipped_at, image_id=image_id)
                    )
                    if res == SKIP_MARK_FAILED:
                        total_failed += 1
                        consecutive_failures += 1
                        log("⚠️ 话题 %s 跳过标记写库失败（库被占用），图片保留待入库"
                            % (topic_id or image_id))
                    else:
                        total_deleted += 1
                        consecutive_failures = 0
                        blocked_topic_ids.clear()
                elif refresh_status == "" and not fresh_url:
                    res = mark_images_unrecoverable(conn, skipped_at, image_id=image_id)
                    if res == SKIP_MARK_FAILED:
                        total_failed += 1
                        consecutive_failures += 1
                        log("⚠️ 图片 %s 跳过标记写库失败（库被占用），保留待入库" % image_id)
                    else:
                        total_missing += 1
                        consecutive_failures = 0
                        blocked_topic_ids.clear()
                else:
                    total_failed += 1
                    if refresh_status in ("rate_limited", "transient"):
                        # 风控与网络/5xx 抖动都是临时故障：只计数，绝不写 blob_skip_at
                        mark_image_failure(conn, image_id, IMAGE_FAIL_MARK_LIMIT,
                                           skipped_at, mark_skip=False)
                        if refresh_status == "rate_limited":
                            blocked_topic_ids.add(topic_id)
                            consecutive_failures = 0
                            if len(blocked_topic_ids) >= IMAGE_REFRESH_BLOCK_LIMIT:
                                cooldowns += 1
                                blocked_topic_ids.clear()
                                if cooldowns >= IMAGE_BACKFILL_MAX_COOLDOWNS:
                                    log("风控持续，先停本轮")
                                    stop = True
                                    break
                                log("⚠️ 风控连续命中，长休眠 %.0f 秒" % pacer.long_sleep_delay())
                                time.sleep(pacer.long_sleep_delay())
                        else:
                            blocked_topic_ids.clear()
                            consecutive_failures += 1
                            if consecutive_failures >= 20:
                                cooldowns += 1
                                consecutive_failures = 0
                                if cooldowns >= IMAGE_BACKFILL_MAX_COOLDOWNS:
                                    log("连续临时故障，先停本轮")
                                    stop = True
                                    break
                                log("⚠️ 连续临时故障，长休眠 %.0f 秒" % pacer.long_sleep_delay())
                                time.sleep(pacer.long_sleep_delay())
                    else:
                        consecutive_failures += 1
                        mark_image_failure(conn, image_id, IMAGE_FAIL_MARK_LIMIT, skipped_at)
                        if consecutive_failures >= 20:
                            cooldowns += 1
                            consecutive_failures = 0
                            if cooldowns >= IMAGE_BACKFILL_MAX_COOLDOWNS:
                                log("连续失败过多，先停本轮")
                                stop = True
                                break
                            log("⚠️ 连续失败，长休眠 %.0f 秒" % pacer.long_sleep_delay())
                            time.sleep(pacer.long_sleep_delay())

                total_processed += 1

            if batch:
                res = backfill_from_bytes(conn, batch)
                total_stored += res["stored"]
                conn.commit()

            # 进度行
            left = conn.execute(
                "SELECT COUNT(*) FROM images WHERE image_data IS NULL "
                "AND blob_skip_at IS NULL AND COALESCE(original_url,large_url,thumbnail_url) IS NOT NULL"
            ).fetchone()[0]
            el = time.time() - t_start
            rate = total_processed / el if el else 0
            progress.update_progress(
                group_id, total_processed, total_stored, total_failed, left)
            log("[%s] 处理=%d 入库=%d 失败=%d 已删=%d 无图=%d 剩余=%d %.1f张/秒"
                % (db_name, total_processed, total_stored, total_failed,
                   total_deleted, total_missing, left, rate))

        left = conn.execute(
            "SELECT COUNT(*) FROM images WHERE image_data IS NULL AND blob_skip_at IS NULL"
        ).fetchone()[0]
        conn.close()
        log("=== [%s] 结束，剩余待入库=%d ===" % (db_name, left))

    log("完成: 处理=%d 入库=%d 失败=%d 话题已删=%d 详情无图=%d 用时=%.0fs"
        % (total_processed, total_stored, total_failed, total_deleted,
           total_missing, time.time() - t_start))
    # 只有真正没有待入库项才标记完成，否则保留 running 以便下次续跑
    left_all = _pending_count(db_paths)
    if left_all == 0:
        progress.mark_completed(group_id, total_processed, total_stored, total_failed, pending=0)
        log("已全部入库，进度表标记 completed")
    else:
        progress.update_progress(group_id, total_processed, total_stored, total_failed, left_all)
        log("仍有 %d 张待入库，进度表保持 running（下次自动续跑）" % left_all)


if __name__ == "__main__":
    main()