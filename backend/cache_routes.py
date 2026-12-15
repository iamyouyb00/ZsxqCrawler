# -*- coding: utf-8 -*-
"""图片缓存维护路由（从 `backend/main.py` 拆分出的第四个 APIRouter 域）。

只管「文件缓存」的统计与清理，不涉及数据库 BLOB：真正的入库状态看
`images.image_data`（见 AGENTS.md 1.1）。这里清掉的缓存只影响浏览加速，
不影响「已入库」判定——UI 上必须保持这个区分，否则用户会以为清缓存等于删图。
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from .image_cache_manager import get_image_cache_manager

router = APIRouter(prefix="/api/cache", tags=["cache"])


@router.get("/images/info/{group_id}")
def get_image_cache_info(group_id: str):
    """获取指定群组的图片缓存统计信息"""
    try:
        cache_manager = get_image_cache_manager(group_id)
        return cache_manager.get_cache_info()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取缓存信息失败: {str(e)}")


@router.delete("/images/{group_id}")
def clear_image_cache(group_id: str):
    """清空指定群组的图片缓存"""
    try:
        cache_manager = get_image_cache_manager(group_id)
        success, message = cache_manager.clear_cache()

        if success:
            return {"success": True, "message": message}
        else:
            raise HTTPException(status_code=500, detail=message)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"清空缓存失败: {str(e)}")