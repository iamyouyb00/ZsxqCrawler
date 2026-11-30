# -*- coding: utf-8 -*-
"""pytest 全局隔离：把数据目录固定到临时目录。

`backend.packaged_path.get_data_dir()` 在未显式指定 `ZSXQ_DATA_DIR` 时，
会回退到 Electron 的 userData 目录（与安装版共用同一份真实数据）。
测试若直接 import `backend.main`，`ensure_ca_bundle()` 会覆盖真实数据目录里的
`output/cacert.pem`，`DatabasePathManager` 也可能写入 `config.toml`。

这里在导入被测模块之前就把环境变量指向临时目录，保证测试永远不碰真实数据。
每个测试会话一个独立临时目录，会话结束自动清理。
"""

import os
import tempfile
from pathlib import Path

_session_root = Path(tempfile.mkdtemp(prefix="zsxq-tests-"))

os.environ["ZSXQ_DATA_DIR"] = str(_session_root)
os.environ["ZSXQ_LOG_DIR"] = str(_session_root / "output" / "logs")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

(_session_root / "output" / "logs").mkdir(parents=True, exist_ok=True)