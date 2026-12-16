"""查看最近任务与日志。用法: python scripts/diagnostics/diag_tasks.py [limit]"""
import os
import sqlite3
import sys

limit = int(sys.argv[1]) if len(sys.argv) > 1 else 10
db = os.path.join("output", "databases", "zsxq_config.db")
conn = sqlite3.connect(db)
conn.row_factory = sqlite3.Row
tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
print("tables:", tables)
for table in tables:
    if "task" in table:
        cols = [d[1] for d in conn.execute(f"PRAGMA table_info({table})")]
        print(f"\n=== {table} cols={cols}")
        order = "id DESC" if "id" in cols else "rowid DESC"
        for row in conn.execute(f"SELECT * FROM {table} ORDER BY {order} LIMIT ?", (limit,)):
            d = dict(row)
            if "log" in d and d["log"]:
                d["log"] = str(d["log"])[:300]
            print(d)