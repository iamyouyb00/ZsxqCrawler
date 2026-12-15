# -*- coding: utf-8 -*-
"""`config.toml` 的安全写入工具（从 `backend/main.py` 提取）。

为什么单独成模块：设置域路由（`settings_routes.py`）与 main 里其它写配置的路径
（下载设置、Cookie、定时任务等）用的是同一套「按段写字段、保留注释」逻辑。
留在 main 里，任何 router 想写配置都得 import main，形成循环；提出来之后
router 只依赖本模块。

约束：写入必须**就地改一行**，不能整文件重写——`config.toml` 里有人工注释，
整文件序列化会把注释与顺序全丢掉。
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

from .packaged_path import get_config_path, get_project_root


def toml_literal(value: Any) -> str:
    """把 Python 值序列化成 TOML 标量字面量。"""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


def upsert_toml_value(
    text: str,
    section: str,
    key: str,
    value: Any,
    *,
    comment_if_empty: bool = False,
) -> str:
    """在保留其它配置与注释的前提下更新一个 TOML 标量字段。"""
    lines = text.splitlines()
    section_re = re.compile(r"^\s*\[\s*" + re.escape(section) + r"\s*\]\s*(?:#.*)?$")
    key_re = re.compile(r"^\s*" + re.escape(key) + r"\s*=")
    commented_key_re = re.compile(r"^\s*#\s*" + re.escape(key) + r"\s*=")
    literal = toml_literal(value)
    empty_value = value == "" or value is None
    replacement = f"# {key} = {literal}" if comment_if_empty and empty_value else f"{key} = {literal}"

    section_start = -1
    for index, line in enumerate(lines):
        if section_re.match(line):
            section_start = index
            break

    if section_start >= 0:
        section_end = len(lines)
        for index in range(section_start + 1, len(lines)):
            if re.match(r"^\s*\[", lines[index]):
                section_end = index
                break

        for index in range(section_start + 1, section_end):
            if key_re.match(lines[index]):
                lines[index] = replacement
                return "\n".join(lines) + ("\n" if text.endswith("\n") else "")

        for index in range(section_start + 1, section_end):
            if commented_key_re.match(lines[index]):
                lines[index] = replacement
                return "\n".join(lines) + ("\n" if text.endswith("\n") else "")

        insert_at = section_end
        while insert_at > section_start + 1 and not lines[insert_at - 1].strip():
            insert_at -= 1
        lines.insert(insert_at, replacement)
        return "\n".join(lines) + ("\n" if text.endswith("\n") else "")

    if lines and lines[-1].strip():
        lines.append("")
    lines.append(f"[{section}]")
    lines.append(replacement)
    return "\n".join(lines) + "\n"


def get_writable_config_path() -> str:
    """可写 `config.toml` 的绝对路径（打包版走 userData，源码模式走仓库根）。"""
    try:
        return get_config_path()
    except ImportError:
        return os.path.join(get_project_root(), "config.toml")


def read_config_text(config_path: str) -> str:
    """读取配置原文；文件不存在时给一份带空段的最小骨架。"""
    if not os.path.exists(config_path):
        return "[auth]\n[download]\n[database]\n[crawl]\n"
    with open(config_path, "r", encoding="utf-8") as f:
        return f.read()


def update_config_section(config_path: str, section: str, values: dict) -> None:
    """一次写入一个配置段里的多个字段（保留注释与其它段）。"""
    content = read_config_text(config_path)
    for key, value in values.items():
        content = upsert_toml_value(content, section, key, value)
    with open(config_path, "w", encoding="utf-8") as f:
        f.write(content)