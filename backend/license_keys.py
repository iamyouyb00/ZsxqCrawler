# -*- coding: utf-8 -*-
"""激活码格式定义与校验入口。

## 激活码格式（v2）

    ZSXQ2.<payload>.<signature>

- `payload`：ASCII 明文，`|` 分隔的五段
  `密钥ID|版本|到期日|机器码|流水号`
  - 密钥ID：对应 `_DEFAULT_PUBLIC_KEYS_HEX` 里的公钥，便于轮换；
  - 版本：`personal` / `pro` / `team`；
  - 到期日：`YYYYMMDD` 或 `never`；
  - 机器码：`get_machine_code()` 的值，`*` 表示不绑定机器；
  - 流水号：可选，签发方对账用，客户端只做展示。
- `signature`：对 `payload` 字节的 RSA-2048 PKCS#1 v1.5 SHA-256 签名，
  base64url 无填充。

payload 用明文而不是 base64：客服排查时能直接看出绑定机器与到期日，也便于用
`python scripts/issue_license.py verify --key ...` 复现。明文不影响安全性——
篡改任何一段都会导致签名校验失败。

## 旧格式（v1，已废弃）

旧实现接受任意 ≥8 字符的字符串并本地 HMAC 自签，等于没有校验。v1 激活码与
v1 数据库行都会被判为无效（见 `license_manager.LEGACY_REJECT_MESSAGE`）。
"""

from __future__ import annotations

import base64
import json
import os
from datetime import date, datetime
from typing import Any, Dict, Optional, Tuple

from .license_signing import DEFAULT_EXPONENT, verify

KEY_PREFIX = "ZSXQ2"
PAYLOAD_SEPARATOR = "|"
PAYLOAD_FIELDS = 5
VALID_EDITIONS = ("personal", "pro", "team")

# kid -> RSA 模数（十六进制）。公钥可以公开：它只能验证，不能签发。
# 轮换密钥时新增一条，旧条目保留，已发出的激活码继续有效。
_DEFAULT_PUBLIC_KEYS_HEX: Dict[str, str] = {
    "k1": (
        "84258ecb0ca455feb9d864f6dca639df63e0a5740a2813630d4601257941566c"
        "61bee1e087a0e1ce1f4f049238f35eefc3d5a816b2becc60f50481ff065591ae"
        "4101654cb60c1a32a57113a0d2f85b093200802d7423408317fafffaaf2ef0c5"
        "45a21b09e89fc7a5fa65a3269e0e28a0e0dde3a7189c7ef1165c930329c39651"
        "4a11188312cdf8a30bd9748282a65b2ec41ed67bfe181ba914124d1d9c6d2e4d"
        "e72e101664eec33c62e26f5ece72b4b1c7df527efca5448a71f181fe7090843a"
        "c239ddb65db960aef3e5f17e6dda7c728bccba9ab2fc4fd00c43f14092c130a3"
        "e30c5b49f777c575306152c5b1fa39b4a618755116b3c446c90c35da200eae61"
    ),
}

LEGACY_REJECT_MESSAGE = (
    "该激活码不是当前版本支持的格式（旧版对称校验的激活码已全部失效）。"
    "请向发行方索取 ZSXQ2 开头的新版激活码。"
)


class LicenseKeyError(ValueError):
    """激活码格式非法、签名不通过或已过期。"""


def _decode_signature(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode(text + padding)
    except (ValueError, TypeError) as exc:
        raise LicenseKeyError("激活码签名段不是合法的 base64url") from exc


def encode_signature(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def public_keys() -> Dict[str, Tuple[int, int]]:
    """返回客户端可用的公钥表：内置公钥 + `ZSXQ_LICENSE_PUBLIC_KEYS` 覆盖/追加。

    环境变量格式（JSON）：
        {"k2": {"n": "<hex>", "e": 65537}}
    测试与密钥轮换演练用；生产环境不需要设置。
    """
    keys: Dict[str, Tuple[int, int]] = {}
    for kid, modulus_hex in _DEFAULT_PUBLIC_KEYS_HEX.items():
        if not modulus_hex or modulus_hex.startswith("__"):
            continue
        keys[kid] = (int(modulus_hex, 16), DEFAULT_EXPONENT)

    raw = os.getenv("ZSXQ_LICENSE_PUBLIC_KEYS", "").strip()
    if raw:
        # 环境变量覆盖只用于开发/测试与密钥轮换演练：打包版必须忽略它，
        # 否则用户只要设置一个环境变量就能塞进自己的公钥、自签激活码。
        try:
            from .packaged_path import is_packaged

            allow_override = not is_packaged()
        except Exception:  # pragma: no cover - 路径模块异常时保守拒绝
            allow_override = False
    else:
        allow_override = False

    if raw and allow_override:
        try:
            extra = json.loads(raw)
        except ValueError:
            extra = {}
        if isinstance(extra, dict):
            for kid, spec in extra.items():
                if not isinstance(spec, dict):
                    continue
                try:
                    modulus = int(str(spec.get("n", "")), 16)
                    exponent = int(spec.get("e", DEFAULT_EXPONENT))
                except (TypeError, ValueError):
                    continue
                if modulus > 0 and exponent > 1:
                    keys[str(kid)] = (modulus, exponent)
    return keys


def build_payload(*, kid: str, edition: str, expires: str, machine: str, serial: str = "") -> str:
    """拼出 payload 明文。签发与校验共用，避免两边格式漂移。"""
    if edition not in VALID_EDITIONS:
        raise LicenseKeyError(f"未知版本：{edition}")
    safe_serial = serial.replace(PAYLOAD_SEPARATOR, "-")
    return PAYLOAD_SEPARATOR.join(
        [kid, edition, expires or "never", machine or "*", safe_serial]
    )


def parse_license_key(license_key: str) -> Tuple[str, str, bytes]:
    """拆出 `(payload, signature_b64, signature_bytes)`，只做结构检查。"""
    key = (license_key or "").strip().replace("\r", "").replace("\n", "")
    if not key:
        raise LicenseKeyError("激活码为空")
    if not key.startswith(KEY_PREFIX + "."):
        raise LicenseKeyError(LEGACY_REJECT_MESSAGE)

    body = key[len(KEY_PREFIX) + 1:]
    payload, _, signature_text = body.rpartition(".")
    if not payload or not signature_text:
        raise LicenseKeyError("激活码结构不完整，应为 ZSXQ2.<payload>.<signature>")
    parts = payload.split(PAYLOAD_SEPARATOR)
    if len(parts) != PAYLOAD_FIELDS:
        raise LicenseKeyError("激活码 payload 段数不正确")
    return payload, signature_text, _decode_signature(signature_text)


def _parse_expiry(raw: str) -> Optional[date]:
    if raw in ("", "never"):
        return None
    try:
        return datetime.strptime(raw, "%Y%m%d").date()
    except ValueError as exc:
        raise LicenseKeyError(f"到期日格式非法：{raw}") from exc


def verify_license_key(
    license_key: str,
    *,
    machine_code: Optional[str] = None,
    today: Optional[date] = None,
    check_expiry: bool = True,
) -> Dict[str, Any]:
    """完整校验激活码，返回解析结果；任何一步不通过都抛 `LicenseKeyError`。

    `machine_code` 传 `None` 时只校验签名与格式（签发工具自检用）；
    传字符串时同时校验机器绑定。

    `check_expiry=False` 只跳过到期判断，仍校验签名与机器绑定：读已存库的
    激活记录时用这个模式，好把「签名有效但已过期」和「记录被篡改」区分开。
    """
    payload, signature_text, signature = parse_license_key(license_key)
    kid, edition, expires_raw, machine, serial = payload.split(PAYLOAD_SEPARATOR)

    keys = public_keys()
    key = keys.get(kid)
    if key is None:
        raise LicenseKeyError(f"未知密钥 ID：{kid}（客户端未内置该公钥，请升级到最新版本）")
    if not verify(payload.encode("utf-8"), signature, key[0], key[1]):
        raise LicenseKeyError("激活码签名校验失败：内容被改动或并非本产品签发")

    if edition not in VALID_EDITIONS:
        raise LicenseKeyError(f"激活码里的版本非法：{edition}")

    expires = _parse_expiry(expires_raw)
    if machine_code is not None and machine not in ("*", machine_code):
        raise LicenseKeyError("激活码绑定的是另一台机器，请在目标机器上重新申请")

    current = today or datetime.now().date()
    if check_expiry and expires is not None and expires < current:
        raise LicenseKeyError(f"激活码已于 {expires.isoformat()} 到期")

    return {
        "kid": kid,
        "edition": edition,
        "expires": expires.isoformat() if expires else None,
        "machine": machine,
        "serial": serial,
        "signature": signature_text,
        "payload": payload,
    }
