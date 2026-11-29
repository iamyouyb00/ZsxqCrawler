# -*- coding: utf-8 -*-
"""下载文件名的净化与落地路径收敛。

远端返回的文件名（文件名本身或 `content-disposition` 头）不可信：

- 可能包含 `../`、绝对路径或盘符，直接拼接会写到下载目录之外；
- 可能包含 Windows 非法字符（``\\ / : * ? " < > |``）、控制字符；
- 可能命中 Windows 保留名（``CON``/``NUL``/``COM1`` 等）导致 ``OSError``；
- 可能以点或空格结尾（Windows 会静默去掉，导致记录路径与实际路径不符）；
- 可能超长（>260 字符整体路径限制）。

历史实现用 ``"".join(c for c in name if c.isalnum() or c in '._-（）()[]{}')``，
保留字符集本身就是安全的，但 `..` 能完整通过、保留名与超长没有处理。本模块在
**保持历史字符集不变** 的前提下（已下载文件仍能命中，避免升级后全量重下）补齐这些缺口。
"""

from __future__ import annotations

import os
import re
from typing import List, Optional, Tuple

# 与历史实现一致的允许字符：字母/数字（含中文）+ 少量符号
_ALLOWED_SYMBOLS = frozenset("._-（）()[]{}")

# Windows 保留设备名（不区分大小写，带扩展名同样无效）
_RESERVED_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + [f"COM{i}" for i in range(1, 10)]
    + [f"LPT{i}" for i in range(1, 10)]
)

DEFAULT_MAX_LENGTH = 120
# 目录名 + 文件名 + 临时 `.part` 后缀的总长度上限（Windows 默认 260）
_MAX_PATH_LENGTH = 240

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def _legacy_sanitize(name: str) -> str:
    """历史字符白名单（保持不变，保证兼容既有本地文件）。"""
    return "".join(c for c in name if c.isalnum() or c in _ALLOWED_SYMBOLS)


def _basename(name: str) -> str:
    """只取最后一段文件名，杜绝 `../` 与绝对路径。"""
    text = str(name or "").replace("\\", "/")
    return text.rsplit("/", 1)[-1]


def _split_stem_suffix(name: str) -> Tuple[str, str]:
    stem, dot, suffix = name.rpartition(".")
    if not dot or not stem:
        return name, ""
    return stem, "." + suffix


def _truncate(name: str, max_length: int) -> str:
    """截断文件名主体，尽量保留扩展名。"""
    if len(name) <= max_length:
        return name
    stem, suffix = _split_stem_suffix(name)
    keep = max(1, max_length - len(suffix))
    return (stem[:keep].rstrip(" .") or stem[:keep]) + suffix


def _is_reserved(name: str) -> bool:
    stem, _ = _split_stem_suffix(name)
    return stem.upper() in _RESERVED_NAMES


def safe_download_filename(
    name: str,
    fallback: str = "download",
    max_length: int = DEFAULT_MAX_LENGTH,
) -> str:
    """把远端文件名净化为可安全落地的单段文件名。

    - 只保留最后一段；`.`/`..`/空名回退到 ``fallback``；
    - 命中 Windows 保留名时加前导下划线；
    - 去掉首尾的点与空格（Windows 会静默丢弃）；
    - 超长时截断并保留扩展名；
    - 保证返回值不含路径分隔符，因此 `os.path.join(dir, 结果)` 一定落在 `dir` 内。
    """
    base = _CONTROL_CHARS.sub("", _basename(name))
    cleaned = _legacy_sanitize(base).strip(" .")
    if not cleaned or set(cleaned) <= {"."}:
        cleaned = _legacy_sanitize(_basename(fallback)).strip(" .") or "download"
    cleaned = _truncate(cleaned, max(8, min(int(max_length), _MAX_PATH_LENGTH)))
    if _is_reserved(cleaned):
        cleaned = "_" + cleaned
    return cleaned


def with_conflict_suffix(name: str, file_id: object, max_length: int = DEFAULT_MAX_LENGTH) -> str:
    """同名但属于不同文件时，追加 `__<file_id>` 后缀，避免互相覆盖。"""
    suffix = _legacy_sanitize(str(file_id)) or "conflict"
    stem, dot_suffix = _split_stem_suffix(name)
    combined = f"{stem}__{suffix}{dot_suffix}"
    return _truncate(combined, max(8, min(int(max_length), _MAX_PATH_LENGTH)))


def is_within_directory(directory: str, path: str) -> Optional[bool]:
    """`path` 是否位于 `directory` 内（按真实路径比较，忽略大小写）。"""
    if not directory or not path:
        return False
    try:
        base = os.path.normcase(os.path.abspath(directory))
        candidate = os.path.normcase(os.path.abspath(path))
    except (OSError, ValueError):
        return False
    if candidate == base:
        return True
    return candidate.startswith(base + os.sep)


def resolve_download_path(directory: str, name: str, file_id: object = None) -> str:
    """生成下载目标路径，并保证不会越出 `directory`。

    净化后的文件名理论上已经安全，这里再按真实路径校验一次，作为纵深防御。
    """
    safe = safe_download_filename(name, fallback=f"file_{file_id}" if file_id is not None else "download")
    path = os.path.join(directory, safe)
    if not is_within_directory(directory, path):
        safe = f"file_{file_id or 'download'}"
        path = os.path.join(directory, safe)
    return path


def download_path_candidates(directory: str, name: str, file_id: object = None) -> List[str]:
    """返回该文件可能的落地路径：正常名 + 冲突后缀名（用于状态查询）。"""
    primary = resolve_download_path(directory, name, file_id)
    candidates = [primary]
    if file_id is not None:
        conflicted = os.path.join(directory, with_conflict_suffix(os.path.basename(primary), file_id))
        if conflicted != primary:
            candidates.append(conflicted)
    return candidates