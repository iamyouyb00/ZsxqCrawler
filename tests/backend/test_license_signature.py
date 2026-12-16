# -*- coding: utf-8 -*-
"""激活码签名校验与授权拦截的回归用例。

覆盖旧实现的真实漏洞：任意 ≥8 字符的字符串都能「激活」成专业版，且全仓没有
任何功能被授权拦截。现在激活必须通过 RSA 验签 + 机器绑定 + 到期日三重校验。
"""

import json
import os
from tests.tmp_utils import temporary_directory
import unittest
from datetime import date, timedelta

from backend import license_manager
from backend.license_keys import (
    KEY_PREFIX,
    LicenseKeyError,
    build_payload,
    encode_signature,
    verify_license_key,
)
from backend.license_signing import generate_keypair, sign

_TEST_KID = "testk1"
_MODULUS, _EXPONENT, _PRIVATE = generate_keypair(1024)


def _make_key(*, edition="pro", expires=None, machine="*", serial="T1", kid=_TEST_KID):
    payload = build_payload(
        kid=kid,
        edition=edition,
        expires=expires or "never",
        machine=machine,
        serial=serial,
    )
    signature = sign(payload.encode("utf-8"), _PRIVATE, _MODULUS)
    return f"{KEY_PREFIX}.{payload}.{encode_signature(signature)}"


class LicenseSignatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._env_backup = {
            key: os.environ.get(key)
            for key in ("ZSXQ_LICENSE_PUBLIC_KEYS", "ZSXQ_LICENSE_ENFORCE", "ZSXQ_LICENSE_DISABLED", "ZSXQ_DATA_DIR")
        }
        os.environ["ZSXQ_LICENSE_PUBLIC_KEYS"] = json.dumps(
            {_TEST_KID: {"n": format(_MODULUS, "x"), "e": _EXPONENT}}
        )
        os.environ["ZSXQ_LICENSE_ENFORCE"] = "1"
        # 授权体系当前默认关闭；本组用例验证「开启时」的正式行为。
        os.environ["ZSXQ_LICENSE_DISABLED"] = "0"

    @classmethod
    def tearDownClass(cls):
        for key, value in cls._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def setUp(self):
        self._tmp = temporary_directory()
        self._data_backup = os.environ.get("ZSXQ_DATA_DIR")
        os.environ["ZSXQ_DATA_DIR"] = self._tmp.name

    def tearDown(self):
        if self._data_backup is None:
            os.environ.pop("ZSXQ_DATA_DIR", None)
        else:
            os.environ["ZSXQ_DATA_DIR"] = self._data_backup
        self._tmp.cleanup()

    # ------------------------------------------------------------ 旧的洞

    def test_arbitrary_string_no_longer_activates(self):
        """任意 8 字符以上的字符串不得再被当成有效激活码。"""
        for candidate in ("AAAAAAAA", "PRO-whatever-123456", "TEAM-fake-key-0001"):
            with self.assertRaises(LicenseKeyError):
                license_manager.activate_license(candidate)

    def test_legacy_hmac_key_is_rejected_with_migration_hint(self):
        with self.assertRaises(LicenseKeyError) as ctx:
            verify_license_key("PRO-ABCD1234-EFGH5678", machine_code="*")
        self.assertIn("ZSXQ2", str(ctx.exception))

    # ------------------------------------------------------------ 验签

    def test_signed_key_activates(self):
        machine = license_manager.get_machine_code()
        key = _make_key(machine=machine)
        status = license_manager.activate_license(key)
        self.assertEqual(status["status"], "active")
        self.assertEqual(status["edition"], "pro")
        self.assertEqual(status["machine_code"], machine)

    def test_tampered_payload_is_rejected(self):
        machine = license_manager.get_machine_code()
        key = _make_key(machine=machine)
        tampered = key.replace("|pro|", "|team|")
        self.assertNotEqual(key, tampered)
        with self.assertRaises(LicenseKeyError):
            verify_license_key(tampered, machine_code=machine)

    def test_tampered_signature_is_rejected(self):
        machine = license_manager.get_machine_code()
        key = _make_key(machine=machine)
        prefix, _, signature = key.rpartition(".")
        flipped = ("A" if signature[0] != "A" else "B") + signature[1:]
        with self.assertRaises(LicenseKeyError):
            verify_license_key(f"{prefix}.{flipped}", machine_code=machine)

    def test_key_bound_to_other_machine_is_rejected(self):
        key = _make_key(machine="ZSXQ-0000-0000-0000-0000")
        with self.assertRaises(LicenseKeyError):
            verify_license_key(key, machine_code="ZSXQ-1111-2222-3333-4444")

    def test_wildcard_machine_key_works_everywhere(self):
        info = verify_license_key(_make_key(machine="*"), machine_code="ZSXQ-9999-9999-9999-9999")
        self.assertEqual(info["machine"], "*")

    def test_expired_key_is_rejected(self):
        yesterday = (date.today() - timedelta(days=1)).strftime("%Y%m%d")
        key = _make_key(expires=yesterday, machine="*")
        with self.assertRaises(LicenseKeyError):
            verify_license_key(key, machine_code="ZSXQ-1111-2222-3333-4444")

    def test_env_public_key_override_is_ignored_when_packaged(self):
        """打包版必须忽略 ZSXQ_LICENSE_PUBLIC_KEYS，否则塞公钥就能自签激活。"""
        from unittest import mock

        import backend.packaged_path as packaged_path

        key = _make_key(machine="*")
        with mock.patch.object(packaged_path, "is_packaged", return_value=True):
            with self.assertRaises(LicenseKeyError) as ctx:
                verify_license_key(key, machine_code="*")
        self.assertIn("未知密钥 ID", str(ctx.exception))

    def test_unknown_key_id_is_rejected(self):
        key = _make_key(machine="*", kid="k999")
        with self.assertRaises(LicenseKeyError):
            verify_license_key(key, machine_code="*")

    # ------------------------------------------------------------ 存储与状态

    def test_stored_row_is_reverified_against_signature(self):
        """直接改库把 license_key 换成伪造内容，状态必须变成 invalid。"""
        machine = license_manager.get_machine_code()
        license_manager.activate_license(_make_key(machine=machine))

        conn = license_manager._connect()
        try:
            forged = _make_key(edition="team", machine=machine).replace("|team|", "|pro|")
            conn.execute("UPDATE licenses SET license_key = ?", (forged,))
            conn.commit()
        finally:
            conn.close()

        status = license_manager.get_license_status()
        self.assertEqual(status["status"], "invalid")
        self.assertIn("无效", status["message"])

    def test_deactivate_falls_back_to_trial(self):
        machine = license_manager.get_machine_code()
        license_manager.activate_license(_make_key(machine=machine))
        status = license_manager.deactivate_license()
        self.assertIn(status["status"], {"trial", "expired"})
        self.assertEqual(status["edition"], "trial")


class LicenseEnforcementTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._env_backup = {
            key: os.environ.get(key)
            for key in ("ZSXQ_LICENSE_PUBLIC_KEYS", "ZSXQ_LICENSE_ENFORCE", "ZSXQ_LICENSE_DISABLED")
        }
        os.environ["ZSXQ_LICENSE_PUBLIC_KEYS"] = json.dumps(
            {_TEST_KID: {"n": format(_MODULUS, "x"), "e": _EXPONENT}}
        )
        os.environ["ZSXQ_LICENSE_DISABLED"] = "0"

    @classmethod
    def tearDownClass(cls):
        for key, value in cls._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def setUp(self):
        self._tmp = temporary_directory()
        self._data_backup = os.environ.get("ZSXQ_DATA_DIR")
        os.environ["ZSXQ_DATA_DIR"] = self._tmp.name

    def tearDown(self):
        if self._data_backup is None:
            os.environ.pop("ZSXQ_DATA_DIR", None)
        else:
            os.environ["ZSXQ_DATA_DIR"] = self._data_backup
        self._tmp.cleanup()

    def test_enforcement_can_be_disabled(self):
        os.environ["ZSXQ_LICENSE_ENFORCE"] = "0"
        self.assertFalse(license_manager.enforcement_enabled())
        self.assertTrue(license_manager.check_feature_access("export")["allowed"])

    def test_trial_allows_export(self):
        os.environ["ZSXQ_LICENSE_ENFORCE"] = "1"
        self.assertTrue(license_manager.check_feature_access("export")["allowed"])

    def test_expired_license_blocks_export(self):
        os.environ["ZSXQ_LICENSE_ENFORCE"] = "1"
        machine = license_manager.get_machine_code()
        license_manager.activate_license(_make_key(machine=machine))

        conn = license_manager._connect()
        try:
            past = (date.today() - timedelta(days=3)).isoformat()
            conn.execute(
                "UPDATE licenses SET expires_at = ? WHERE machine_code = ?",
                (past, machine),
            )
            # 让签名仍然有效：直接用到期日在过去的合法激活码替换
            expired_key = _make_key(
                expires=(date.today() - timedelta(days=3)).strftime("%Y%m%d"),
                machine=machine,
            )
            conn.execute("UPDATE licenses SET license_key = ? WHERE machine_code = ?", (expired_key, machine))
            conn.commit()
        finally:
            conn.close()

        decision = license_manager.check_feature_access("export")
        self.assertFalse(decision["allowed"])
        self.assertIn("导出", decision["reason"])

    def test_unknown_feature_is_not_gated(self):
        os.environ["ZSXQ_LICENSE_ENFORCE"] = "1"
        self.assertTrue(license_manager.check_feature_access("crawl")["allowed"])


class LicenseTemporarilyDisabledTest(unittest.TestCase):
    """临时关闭授权体系：功能全放行、试用期无限长。"""

    @classmethod
    def setUpClass(cls):
        cls._env_backup = {
            key: os.environ.get(key)
            for key in ("ZSXQ_LICENSE_DISABLED", "ZSXQ_LICENSE_ENFORCE", "ZSXQ_DATA_DIR")
        }
        os.environ["ZSXQ_LICENSE_DISABLED"] = "1"

    @classmethod
    def tearDownClass(cls):
        for key, value in cls._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def setUp(self):
        self._tmp = temporary_directory()
        self._data_backup = os.environ.get("ZSXQ_DATA_DIR")
        os.environ["ZSXQ_DATA_DIR"] = self._tmp.name

    def tearDown(self):
        if self._data_backup is None:
            os.environ.pop("ZSXQ_DATA_DIR", None)
        else:
            os.environ["ZSXQ_DATA_DIR"] = self._data_backup
        self._tmp.cleanup()

    def test_status_is_unlimited_trial(self):
        status = license_manager.get_license_status()
        self.assertEqual(status["status"], "trial")
        self.assertIsNone(status["expires_at"])
        self.assertEqual(status["grace_days_left"], 9999)
        self.assertIn("临时关闭", status["message"])

    def test_export_is_allowed_without_activation(self):
        os.environ["ZSXQ_LICENSE_ENFORCE"] = "1"
        self.assertFalse(license_manager.enforcement_enabled())
        decision = license_manager.check_feature_access("export")
        self.assertTrue(decision["allowed"])
        self.assertEqual(decision["reason"], "")

    def test_debug_info_reports_disabled(self):
        info = license_manager.license_debug_info()
        self.assertTrue(info["licensing_disabled"])
        self.assertFalse(info["enforcement"])


class LicenseRouterTest(unittest.TestCase):
    """授权域已拆成 APIRouter，必须真的挂到应用上。"""

    def test_license_routes_are_registered(self):
        from backend.main import app

        paths = {route.path for route in app.routes}
        for expected in (
            "/api/license/status",
            "/api/license/machine-code",
            "/api/license/activate",
            "/api/license/deactivate",
            "/api/license/refresh",
            "/api/license/debug",
        ):
            self.assertIn(expected, paths)

    def test_export_routes_require_license_dependency(self):
        """导出类接口必须挂授权闸门，否则「到期拦截」是空的。"""
        from backend.license_routes import require_export_license
        from backend.main import app

        guarded = []
        unguarded = []
        for route in app.routes:
            path = getattr(route, "path", "")
            if not path:
                continue
            # 进度查询只读状态，不产出文件，不需要授权闸门。
            is_export = (
                "export" in path and not path.endswith("/progress")
            ) or path.startswith("/api/pdf-exports/")
            if not is_export:
                continue
            calls = [dep.call for dep in getattr(route, "dependant", None).dependencies] if route.dependant else []
            if require_export_license in calls:
                guarded.append(path)
            else:
                unguarded.append(path)
        self.assertGreaterEqual(len(guarded), 8, f"导出类路由过少：{guarded}")
        self.assertEqual(unguarded, [], f"以下导出接口缺少授权闸门：{unguarded}")


if __name__ == "__main__":
    unittest.main()
