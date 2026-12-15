"""群目录域：本地 output 目录扫描、平台群列表拉取（TTL/负缓存/单飞）、群元信息读写。

第十五刀从 `backend/main.py` 搬出（15 个对象、约 460 行）。**零注入**：
这一域只依赖独立模块——目录扫描用 `packaged_path.get_data_dir()` 自己解析 output 路径，
群列表缓存用本模块自己的 dict + 锁，平台出网走 `crawl_helpers`（页面缓存 / 出网闸门 /
风控登记），账号侧信息来自 `crawler_registry`，群元信息落盘用 `db_path_manager`。
因此本模块没有 `configure()`，也不 import `backend.main`。

三条必须保持的语义（改了会静默出问题）：

1. `LOCAL_OUTPUT_DIR` 必须是「导入期一次计算」——`OUTPUT_DIR` 为绝对路径时直接用，
   相对路径以数据目录为基准（打包/绿色版下不能落到只读的程序目录）。
2. `fetch_home_groups` 的 TTL 每次读 `[runtime]`，不写死常量；缓存按 Cookie 分桶，
   失败也有负缓存，同一 Cookie 并发只放一条请求出去（单飞）。
3. `scan_local_groups` 写的是 `runtime_state._local_groups_cache`（唯一真值），
   统计域与群列表读同一份；异常必须降级为旧缓存而不是抛错。

调用方：main 的 `/api/groups`、群导出、删除群、导入后刷新，以及各域的 `configure()`
注入（crawl_routes / image_routes / group_routes / import_routes / crawler_registry）。
"""
import json
import os
import threading
import time
from typing import Any, Dict, List
import requests
from . import rate_limit_guard
from .accounts_sql_manager import get_accounts_sql_manager
from .archive_utils import account_group_to_meta as _account_group_to_meta
from .crawl_helpers import (
    _apply_probe_gate,
    _note_rate_limit,
    _runtime_settings,
    build_stealth_headers,
)
from .crawler_registry import get_primary_cookie
from .db_path_manager import get_db_path_manager
from .runtime_state import _local_groups_cache
from .zsxq_database import ZSXQDatabase
from .zsxq_retry import normalize_error_code

# 数据目录基准（与 main 同一口径：开发/打包都跟随数据目录，程序目录在安装版里只读）。
try:
    from .packaged_path import get_data_dir

    data_dir = get_data_dir()
except ImportError:  # 直接以脚本方式运行 backend/ 下的文件时
    data_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))

# =========================
# 本地群扫描（output 目录）
# =========================

# 可配置：默认 <数据目录>/output；可通过环境变量 OUTPUT_DIR 覆盖
LOCAL_OUTPUT_DIR = os.environ.get("OUTPUT_DIR", "output")
if not os.path.isabs(LOCAL_OUTPUT_DIR):
    # 打包/绿色版下不能落到只读的程序目录，必须跟随 ZSXQ_DATA_DIR
    LOCAL_OUTPUT_DIR = os.path.join(data_dir, LOCAL_OUTPUT_DIR)
# 处理上限保护，默认 10000；可通过 LOCAL_GROUPS_SCAN_LIMIT 覆盖
try:
    LOCAL_SCAN_LIMIT = int(os.environ.get("LOCAL_GROUPS_SCAN_LIMIT", "10000"))
except Exception:
    LOCAL_SCAN_LIMIT = 10000


def _safe_listdir(path: str):
    """安全列目录，异常不抛出，返回空列表并告警"""
    try:
        return os.listdir(path)
    except Exception as e:
        print(f"⚠️ 无法读取目录 {path}: {e}")
        return []


def _collect_numeric_dirs(base: str, limit: int) -> set:
    """
    扫描 base 的一级子目录，收集纯数字目录名（^\\d+$）作为群ID。
    忽略：非目录、软链接、隐藏目录（以 . 开头）。
    """
    ids = set()
    if not base:
        return ids

    base_abs = os.path.abspath(base)
    if not (os.path.exists(base_abs) and os.path.isdir(base_abs)):
        # 视为空集合，不报错
        print(f"⚠️ 目录不存在或不可读: {base_abs}，视为空集合")
        return ids

    processed = 0
    for name in _safe_listdir(base_abs):
        # 隐藏目录
        if not name or name.startswith('.'):
            continue

        path = os.path.join(base_abs, name)
        try:
            # 软链接/非目录忽略
            if os.path.islink(path) or not os.path.isdir(path):
                continue

            # 仅纯数字目录名
            if name.isdigit():
                ids.add(int(name))
                processed += 1
                if processed >= limit:
                    print(f"⚠️ 子目录数量超过上限 {limit}，已截断")
                    break
        except Exception:
            # 单项失败安全降级
            continue

    return ids


def scan_local_groups(output_dir: str = None, limit: int = None) -> set:
    """
    扫描本地 output 的一级子目录，获取群ID集合。
    同时兼容 output/databases 结构（如存在）。
    同步执行（用于手动刷新或强制刷新），异常安全降级。
    """
    try:
        odir = output_dir or LOCAL_OUTPUT_DIR
        lim = int(limit or LOCAL_SCAN_LIMIT)

        # 主路径：仅扫描 output 的一级子目录
        ids_primary = _collect_numeric_dirs(odir, lim)

        # 兼容路径：output/databases 的一级子目录（若存在）
        ids_secondary = _collect_numeric_dirs(os.path.join(odir, "databases"), lim)

        ids = set(ids_primary) | set(ids_secondary)

        # 更新缓存（写入新集合对象，避免与正在遍历的读者共享同一个 set）
        _local_groups_cache["ids"] = set(ids)
        _local_groups_cache["scanned_at"] = time.time()

        return ids
    except Exception as e:
        print(f"⚠️ 本地群扫描异常: {e}")
        # 安全降级为旧缓存
        return set(_local_groups_cache.get("ids", set()))


def _load_account_groups_meta_map() -> Dict[str, Dict[str, Any]]:
    cookies: List[str] = []
    primary_cookie = get_primary_cookie()
    if primary_cookie:
        cookies.append(primary_cookie)
    try:
        sql_mgr = get_accounts_sql_manager()
        for account in sql_mgr.get_accounts(mask_cookie=False) or []:
            cookie = (account.get("cookie") or "").strip()
            if cookie and cookie != "your_cookie_here":
                cookies.append(cookie)
    except Exception:
        pass

    result: Dict[str, Dict[str, Any]] = {}
    seen_cookies = set()
    for cookie in cookies:
        if cookie in seen_cookies:
            continue
        seen_cookies.add(cookie)
        try:
            for group in fetch_groups_from_api(cookie) or []:
                gid = str(group.get("group_id") or "")
                if gid and gid not in result:
                    result[gid] = _account_group_to_meta(group)
        except Exception:
            continue
    return result


def fetch_groups_from_api(cookie: str) -> List[dict]:
    """从知识星球API获取群组列表"""

    # 如果是测试Cookie，返回模拟数据
    if cookie == "test_cookie":
        return [
            {
                "group_id": 123456,
                "name": "测试知识星球群组",
                "type": "public",
                "background_url": "https://via.placeholder.com/400x200/4f46e5/ffffff?text=Test+Group",
                "description": "这是一个用于测试的知识星球群组，包含各种技术讨论和学习资源分享。",
                "create_time": "2023-01-15T10:30:00+08:00",
                "subscription_time": "2024-01-01T00:00:00+08:00",
                "expiry_time": "2024-12-31T23:59:59+08:00",
                "status": "active",
                "owner": {
                    "user_id": 1001,
                    "name": "测试群主",
                    "avatar_url": "https://via.placeholder.com/64x64/10b981/ffffff?text=Owner"
                },
                "statistics": {
                    "members_count": 1250,
                    "topics_count": 89,
                    "files_count": 156
                }
            },
            {
                "group_id": 789012,
                "name": "技术交流群",
                "type": "private",
                "background_url": "https://via.placeholder.com/400x200/059669/ffffff?text=Tech+Group",
                "description": "专注于前端、后端、移动开发等技术领域的深度交流与实践分享。",
                "create_time": "2023-03-20T14:15:00+08:00",
                "subscription_time": "2024-02-15T00:00:00+08:00",
                "expiry_time": "2025-02-14T23:59:59+08:00",
                "status": "active",
                "owner": {
                    "user_id": 1002,
                    "name": "技术专家",
                    "avatar_url": "https://via.placeholder.com/64x64/dc2626/ffffff?text=Tech"
                },
                "statistics": {
                    "members_count": 856,
                    "topics_count": 234,
                    "files_count": 67
                }
            },
            {
                "group_id": 345678,
                "name": "产品设计讨论",
                "type": "public",
                "background_url": "https://via.placeholder.com/400x200/7c3aed/ffffff?text=Design+Group",
                "description": "UI/UX设计、产品思维、用户体验等设计相关话题的专业讨论社区。",
                "create_time": "2023-06-10T09:45:00+08:00",
                "subscription_time": "2024-03-01T00:00:00+08:00",
                "expiry_time": "2024-08-31T23:59:59+08:00",
                "status": "active",
                "owner": {
                    "user_id": 1003,
                    "name": "设计师",
                    "avatar_url": "https://via.placeholder.com/64x64/ea580c/ffffff?text=Design"
                },
                "statistics": {
                    "members_count": 432,
                    "topics_count": 156,
                    "files_count": 89
                }
            },
            {
                "group_id": 456789,
                "name": "创业投资圈",
                "type": "private",
                "background_url": "https://via.placeholder.com/400x200/dc2626/ffffff?text=Startup",
                "description": "创业者、投资人、行业专家的交流平台，分享创业经验和投资见解。",
                "create_time": "2023-08-05T16:20:00+08:00",
                "subscription_time": "2024-01-10T00:00:00+08:00",
                "expiry_time": "2024-07-09T23:59:59+08:00",
                "status": "expiring_soon",
                "owner": {
                    "user_id": 1004,
                    "name": "投资人",
                    "avatar_url": "https://via.placeholder.com/64x64/f59e0b/ffffff?text=VC"
                },
                "statistics": {
                    "members_count": 298,
                    "topics_count": 78,
                    "files_count": 45
                }
            },
            {
                "group_id": 567890,
                "name": "AI人工智能研究",
                "type": "public",
                "background_url": "https://via.placeholder.com/400x200/06b6d4/ffffff?text=AI+Research",
                "description": "人工智能、机器学习、深度学习等前沿技术的研究与应用讨论。",
                "create_time": "2023-09-12T11:30:00+08:00",
                "subscription_time": "2024-04-01T00:00:00+08:00",
                "expiry_time": "2025-03-31T23:59:59+08:00",
                "status": "active",
                "owner": {
                    "user_id": 1005,
                    "name": "AI研究员",
                    "avatar_url": "https://via.placeholder.com/64x64/8b5cf6/ffffff?text=AI"
                },
                "statistics": {
                    "members_count": 1876,
                    "topics_count": 345,
                    "files_count": 234
                }
            }
        ]

    headers = build_stealth_headers(cookie)

    try:
        response = requests.get('https://api.zsxq.com/v2/groups', headers=headers, timeout=30)
    except requests.RequestException as e:
        raise Exception(f"网络请求失败: {str(e)}")

    # 官方在 401/403 等情况下会带 JSON 说明（code/error）；先解析响应体再判断状态码，
    # 这样「Cookie 失效」能明确写进错误信息，而不是只留一句 "401 Client Error"。
    try:
        data = response.json()
    except ValueError:
        data = None

    if response.status_code >= 400 and not isinstance(data, dict):
        raise Exception(f"网络请求失败: {response.status_code} Client Error")

    if not isinstance(data, dict):
        raise Exception("响应格式异常: 顶层不是对象")

    if data.get('succeeded'):
        resp_data = data.get('resp_data') or {}
        if not isinstance(resp_data, dict):
            raise Exception("响应格式异常: resp_data 不是对象")
        groups = resp_data.get('groups')
        rate_limit_guard.mark_success()
        return groups if isinstance(groups, list) else []

    # 失败分支：官方在不同错误下返回的字段并不一致（如 401 只给 code/error），
    # 之前只读 error_message，导致一律显示「未知错误」，无法判断是 Cookie 失效
    # 还是风控 / 服务端异常。这里按优先级把 code 与可用的描述一起带出来。
    error_code = data.get('code') or data.get('error_code') or response.status_code
    if normalize_error_code(error_code) == 1059:
        # 账号级风控：登记冷却，让后台探测/页面请求一起让路
        _note_rate_limit("groups")
    error_text = (
        data.get('error_message')
        or data.get('error')
        or data.get('message')
        or ((data.get('info') or {}).get('message') if isinstance(data.get('info'), dict) else None)
        or '接口未返回错误描述'
    )
    raise Exception(f"API返回失败: code={error_code if error_code is not None else '-'}, {error_text}")


# 首页 /api/groups 拉取「当前账号群列表」的短缓存。
# 首页会周期刷新，而 Cookie 失效时每次请求都要等一次 1~10s 的网络往返；
# 成功结果缓存、失败结果负缓存，既挡住重复探测又能较快恢复。
# 具体秒数来自 [runtime]（采集中心 → 后台刷新与探测），未配置时回落到下面这组默认值，
# 与 backend/runtime_settings.py 的默认值保持一致。
# 缓存按 Cookie 分桶：账号检测与首页共用同一份结果，避免同一个 Cookie 被探测多次。
# TTL 不在这里写死：每次读 `_runtime_settings()`，改了设置即时生效（见 fetch_home_groups）。
_groups_fetch_cache: Dict[str, Dict[str, Any]] = {}
_groups_fetch_locks: Dict[str, threading.Lock] = {}
_groups_fetch_meta_lock = threading.Lock()

# 页面级出网的短 TTL 缓存。
# 群详情（名称/简介/人数）与「是否有专栏」变化极慢，但原来每次进群都打一次平台接口，
# 翻几个群就是一串不受控的请求——这也是 1059 的来源。缓存只放内存，不落库：
# 页面读路径写库会与采集写入抢锁（1.43 GB 的库上任何写事务都会被放大成秒级占用）。


def clear_home_groups_cache() -> None:
    """失效群列表缓存（账号增删、重新登录后调用）。"""
    with _groups_fetch_meta_lock:
        _groups_fetch_cache.clear()


def _lock_for_cookie(cookie: str) -> threading.Lock:
    with _groups_fetch_meta_lock:
        lock = _groups_fetch_locks.get(cookie)
        if lock is None:
            lock = threading.Lock()
            _groups_fetch_locks[cookie] = lock
        return lock


def fetch_home_groups(cookie: str, force_refresh: bool = False, via_user: bool = False) -> List[dict]:
    """带 TTL / 负缓存 / 单飞的账号群列表拉取，首页与账号检测共用。

    - 成功：`[runtime] groups_cache_ttl` 内直接复用；
    - 失败：`[runtime] groups_failure_ttl` 内直接抛出上次的错误，不再发网络请求；
    - 同一 Cookie 并发调用只会有一条真正发出请求；
    - `via_user=True`（用户手动同步）跳过 TTL 并不过闸门。
    """
    if not cookie:
        return []
    if force_refresh:
        _apply_probe_gate(via_user=via_user)
        return fetch_groups_from_api(cookie)

    lock = _lock_for_cookie(cookie)
    with lock:
        now_ts = time.time()
        entry = _groups_fetch_cache.get(cookie) or {}
        settings = _runtime_settings()
        cache_ttl = float(settings.get("groups_cache_ttl") or 0)
        failure_ttl = float(settings.get("groups_failure_ttl") or 0)
        # 账号级 1059 冷却中：有旧缓存就先用旧缓存（哪怕已过期），
        # 没有再明确报「限流中，X 秒后自动重试」，绝不继续往平台上打。
        if rate_limit_guard.should_defer(via_user=via_user):
            if entry.get("groups") is not None:
                return entry["groups"]
            remaining = int(rate_limit_guard.wait_seconds())
            raise RuntimeError(f"平台限流中（code 1059），约 {remaining} 秒后自动重试")
        if entry.get("groups") is not None and now_ts - entry.get("built_at", 0.0) < cache_ttl:
            return entry["groups"]
        if entry.get("failed_at") and now_ts - entry["failed_at"] < failure_ttl:
            raise RuntimeError(entry.get("error") or "账号群列表获取失败")

        try:
            _apply_probe_gate(via_user=via_user)
            groups = fetch_groups_from_api(cookie)
        except Exception as exc:
            _groups_fetch_cache[cookie] = {
                "groups": None,
                "error": str(exc),
                "failed_at": time.time(),
                "built_at": 0.0,
            }
            raise

        _groups_fetch_cache[cookie] = {
            "groups": groups,
            "error": "",
            "failed_at": 0.0,
            "built_at": time.time(),
        }
        return groups


def _persist_group_meta_local(group_id: int, info: Dict[str, Any]):
    """
    将群组的封面、名称、群主与时间等元信息持久化到本地目录。
    这样即使后续账号 Cookie 失效，仅保留本地数据时，也能展示完整信息。
    """
    try:
        from pathlib import Path

        path_manager = get_db_path_manager()
        group_dir = path_manager.get_group_data_dir(str(group_id))
        meta_path = Path(group_dir) / "group_meta.json"

        meta = {
            "group_id": group_id,
            "name": info.get("name") or f"本地群（{group_id}）",
            "type": info.get("type", ""),
            "background_url": info.get("background_url", ""),
            "owner": info.get("owner", {}) or {},
            "statistics": info.get("statistics", {}) or {},
            "create_time": info.get("create_time"),
            "subscription_time": info.get("subscription_time"),
            "expiry_time": info.get("expiry_time"),
            "join_time": info.get("join_time"),
            "last_active_time": info.get("last_active_time"),
            "description": info.get("description", ""),
            "is_trial": info.get("is_trial", False),
            "trial_end_time": info.get("trial_end_time"),
            "membership_end_time": info.get("membership_end_time"),
        }

        with meta_path.open("w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"⚠️ 写入本地群组元数据失败: {e}")


def get_local_group_meta(gid_int: int) -> Dict[str, Any]:
    """从本地读取单群元信息：优先 group_meta.json，其次本地话题库。

    纯本地 IO（JSON 文件 + 一次 SQLite 查询），不触发网络请求与账号探测，
    因此可作为详情页冷启动的「秒开」数据源。
    """
    local_name = f"本地群（{gid_int}）"
    local_type = "local"
    local_bg = ""
    owner: Dict[str, Any] = {}
    join_time = None
    expiry_time = None
    last_active_time = None
    description = ""
    statistics: Dict[str, Any] = {}

    # 1. 优先读取本地元数据文件（如果之前有账号+本地时已经落盘）
    try:
        from pathlib import Path

        path_manager = get_db_path_manager()
        group_dir = path_manager.get_group_data_dir(str(gid_int))
        meta_path = Path(group_dir) / "group_meta.json"
        if meta_path.exists():
            with meta_path.open("r", encoding="utf-8") as f:
                meta = json.load(f)
            local_name = meta.get("name", local_name)
            local_type = meta.get("type", local_type)
            local_bg = meta.get("background_url", local_bg)
            owner = meta.get("owner", {}) or owner
            statistics = meta.get("statistics", {}) or statistics
            join_time = meta.get("join_time", join_time)
            expiry_time = meta.get("expiry_time", expiry_time)
            last_active_time = meta.get("last_active_time", last_active_time)
            description = meta.get("description", description)
    except Exception as e:
        print(f"⚠️ 读取本地群组 {gid_int} 元数据文件失败: {e}")

    # 2. 若元数据文件中仍缺少信息，再从本地数据库补充
    try:
        path_manager = get_db_path_manager()
        db_paths = path_manager.list_group_databases(str(gid_int))
        topics_db = db_paths.get("topics")
        if topics_db and os.path.exists(topics_db):
            db = ZSXQDatabase(topics_db)
            try:
                cur = db.cursor
                # 群组基础信息
                if not local_bg or local_name.startswith("本地群（"):
                    cur.execute(
                        "SELECT name, type, background_url FROM groups WHERE group_id = ? LIMIT 1",
                        (gid_int,),
                    )
                    row = cur.fetchone()
                    if row:
                        if row[0]:
                            local_name = row[0]
                        if row[1]:
                            local_type = row[1]
                        if row[2]:
                            local_bg = row[2]

                # 本地数据时间范围（以话题时间替代"加入/过期时间"的近似）
                if not join_time or not expiry_time:
                    cur.execute(
                        """
                        SELECT MIN(create_time), MAX(create_time)
                        FROM topics
                        WHERE group_id = ? AND create_time IS NOT NULL AND create_time != ''
                        """,
                        (gid_int,),
                    )
                    trow = cur.fetchone()
                    if trow:
                        if not join_time:
                            join_time = trow[0]
                        if not expiry_time:
                            expiry_time = trow[1]
                        if not last_active_time:
                            last_active_time = trow[1]

                # 简单统计：话题数量
                if not statistics:
                    cur.execute(
                        "SELECT COUNT(*) FROM topics WHERE group_id = ?",
                        (gid_int,),
                    )
                    topics_count = cur.fetchone()[0] or 0
                    statistics = {
                        "topics": {
                            "topics_count": topics_count,
                            "answers_count": 0,
                            "digests_count": 0,
                        }
                    }
            finally:
                db.close()
    except Exception as e:
        # 出错时降级为占位信息，不中断整个接口
        print(f"⚠️ 读取本地群组 {gid_int} 元数据失败: {e}")

    return {
        "group_id": gid_int,
        "name": local_name,
        "type": local_type,
        "background_url": local_bg,
        "owner": owner,
        "statistics": statistics,
        "status": None,
        "create_time": join_time,
        "subscription_time": None,
        "expiry_time": expiry_time,
        "join_time": join_time,
        "last_active_time": last_active_time,
        "description": description,
        "is_trial": False,
        "trial_end_time": None,
        "membership_end_time": None,
        "account": None,
        "source": "local",
    }
