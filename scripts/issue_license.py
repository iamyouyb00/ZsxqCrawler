#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""激活码签发工具（发行方本地使用，不随产品分发）。

私钥只存在于发行方机器；客户端只内置公钥，因此客户端代码泄露也无法伪造激活码。

用法：

    # 1) 首次生成密钥对（私钥写入 secrets/，已被 .gitignore 忽略）
    python scripts/issue_license.py genkey

    # 2) 给某台机器签发一年期专业版
    python scripts/issue_license.py issue --edition pro --days 365 \\
        --machine ZSXQ-1A2B-3C4D-5E6F-7A8B

    # 3) 签发不绑定机器的团队版（--machine '*'）
    python scripts/issue_license.py issue --edition team --expires 2027-12-31 --machine '*'

    # 4) 校验一个激活码（客服排查用）
    python scripts/issue_license.py verify --key 'ZSXQ2....'

私钥备份提醒：私钥丢失后无法再签发新码，已发出的码仍然有效（客户端只需公钥）；
私钥泄露则等于授权体系失守，必须轮换密钥 ID 并重新签发。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.license_keys import (  # noqa: E402
    KEY_PREFIX,
    LicenseKeyError,
    build_payload,
    public_keys,
    verify_license_key,
)
from backend.license_signing import generate_keypair, sign  # noqa: E402

DEFAULT_KEY_FILE = ROOT / "secrets" / "license_private_key.json"


def _load_private_key(path: Path) -> dict:
    if not path.is_file():
        raise SystemExit(f"私钥文件不存在：{path}\n先运行 genkey 生成，或确认已从备份恢复。")
    data = json.loads(path.read_text(encoding="utf-8"))
    missing = {"kid", "n", "e", "d"} - set(data)
    if missing:
        raise SystemExit(f"私钥文件缺少字段：{', '.join(sorted(missing))}")
    return data


def cmd_genkey(args: argparse.Namespace) -> int:
    out = Path(args.out).expanduser()
    if out.exists() and not args.force:
        raise SystemExit(f"{out} 已存在；如需覆盖请加 --force（覆盖后已发出的旧码仍有效）")
    print(f"正在生成 {args.bits} 位 RSA 密钥对……", file=sys.stderr)
    modulus, exponent, private_exponent = generate_keypair(args.bits)
    payload = {
        "kid": args.kid,
        "n": format(modulus, "x"),
        "e": exponent,
        "d": format(private_exponent, "x"),
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    try:
        os.chmod(out, 0o600)
    except OSError:
        pass
    print(f"私钥已写入：{out}")
    print("把下面这行填进 backend/license_keys.py 的 _DEFAULT_PUBLIC_KEYS_HEX：")
    print()
    print(f'    "{args.kid}": "{format(modulus, "x")}",')
    print()
    print("提醒：私钥务必离线备份；它只用于签发，不参与任何客户端逻辑。")
    return 0


def cmd_issue(args: argparse.Namespace) -> int:
    private_key = _load_private_key(Path(args.key_file).expanduser())
    kid = private_key["kid"]
    modulus = int(private_key["n"], 16)
    private_exponent = int(private_key["d"], 16)

    if args.expires and args.days:
        raise SystemExit("--expires 与 --days 只能二选一")
    if args.expires:
        try:
            expires = date.fromisoformat(args.expires)
        except ValueError as exc:
            raise SystemExit("--expires 需要 YYYY-MM-DD 格式") from exc
    elif args.days:
        expires = date.today() + timedelta(days=args.days)
    else:
        expires = None

    payload = build_payload(
        kid=kid,
        edition=args.edition,
        expires=expires.strftime("%Y%m%d") if expires else "never",
        machine=args.machine,
        serial=args.serial or "",
    )
    signature = sign(payload.encode("utf-8"), private_exponent, modulus)
    key = f"{KEY_PREFIX}.{payload}.{_b64(signature)}"
    print(key)
    if args.machine == "*":
        print("注意：该码不绑定机器，任何机器都能激活。", file=sys.stderr)
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    try:
        info = verify_license_key(args.key)
    except LicenseKeyError as exc:
        print(f"校验失败：{exc}")
        return 1
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


def _b64(raw: bytes) -> str:
    import base64

    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def cmd_keys(args: argparse.Namespace) -> int:
    for kid, (modulus, exponent) in public_keys().items():
        print(f"{kid}: {modulus.bit_length()} 位, e={exponent}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="激活码签发与校验")
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser("genkey", help="生成新的 RSA 密钥对")
    gen.add_argument("--bits", type=int, default=2048)
    gen.add_argument("--kid", default="k1", help="密钥 ID，轮换时递增（k2、k3…）")
    gen.add_argument("--out", default=str(DEFAULT_KEY_FILE))
    gen.add_argument("--force", action="store_true")
    gen.set_defaults(func=cmd_genkey)

    issue = sub.add_parser("issue", help="签发激活码")
    issue.add_argument("--key-file", default=str(DEFAULT_KEY_FILE))
    issue.add_argument("--edition", default="pro", choices=["personal", "pro", "team"])
    issue.add_argument("--days", type=int, default=365, help="有效天数（与 --expires 二选一）")
    issue.add_argument("--expires", default="", help="到期日 YYYY-MM-DD")
    issue.add_argument("--machine", default="*", help="绑定机器码，'*' 表示不绑定")
    issue.add_argument("--serial", default="", help="可选流水号，便于对账")
    issue.set_defaults(func=cmd_issue)

    ver = sub.add_parser("verify", help="校验激活码")
    ver.add_argument("--key", required=True)
    ver.set_defaults(func=cmd_verify)

    keys = sub.add_parser("keys", help="列出客户端内置的公钥")
    keys.set_defaults(func=cmd_keys)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
