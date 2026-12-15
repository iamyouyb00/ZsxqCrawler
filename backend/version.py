"""应用版本号（后端唯一出处）。

`package.json` 的 `version` 是人读真值，`static_check.py` 的「版本一致性」检查会
断言本文件与它相等；`main.py` 的 `/` 与 FastAPI 元数据都从这里取，避免出现
「安装包是 1.0.1、接口还报 1.0.0」这种双份漂移。

发版时同步三处：本文件、`package.json`、`CHANGELOG.md`（以及 `docs/*.md` 的
「适用版本」行），然后跑 `scripts/static_check.py --only version`。
"""

from __future__ import annotations

__version__ = "1.0.1"