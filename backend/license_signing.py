# -*- coding: utf-8 -*-
"""激活码签名与校验（纯标准库：RSA-2048 + PKCS#1 v1.5 + SHA-256）。

## 为什么自己实现而不引入 cryptography

- 离线打包链（`scripts/build-offline.bat`）只允许本地 wheelhouse，新增依赖等于
  给打包流程多一个必须预置的 wheel，历史上这里踩过 `pip --no-index` 失败；
- 客户端只需要「用公钥验签」这一条路径：一次模幂 + 一次定长字节比较，标准库
  `int` 足够，代码量比引入依赖后的评审与升级成本更小；
- 私钥只存在于发行方机器（`scripts/issue_license.py`），客户端代码里没有任何
  秘密。这与旧实现的关键区别：旧实现把对称密钥写在客户端里，任何拿到源码的人
  都能离线伪造激活码。

## 验签流程（RFC 8017 §8.2.2）

1. `s = int(signature)`，`m = pow(s, e, n)`，按模长 `k` 补零成 `k` 字节；
2. 期望值 `EM = 0x00 || 0x01 || 0xFF…FF || 0x00 || DigestInfo(SHA-256) || H(payload)`；
3. 常量时间比较，不一致即拒绝。

只要 `EM` 与期望值逐字节相等就说明签名由私钥产生：伪造需要计算 RSA 反函数。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Tuple


# DigestInfo 前缀：SEQUENCE { SEQUENCE { OID sha256, NULL }, OCTET STRING(32) }
_SHA256_DIGEST_INFO_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")

DEFAULT_EXPONENT = 65537


class SignatureError(ValueError):
    """签名结构非法或校验不通过。"""


def _int_to_bytes(value: int, length: int) -> bytes:
    return value.to_bytes(length, "big")


def encode_pkcs1_v15_sha256(payload: bytes, key_bytes: int) -> bytes:
    """构造 PKCS#1 v1.5 的 EM（带 SHA-256 DigestInfo）。"""
    digest_info = _SHA256_DIGEST_INFO_PREFIX + hashlib.sha256(payload).digest()
    padding_length = key_bytes - len(digest_info) - 3
    if padding_length < 8:
        raise SignatureError("RSA 模长不足以容纳 SHA-256 签名")
    return b"\x00\x01" + b"\xff" * padding_length + b"\x00" + digest_info


def verify(payload: bytes, signature: bytes, modulus: int, exponent: int = DEFAULT_EXPONENT) -> bool:
    """用公钥校验签名。任何结构异常都返回 False，不抛给调用方。"""
    if not payload or not signature or modulus <= 0:
        return False
    key_bytes = (modulus.bit_length() + 7) // 8
    if len(signature) != key_bytes:
        return False
    signature_int = int.from_bytes(signature, "big")
    if signature_int >= modulus:
        return False
    try:
        expected = encode_pkcs1_v15_sha256(payload, key_bytes)
    except SignatureError:
        return False
    actual = _int_to_bytes(pow(signature_int, exponent, modulus), key_bytes)
    return hmac.compare_digest(actual, expected)


def sign(payload: bytes, private_exponent: int, modulus: int) -> bytes:
    """用私钥生成签名（仅发行方使用，客户端不应调用）。"""
    key_bytes = (modulus.bit_length() + 7) // 8
    encoded = encode_pkcs1_v15_sha256(payload, key_bytes)
    signature_int = pow(int.from_bytes(encoded, "big"), private_exponent, modulus)
    return _int_to_bytes(signature_int, key_bytes)


# ------------------------------------------------------------------ 密钥生成


_SMALL_PRIMES = (
    3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37, 41, 43, 47, 53, 59, 61, 67,
    71, 73, 79, 83, 89, 97, 101, 103, 107, 109, 113, 127, 131, 137, 139, 149,
)


def _is_probable_prime(candidate: int, rounds: int = 32) -> bool:
    if candidate < 2:
        return False
    for prime in _SMALL_PRIMES:
        if candidate == prime:
            return True
        if candidate % prime == 0:
            return False
    # Miller-Rabin，底数取自 secrets，避免固定底数被构造伪素数攻击。
    d = candidate - 1
    shift = 0
    while d % 2 == 0:
        d //= 2
        shift += 1
    for _ in range(rounds):
        base = secrets.randbelow(candidate - 3) + 2
        value = pow(base, d, candidate)
        if value in (1, candidate - 1):
            continue
        for _ in range(shift - 1):
            value = pow(value, 2, candidate)
            if value == candidate - 1:
                break
        else:
            return False
    return True


def _generate_prime(bits: int, exponent: int) -> int:
    while True:
        candidate = secrets.randbits(bits) | (1 << (bits - 1)) | 1
        if (candidate - 1) % exponent == 0:
            continue
        if _is_probable_prime(candidate):
            return candidate


def generate_keypair(bits: int = 2048, exponent: int = DEFAULT_EXPONENT) -> Tuple[int, int, int]:
    """生成 RSA 密钥对，返回 `(n, e, d)`。仅供签发工具与测试使用。"""
    if bits < 1024:
        raise ValueError("RSA 模长至少 1024 位")
    half = bits // 2
    while True:
        p = _generate_prime(half, exponent)
        q = _generate_prime(bits - half, exponent)
        if p == q:
            continue
        modulus = p * q
        if modulus.bit_length() != bits:
            continue
        carmichael = (p - 1) * (q - 1) // _gcd(p - 1, q - 1)
        try:
            private_exponent = pow(exponent, -1, carmichael)
        except ValueError:
            continue
        return modulus, exponent, private_exponent


def _gcd(a: int, b: int) -> int:
    while b:
        a, b = b, a % b
    return a
