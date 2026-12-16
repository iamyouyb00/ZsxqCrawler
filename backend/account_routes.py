"""账号域：账号增删查、群-账号绑定、账号自身信息（self）读取与刷新。

第十一刀从 `backend/main.py` 搬出（12 个对象、162 行正文）。这一刀**不需要任何注入**：
账号库（`accounts_sql_manager`）、账号信息库（`account_info_db`）、Cookie 解析与账号探测
（`crawler_registry`）、错误码归一（`zsxq_retry`）、1059 冷却（`rate_limit_guard`）全是
独立模块，本模块直接 import 即可，因此没有 `configure()`，也就没有「忘装配」的风险。

口径与前几刀一致：本模块**不 import backend.main**。测试侧 patch 目标要打本模块
（`backend.account_routes.X`），打 `backend.main` 只会改别名、内部调用不受影响。
"""
from . import rate_limit_guard
from .account_info_db import get_account_info_db
from .accounts_sql_manager import get_accounts_sql_manager
from .crawl_helpers import _note_rate_limit, build_stealth_headers
from .crawler_registry import (
    clear_account_detect_cache,
    get_account_summary_for_group_auto,
    get_cookie_for_group,
)
from .task_runtime import _spawn_background_task
from .zsxq_retry import normalize_error_code
from fastapi import APIRouter
from fastapi import HTTPException
from pydantic import BaseModel, Field
from typing import Any, Dict, Optional
import asyncio
import requests

router = APIRouter()

class AccountCreateRequest(BaseModel):
    cookie: str = Field(..., description="账号Cookie")
    name: Optional[str] = Field(default=None, description="账号名称")


class AssignGroupAccountRequest(BaseModel):
    account_id: str = Field(..., description="账号ID")


@router.get("/api/accounts")
def list_accounts():
    """获取所有账号列表"""
    try:
        sql_mgr = get_accounts_sql_manager()
        accounts = sql_mgr.get_accounts(mask_cookie=True)
        return {"accounts": accounts}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to retrieve account list: {str(e)}")


@router.post("/api/accounts")
def create_account(request: AccountCreateRequest):
    """创建新账号"""
    try:
        sql_mgr = get_accounts_sql_manager()
        acc = sql_mgr.add_account(request.cookie, request.name)
        new_id = acc.get("id")
        safe_acc = sql_mgr.get_account_by_id(new_id, mask_cookie=True)
        # 清除账号群组检测缓存，使新账号的群组立即可见
        clear_account_detect_cache()

        # 后台异步抓取该账号的 self 信息并落库（不阻塞响应）
        if new_id and request.cookie:
            _spawn_background_task(asyncio.to_thread(_fetch_and_store_account_self_background, new_id, request.cookie))

        return {"account": safe_acc}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to create account: {str(e)}")


@router.delete("/api/accounts/{account_id}")
def remove_account(account_id: str):
    """删除账号"""
    try:
        sql_mgr = get_accounts_sql_manager()
        ok = sql_mgr.delete_account(account_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Account does not exist")
        # 清除账号群组检测缓存
        clear_account_detect_cache()
        return {"success": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to delete account: {str(e)}")


@router.post("/api/groups/{group_id}/assign-account")
def assign_account_to_group(group_id: str, request: AssignGroupAccountRequest):
    """兼容旧接口：社群账号绑定已废弃，统一改为运行时自动匹配。"""
    try:
        return {
            "success": True,
            "message": "社群与账号的静态绑定已废弃；系统会根据当前登录 Cookie 和可用账号自动匹配可访问该社群的账号。"
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to assign account: {str(e)}")


@router.get("/api/groups/{group_id}/account")
def get_group_account(group_id: str):
    """获取群组当前自动匹配到的账号（同步 def，避免账号探测阻塞事件循环）。"""
    try:
        summary = get_account_summary_for_group_auto(group_id)
        return {"account": summary}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取群组账号失败: {str(e)}")


class AccountSelfRateLimited(Exception):
    """账号 self 接口命中平台 1059 风控；由路由转为 429 并携带剩余冷却秒数。"""

    def __init__(self, remaining_seconds: int):
        self.remaining_seconds = remaining_seconds
        super().__init__(f"rate limited, retry after {remaining_seconds}s")


def _fetch_and_store_account_self(account_id: str, cookie: str) -> Optional[Dict[str, Any]]:
    """同步抓取 /v3/users/self 并写入数据库；1059 抛 AccountSelfRateLimited，其余失败返回 None。"""
    try:
        if not cookie:
            return None
        headers = build_stealth_headers(cookie)
        resp = requests.get('https://api.zsxq.com/v3/users/self', headers=headers, timeout=30)
        # 1059 风控可能以非 200 状态返回，先解析业务码，避免 raise_for_status 把风控吞成 502
        try:
            data = resp.json()
        except ValueError:
            data = None
        if isinstance(data, dict) and not data.get('succeeded'):
            if normalize_error_code(data.get('code')) == 1059:
                _note_rate_limit("account_self")
                raise AccountSelfRateLimited(int(rate_limit_guard.wait_seconds()))
        resp.raise_for_status()
        if not isinstance(data, dict) or not data.get('succeeded'):
            return None
        rate_limit_guard.mark_success()

        rd = data.get('resp_data', {}) or {}
        user = rd.get('user', {}) or {}
        wechat = (rd.get('accounts', {}) or {}).get('wechat', {}) or {}

        self_info = {
            "uid": user.get("uid"),
            "name": user.get("name") or wechat.get("name"),
            "avatar_url": user.get("avatar_url") or wechat.get("avatar_url"),
            "location": user.get("location"),
            "user_sid": user.get("user_sid"),
            "grade": user.get("grade"),
        }
        db = get_account_info_db()
        db.upsert_self_info(account_id, self_info, raw_json=data)
        return db.get_self_info(account_id)
    except AccountSelfRateLimited:
        raise
    except Exception as e:
        print(f"⚠️ 抓取账号 {account_id} self 信息失败: {e}")
        return None


def _refresh_self_error(exc: AccountSelfRateLimited) -> HTTPException:
    return HTTPException(
        status_code=429,
        detail=f"平台限流（1059），已登记冷却，请约 {exc.remaining_seconds} 秒后重试",
    )


def _fetch_and_store_account_self_background(account_id: str, cookie: str) -> None:
    """新建账号后的后台预热：风控/网络失败静默降级，不能把异常抛给调度器。"""
    try:
        _fetch_and_store_account_self(account_id, cookie)
    except AccountSelfRateLimited:
        pass


@router.get("/api/accounts/{account_id}/self")
def get_account_self(account_id: str):
    """仅返回数据库中已持久化的账号自我信息；若无则返回 None（请前端调用 refresh 主动刷新）。

    注意：此端点必须保持只读且快速，否则会阻塞 FastAPI 事件循环并拖慢账号管理页切换。
    """
    try:
        db = get_account_info_db()
        info = db.get_self_info(account_id)
        return {"self": info}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to retrieve account info: {str(e)}")


@router.post("/api/accounts/{account_id}/self/refresh")
async def refresh_account_self(account_id: str):
    """强制抓取 /v3/users/self 并更新持久化（在线程池执行，不阻塞事件循环）"""
    try:
        sql_mgr = get_accounts_sql_manager()
        acc = sql_mgr.get_account_by_id(account_id, mask_cookie=False)
        if not acc:
            raise HTTPException(status_code=404, detail="Account does not exist")

        cookie = acc.get("cookie", "")
        if not cookie:
            raise HTTPException(status_code=400, detail="Account has no configured Cookie")

        try:
            info = await asyncio.to_thread(_fetch_and_store_account_self, account_id, cookie)
        except AccountSelfRateLimited as exc:
            raise _refresh_self_error(exc)
        if info is None:
            raise HTTPException(status_code=502, detail="抓取或解析 /v3/users/self 失败")
        return {"self": info}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to refresh account info: {str(e)}")


@router.get("/api/groups/{group_id}/self")
def get_group_account_self(group_id: str):
    """仅返回群组当前使用账号的已持久化自我信息；若无则返回 None。

    注意：此端点只读，不会主动抓取 zsxq API，避免阻塞事件循环。
    """
    try:
        summary = get_account_summary_for_group_auto(group_id)
        account_id = (summary or {}).get('id', 'default')
        db = get_account_info_db()
        info = db.get_self_info(account_id)
        return {"self": info}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取群组账号信息失败: {str(e)}")


@router.post("/api/groups/{group_id}/self/refresh")
async def refresh_group_account_self(group_id: str):
    """强制抓取群组当前使用账号的自我信息并持久化（在线程池执行，不阻塞事件循环）"""
    try:
        # 账号探测与 Cookie 解析都是同步 IO，放到线程池里，避免冻结事件循环
        summary, cookie = await asyncio.to_thread(
            lambda: (get_account_summary_for_group_auto(group_id),
                     get_cookie_for_group(group_id))
        )
        account_id = (summary or {}).get('id', 'default')

        if not cookie:
            raise HTTPException(status_code=400, detail="未找到可用Cookie，请先配置账号或默认Cookie")

        try:
            info = await asyncio.to_thread(_fetch_and_store_account_self, account_id, cookie)
        except AccountSelfRateLimited as exc:
            raise _refresh_self_error(exc)
        if info is None:
            raise HTTPException(status_code=502, detail="抓取或解析 /v3/users/self 失败")
        return {"self": info}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"刷新群组账号信息失败: {str(e)}")
