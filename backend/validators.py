#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""请求参数校验的共用实现（群 ID、分页）。

从 backend/main.py 迁出：群 ID 校验几乎每个群相关路由都要用，分页校验在
话题/文件/专栏列表里复用。放在 main 里会让任何拆出去的 router 反向 import main，
违反「新模块不许 import backend.main」的拆分约束。
"""

from typing import Tuple

from fastapi import HTTPException


def validate_group_id(group_id: str) -> str:
    """统一校验群组 ID，避免路径穿越和无效数据库请求。"""
    normalized = str(group_id)
    if not normalized or not normalized.isascii() or not normalized.isdigit():
        raise HTTPException(status_code=400, detail="社群 ID 格式不正确")
    return normalized


def validate_pagination(page: int, per_page: int, max_per_page: int = 200) -> Tuple[int, int]:
    if page < 1 or page > 1_000_000:
        raise HTTPException(status_code=400, detail="页码超出有效范围")
    if per_page < 1 or per_page > max_per_page:
        raise HTTPException(status_code=400, detail=f"每页数量必须在 1 到 {max_per_page} 之间")
    return page, per_page