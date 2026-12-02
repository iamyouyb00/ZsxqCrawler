#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""清理历史视频数据（只读预览 / --apply 才删除）。

v1.0.0 起视频不下载、不入库，但旧版本在 ``zsxq_columns_<群ID>.db`` 的
``videos`` 表里留过记录、在 ``column_videos/`` 下留过 mp4。本脚本用于一次性清理：

    python scripts/purge_videos.py                # 只打印，不删任何东西
    python scripts/purge_videos.py --apply        # 真正删除 videos 行与视频文件

判定口径与代码一致：
- 只处理 ``output/databases/<纯数字群ID>/`` 下的 ``zsxq_columns_*.db``；
- ``videos`` 表缺失时跳过（老库没这张表）；
- ``column_videos/`` 删除的是整个目录（含 m3u8 链接 txt 与封面残留）。

用法前提：与后端一致的数据目录。默认取 ``ZSXQ_DATA_DIR``，未设置时按
``packaged_path.get_data_dir()``（安装版 = ``%APPDATA%\\zsxq-crawler-desktop``）。
"""

import argparse
import os
import re
import shutil
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

GROUP_DIR_PATTERN = re.compile(r"^\d+$")


def resolve_data_dir(explicit: str) -> str:
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    from backend.packaged_path import get_data_dir

    return get_data_dir()


def iter_group_databases(databases_dir: str):
    if not os.path.isdir(databases_dir):
        return
    for name in sorted(os.listdir(databases_dir)):
        group_dir = os.path.join(databases_dir, name)
        if not GROUP_DIR_PATTERN.match(name) or not os.path.isdir(group_dir):
            continue
        for filename in sorted(os.listdir(group_dir)):
            if filename.startswith("zsxq_columns_") and filename.endswith(".db"):
                yield name, group_dir, os.path.join(group_dir, filename)


def count_videos(db_path: str):
    uri = "file:%s?mode=ro" % db_path.replace("\\", "/").replace("?", "%3f").replace("#", "%23")
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error:
        return None
    try:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='videos'"
        ).fetchone()
        if not row:
            return None
        return conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0]
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def purge_video_rows(db_path: str) -> int:
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.execute("BEGIN IMMEDIATE")
        deleted = conn.execute("DELETE FROM videos").rowcount
        conn.commit()
        return deleted
    except sqlite3.Error:
        conn.rollback()
        raise
    finally:
        conn.close()


def dir_stats(path: str):
    files = 0
    size = 0
    for root, _, names in os.walk(path):
        for name in names:
            files += 1
            try:
                size += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return files, size


def main() -> int:
    parser = argparse.ArgumentParser(description="清理历史视频记录与视频文件")
    parser.add_argument("--data-dir", default="", help="数据目录（默认 ZSXQ_DATA_DIR / 安装版 userData）")
    parser.add_argument("--apply", action="store_true", help="真正执行删除；不加时只预览")
    args = parser.parse_args()

    data_dir = resolve_data_dir(args.data_dir)
    databases_dir = os.path.join(data_dir, "output", "databases")
    print("数据目录: %s" % data_dir)
    print("数据库目录: %s" % databases_dir)
    print("模式: %s" % ("APPLY（会删除）" if args.apply else "预览（不删除）"))
    print("-" * 60)

    total_rows = 0
    total_files = 0
    total_size = 0
    touched_groups = 0
    errors = []

    for group_id, group_dir, db_path in iter_group_databases(databases_dir):
        rows = count_videos(db_path)
        videos_dir = os.path.join(group_dir, "column_videos")
        files, size = dir_stats(videos_dir) if os.path.isdir(videos_dir) else (0, 0)
        if not rows and not files:
            continue
        touched_groups += 1
        print("群 %s: videos 行 %s，column_videos %d 个文件 / %.1f MB" % (
            group_id,
            "无表" if rows is None else rows,
            files,
            size / 1024 / 1024,
        ))
        if rows:
            total_rows += rows
        total_files += files
        total_size += size

        if not args.apply:
            continue
        try:
            if rows:
                deleted = purge_video_rows(db_path)
                print("  → 已删除 videos 行 %d" % deleted)
            if os.path.isdir(videos_dir):
                shutil.rmtree(videos_dir)
                print("  → 已删除 column_videos 目录")
        except Exception as exc:  # noqa: BLE001 - 单群失败不影响其他群
            errors.append({"group_id": group_id, "error": str(exc)})
            print("  ✗ 失败: %s" % exc)

    print("-" * 60)
    print("涉及群组: %d；待清理 videos 行: %d；视频文件: %d 个 / %.1f MB" % (
        touched_groups, total_rows, total_files, total_size / 1024 / 1024,
    ))
    if not args.apply and touched_groups:
        print("这是预览。确认无误后加 --apply 执行删除。")
    if errors:
        print("失败 %d 个群，详见上方日志。" % len(errors))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
