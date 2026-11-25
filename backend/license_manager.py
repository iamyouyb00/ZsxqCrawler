# -*- coding: utf-8 -*-
"""本地授权状态管理，供商业版 UI 与后端接口使用。"""

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
import platform
import sqlite3
import uuid
from typing import Any, Dict, Optional

from .packaged_path import get_data_dir

_LICENSE_SECRET = os.getenv("ZSXQ_LICENSE_SECRET", "zsxq-local-license-v1")
_TRIAL_DAYS = 14
_FEATURESets = {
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
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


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
    conn.commit()
    return conn


def _state_get(conn: sqlite3.Connection, key: str, default: Optional[str] = None) -> Optional[str]:
    row = conn.execute("SELECT value FROM license_state WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def _state_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("""
        INSERT INTO license_state(key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value
    """, (key, value))


def get_machine_code() -> str:
    """生成稳定的机器码标识（非明文硬件信息）。"""
    raw = f"{platform.node()}|{uuid.getnode()}|{platform.system()}|{platform.machine()}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16].upper()
    return f"ZSXQ-{digest[0:4]}-{digest[4:8]}-{digest[8:12]}-{digest[12:16]}"


def _hash_license_key(key: str) -> str:
    normalized = key.strip().upper().replace(" ", "").replace("-", "")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _signature(license_hash: str, machine_code: str, edition: str, expires_at: str) -> str:
    payload = f"{license_hash}|{machine_code}|{edition}|{expires_at}".encode("utf-8")
    return hmac.new(_LICENSE_SECRET.encode("utf-8"), payload, hashlib.sha256).hexdigest()


def _edition_from_key(key: str) -> str:
    upper = key.strip().upper()
    if upper.startswith("TEAM-"):
        return "team"
    if upper.startswith("PRO-"):
        return "pro"
    if upper.startswith("PERSONAL-"):
        return "personal"
    return "pro"


def _features(edition: str) -> Dict[str, Any]:
    return dict(_FEATURESets.get(edition, _FEATURESets["trial"]))


def _trial_status(conn: sqlite3.Connection, machine_code: str) -> Dict[str, Any]:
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
        "features": _features("trial"),
        "grace_days_left": days_left,
        "message": "试用版" if status == "trial" else "试用已过期",
    }


def get_license_status() -> Dict[str, Any]:
    machine_code = get_machine_code()
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM licenses WHERE machine_code = ? AND status = 'active' ORDER BY updated_at DESC LIMIT 1",
            (machine_code,),
        ).fetchone()
        if not row:
            return _trial_status(conn, machine_code)

        expires = _parse(row["expires_at"])
        status = "active" if not expires or expires >= _now() else "expired"
        days_left = max(0, (expires.date() - _now().date()).days) if expires else 0
        return {
            "status": status,
            "edition": row["edition"],
            "activated_at": row["activated_at"],
            "expires_at": row["expires_at"],
            "machine_code": machine_code,
            "features": _features(row["edition"]),
            "grace_days_left": days_left,
            "message": "已激活" if status == "active" else "授权已过期",
        }
    finally:
        conn.close()


def activate_license(license_key: str) -> Dict[str, Any]:
    key = (license_key or "").strip()
    if len(key) < 8:
        raise ValueError("激活码长度不足")

    machine_code = get_machine_code()
    license_hash = _hash_license_key(key)
    edition = _edition_from_key(key)

    expires: Optional[datetime] = None
    if key.upper().startswith("TRIAL7-"):
        expires = _now() + timedelta(days=7)

    expires_iso = _iso(expires) or ""
    signature = _signature(license_hash, machine_code, edition, expires_iso)
    now_iso = _iso(_now()) or ""

    conn = _connect()
    try:
        conn.execute("""
            INSERT INTO licenses(
                license_key_hash, edition, status, machine_code,
                activated_at, expires_at, signature, created_at, updated_at
            ) VALUES (?, ?, 'active', ?, ?, ?, ?, ?, ?)
            ON CONFLICT(license_key_hash) DO UPDATE SET
                edition=excluded.edition,
                status='active',
                machine_code=excluded.machine_code,
                activated_at=excluded.activated_at,
                expires_at=excluded.expires_at,
                signature=excluded.signature,
                updated_at=excluded.updated_at
        """, (
            license_hash,
            edition,
            machine_code,
            now_iso,
            expires_iso or None,
            signature,
            now_iso,
            now_iso,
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


def license_debug_info() -> Dict[str, Any]:
    conn = _connect()
    try:
        rows = conn.execute("SELECT license_key_hash, edition, status, machine_code, activated_at, expires_at FROM licenses").fetchall()
        return {"machine_code": get_machine_code(), "licenses": [dict(row) for row in rows]}
    finally:
        conn.close()
