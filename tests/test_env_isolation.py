# -*- coding: utf-8 -*-
"""环境隔离守卫：测试必须在与全局 site-packages 隔离的环境中运行。

为什么需要这条测试：本项目历史上 `.venv` 是用 `virtualenv` 创建的，且
`include-system-site-packages = true`，于是本机全局装的 `pandas`/`PySide6`/
`cantools` 等无关包会混进 `sys.path`。后果是「本机全绿、干净机器装不上」，
而且依赖缺失会被全局包悄悄兜住，问题直到发布才暴露。

这条测试会在这类环境里明确失败，并给出修复方法，避免静默回归。
"""

import site
import sys
from pathlib import Path

import pytest


def _venv_site_packages() -> list:
    return [p for p in sys.path if p.replace("\\", "/").endswith("site-packages")]


def _in_virtualenv() -> bool:
    """当前解释器是不是 venv。

    这条守卫只在 venv 里有意义：CI 的 hosted toolcache Python、系统 Python
    本来就会启用 user site，对它们硬断言 ENABLE_USER_SITE is False 只会让
    「干净机器跑测试」变成假红（CI 连红 11 次就有这一条）。
    CI 侧已改为在 `.venv-ci` 里跑用例，于是这里仍然真实生效。
    """
    return (Path(sys.prefix) / "pyvenv.cfg").is_file()


def test_user_site_is_disabled():
    """venv 不应启用 user site（对应 pyvenv.cfg 的 include-system-site-packages）。"""
    if not _in_virtualenv():
        pytest.skip("非 venv 解释器（系统 Python）：user site 由该解释器决定，跳过")
    assert site.ENABLE_USER_SITE is False, (
        "当前 Python 环境启用了 user site，全局安装的包会污染本项目。\n"
        f"site.ENABLE_USER_SITE = {site.ENABLE_USER_SITE}\n"
        "修复：把 .venv/pyvenv.cfg 里的 include-system-site-packages 改为 false，"
        "或重建环境：uv venv --python 3.12 .venv && uv sync --group dev"
    )


def test_only_venv_site_packages_on_path():
    """sys.path 里应当只有本项目 venv 的一条 site-packages。"""
    if not _in_virtualenv():
        pytest.skip("非 venv 解释器（系统 Python）：sys.path 由该解释器决定，跳过")
    found = _venv_site_packages()
    assert len(found) == 1, (
        f"sys.path 里出现了 {len(found)} 条 site-packages，说明环境被其他 Python 污染：\n"
        + "\n".join(f"  - {p}" for p in found)
        + "\n修复：重建环境或关闭 include-system-site-packages。"
    )


def test_venv_config_does_not_inherit_system_packages():
    """直接读取 pyvenv.cfg，防止测试进程另有遮蔽。"""
    cfg = Path(sys.prefix) / "pyvenv.cfg"
    if not cfg.is_file():
        return  # 非 venv 环境（例如 CI 容器里的系统 Python），跳过检查
    text = cfg.read_text(encoding="utf-8", errors="ignore").lower()
    assert "include-system-site-packages = true" not in text, (
        f"{cfg} 里 include-system-site-packages 仍为 true，会继承全局包。\n"
        "修复：改为 false，或 uv venv --python 3.12 .venv 重建。"
    )