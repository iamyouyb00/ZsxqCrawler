# -*- coding: utf-8 -*-
"""本地授权状态管理，供界面与后端接口使用。

## 与旧实现的区别（重要）

旧实现用对称 HMAC 自签：客户端里带着密钥，任意 ≥8 字符的字符串都能「激活」成
专业版，全仓也没有任何功能被授权拦截——授权只是 UI 上的一个徽章。

现在：

1. 激活码由发行方用 **RSA 私钥**签发，客户端只内置 **公钥**，见
   `backend/license_keys.py` 与 `scripts/issue_license.py`；
2. 激活时校验签名 + 机器绑定 + 到期日，任一不通过直接拒绝；
3. 已存库的激活记录每次读状态都重新验签，改数据库也骗不过去；
4. 试用到期/授权无效时，导出类功能会被拦截（打包版默认开启，见
   `enforcement_enabled()`）。

## 机器码

Windows 上取注册表 `HKLM\\SOFTWARE\\Microsoft\\Cryptography\\MachineGuid`
（重装系统才会变），其它平台回退到 hostname + MAC。机器码只用于绑定，不上传。
"""

from __future__ import annotations

import hashlib
import os
import platform
import sqlite3
import sys
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from .packaged_path import get_data_dir, is_packaged

try:  # 仅 Windows 有 winreg
    import winreg  # type: ignore
except ImportError:  # pragma: no cover - 非 Windows 平台
    winreg = None  # type: ignore

from .license_keys import LicenseKeyError, verify_license_key

_TRIAL_DAYS = 14

# 临时开关：关闭授权体系（不删除任何源码/数据）。
# 默认关闭（=1）：所有功能放行、试用期无限长；要恢复正式授权校验时设
# ZSXQ_LICENSE_DISABLED=0。放在环境变量而不是写死常量，便于临时开关与回滚。
_LICENSE_DISABLED_DEFAULT = "1"


def licensing_disabled() -> bool:
    """授权体系是否处于临时关闭状态。"""
    raw = os.getenv("ZSXQ_LICENSE_DISABLED", _LICENSE_DISABLED_DEFAULT)
    return raw.strip().lower() not in {"0", "false", "no", "off"}

# 授权到期后仍放行的功能（导出属于付费能力，到期即拦截）。
_PREMIUM_FEATURES = {"export"}

_FEATURE_SETS = {
    "trial": {
        "multi_group": True,
        "pdf_export": True,
        "schedule": True,
        "image_backfill": True,
        "mcp": True,
        "max_groups": 999,
    },
    "personal": {
        "multi_group": True,
        "pdf_export": True,
        "schedule": True,
        "image_backfill": True,
        "mcp": False,
        "max_groups": 20,
    },
    "pro": {
        "multi_group": True,
        "pdf_export": True,
        "schedule": True,
        "image_backfill": True,
        "mcp": True,
        "max_groups": 200,
    },
    "team": {
        "multi_group": True,
        "pdf_export": True,
        "schedule": True,
        "image_backfill": True,
        "mcp": True,
        "max_groups": 999,
    },
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


def _parse(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _db_path() -> str:
    return os.path.join(get_data_dir(), "licenses.db")


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(_db_path())
    conn.row_factory = sqlite3.Row
    conn.execute("""
        CREATE TABLE IF NOT EXISTS license_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS licenses (
            license_key_hash TEXT PRIMARY KEY,
            edition TEXT NOT NULL,
            status TEXT NOT NULL,
            machine_code TEXT NOT NULL,
            activated_at TEXT NOT NULL,
            expires_at TEXT,
            signature TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    _migrate_license_columns(conn)
    conn.commit()
    return conn


def _migrate_license_columns(conn: sqlite3.Connection) -> None:
    """补 `license_key` 列：读状态时要拿原文重新验签，不能只存签名。"""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(licenses)")}
    if "license_key" not in existing:
        conn.execute("ALTER TABLE licenses ADD COLUMN license_key TEXT")


def _state_get(conn: sqlite3.Connection, key: str, default: Optional[str] = None) -> Optional[str]:
    row = conn.execute("SELECT value FROM license_state WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def _state_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("""
        INSERT INTO license_state(key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value
    """, (key, value))


# ------------------------------------------------------------------ 机器码


def _windows_machine_guid() -> str:
    if winreg is None:
        return ""
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Cryptography",
            0,
            winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0),
        ) as key:
            value, _ = winreg.QueryValueEx(key, "MachineGuid")
            return str(value or "")
    except OSError:
        return ""


def _machine_fingerprint() -> str:
    """机器指纹原始串。优先 MachineGuid，避免换网卡/改主机名就失效。"""
    guid = _windows_machine_guid()
    if guid:
        return f"win-guid|{guid.strip().lower()}"
    return "|".join(
        [
            platform.node(),
            str(uuid.getnode()),
            platform.system(),
            platform.machine(),
        ]
    )


def get_machine_code() -> str:
    """生成稳定的机器码标识（非明文硬件信息）。"""
    digest = hashlib.sha256(_machine_fingerprint().encode("utf-8")).hexdigest()[:16].upper()
    return f"ZSXQ-{digest[0:4]}-{digest[4:8]}-{digest[8:12]}-{digest[12:16]}"


# ------------------------------------------------------------------ 试用


def _unlimited_trial_status(machine_code: str) -> Dict[str, Any]:
    """授权体系临时关闭时的状态：试用版、无到期日、功能全开。"""
    return {
        "status": "trial",
        "edition": "trial",
        "activated_at": _iso(_now()),
        "expires_at": None,
        "machine_code": machine_code,
        "features": dict(_FEATURE_SETS["trial"]),
        "grace_days_left": 9999,
        "message": "试用版（授权体系已临时关闭，试用期无限长）",
    }


def _trial_status(conn: sqlite3.Connection, machine_code: str) -> Dict[str, Any]:
    if licensing_disabled():
        return _unlimited_trial_status(machine_code)
    started_raw = _state_get(conn, "trial_started_at")
    started = _parse(started_raw) or _now()
    if not started_raw:
        _state_set(conn, "trial_started_at", started.isoformat())
        conn.commit()

    expires = started + timedelta(days=_TRIAL_DAYS)
    status = "trial" if _now() <= expires else "expired"
    days_left = max(0, (expires.date() - _now().date()).days)
    return {
        "status": status,
        "edition": "trial",
        "activated_at": started.isoformat(),
        "expires_at": expires.isoformat(),
        "machine_code": machine_code,
        "features": dict(_FEATURE_SETS["trial"]),
        "grace_days_left": days_left,
        "message": "试用版" if status == "trial" else "试用已过期，请激活正式版",
    }


# ------------------------------------------------------------------ 状态


def _row_status(row: sqlite3.Row, machine_code: str) -> Dict[str, Any]:
    """对已存库的激活记录重新验签，避免直接改库绕过授权。"""
    stored_key = (row["license_key"] or "").strip()
    edition = row["edition"]
    activated_at = row["activated_at"]
    expires_raw = row["expires_at"]

    def _payload(**overrides: Any) -> Dict[str, Any]:
        base = {
            "status": overrides.pop("status", "active"),
            "edition": edition,
            "activated_at": activated_at,
            "expires_at": expires_raw,
            "machine_code": machine_code,
            "features": dict(_FEATURE_SETS.get(edition, _FEATURE_SETS["trial"])),
            "grace_days_left": overrides.pop("grace_days_left", 0),
            "message": overrides.pop("message", "已激活"),
        }
        base.update(overrides)
        return base

    if not stored_key:
        return _payload(status="invalid", message="激活记录缺少激活码，请重新激活")

    try:
        info = verify_license_key(stored_key, machine_code=machine_code, check_expiry=False)
    except LicenseKeyError as exc:
        return _payload(status="invalid", message=f"激活码无效：{exc}")

    expires = _parse(info.get("expires"))
    if expires is not None and expires < _now():
        return _payload(
            status="expired",
            edition=info["edition"],
            expires_at=expires.isoformat(),
            message="授权已过期，请续期",
        )

    return _payload(
        edition=info["edition"],
        expires_at=info.get("expires") or "",
        grace_days_left=((expires.date() - _now().date()).days if expires else 0),
        message="已激活",
    )


def get_license_status() -> Dict[str, Any]:
    machine_code = get_machine_code()
    if licensing_disabled():
        return _unlimited_trial_status(machine_code)
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM licenses WHERE machine_code = ? AND status = 'active' "
            "ORDER BY updated_at DESC LIMIT 1",
            (machine_code,),
        ).fetchone()
        if not row:
            return _trial_status(conn, machine_code)
        return _row_status(row, machine_code)
    finally:
        conn.close()


def activate_license(license_key: str) -> Dict[str, Any]:
    """校验并写入激活记录；校验失败抛 `LicenseKeyError`（调用方转 400）。"""
    machine_code = get_machine_code()
    info = verify_license_key(license_key, machine_code=machine_code)

    key_text = (license_key or "").strip().replace("\r", "").replace("\n", "")
    license_hash = hashlib.sha256(key_text.encode("utf-8")).hexdigest()
    now_iso = _iso(_now()) or ""
    expires_iso = info.get("expires") or ""

    conn = _connect()
    try:
        conn.execute("""
            INSERT INTO licenses(
                license_key_hash, edition, status, machine_code,
                activated_at, expires_at, signature, created_at, updated_at, license_key
            ) VALUES (?, ?, 'active', ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(license_key_hash) DO UPDATE SET
                edition=excluded.edition,
                status='active',
                machine_code=excluded.machine_code,
                activated_at=excluded.activated_at,
                expires_at=excluded.expires_at,
                signature=excluded.signature,
                updated_at=excluded.updated_at,
                license_key=excluded.license_key
        """, (
            license_hash,
            info["edition"],
            machine_code,
            now_iso,
            expires_iso or None,
            info["signature"],
            now_iso,
            now_iso,
            key_text,
        ))
        conn.commit()
    finally:
        conn.close()

    return get_license_status()


def deactivate_license() -> Dict[str, Any]:
    machine_code = get_machine_code()
    conn = _connect()
    try:
        conn.execute("DELETE FROM licenses WHERE machine_code = ?", (machine_code,))
        conn.commit()
    finally:
        conn.close()
    return get_license_status()


# ------------------------------------------------------------------ 功能拦截


def enforcement_enabled() -> bool:
    """是否启用功能拦截。

    默认值：打包版开启、源码运行关闭——开发与自动化测试不受授权状态影响，
    但用户装上的那一份是真拦截。需要在本机验证拦截效果时设
    `ZSXQ_LICENSE_ENFORCE=1`；临时解除设 `0`。

    `ZSXQ_LICENSE_DISABLED`（默认 1）优先：授权体系临时关闭时一律不拦截。
    """
    if licensing_disabled():
        return False
    raw = os.getenv("ZSXQ_LICENSE_ENFORCE")
    if raw is not None and raw.strip():
        return raw.strip().lower() not in {"0", "false", "no", "off"}
    return bool(is_packaged())


def check_feature_access(feature: str) -> Dict[str, Any]:
    """返回 `{"allowed": bool, "reason": str}`；`allowed=False` 时调用方回 403。"""
    # 授权体系临时关闭时，所有功能（含导出）无条件放行。
    if licensing_disabled():
        return {"allowed": True, "reason": ""}
    if feature not in _PREMIUM_FEATURES:
        return {"allowed": True, "reason": ""}
    if not enforcement_enabled():
        return {"allowed": True, "reason": ""}

    status = get_license_status()
    if status["status"] in ("active", "trial"):
        return {"allowed": True, "reason": ""}
    if status["status"] == "expired":
        reason = "试用期或授权已到期，导出功能已停用；请在「授权与关于」页激活后重试。"
    else:
        detail = status.get("message") or "授权无效"
        reason = f"{detail}；导出功能已停用，请在「授权与关于」页重新激活。"
    return {"allowed": False, "reason": reason}


def license_debug_info() -> Dict[str, Any]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT license_key_hash, edition, status, machine_code, activated_at, expires_at "
            "FROM licenses"
        ).fetchall()
        return {
            "machine_code": get_machine_code(),
            "enforcement": enforcement_enabled(),
            "licensing_disabled": licensing_disabled(),
            "platform": sys.platform,
            "trial_started_at": _state_get(conn, "trial_started_at"),
            "licenses": [dict(row) for row in rows],
        }
    finally:
        conn.close()
