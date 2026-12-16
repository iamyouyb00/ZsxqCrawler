#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读探针：验证图片入库的「跳过」（blob_skip_at）判定是否成立。

背景
----
`backend/main.py` 的 `run_image_backfill_task` 把两种情况判为内容级不可恢复，
写 `blob_skip_at` 永久跳过：

1. 刷新话题详情返回业务码 1007（话题不存在/已删除）或 1011（作者被拉黑）；
2. 话题详情能拉到，但返回的 JSON 里已经找不到这张图（刷新成功却拿不到新 URL）。

如果这两条来自「被拦截页顶替」「权限退化」「图片提取漏字段」，就会把本来还能
下载的图永久钉死。本脚本逐张验证，不写任何数据库表。

判定口径（一道比一道宽）
------------------------
对每一张被标记跳过的图片：

- 话题详情里还返回这个 `image_id`  → **误判**（清标记即可救回）
- 未命中，但库里存的 URL 仍能下到真图 → **误判**（URL 没过期）
- 直连只有 1734 字节防盗链占位图 / 不是图片 → 真不可恢复
- 话题详情返回 1007/1011              → 真删除，判定正确
- 话题详情被拦截页顶替、HTTP 非 2xx   → 不可信，先解决 Cookie/风控

用法
----
    .\\.venv\\Scripts\\python.exe scripts\\probe_skipped_topics.py --group 15284248885222
    ... --topics 8 --images-per-topic 3 --sleep 5

退出码：0 = 跳过判定全部成立；1 = 发现误判或不可信结果；2 = 参数/环境问题。
"""

import argparse
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir)))

# 知识星球过期签名统一返回这个尺寸的防盗链占位 JPEG（见 AGENTS.md 1.3）
PLACEHOLDER_BYTES = 1734
PLACEHOLDER_TOLERANCE = 16


def default_data_dir() -> str:
    env = (os.environ.get("ZSXQ_DATA_DIR") or "").strip()
    if env:
        return os.path.abspath(os.path.expanduser(env))
    if sys.platform == "win32":
        base = os.getenv("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    elif sys.platform == "darwin":
        base = os.path.join(os.path.expanduser("~"), "Library", "Application Support")
    else:
        base = os.getenv("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "zsxq-crawler-desktop")


def open_ro(path: str) -> sqlite3.Connection:
    return sqlite3.connect("file:%s?mode=ro" % path.replace("\\", "/"), uri=True, timeout=15)


def collect_skipped_topics(db_path: str, limit: int):
    """[(topic_id, 库内图片数, 跳过数, 话题创建时间)]，只读。"""
    conn = open_ro(db_path)
    try:
        rows = conn.execute(
            """
            select i.topic_id, count(*),
                   sum(case when i.blob_skip_at is not null then 1 else 0 end),
                   coalesce(max(t.create_time), '')
              from images i left join topics t on t.topic_id = i.topic_id
             where i.blob_skip_at is not null and i.topic_id is not null
             group by i.topic_id
             order by max(i.blob_skip_at) desc
             limit ?
            """,
            (limit,),
        ).fetchall()
        return [(int(r[0]), r[1], r[2], str(r[3] or "")) for r in rows]
    finally:
        conn.close()


def collect_skipped_images(db_path: str, topic_id: int, limit: int):
    """该话题下被跳过且仍未入库的图片：[(image_id, url, skipped_at)]。"""
    conn = open_ro(db_path)
    try:
        rows = conn.execute(
            """
            select image_id, coalesce(original_url, large_url, thumbnail_url, ''), blob_skip_at
              from images
             where topic_id = ? and blob_skip_at is not null and image_data is null
             order by image_id
             limit ?
            """,
            (topic_id, limit),
        ).fetchall()
        return [(int(r[0]), str(r[1] or ""), str(r[2] or "")) for r in rows]
    finally:
        conn.close()


def collect_control_topic(db_path: str):
    conn = open_ro(db_path)
    try:
        row = conn.execute(
            """
            select i.topic_id, count(*)
              from images i left join topics t on t.topic_id = i.topic_id
             where i.image_data is not null and i.topic_id is not null
             group by i.topic_id
             order by coalesce(max(t.create_time), '') desc
             limit 1
            """
        ).fetchone()
        return (int(row[0]), row[1]) if row else None
    finally:
        conn.close()


def fetch_topic_detail(topic_id: int, cookie: str):
    """与 _fetch_topic_image_urls_once 完全相同的请求方式，返回原始观测。"""
    import requests

    import backend.main as M

    obs = {"topic_id": topic_id, "http": None, "succeeded": None, "code": None,
           "info": "", "image_ids": set(), "error": ""}
    try:
        response = requests.get(
            "https://api.zsxq.com/v2/topics/%s" % topic_id,
            headers=M.build_stealth_headers(cookie or ""),
            timeout=20,
        )
    except Exception as exc:
        obs["error"] = "%s: %s" % (type(exc).__name__, exc)
        return obs

    obs["http"] = response.status_code
    if not 200 <= response.status_code < 300:
        obs["error"] = "HTTP %s: %s" % (response.status_code,
                                       response.text[:160].replace("\n", " "))
        return obs
    try:
        payload = response.json()
    except ValueError:
        obs["error"] = "响应不是 JSON（疑似被拦截页顶替）: %r" % response.text[:120]
        return obs
    if not isinstance(payload, dict):
        obs["error"] = "payload 不是对象"
        return obs

    obs["succeeded"] = bool(payload.get("succeeded"))
    obs["code"] = M.normalize_error_code(payload.get("code"))
    obs["info"] = str(payload.get("error") or payload.get("info") or "")[:160]
    if obs["succeeded"]:
        acc = {}
        M._collect_image_urls_from_node(payload.get("resp_data") or {}, acc)
        obs["image_ids"] = set(acc.keys())
    return obs


def probe_stored_url(url: str, cookie: str):
    """直连库里存的 URL，判断还能不能拿到真图。返回 (状态, 说明)。"""
    import requests

    import backend.main as M

    if not url:
        return "no_url", "库里没有可用 URL"
    try:
        response = requests.get(url, headers=M.build_stealth_headers(cookie or ""),
                                timeout=20, stream=True)
    except Exception as exc:
        return "unknown", "连接失败 %s: %s" % (type(exc).__name__, exc)
    try:
        status = response.status_code
        declared = response.headers.get("content-length")
        chunk = next(response.iter_content(64 * 1024), b"") or b""
    finally:
        response.close()

    size = int(declared) if declared and declared.isdigit() else len(chunk)
    if not 200 <= status < 300:
        return "dead", "HTTP %s" % status
    looks_image = chunk[:3] == b"\xff\xd8\xff" or chunk[:8] == b"\x89PNG\r\n\x1a\n"
    if not looks_image:
        return "dead", "HTTP %s，返回内容不是图片（%d 字节）" % (status, size)
    if abs(size - PLACEHOLDER_BYTES) <= PLACEHOLDER_TOLERANCE:
        return "placeholder", "HTTP %s，仅 %d 字节，是防盗链占位图" % (status, size)
    return "alive", "HTTP %s，%d 字节，仍是真图" % (status, size)


def main() -> int:
    parser = argparse.ArgumentParser(description="只读探针：验证被跳过图片是否真的取不到")
    parser.add_argument("--group", required=True, help="群组 ID")
    parser.add_argument("--topics", type=int, default=5, help="探测多少个被跳过的话题（默认 5）")
    parser.add_argument("--images-per-topic", type=int, default=2, help="每话题最多核对几张图（默认 2）")
    parser.add_argument("--sleep", type=float, default=5.0, help="每次请求间隔秒数（默认 5）")
    parser.add_argument("--data-dir", default="", help="数据目录，默认与安装版一致")
    args = parser.parse_args()

    data_dir = os.path.abspath(os.path.expanduser(args.data_dir)) if args.data_dir else default_data_dir()
    db_path = os.path.join(data_dir, "output", "databases", args.group,
                           "zsxq_topics_%s.db" % args.group)
    print("数据目录:", data_dir)
    print("话题库  :", db_path)
    if not os.path.isfile(db_path):
        print("[ERROR] 话题库不存在，检查 --data-dir 或 --group")
        return 2

    import backend.main as M

    try:
        cookie = M.get_cookie_for_group(args.group)
    except Exception as exc:
        print("[WARN] 按群组取 Cookie 失败(%s)，回退到主 Cookie" % exc)
        cookie = None
    if not cookie:
        cookie = M.get_primary_cookie()
    if not cookie or cookie == "your_cookie_here":
        print("[ERROR] 没有可用 Cookie，先在账号管理里登录")
        return 2
    print("Cookie  : 已加载（长度 %d，不打印内容）" % len(cookie))
    print("数据库  : 只读打开（mode=ro），本脚本不写任何表")
    print()

    control = collect_control_topic(db_path)
    if control:
        obs = fetch_topic_detail(control[0], cookie)
        ok = bool(obs["succeeded"]) and bool(obs["image_ids"])
        print("== 对照话题（已入库 %s 张）==" % control[1])
        print("  topic %s  HTTP=%s succeeded=%s code=%s 图片=%d  →  %s"
              % (control[0], obs["http"], obs["succeeded"], obs["code"],
                 len(obs["image_ids"]), "Cookie 有效" if ok else "Cookie 可疑"))
        if not ok:
            print("  [STOP] 对照话题都拉不到，先解决 Cookie/风控，再看被跳过的图")
            return 1
        time.sleep(args.sleep)
        print()

    topics = collect_skipped_topics(db_path, args.topics)
    if not topics:
        print("该群没有 blob_skip_at 标记的图片，无需探测")
        return 0

    stats = {"真不可恢复": 0, "误判": 0, "不可信": 0}
    print("== 被标记跳过的话题（%d 个）==" % len(topics))
    for index, (topic_id, img_total, skip_total, create_time) in enumerate(topics, 1):
        images = collect_skipped_images(db_path, topic_id, args.images_per_topic)
        detail = fetch_topic_detail(topic_id, cookie)
        print("  [%d] topic %s  库内 %s 张（跳过 %s），话题创建 %s"
              % (index, topic_id, img_total, skip_total, create_time))
        if detail["error"]:
            print("      详情请求失败: %s" % detail["error"])
        elif detail["succeeded"] is False:
            print("      详情: HTTP=%s code=%s %s"
                  % (detail["http"], detail["code"], detail["info"]))
        else:
            print("      详情: HTTP=%s succeeded=True，返回图片 %d 张"
                  % (detail["http"], len(detail["image_ids"])))

        for image_id, url, skipped_at in images:
            in_detail = str(image_id) in detail["image_ids"]
            if in_detail:
                state, state_detail = "alive", "话题详情里仍有这个 image_id，可直接刷新 URL 救回"
            else:
                time.sleep(args.sleep)
                state, state_detail = probe_stored_url(url, cookie)

            if detail["error"]:
                verdict = "不可信"
            elif detail["succeeded"] is False:
                verdict = "真不可恢复" if detail["code"] in (1007, 1011) else "不可信"
            elif state == "alive":
                verdict = "误判"
            elif state in ("placeholder", "dead", "no_url"):
                verdict = "真不可恢复"
            else:
                verdict = "不可信"
            stats[verdict] += 1

            print("      - image %s（标记于 %s）" % (image_id, skipped_at))
            print("        详情命中: %s；已存 URL: %s" % (in_detail, state_detail))
            print("        判定: %s" % verdict)

        if index < len(topics):
            time.sleep(args.sleep)

    print()
    print("== 汇总 ==")
    print("  真不可恢复 %d / 误判 %d / 不可信 %d"
          % (stats["真不可恢复"], stats["误判"], stats["不可信"]))
    if stats["误判"] or stats["不可信"]:
        print("  有可救回或不可信的图：先确认 Cookie/风控，再决定是否用「重试跳过图片」清标记。")
        return 1
    print("  跳过判定成立：这些图在平台侧确实取不到（话题已删，或详情已无此图且签名已过期）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
