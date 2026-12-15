# -*- coding: utf-8 -*-
"""授权相关路由（从 backend/main.py 拆分出的第一个 APIRouter 域）。

拆出原因：main.py 有 11k+ 行、125 个路由，任何一处改动都要在巨型文件里跳转。
授权域自包含（只依赖 license_manager，不碰任务/数据库/采集状态），适合先拆。

后续可按同样方式拆出 export / tasks / images / accounts 域；拆分原则见
backend/runtime_state.py 的模块说明。
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .license_manager import (
    activate_license,
    check_feature_access,
    deactivate_license,
    get_license_status,
    get_machine_code,
    license_debug_info,
)

router = APIRouter(prefix="/api/license", tags=["license"])


def require_export_license() -> None:
    """导出类接口的授权闸门。

    试用到期或授权无效时返回 403。是否真的拦截由
    `license_manager.enforcement_enabled()` 决定（打包版开启、源码运行关闭），
    这样开发与自动化测试不受授权状态影响。

    从 main.py 迁入授权域：main 与 export_routes 都从这里拿同一个依赖，
    避免两份实现各自漂移。
    """
    decision = check_feature_access("export")
    if not decision["allowed"]:
        raise HTTPException(status_code=403, detail=decision["reason"])


class LicenseActivateRequest(BaseModel):
    license_key: str = Field(..., min_length=8, description="激活码")


@router.get("/status")
def get_status():
    return get_license_status()


@router.get("/machine-code")
def machine_code():
    return {"machine_code": get_machine_code()}


@router.post("/activate")
def activate(payload: LicenseActivateRequest):
    try:
        return activate_license(payload.license_key)
    except ValueError as exc:
        # LicenseKeyError 继承 ValueError：签名/机器/到期任何一步失败都回 400。
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"激活失败: {exc}") from exc


@router.post("/deactivate")
def deactivate():
    return deactivate_license()


@router.post("/refresh")
def refresh():
    return get_license_status()


@router.get("/debug")
def debug():
    return license_debug_info()
