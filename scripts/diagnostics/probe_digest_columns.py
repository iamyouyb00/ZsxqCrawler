# -*- coding: utf-8 -*-
"""探查：必看专栏 / 精华主题 的官方数据形态，用于确认入库字段。

结论（见输出）：
- 精华主题 = topics?scope=digests，topic.digested=true
- 必看专栏 = columns 列表；群主可设置「必看」标记，但 v2 接口不返回该字段
"""

import json
import os
import sys
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests

from backend.main import build_stealth_headers, get_cookie_for_group, load_config

GID = "51111528121184"
cookie = get_cookie_for_group(GID) or (load_config() or {}).get("auth", {}).get("cookie", "")
print("cookie_len", len(cookie or ""))
H = build_stealth_headers(cookie)


def get(url, tries=5):
    for i in range(tries):
        r = requests.get(url, headers=H, timeout=25)
        try:
            d = r.json()
        except Exception:
            time.sleep(3)
            continue
        if d.get("succeeded"):
            return d["resp_data"]
        time.sleep(3 + i)
    return None


print("=== digests response shape ===")
rd = get(f"https://api.zsxq.com/v2/groups/{GID}/topics?scope=digests&count=3")
print("keys", list(rd.keys()))
print("user_specific", json.dumps(rd.get("user_specific"), ensure_ascii=False)[:200])
t = rd["topics"][0]
print("topic fields present:", sorted(t.keys()))
print("talk keys:", sorted((t.get("talk") or {}).keys()))
print("talk.images count:", len((t.get("talk") or {}).get("images") or []))
print("group keys:", sorted((t.get("group") or {}).keys()))
print("user_specific keys:", sorted((t.get("user_specific") or {}).keys()))

print()
print("=== columns response shape ===")
rd2 = get(f"https://api.zsxq.com/v2/groups/{GID}/columns")
print("keys", list(rd2.keys()))
print("columns:", len(rd2.get("columns") or []))
print("resp_data full:", json.dumps(rd2, ensure_ascii=False)[:600])