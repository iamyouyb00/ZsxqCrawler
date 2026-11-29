"""诊断三库图片入库进度。用法: python scripts/diag_image_progress.py [group_id]"""
import os
import sqlite3
import sys


def dump(path: str, label: str) -> None:
    if not os.path.isfile(path):
        print(f"[{label}] 缺库: {path}")
        return
    conn = sqlite3.connect(path)
    try:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        print(f"[{label}] {os.path.basename(path)} tables={tables}")
        if "images" not in tables:
            return
        total = conn.execute("SELECT COUNT(*) FROM images").fetchone()[0]
        stored = conn.execute("SELECT COUNT(*) FROM images WHERE image_data IS NOT NULL").fetchone()[0]
        empty = total - stored
        print(f"  total={total} stored={stored} pending={empty}")
        cols = [d[1] for d in conn.execute("PRAGMA table_info(images)")]
        print(f"  cols={cols}")
        for col in ("skip_reason", "skipped_at", "failed_count", "fail_count", "status"):
            if col in cols:
                rows = conn.execute(
                    f"SELECT {col}, COUNT(*) FROM images GROUP BY {col} ORDER BY 2 DESC LIMIT 8"
                ).fetchall()
                print(f"  {col}: {rows}")
        # 待入库按话题抽样
        q = "SELECT image_id, topic_id, create_time, url FROM images WHERE image_data IS NULL"
        if "skipped_at" in cols:
            q += " AND skipped_at IS NULL"
        q += " ORDER BY create_time DESC LIMIT 5"
        try:
            for row in conn.execute(q):
                print(f"  pending sample: {row}")
        except sqlite3.OperationalError as exc:
            print(f"  sample failed: {exc}")
        if "topics" in tables or "topics" in tables:
            pass
        topic_tables = [t for t in tables if t.startswith("topic")]
        for t in topic_tables[:3]:
            try:
                print(f"  {t} count={conn.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]}")
            except sqlite3.Error:
                pass
    finally:
        conn.close()


def main() -> None:
    base = os.path.join("output", "databases")
    if len(sys.argv) > 1:
        groups = [sys.argv[1]]
    else:
        groups = [
            d for d in os.listdir(base)
            if d.isdigit() and os.path.isdir(os.path.join(base, d))
        ]
    for gid in groups:
        for kind in ("topics", "files", "columns"):
            dump(os.path.join(base, gid, f"zsxq_{kind}_{gid}.db"), f"{gid}/{kind}")


if __name__ == "__main__":
    main()