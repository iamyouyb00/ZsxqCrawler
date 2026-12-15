# -*- coding: utf-8 -*-
"""config.toml 与账号库 Cookie 不一致时的兜底与自愈。

背景：真实机器上出现 ``config.toml`` 的 ``[auth] cookie`` 只有 16 个字符、
没有 ``=``（是半截 token，不是 Cookie）。这种值拿去请求必然 401，于是
「平台群同步/账号探测」每次白跑一次，日志里反复出现「获取账号群失败」。
"""

from __future__ import annotations

import os
import tomllib

import pytest

import backend.secret_store as secret_store

GOOD_COOKIE = "abtest_env=product; zsxq_access_token=0123456789abcdef0123456789abcdef"
BROKEN_COOKIE = "1795145357002abc"  # 16 字符、没有 '='，就是真实机器上的那种坏值


@pytest.fixture()
def backend_main():
    from backend import main as module

    return module


@pytest.fixture()
def config_path(backend_main, tmp_path, monkeypatch):
    """把可写配置路径指到临时目录，避免碰会话级真实 config。"""
    path = tmp_path / "config.toml"
    path.write_text(
        "[auth]\ncookie = \"your_cookie_here\"\ngroup_id = \"15284248885222\"\n[download]\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(backend_main, "_get_writable_config_path", lambda: str(path))
    return path


@pytest.fixture()
def fake_accounts(backend_main, monkeypatch):
    accounts = [{"id": "acc_1", "name": "个人", "cookie": GOOD_COOKIE, "created_at": "2026-12-01"}]

    class _Manager:
        def get_accounts(self, mask_cookie: bool = False):
            return list(accounts)

        def get_first_account(self, mask_cookie: bool = False):
            return dict(accounts[0]) if accounts else None

    monkeypatch.setattr(backend_main, "get_accounts_sql_manager", lambda: _Manager())
    return accounts


@pytest.fixture(autouse=True)
def reset_heal_state(backend_main):
    backend_main._config_cookie_heal_state.update({"attempted": False, "result": ""})
    backend_main.clear_account_detect_cache()
    yield
    backend_main._config_cookie_heal_state.update({"attempted": False, "result": ""})


def _read_cookie(backend_main, path) -> str:
    with open(path, "rb") as handle:
        cfg = tomllib.load(handle)
    return secret_store.open_field(cfg["auth"]["cookie"])


def test_cookie_looks_valid_rejects_bare_token(backend_main):
    assert backend_main._cookie_looks_valid(GOOD_COOKIE) is True
    assert backend_main._cookie_looks_valid(BROKEN_COOKIE) is False
    assert backend_main._cookie_looks_valid("your_cookie_here") is False
    assert backend_main._cookie_looks_valid("") is False


def test_primary_cookie_falls_back_when_config_is_broken(
    backend_main, config_path, fake_accounts, monkeypatch
):
    config_path.write_text(
        f'[auth]\ncookie = "{secret_store.seal(BROKEN_COOKIE)}"\ngroup_id = "1"\n', encoding="utf-8"
    )
    # load_config 走真实解析：这里用同一份文件构造返回
    monkeypatch.setattr(
        backend_main,
        "load_config",
        lambda: {"auth": {"cookie": BROKEN_COOKIE, "group_id": "1"}},
    )
    assert backend_main.get_primary_cookie() == GOOD_COOKIE


def test_config_cookie_source_ignores_broken_value(backend_main, monkeypatch):
    monkeypatch.setattr(
        backend_main,
        "load_config",
        lambda: {"auth": {"cookie": BROKEN_COOKIE, "group_id": "1"}},
    )
    assert backend_main._get_config_cookie_source() is None


def test_heal_rewrites_config_with_account_cookie(backend_main, config_path, fake_accounts, monkeypatch):
    config_path.write_text(
        f'[auth]\ncookie = "{secret_store.seal(BROKEN_COOKIE)}"\ngroup_id = "1"\n', encoding="utf-8"
    )
    monkeypatch.setattr(
        backend_main,
        "load_config",
        lambda: {"auth": {"cookie": BROKEN_COOKIE, "group_id": "1"}},
    )
    warnings = []
    monkeypatch.setattr(backend_main, "log_warning", lambda msg, **kw: warnings.append(msg))

    assert backend_main._heal_config_cookie() == "healed"
    assert _read_cookie(backend_main, config_path) == GOOD_COOKIE
    # 原文件留了备份
    backups = [name for name in os.listdir(config_path.parent) if ".bak-cookie-" in name]
    assert len(backups) == 1
    assert any("Cookie 已不可用" in message for message in warnings)
    # 只写一次：第二次调用直接返回缓存结果
    assert backend_main._heal_config_cookie() == "healed"
    assert len([n for n in os.listdir(config_path.parent) if ".bak-cookie-" in n]) == 1


def test_heal_skips_when_config_cookie_is_fine(backend_main, config_path, fake_accounts, monkeypatch):
    config_path.write_text(
        f'[auth]\ncookie = "{secret_store.seal(GOOD_COOKIE)}"\ngroup_id = "1"\n', encoding="utf-8"
    )
    monkeypatch.setattr(
        backend_main,
        "load_config",
        lambda: {"auth": {"cookie": GOOD_COOKIE, "group_id": "1"}},
    )
    assert backend_main._heal_config_cookie() == "skipped"
    assert not [n for n in os.listdir(config_path.parent) if ".bak-cookie-" in n]


def test_heal_skips_when_account_cookie_also_broken(backend_main, config_path, monkeypatch):
    config_path.write_text(
        f'[auth]\ncookie = "{secret_store.seal(BROKEN_COOKIE)}"\ngroup_id = "1"\n', encoding="utf-8"
    )
    monkeypatch.setattr(
        backend_main,
        "load_config",
        lambda: {"auth": {"cookie": BROKEN_COOKIE, "group_id": "1"}},
    )

    class _Manager:
        def get_accounts(self, mask_cookie: bool = False):
            return []

        def get_first_account(self, mask_cookie: bool = False):
            return None

    monkeypatch.setattr(backend_main, "get_accounts_sql_manager", lambda: _Manager())
    assert backend_main._heal_config_cookie() == "skipped"
    assert _read_cookie(backend_main, config_path) == BROKEN_COOKIE


def test_healthy_cookie_prefers_newest_probed_account(backend_main, monkeypatch):
    accounts = [
        {"id": "acc_old", "name": "旧", "cookie": GOOD_COOKIE, "created_at": "2026-10-01"},
        {
            "id": "acc_new",
            "name": "新",
            "cookie": "abtest_env=product; zsxq_access_token=fedcba9876543210fedcba9876543210",
            "created_at": "2026-12-01",
        },
    ]
    monkeypatch.setattr(backend_main, "_get_all_account_sources", lambda: accounts)
    monkeypatch.setattr(
        backend_main, "fetch_groups_from_api", lambda cookie: [{"group_id": 1, "name": "群"}]
    )

    class _Manager:
        def get_accounts(self, mask_cookie: bool = False):
            return list(accounts)

        def get_first_account(self, mask_cookie: bool = False):
            return dict(accounts[-1])

    monkeypatch.setattr(backend_main, "get_accounts_sql_manager", lambda: _Manager())
    backend_main.build_account_group_detection(force_refresh=True)
    assert backend_main._healthy_cookie_from_accounts() == accounts[-1]["cookie"]