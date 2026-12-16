"""统计待入库图片的可达性：有 URL / 无 URL / 已跳过。"""
import os
import sqlite3

BASE = os.path.join("output", "databases")
for gid in sorted(os.listdir(BASE)):
    d = os.path.join(BASE, gid)
    if not (gid.isdigit() and os.path.isdir(d)):
        continue
    for kind in ("topics", "files", "columns"):
        p = os.path.join(d, f"zsxq_{kind}_{gid}.db")
        if not os.path.isfile(p):
            continue
        c = sqlite3.connect(p)
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='images'").fetchone():
            c.close()
            continue
        cols = {r[1] for r in c.execute("PRAGMA table_info(images)")}
        url_cols = [x for x in ("original_url", "large_url", "thumbnail_url") if x in cols]
        if not url_cols:
            print(f"{gid}/{kind}: 无 URL 列")
            c.close()
            continue
        parts = [f"NULLIF(TRIM({x}),'')" for x in url_cols]
        url_expr = parts[0] if len(parts) == 1 else "COALESCE(" + ", ".join(parts) + ")"
        total = c.execute("SELECT COUNT(*) FROM images").fetchone()[0]
        stored = c.execute("SELECT COUNT(*) FROM images WHERE image_data IS NOT NULL").fetchone()[0]
        skipped = c.execute("SELECT COUNT(*) FROM images WHERE image_data IS NULL AND blob_skip_at IS NOT NULL").fetchone()[0] if "blob_skip_at" in cols else 0
        no_url = c.execute(f"SELECT COUNT(*) FROM images WHERE image_data IS NULL AND ({url_expr}) IS NULL").fetchone()[0]
        pending = c.execute(f"SELECT COUNT(*) FROM images WHERE image_data IS NULL AND ({url_expr}) IS NOT NULL").fetchone()[0]
        print(f"{gid}/{kind}: total={total} stored={stored} skipped={skipped} pending_with_url={pending} pending_no_url={no_url}")
        if no_url:
            for row in c.execute(f"SELECT image_id, topic_id, type, original_url, large_url, thumbnail_url FROM images WHERE image_data IS NULL AND ({url_expr}) IS NULL LIMIT 5"):
                print("   no-url:", row)
        c.close()