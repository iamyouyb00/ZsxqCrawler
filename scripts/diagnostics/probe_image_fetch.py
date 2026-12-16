"""验证单张图片能否下载并判断占位图/过期。用法: python scripts/diagnostics/probe_image_fetch.py <group_id> <n>"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend import image_blob_store as blob  # noqa: E402
from backend.image_cache_manager import download_image_bytes  # noqa: E402

GROUP = sys.argv[1] if len(sys.argv) > 1 else "15284248885222"
N = int(sys.argv[2]) if len(sys.argv) > 2 else 5

import sqlite3

db = os.path.join("output", "databases", GROUP, f"zsxq_topics_{GROUP}.db")
conn = sqlite3.connect(db)
rows = conn.execute(
    "SELECT i.image_id, i.topic_id, i.original_url, t.create_time FROM images i "
    "LEFT JOIN topics t ON t.topic_id=i.topic_id WHERE i.image_data IS NULL "
    "ORDER BY t.create_time DESC LIMIT ?",
    (N,),
).fetchall()

cookie = ""
try:
    import tomllib

    with open("config.toml", "rb") as fh:
        cookie = tomllib.load(fh).get("auth", {}).get("cookie", "")
except Exception as exc:
    print("cookie load failed:", exc)

print("cookie present:", bool(cookie))
for image_id, topic_id, url, ct in rows:
    print("-" * 70)
    print("image_id", image_id, "topic", topic_id, "create_time", ct)
    print("expired:", blob._image_url_expired(url) if hasattr(blob, "_image_url_expired") else "n/a")
    fetched = download_image_bytes(url, timeout=20, cookie=cookie or None)
    if not fetched:
        print("  fetch -> None")
        continue
    raw, ctype = fetched
    print(f"  bytes={len(raw)} ctype={ctype} looks_like_image={blob.looks_like_image(raw)} "
          f"placeholder={blob.is_placeholder_image(raw)}")