"""验证 list_pending_images_recent 的游标语义：批量入库后是否会重复选中已入库图片。

用法: python scripts/diagnostics/probe_pending_cursor.py <group_id>
只读，不修改任何数据。
"""
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend import image_blob_store as blob  # noqa: E402

GROUP = sys.argv[1] if len(sys.argv) > 1 else "15284248885222"
db = os.path.join("output", "databases", GROUP, f"zsxq_topics_{GROUP}.db")
conn = sqlite3.connect(db)

print("== 第1批（无游标）==")
b1 = blob.list_pending_images_recent(conn, limit=5)
for row in b1:
    print("  ", row)

if b1:
    last_ct = b1[-1][3]
    last_id = b1[-1][0]
    print(f"== 第2批（游标 create_time={last_ct!r}, image_id={last_id}）==")
    b2 = blob.list_pending_images_recent(
        conn, limit=5, after_create_time=last_ct, after_image_id=last_id
    )
    for row in b2:
        print("  ", row)

    ids1 = {r[0] for r in b1}
    ids2 = {r[0] for r in b2}
    print("\n重叠 image_id:", ids1 & ids2)
    print("第1批全部已入库后，再用同样游标取第2批（模拟批量写库后继续）：")
    b3 = blob.list_pending_images_recent(
        conn, limit=5, after_create_time=last_ct, after_image_id=last_id
    )
    print("  b3 == b2:", [r[0] for r in b3] == [r[0] for r in b2])

# 关键：同一话题多图时（create_time 相同）游标是否正确推进
print("\n== 同一话题(相同 create_time)的多张图片分批 ==")
b4 = blob.list_pending_images_recent(conn, limit=3)
same_ct = {r[3] for r in b4}
print("  首批 create_time 集合:", same_ct)
if b4:
    b5 = blob.list_pending_images_recent(
        conn, limit=3, after_create_time=b4[-1][3], after_image_id=b4[-1][0]
    )
    print("  第二批:", [(r[0], r[3]) for r in b5])
    print("  重叠:", {r[0] for r in b4} & {r[0] for r in b5})
conn.close()