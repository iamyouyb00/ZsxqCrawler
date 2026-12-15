#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""爬虫单例与账号 / Cookie 解析注册表。

从 ``backend/main.py`` 迁出。「用哪个 Cookie、哪个爬虫实例、哪个群归哪个账号」
是首页、采集、下载、图片入库、导出清单共同的入口；留在 main 会让任何拆出去的
router 反向依赖 main（拆分硬约束）。

**唯一出网依赖用 ``configure()`` 注入**：账号探测需要知道每个账号能访问哪些群，
这要用 main 的 ``fetch_home_groups``（带 TTL 缓存、账号级风控冷却与出网闸门）。
本模块不自建第二份平台请求实现，避免出现两套节流互不知情。

状态与并发要点（改动前先读）：
- ``crawler_instance`` 是本模块的模块级单例。外部**不要**直接赋值，走
  :func:`reset_crawler` / :func:`set_crawler_instance`，否则 main 侧的别名会失联。
- 账号探测是单飞（singleflight）：同一时刻只有一个探测在跑，其余请求等同一份结果，
  失败结果按 ``account_detect_failure_ttl`` 做负缓存，避免首屏 7 个接口各探一次。
- 任何账号增删/重新登录都要调 :func:`clear_account_detect_cache`，否则会继续用旧映射。
"""

from __future__ import annotations

import os
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from fastapi import HTTPException

from . import secret_store
from .accounts_sql_manager import get_accounts_sql_manager
from .config_writer import get_writable_config_path, read_config_text, upsert_toml_value
from .db_path_manager import get_db_path_manager
from .logger_config import log_warning
from .runtime_settings import load_runtime_settings
from .zsxq_interactive_crawler import ZSXQInteractiveCrawler, load_config

# ---------------------------------------------------------------------------
# 注入点：账号探测要拉每个账号的群列表，实现留在 main 的出网层
# ---------------------------------------------------------------------------

_fetch_home_groups: Optional[Callable[..., List[dict]]] = None
_clear_home_groups_cache: Optional[Callable[[], None]] = None


def configure(
    *,
    fetch_home_groups: Callable[..., List[dict]],
    clear_home_groups_cache: Optional[Callable[[], None]] = None,
) -> None:
    """装配出网依赖；在 ``app.include_router`` 之前调用一次。"""
    global _fetch_home_groups, _clear_home_groups_cache
    _fetch_home_groups = fetch_home_groups
    _clear_home_groups_cache = clear_home_groups_cache


def _require_fetch_home_groups() -> Callable[..., List[dict]]:
    if _fetch_home_groups is None:
        raise RuntimeError("crawler_registry 未配置 fetch_home_groups，请先调用 configure()")
    return _fetch_home_groups


# ---------------------------------------------------------------------------
# 爬虫单例
# ---------------------------------------------------------------------------

crawler_instance: Optional[ZSXQInteractiveCrawler] = None


def get_crawler_instance() -> Optional[ZSXQInteractiveCrawler]:
    """读取当前爬虫实例（可能为 None）。"""
    return crawler_instance


def set_crawler_instance(crawler: Optional[ZSXQInteractiveCrawler]) -> None:
    global crawler_instance
    crawler_instance = crawler


def reset_crawler() -> None:
    """丢弃当前实例，下次 ``get_crawler()`` 会按最新配置重建。"""
    global crawler_instance
    crawler_instance = None


def get_crawler_safe() -> Optional[ZSXQInteractiveCrawler]:
    """安全获取爬虫实例，配置未设置时返回 None"""
    try:
        return get_crawler()
    except HTTPException:
        return None


def get_crawler(log_callback=None) -> ZSXQInteractiveCrawler:
    """获取爬虫实例"""
    global crawler_instance
    if crawler_instance is None:
        config = load_config()
        if not config:
            raise HTTPException(status_code=500, detail="配置文件加载失败")

        auth_config = config.get('auth', {})

        # 与首页/同步共用同一套 Cookie 解析：config.toml 里的值坏了要能回退账号库
        cookie = get_primary_cookie() or ''
        group_id = auth_config.get('group_id', '')

        if cookie == "your_cookie_here" or group_id == "your_group_id_here" or not cookie or not group_id:
            raise HTTPException(status_code=400, detail="请先在config.toml中配置Cookie和群组ID")

        # 使用路径管理器获取数据库路径
        path_manager = get_db_path_manager()
        db_path = path_manager.get_topics_db_path(group_id)

        crawler_instance = ZSXQInteractiveCrawler(cookie, group_id, db_path, log_callback)

    return crawler_instance


def get_crawler_for_group(group_id: str, log_callback=None) -> ZSXQInteractiveCrawler:
    """为指定群组获取爬虫实例"""
    config = load_config()
    if not config:
        raise HTTPException(status_code=500, detail="配置文件加载失败")

    # 自动匹配该群组所属账号，获取对应Cookie
    cookie = get_cookie_for_group(group_id)

    if not cookie or cookie == "your_cookie_here":
        raise HTTPException(status_code=400, detail="未找到可用Cookie，请先在账号管理或config.toml中配置")

    # 使用路径管理器获取指定群组的数据库路径
    path_manager = get_db_path_manager()
    db_path = path_manager.get_topics_db_path(group_id)

    return ZSXQInteractiveCrawler(cookie, group_id, db_path, log_callback)


# ---------------------------------------------------------------------------
# Cookie 解析
# ---------------------------------------------------------------------------

def cookie_looks_valid(cookie: Optional[str]) -> bool:
    """粗判一段文本是否像「真 Cookie」。

    真实知识星球 Cookie 至少形如 ``abtest_env=product; zsxq_access_token=xxx``，
    必然含 ``=``。历史上出现过 config.toml 里存的是半截 token / 用户 id
    （16 个字符、没有 ``=``），这种值拿去当 Cookie 只会换来 401，
    还会让「平台群同步」每次白跑一趟并写进错误日志。
    """
    value = (cookie or "").strip()
    if not value or value in ("your_cookie_here", "***", "未配置"):
        return False
    if "=" not in value or len(value) < 20:
        return False
    return bool(re.search(r"[A-Za-z0-9_\-]+\s*=\s*[^;\s]+", value))


def get_primary_cookie() -> Optional[str]:
    """
    获取当前优先使用的Cookie：
    1. 若 config.toml 中存在**看起来有效**且未被判定 401 的登录 Cookie，则优先使用它
    2. 否则回退到账号管理中的账号 Cookie（优先最近探测成功的）
    """
    # 1. config.toml 中的当前登录 Cookie
    try:
        config = load_config()
        if config:
            auth_config = config.get("auth", {}) or {}
            cookie = (auth_config.get("cookie") or "").strip()
            if cookie_looks_valid(cookie) and not cookie_is_known_invalid(cookie):
                return cookie
    except Exception:
        pass

    # 2. 账号探测里最近确认可用的登录态
    healthy = _healthy_cookie_from_accounts()
    if healthy:
        return healthy

    # 3. 第一个账号
    try:
        sql_mgr = get_accounts_sql_manager()
        first_acc = sql_mgr.get_first_account(mask_cookie=False)
        if first_acc:
            cookie = (first_acc.get("cookie") or "").strip()
            if cookie_looks_valid(cookie):
                return cookie
    except Exception:
        pass

    return None


def is_configured() -> bool:
    """检查是否已配置至少一个可用的认证Cookie（账号管理或config.toml 均可）"""
    return get_primary_cookie() is not None


# ---------------------------------------------------------------------------
# 账号探测缓存（group_id -> 账号）与单飞控制
# ---------------------------------------------------------------------------

# 账号探测并发度：多账号时顺序探测会让首屏等 N 个网络往返。
ACCOUNT_DETECT_MAX_WORKERS = 4

_account_detect_cache: Dict[str, Any] = {
    "built_at": 0,
    "group_to_account": {},
    "cookie_by_account": {},
    "invalid_accounts": set(),
    # 本轮探测里确实成功拿到群列表的账号 Cookie：config.toml 失效时就靠它兜底
    "healthy_cookies": {},
    # 上次探测是否失败；失败期间按 account_detect_failure_ttl 复用空结果
    "failed_at": 0,
    "last_error": "",
}
# 单飞：同一时刻只允许一个探测在跑，其余请求等待同一份结果
_account_detect_lock = threading.Lock()
_account_detect_inflight: Optional[threading.Event] = None


def _runtime_settings() -> Dict[str, Any]:
    """读取 [runtime] 后台刷新参数（带 2 秒缓存，页面轮询也不会反复读盘）。"""
    return load_runtime_settings(load_config)


def clear_account_detect_cache() -> None:
    """清除账号群组检测缓存，使新账号/删除账号后群组立即刷新"""
    _account_detect_cache["built_at"] = 0
    _account_detect_cache["group_to_account"] = {}
    _account_detect_cache["cookie_by_account"] = {}
    _account_detect_cache["invalid_accounts"] = set()
    _account_detect_cache["healthy_cookies"] = {}
    _account_detect_cache["failed_at"] = 0
    _account_detect_cache["last_error"] = ""
    # 账号体系变了，首页群列表缓存同样要失效，否则重新登录后仍展示旧群集合
    if _clear_home_groups_cache is not None:
        try:
            _clear_home_groups_cache()
        except Exception:
            pass


def _get_config_cookie_source() -> Optional[Dict[str, Any]]:
    """获取 config.toml 中当前登录账号的伪账号源。

    格式都不像 Cookie 的值（半截 token / 用户 id）直接不算一个来源：拿它去探测
    必然 401，只会白占一次平台请求并把原因覆盖成「Cookie 失效」。
    """
    try:
        cfg = load_config()
        auth = cfg.get("auth", {}) if cfg else {}
        cookie = (auth.get("cookie") or "").strip()
        if not cookie_looks_valid(cookie):
            return None
        return {
            "id": "default",
            "name": "当前登录账号",
            "cookie": cookie,
            "created_at": None,
            "is_default": True,
            "source": "config",
        }
    except Exception:
        return None


def _get_all_account_sources() -> List[Dict[str, Any]]:
    """获取所有账号来源，优先当前登录 Cookie，其次账号管理中的账号。"""
    sources: List[Dict[str, Any]] = []
    seen_cookies = set()

    config_source = _get_config_cookie_source()
    if config_source:
        cookie = (config_source.get("cookie") or "").strip()
        if cookie:
            sources.append(config_source)
            seen_cookies.add(cookie)

    try:
        sql_mgr = get_accounts_sql_manager()
        accounts = sql_mgr.get_accounts(mask_cookie=False)
        for acc in accounts or []:
            cookie = (acc.get("cookie") or "").strip()
            if not cookie or cookie in seen_cookies:
                continue
            sources.append(acc)
            seen_cookies.add(cookie)
    except Exception:
        pass
    return sources


def build_account_group_detection(force_refresh: bool = False, via_user: bool = False) -> Dict[str, Dict[str, Any]]:
    """
    构建自动匹配映射：group_id -> 账号摘要
    遍历所有账号来源，调用官方 /v2/groups 获取其可访问群组进行比对。

    缓存策略（直接影响页面加载速度）：
    - 成功：缓存 ``account_detect_ttl``；
    - 失败：缓存 ``account_detect_failure_ttl``（负缓存）。此前失败不缓存，
      导致 Cookie 失效时每个页面请求都要重跑数秒网络探测。
    - 单飞：同一时刻只允许一个探测线程在跑，其余调用直接等待它的结果，
      避免页面首屏 7 个接口各自触发一次探测。
    """
    global _account_detect_inflight

    fetch_home_groups = _require_fetch_home_groups()
    cache = _account_detect_cache

    def _fresh() -> Optional[Dict[str, Dict[str, Any]]]:
        """命中缓存则返回映射（成功或失败都可命中），否则 None。"""
        if force_refresh:
            return None
        now_ts = time.time()
        runtime = _runtime_settings()
        detect_ttl = float(runtime.get("account_detect_ttl") or 0)
        failure_ttl = float(runtime.get("account_detect_failure_ttl") or 0)
        if cache.get("group_to_account") and now_ts - cache.get("built_at", 0) < detect_ttl:
            return cache["group_to_account"]
        if cache.get("failed_at") and now_ts - cache["failed_at"] < failure_ttl:
            return {}
        return None

    hit = _fresh()
    if hit is not None:
        return hit

    # 单飞：把并发探测收敛成一次
    with _account_detect_lock:
        if _account_detect_inflight is not None:
            waiter = _account_detect_inflight
        else:
            waiter = None
            _account_detect_inflight = threading.Event()
    if waiter is not None:
        # 已有探测在跑：等它结束（绑定超时，避免异常时永久阻塞）
        waiter.wait(timeout=60)
        again = _fresh()
        if again is not None:
            return again
        return cache.get("group_to_account") or {}

    try:
        group_to_account: Dict[str, Dict[str, Any]] = {}
        cookie_by_account: Dict[str, str] = {}
        invalid_accounts: List[str] = []
        healthy_cookies: Dict[str, str] = {}
        last_error = ""

        sources = _get_all_account_sources()
        # 并发探测：多账号时顺序跑会让首屏等 N 个网络往返（每个 1~10s）。
        # 并发度受限，避免把官方接口打成集中请求。
        probe_results: Dict[str, Any] = {}

        def _probe(src: Dict[str, Any]):
            cookie = src.get("cookie", "")
            acc_id = src.get("id")
            if not cookie or cookie == "your_cookie_here" or not acc_id:
                return None
            # 与首页共用同一份带 TTL 的结果：同一 Cookie 不会被重复探测
            return acc_id, src, fetch_home_groups(cookie, force_refresh=force_refresh, via_user=via_user)

        if sources:
            with ThreadPoolExecutor(max_workers=min(ACCOUNT_DETECT_MAX_WORKERS, len(sources))) as pool:
                futures = {pool.submit(_probe, src): src for src in sources}
                for fut in as_completed(futures):
                    src = futures[fut]
                    acc_id = src.get("id")
                    cookie = src.get("cookie", "")
                    try:
                        result = fut.result()
                    except Exception as exc:
                        result = None
                        if acc_id:
                            cookie_by_account[acc_id] = cookie
                            last_error = str(exc)
                            log_warning(f"账号群组检测失败: account={acc_id}, reason={exc}")
                            if "401" in last_error or "Unauthorized" in last_error:
                                invalid_accounts.append(acc_id)
                        continue
                    if result:
                        probe_results[acc_id] = result
                        # 探测成功的登录态记下来：config.toml 失效时靠它兜底
                        healthy = (src.get("cookie") or "").strip()
                        if acc_id and healthy:
                            healthy_cookies[acc_id] = healthy

        # 按账号顺序合并，保证同一个群优先归属靠前的账号（与串行语义一致）
        for src in sources:
            acc_id = src.get("id")
            if not acc_id or acc_id not in probe_results:
                continue
            cookie_by_account.setdefault(acc_id, src.get("cookie", ""))
            _, _, groups = probe_results[acc_id]
            for g in groups or []:
                gid = str(g.get("group_id"))
                if gid and gid not in group_to_account:
                    group_to_account[gid] = {
                        "id": acc_id,
                        "name": src.get("name") or acc_id,
                        "created_at": src.get("created_at"),
                        "cookie": "***"
                    }

        cache["invalid_accounts"] = set(invalid_accounts)
        cache["cookie_by_account"] = cookie_by_account
        cache["healthy_cookies"] = healthy_cookies
        cache["last_error"] = last_error

        if group_to_account:
            cache["group_to_account"] = group_to_account
            cache["built_at"] = time.time()
            cache["failed_at"] = 0
        else:
            # 负缓存：短暂记住“这次探测没结果”，避免页面连续请求反复重试。
            cache["failed_at"] = time.time()
            failure_ttl = int(_runtime_settings().get("account_detect_failure_ttl") or 0)
            log_warning(
                "账号群组检测未获取到任何结果，将在 "
                f"{failure_ttl} 秒内复用该结果后再重试"
            )
        return group_to_account
    finally:
        # 无论成功失败都释放单飞锁，唤醒等待者
        with _account_detect_lock:
            event = _account_detect_inflight
            _account_detect_inflight = None
        if event is not None:
            event.set()


def get_cookie_for_group(group_id: str, force_refresh: bool = False) -> str:
    """根据自动匹配结果选择用于该群组的Cookie，失败则回退到 config.toml 或账号库。

    定时采集传入 force_refresh=True，避免命中启动时网络故障留下的旧映射。
    """
    mapping = build_account_group_detection(force_refresh=force_refresh)
    summary = mapping.get(str(group_id))
    cookie = None
    if summary:
        cookie = _account_detect_cache.get("cookie_by_account", {}).get(summary["id"])
    if not cookie:
        cfg = load_config()
        auth = cfg.get('auth', {}) if cfg else {}
        cookie = (auth.get('cookie', '') or '').strip()
    if not cookie or cookie == "your_cookie_here":
        # 账号群组检测失败（网络/风控）时不要直接放弃：账号库里通常仍有可用登录态，
        # 用它继续采集比回退到占位 Cookie 直接报错更有价值。
        cookie = _fallback_cookie_from_accounts()
        if cookie:
            log_warning(f"账号群组检测未匹配到群组 {group_id}，已回退到账号管理中的 Cookie")
    elif cookie_is_known_invalid(cookie):
        # config.toml / 已被检测确认 401 的 Cookie 不要直接交出去：调用方拿它抓图
        # 会逐张打必然 401 的详情刷新，靠风控冷却白跑十几分钟。优先换成账号库里
        # 尚未判定失效的登录态；真没有可用账号时仍返回原 Cookie，由调用方预检拦下。
        fallback = _fallback_cookie_from_accounts()
        if fallback:
            log_warning(
                f"群组 {group_id} 的当前 Cookie 已失效，已改用账号管理中的可用 Cookie"
            )
            cookie = fallback
    return cookie


def _fallback_cookie_from_accounts() -> str:
    """账号检测无结果时的兜底 Cookie：优先最新账号，并跳过本次检测已确认失效的账号。"""
    try:
        sql_mgr = get_accounts_sql_manager()
        accounts = sql_mgr.get_accounts(mask_cookie=False)
    except Exception:
        return ""
    invalid = {str(item) for item in (_account_detect_cache.get("invalid_accounts") or set())}
    candidates = [
        acc for acc in (accounts or [])
        if str(acc.get("id")) not in invalid
    ]
    # 账号库按创建时间升序返回，越靠后越新；优先用最新的登录态。
    for acc in reversed(candidates):
        cookie = str(acc.get("cookie") or "").strip()
        if cookie and cookie != "your_cookie_here":
            return cookie
    return ""


def cookie_is_known_invalid(cookie: str) -> bool:
    """账号检测已确认该 Cookie 401 失效时返回 True。

    首页/详情页会在 Cookie 失效期间反复请求上游接口，每次都要等 1~10s 才拿到 401。
    既然账号检测已经确认失效，就直接走本地回退，用户重新登录后
    clear_account_detect_cache() 会让判定自动恢复。
    """
    if not cookie:
        return False
    cache = _account_detect_cache
    invalid = {str(item) for item in (cache.get("invalid_accounts") or set())}
    if not invalid:
        return False
    for acc_id, acc_cookie in (cache.get("cookie_by_account") or {}).items():
        if acc_cookie == cookie and str(acc_id) in invalid:
            return True
    return False


def _healthy_cookie_from_accounts() -> str:
    """返回本轮账号探测里确认可用的 Cookie（没有则空串）。

    账号库按创建时间升序返回，越靠后越新；同一份 ``healthy_cookies`` 里优先取
    最新的那个，避免拿一个能用的旧登录态去顶替用户刚登录的新会话。
    """
    cache = _account_detect_cache
    healthy = cache.get("healthy_cookies") or {}
    if not healthy:
        return ""
    try:
        accounts = get_accounts_sql_manager().get_accounts(mask_cookie=False) or []
    except Exception:
        accounts = []
    for acc in reversed(accounts):
        cookie = str(acc.get("cookie") or "").strip()
        if cookie and cookie in healthy.values():
            return cookie
    return next(iter(healthy.values()), "")


def get_account_summary_for_group_auto(group_id: str) -> Optional[Dict[str, Any]]:
    """返回自动匹配到的账号摘要"""
    mapping = build_account_group_detection(force_refresh=False)
    summary = mapping.get(str(group_id))
    if summary:
        return summary

    # 如果没有匹配到具体群组，优先返回当前登录账号
    config_source = _get_config_cookie_source()
    if config_source:
        return {
            "id": config_source["id"],
            "name": config_source["name"],
            "created_at": config_source.get("created_at"),
            "cookie": "***",
            "is_default": True,
        }

    # 否则返回第一个账号
    try:
        sql_mgr = get_accounts_sql_manager()
        first_acc = sql_mgr.get_first_account(mask_cookie=True)
        if first_acc:
            return {
                "id": first_acc["id"],
                "name": first_acc["name"],
                "created_at": first_acc["created_at"],
                "cookie": first_acc["cookie"],
                "is_default": bool(first_acc.get("is_default")),
            }
    except Exception:
        pass

    return None


# ---------------------------------------------------------------------------
# config.toml Cookie 自愈
# ---------------------------------------------------------------------------

# 一次进程生命周期内只尝试修复一次 config.toml，避免坏配置导致反复写盘
_config_cookie_heal_state: Dict[str, Any] = {"attempted": False, "result": ""}


def heal_config_cookie() -> str:
    """config.toml 的 Cookie 不可用、而账号库里有可用登录态时，把后者写回 config.toml。

    触发条件（两条同时成立，避免网络故障时误覆盖用户配置）：

    - config.toml 里的 Cookie **格式就不像 Cookie**（半截 token / 用户 id），
      或已被账号探测确认 401；
    - 账号库里存在格式合法的 Cookie。

    写盘前留一份 ``config.toml.bak-cookie-<时间戳>``，写完清掉账号探测缓存与爬虫实例，
    页面立刻改用新 Cookie，重启后也不会再拿坏 Cookie 白打一次 401。
    返回 ``"healed"`` / ``"skipped"`` / 失败原因，便于日志与测试断言。
    """
    if _config_cookie_heal_state["attempted"]:
        return _config_cookie_heal_state["result"]
    _config_cookie_heal_state["attempted"] = True

    def _done(result: str) -> str:
        _config_cookie_heal_state["result"] = result
        return result

    try:
        cfg = load_config() or {}
        current = str((cfg.get("auth", {}) or {}).get("cookie") or "").strip()
    except Exception as exc:
        return _done(f"读取配置失败: {exc}")

    if cookie_looks_valid(current) and not cookie_is_known_invalid(current):
        return _done("skipped")

    candidate = _healthy_cookie_from_accounts()
    if not candidate:
        try:
            account = get_accounts_sql_manager().get_first_account(mask_cookie=False)
            candidate = str((account or {}).get("cookie") or "").strip()
        except Exception:
            candidate = ""
    if not cookie_looks_valid(candidate):
        return _done("skipped")
    if candidate == current:
        return _done("skipped")

    try:
        config_path = get_writable_config_path()
        text = read_config_text(config_path)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = f"{config_path}.bak-cookie-{stamp}"
        if os.path.exists(config_path):
            shutil.copy2(config_path, backup)
        updated = upsert_toml_value(text, "auth", "cookie", secret_store.seal(candidate))
        tmp_path = f"{config_path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as handle:
            handle.write(updated)
        os.replace(tmp_path, config_path)
    except Exception as exc:
        return _done(f"写回配置失败: {exc}")

    try:
        clear_account_detect_cache()
    except Exception:
        pass
    reset_crawler()
    log_warning(
        "config.toml 中的 Cookie 已不可用（格式异常或平台返回 401），"
        "已用账号管理中的有效登录态覆盖；原文件备份为 "
        f"{os.path.basename(backup)}"
    )
    return _done("healed")