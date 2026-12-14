# -*- coding: utf-8 -*-
"""本地敏感字段加密（Windows DPAPI，无需第三方依赖）。

## 为什么需要它

`config.toml` 的 `[auth] cookie` 与账号库里的 `cookie` 都是**明文**：知识星球的
Cookie 等价于账号完全控制权，而这两个文件就在用户目录里，任何本地进程、备份
工具、云同步都能直接读走。

## 方案

Windows 上用 DPAPI（`CryptProtectData`/`CryptUnprotectData`）：
- 密钥由操作系统按「当前用户 + 当前机器」派生，不在磁盘上；
- 解密必须由同一用户在同一机器上发起，拷贝到别的机器无用；
- 额外附加应用级 entropy，降低被其它进程直接解密的可能。

非 Windows 平台没有等价的系统级方案，且离线打包链不允许引入 cryptography，
因此那里保持明文并在日志里明确告警——这是已知限制，不假装加密。

## 存储格式

    dpapi:v1:<base64(密文)>

`open_field()` 对不认识的格式原样返回，所以历史明文配置无需迁移脚本即可继续
工作；下一次保存时自然变成密文。
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Optional

PREFIX = "dpapi:v1:"
_ENTROPY = b"ZsxqCrawler/credential/v1"

_warned_unavailable = False


class SecretStoreError(RuntimeError):
    """加解密失败。"""


if sys.platform == "win32":  # pragma: no cover - 平台相关
    class _DataBlob(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p

    _CRYPTPROTECT_UI_FORBIDDEN = 0x01


def _to_blob(data: bytes):
    buffer = ctypes.create_string_buffer(data, len(data))
    blob = _DataBlob()
    blob.cbData = len(data)
    blob.pbData = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))
    # 返回 buffer 以便调用方保持引用，避免被 GC 回收
    return blob, buffer


def _from_blob(blob) -> bytes:
    try:
        return ctypes.string_at(blob.pbData, blob.cbData)
    finally:
        _kernel32.LocalFree(ctypes.cast(blob.pbData, ctypes.c_void_p))


def is_available() -> bool:
    """当前平台是否支持系统级加密。"""
    return sys.platform == "win32"


def is_sealed(value: Optional[str]) -> bool:
    return bool(value) and str(value).startswith(PREFIX)


def seal(plaintext: str) -> str:
    """加密明文；返回带前缀的密文。已加密的值原样返回。"""
    if plaintext is None:
        return plaintext  # type: ignore[return-value]
    if not plaintext:
        return plaintext
    if is_sealed(plaintext):
        return plaintext
    if not is_available():
        _warn_unavailable()
        return plaintext

    data = plaintext.encode("utf-8")
    in_blob, _in_buffer = _to_blob(data)
    entropy_blob, _entropy_buffer = _to_blob(_ENTROPY)
    out_blob = _DataBlob()
    ok = _crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "ZsxqCrawler credential",
        ctypes.byref(entropy_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise SecretStoreError(f"DPAPI 加密失败: {ctypes.get_last_error()}")
    try:
        ciphertext = _from_blob(out_blob)
    finally:
        pass
    return PREFIX + base64.b64encode(ciphertext).decode("ascii")


def unseal(value: Optional[str]) -> str:
    """解密；非密文（历史明文）原样返回。"""
    if value is None:
        return value  # type: ignore[return-value]
    if not value:
        return value
    text = str(value)
    if not is_sealed(text):
        return text
    if not is_available():
        _warn_unavailable()
        return text

    try:
        ciphertext = base64.b64decode(text[len(PREFIX):], validate=True)
    except (ValueError, TypeError) as exc:
        raise SecretStoreError("密文不是合法的 base64") from exc

    in_blob, _in_buffer = _to_blob(ciphertext)
    entropy_blob, _entropy_buffer = _to_blob(_ENTROPY)
    out_blob = _DataBlob()
    ok = _crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(entropy_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise SecretStoreError(
            "DPAPI 解密失败（换用户/换机器后旧凭据无法解密，请重新填写 Cookie）"
        )
    return _from_blob(out_blob).decode("utf-8", errors="replace")


def open_field(value: Optional[str]) -> str:
    """读取路径用的宽容版本：解不开就返回原值并记一条告警，不阻断业务。"""
    try:
        return unseal(value)
    except SecretStoreError as exc:
        _warn_once(f"敏感字段解密失败，已按原文返回：{exc}")
        return str(value or "")


def migrate_config_cookie_file(path: os.PathLike[str] | str) -> bool:
    """把 config.toml 里历史的明文 `[auth] cookie` 就地改写成密文。

    返回是否真的改写了文件。只处理 `[auth]` 段里的第一个 `cookie =`；
    已加密、文件不存在、平台不支持加密时都返回 False（幂等）。

    这里刻意不重写整个 TOML：用户手写的注释、字段顺序、其它段都必须保留。
    """
    candidate = Path(path)
    if not candidate.is_file() or not is_available():
        return False
    try:
        try:
            import tomllib  # Python 3.11+
        except ImportError:  # pragma: no cover - 3.10 及以下
            import tomli as tomllib  # type: ignore
        with candidate.open("rb") as handle:
            document = tomllib.load(handle)
    except (OSError, ValueError):
        return False

    auth = document.get("auth")
    if not isinstance(auth, dict):
        return False
    cookie = auth.get("cookie")
    if not cookie or is_sealed(cookie):
        return False

    sealed = seal(cookie)
    if sealed == cookie:
        return False

    try:
        lines = candidate.read_text(encoding="utf-8").splitlines(keepends=True)
    except OSError:
        return False

    section = ""
    section_re = re.compile(r"^\s*\[([^\]]+)\]\s*(?:#.*)?$")
    cookie_re = re.compile(r"^(\s*cookie\s*=\s*)(.*?)(\s*(?:#.*)?)(\r?\n)?$")
    for index, line in enumerate(lines):
        matched = section_re.match(line)
        if matched:
            section = matched.group(1).strip()
            continue
        if section != "auth":
            continue
        if not cookie_re.match(line):
            continue
        newline = "\r\n" if line.endswith("\r\n") else "\n"
        lines[index] = f"cookie = {json.dumps(sealed, ensure_ascii=False)}{newline}"
        try:
            candidate.write_text("".join(lines), encoding="utf-8")
        except OSError:
            return False
        return True
    return False


def _warn_unavailable() -> None:
    global _warned_unavailable
    if _warned_unavailable:
        return
    _warned_unavailable = True
    _warn_once(
        "当前平台不支持 DPAPI，Cookie 仍以明文保存；"
        "如需加密请在 Windows 上运行，或自行接入系统密钥库。"
    )


def _warn_once(message: str) -> None:
    try:
        from .logger_config import log_warning

        log_warning(message)
    except Exception:  # pragma: no cover - 日志系统未初始化时静默
        if os.environ.get("ZSXQ_SECRET_STORE_DEBUG"):
            print(f"[secret_store] {message}", file=sys.stderr)
