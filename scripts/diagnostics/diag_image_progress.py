"""图片入库进度诊断。

用法:
    python scripts/diagnostics/diag_image_progress.py [group_id ...]

输出每个群三库（topics/files/columns）的：
- 总数 / 已入库 / 待入库 / 已跳过
- 待入库的签名是否已过期（过期的要靠「刷新话题拿新签名」才能救回）
- blob_fail_count 分布（长期为 0 说明失败路径没在计数）
- 图片记录是否缺 URL（缺 URL 的永远无法入库）
"""
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

BASE = os.path.join("output", "databases")
URL_EXPR = "COALESCE(original_url, large_url, thumbnail_url)"


def _expired(url: str) -> bool:
    """按 URL 的 e= 参数判断签名是否过期（与后端 _image_url_expired 同口径）。"""
    try:
        from urllib.parse import parse_qs, urlparse

        expiry = parse_qs(urlparse(url).query).get("e")
        if not expiry:
            return False
        import time

        return int(expiry[0]) < int(time.time())
    except (TypeError, ValueError):
        return False


def dump(path: str, label: str) -> None:
    if not os.path.isfile(path):
        print("[%s] 缺失: %s" % (label, path))
        return
    conn = sqlite3.connect(path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "images" not in tables:
            print("[%s] 无 images 表" % label)
            return
        cols = {r[1] for r in conn.execute("PRAGMA table_info(images)")}

        def scalar(sql):
            try:
                return conn.execute(sql).fetchone()[0]
            except sqlite3.Error:
                return None

        total = scalar("SELECT COUNT(*) FROM images") or 0
        stored = scalar("SELECT COUNT(*) FROM images WHERE image_data IS NOT NULL") or 0
        has_skip = "blob_skip_at" in cols
        skipped = scalar("SELECT COUNT(*) FROM images WHERE blob_skip_at IS NOT NULL") if has_skip else 0
        skipped = skipped or 0
        where_pending = "image_data IS NULL" + (" AND blob_skip_at IS NULL" if has_skip else "")
        pending = scalar("SELECT COUNT(*) FROM images WHERE %s" % where_pending) or 0
        zero_blob = scalar(
            "SELECT COUNT(*) FROM images WHERE image_data IS NOT NULL AND LENGTH(image_data)=0"
        ) or 0
        no_url = scalar(
            "SELECT COUNT(*) FROM images WHERE image_data IS NULL AND (%s) IS NULL" % URL_EXPR
        ) or 0

        print("[%s] %s" % (label, os.path.basename(path)))
        print("  总数=%d 已入库=%d 待入库=%d 已跳过=%d 零字节=%d 无URL=%d"
              % (total, stored, pending, skipped, zero_blob, no_url))
        if total:
            print("  入库率=%.2f%%  可入库完成率=%.2f%%"
                  % (100.0 * stored / total,
                     100.0 * stored / (stored + pending) if (stored + pending) else 0))

        if pending:
            expired = fresh = 0
            for (url,) in conn.execute(
                    "SELECT %s FROM images WHERE %s" % (URL_EXPR, where_pending)):
                if not url:
                    continue
                if _expired(url):
                    expired += 1
                else:
                    fresh += 1
            print("  待入库签名: 有效=%d 已过期=%d（过期需刷新话题救回）" % (fresh, expired))

        if "blob_fail_count" in cols and pending:
            dist = dict(conn.execute(
                "SELECT blob_fail_count, COUNT(*) FROM images WHERE %s GROUP BY 1 ORDER BY 1"
                % where_pending))
            print("  待入库 fail_count 分布: %s" % dist)

        if has_skip and skipped:
            by_time = list(conn.execute(
                "SELECT substr(blob_skip_at,1,13) t, COUNT(*) FROM images "
                "WHERE blob_skip_at IS NOT NULL GROUP BY 1 ORDER BY 1"))
            print("  跳过批次分布: %s" % by_time)
    finally:
        conn.close()


def main() -> None:
    if len(sys.argv) > 1:
        groups = [g for g in sys.argv[1:] if os.path.isdir(os.path.join(BASE, g))]
    else:
        groups = sorted(
            d for d in os.listdir(BASE)
            if d.isdigit() and os.path.isdir(os.path.join(BASE, d))
        ) if os.path.isdir(BASE) else []
    for gid in groups:
        for kind in ("topics", "files", "columns"):
            dump(os.path.join(BASE, gid, "zsxq_%s_%s.db" % (kind, gid)), "%s/%s" % (gid, kind))


if __name__ == "__main__":
    main()