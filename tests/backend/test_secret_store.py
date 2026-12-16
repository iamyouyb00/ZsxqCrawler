# -*- coding: utf-8 -*-
"""敏感字段落盘加密的回归用例（backend/secret_store.py）。

背景：Cookie 等价于知识星球账号完全控制权，旧实现把它明文写进 config.toml 与
账号库。这里锁住三件事：

1. 加密后的密文不含明文，且能原样解回；
2. 历史明文（未加密）继续可读，不需要一次性迁移脚本；
3. 账号库启动时把历史明文行就地加密，读取接口仍返回明文。
"""

import os
import sqlite3
from tests.tmp_utils import temporary_directory
import unittest
from pathlib import Path

from backend import secret_store
from backend.accounts_sql_manager import AccountsSQLManager

PLAIN_COOKIE = "token=abcdef123456; uid=98765; signature=deadbeef"


class SecretStoreTest(unittest.TestCase):
    def test_roundtrip_and_no_plaintext_leak(self):
        sealed = secret_store.seal(PLAIN_COOKIE)
        self.assertTrue(secret_store.is_sealed(sealed))
        self.assertNotIn("abcdef123456", sealed)
        self.assertEqual(secret_store.unseal(sealed), PLAIN_COOKIE)

    def test_legacy_plaintext_passes_through(self):
        self.assertEqual(secret_store.unseal(PLAIN_COOKIE), PLAIN_COOKIE)
        self.assertEqual(secret_store.open_field(PLAIN_COOKIE), PLAIN_COOKIE)

    def test_seal_is_idempotent(self):
        sealed = secret_store.seal(PLAIN_COOKIE)
        self.assertEqual(secret_store.seal(sealed), sealed)

    def test_empty_values_are_untouched(self):
        self.assertEqual(secret_store.seal(""), "")
        self.assertEqual(secret_store.unseal(""), "")
        self.assertIsNone(secret_store.seal(None))
        self.assertIsNone(secret_store.unseal(None))

    def test_broken_ciphertext_does_not_raise_from_open_field(self):
        broken = secret_store.PREFIX + "not-base64!!"
        self.assertEqual(secret_store.open_field(broken), broken)


class ConfigCookieTest(unittest.TestCase):
    """config.toml 的 cookie 在磁盘上是密文、在内存里是明文。"""

    def setUp(self):
        self._tmp = temporary_directory()
        self._backup = os.environ.get("ZSXQ_DATA_DIR")
        os.environ["ZSXQ_DATA_DIR"] = self._tmp.name

    def tearDown(self):
        if self._backup is None:
            os.environ.pop("ZSXQ_DATA_DIR", None)
        else:
            os.environ["ZSXQ_DATA_DIR"] = self._backup
        self._tmp.cleanup()

    def _write_config(self, cookie_value: str) -> Path:
        path = Path(self._tmp.name) / "config.toml"
        path.write_text(
            "[auth]\n"
            f'cookie = "{cookie_value}"\n'
            'group_id = "123456"\n',
            encoding="utf-8",
        )
        return path

    def test_load_config_unseals_cookie(self):
        from backend.zsxq_interactive_crawler import load_config

        self._write_config(secret_store.seal(PLAIN_COOKIE))
        config = load_config()
        self.assertIsNotNone(config)
        self.assertEqual(config["auth"]["cookie"], PLAIN_COOKIE)

    def test_load_config_keeps_legacy_plaintext(self):
        from backend.zsxq_interactive_crawler import load_config

        self._write_config(PLAIN_COOKIE)
        config = load_config()
        self.assertEqual(config["auth"]["cookie"], PLAIN_COOKIE)

    def test_plaintext_config_is_sealed_on_first_load(self):
        """历史明文配置在第一次读取时就地加密，磁盘上不再留明文。"""
        from backend.zsxq_interactive_crawler import load_config

        path = self._write_config(PLAIN_COOKIE)
        config = load_config()
        self.assertEqual(config["auth"]["cookie"], PLAIN_COOKIE)

        raw = path.read_text(encoding="utf-8")
        self.assertIn("dpapi:v1:", raw)
        self.assertNotIn("abcdef123456", raw)

        # 再次读取仍然拿到明文（解密路径可用）
        self.assertEqual(load_config()["auth"]["cookie"], PLAIN_COOKIE)


class AccountCookieTest(unittest.TestCase):
    """账号库里的 cookie 落盘为密文，读取接口返回明文。"""

    def setUp(self):
        self._tmp = temporary_directory()
        self.db_path = os.path.join(self._tmp.name, "accounts.db")
        self._managers = []

    def tearDown(self):
        # 账号管理器持有长连接与 WAL，先关连接再删目录，否则 Windows 上删不掉。
        for manager in self._managers:
            try:
                manager.conn.close()
            except Exception:
                pass
        self._tmp.cleanup()

    def _manager(self) -> AccountsSQLManager:
        manager = AccountsSQLManager(db_path=self.db_path)
        self._managers.append(manager)
        return manager

    def _raw_cookie(self, account_id: str) -> str:
        conn = sqlite3.connect(self.db_path)
        try:
            row = conn.execute("SELECT cookie FROM accounts WHERE id = ?", (account_id,)).fetchone()
            return row[0] if row else ""
        finally:
            conn.close()

    def test_added_account_is_sealed_at_rest(self):
        manager = self._manager()
        account = manager.add_account(PLAIN_COOKIE, name="测试账号")
        raw = self._raw_cookie(account["id"])
        self.assertTrue(secret_store.is_sealed(raw))
        self.assertNotIn("abcdef123456", raw)

        self.assertEqual(account["cookie"], PLAIN_COOKIE)
        self.assertEqual(manager.get_account_by_id(account["id"])["cookie"], PLAIN_COOKIE)

    def test_masked_read_never_exposes_plaintext(self):
        manager = self._manager()
        manager.add_account(PLAIN_COOKIE, name="测试账号")
        listed = manager.get_accounts(mask_cookie=True)
        self.assertEqual(len(listed), 1)
        self.assertTrue(listed[0]["cookie"].startswith("***"))
        self.assertNotIn("abcdef123456", listed[0]["cookie"])

    def test_legacy_plaintext_row_is_sealed_on_startup(self):
        # 先手工造一个「旧版本写入的明文行」
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                "CREATE TABLE accounts (id TEXT PRIMARY KEY, name TEXT, cookie TEXT NOT NULL, "
                "is_default INTEGER DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT)"
            )
            conn.execute(
                "INSERT INTO accounts (id, name, cookie, is_default, created_at) VALUES (?,?,?,0,?)",
                ("acc_legacy", "旧账号", PLAIN_COOKIE, "2026-01-01T00:00:00"),
            )
            conn.commit()
        finally:
            conn.close()

        manager = self._manager()
        self.assertTrue(secret_store.is_sealed(self._raw_cookie("acc_legacy")))
        self.assertEqual(manager.get_account_by_id("acc_legacy")["cookie"], PLAIN_COOKIE)


if __name__ == "__main__":
    unittest.main()
