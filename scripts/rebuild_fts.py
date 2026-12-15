#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""重建话题全文检索索引（FTS5）。

新采集/导入的话题会自动写索引；这个脚本只用于**老库补索引**或索引损坏后重来。
重建期间会持续写库，建议先退出桌面应用，避免与采集线程抢写锁。

用法：
    python scripts/rebuild_fts.py --list                 # 看每个群的索引进度
    python scripts/rebuild_fts.py --all                  # 重建全部本地群
    python scripts/rebuild_fts.py --group 15284248885222 # 只重建一个群
    python scripts/rebuild_fts.py --all --dry-run        # 只统计，不写

索引体积约为正文的 1.5–3 倍（中文双字切分），1 GB 级话题库首次重建可能耗时几分钟，
进度按每批次打印。中断后可重跑，脚本按 topic_id 全量覆盖，不会重复累积。
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import topic_search  # noqa: E402
from backend.db_path_manager import get_db_path_manager  # noqa: E402
from backend.group_catalog import scan_local_groups  # noqa: E402


def _topics_db_path(group_id: str) -> str:
    return get_db_path_manager().get_topics_db_path(str(group_id))


def _status(path: str) -> dict:
    if not os.path.exists(path):
        return {"exists": False}
    conn = sqlite3.connect(path)
    try:
        totals = conn.execute("SELECT COUNT(*) FROM topics").fetchone()[0]
        indexed = topic_search.count_rows(conn)
        return {"exists": True, "topics": int(totals), "indexed": int(indexed)}
    finally:
        conn.close()


def _rebuild_one(group_id: str, batch: int, dry_run: bool) -> bool:
    path = _topics_db_path(group_id)
    if not os.path.exists(path):
        print(f"[跳过] {group_id}: 话题库不存在")
        return False

    before = _status(path)
    print(f"[开始] {group_id} 库={path} 话题 {before.get('topics', 0)} 条，已索引 {before.get('indexed', 0)} 条")
    if dry_run:
        return True

    conn = sqlite3.connect(path)
    started = time.time()
    last_report = [0.0]

    def on_progress(indexed: int, total: int) -> None:
        now = time.time()
        if now - last_report[0] < 1.0 and indexed < total:
            return
        last_report[0] = now
        percent = (indexed / total * 100) if total else 100.0
        print(f"    {indexed}/{total}（{percent:.1f}%）耗时 {now - started:.0f}s")

    try:
        result = topic_search.rebuild(conn, batch_size=batch, on_progress=on_progress)
    finally:
        conn.close()

    after = _status(path)
    print(
        f"[完成] {group_id}: 索引 {result['indexed']}/{result['total']} 条，"
        f"表内 {after.get('indexed', 0)} 条，用时 {time.time() - started:.0f}s"
    )
    return result["ok"] == 1


def main() -> int:
    parser = argparse.ArgumentParser(description="重建话题全文检索索引（FTS5）")
    parser.add_argument("--group", action="append", default=[], help="群组 ID，可重复")
    parser.add_argument("--all", action="store_true", help="重建全部本地群")
    parser.add_argument("--batch", type=int, default=200, help="每批提交条数（默认 200）")
    parser.add_argument("--dry-run", action="store_true", help="只统计，不写库")
    parser.add_argument("--list", action="store_true", help="列出各群索引进度")
    args = parser.parse_args()

    groups = [str(g).strip() for g in args.group if str(g).strip()]
    if args.all:
        groups = sorted(scan_local_groups(), key=lambda x: str(x))
    if not groups:
        parser.print_help()
        return 1

    if args.list:
        for gid in groups:
            print(f"{gid}: {_status(_topics_db_path(gid))}")
        return 0

    failed = []
    for gid in groups:
        try:
            if not _rebuild_one(str(gid), max(1, args.batch), args.dry_run):
                failed.append(str(gid))
        except Exception as exc:  # noqa: BLE001 - 单个群失败不影响其它群
            print(f"[失败] {gid}: {exc}")
            failed.append(str(gid))

    if failed:
        print(f"\n有 {len(failed)} 个群重建失败：{', '.join(failed)}")
        return 1
    print(f"\n全部完成（{len(groups)} 个群）" + ("，本次为 dry-run 未写入" if args.dry_run else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())