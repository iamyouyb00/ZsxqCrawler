# -*- coding: utf-8 -*-
"""测试专用临时目录工具。

AGENTS 约定测试临时目录不要依赖系统 TEMP（受限环境里可能不可写）。这里统一
按以下顺序选根目录，并用写探针确认可写：

1. ``ZSXQ_TEST_TMP``：显式指定；
2. ``ZSXQ_TEST_TMP_ROOT``：由 ``tests/conftest.py`` 在选定会话目录后写入；
3. 仓库内 ``.pytest_tmp/base``：本地默认。

返回标准 ``tempfile.TemporaryDirectory`` 对象，保留 ``.name`` / 上下文管理器 /
``.cleanup()`` 接口，可直接替换原来直接调用 ``tempfile.TemporaryDirectory()`` 的写法。
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _candidates():
    override = os.environ.get("ZSXQ_TEST_TMP")
    if override:
        yield Path(override).expanduser()
    root_env = os.environ.get("ZSXQ_TEST_TMP_ROOT")
    if root_env:
        yield Path(root_env).expanduser()
    yield _REPO_ROOT / ".pytest_tmp" / "base"


def _usable(root: Path) -> bool:
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe = root / f".write-probe-{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _temp_root() -> Path:
    for root in _candidates():
        if _usable(root):
            return root
    raise RuntimeError(
        "无法创建可写的测试临时目录：请设置 ZSXQ_TEST_TMP 指向一个当前用户可写的目录"
    )


def temporary_directory(prefix: str = "zsxq-test-") -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(prefix=prefix, dir=str(_temp_root()))