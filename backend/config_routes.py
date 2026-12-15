"""配置域路由：`/api/config` 的读取与字段级合并写入。

口径与其它路由域一致：本模块**不 import backend.main**，也不需要 `configure()` 注入——
它用到的能力全部来自独立模块：

- `config_writer`：`config.toml` 就地改字段（保留注释）；
- `secret_store`：Cookie 落盘前 DPAPI 加密，禁止明文；
- `crawler_registry`：`is_configured()` 判定与 `reset_crawler()`（改配置后强制重载）；
- `zsxq_interactive_crawler.load_config()`：读配置（带明文 Cookie 历史迁移）。

测试 patch 目标要打本模块（`backend.config_routes.X`），打 `main` 只会改别名。
"""

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import crawler_registry, secret_store
from .config_writer import (
    get_writable_config_path as _get_writable_config_path,
    read_config_text as _read_config_text,
    upsert_toml_value as _upsert_toml_value,
)
from .crawler_registry import clear_account_detect_cache, is_configured
from .zsxq_interactive_crawler import load_config

router = APIRouter()


# Pydantic模型定义
class ConfigModel(BaseModel):
    cookie: Optional[str] = Field(default=None, description="知识星球Cookie；留空表示不修改")
    group_id: Optional[str] = Field(default=None, description="命令行模式群组ID；留空表示不修改")
    download_dir: Optional[str] = Field(default=None, description="下载目录")
    database_path: Optional[str] = Field(default=None, description="自定义数据库路径；空字符串表示恢复自动管理")

@router.get("/api/config")
def get_config():
    """获取当前配置"""
    try:
        config = load_config() or {}
        auth_config = config.get('auth', {}) or {}
        download_config = config.get('download', {}) or {}
        database_config = config.get('database', {}) or {}
        cookie = str(auth_config.get('cookie') or '')
        group_id = str(auth_config.get('group_id') or '')

        configured = is_configured()

        # Cookie 保持脱敏；其它可编辑字段返回真实值供设置界面回显。
        return {
            "configured": configured,
            "auth": {
                "cookie": "***" if cookie and cookie != "your_cookie_here" else "未配置",
                "group_id": "" if group_id == "your_group_id_here" else group_id,
            },
            "database": {"path": str(database_config.get('path') or '')},
            "download": {"dir": str(download_config.get('dir') or 'downloads')}
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取配置失败: {str(e)}")

@router.post("/api/config")
def update_config(config: ConfigModel):
    """更新配置（字段级合并，避免覆盖未提交的隐藏配置）"""
    try:
        config_path = _get_writable_config_path()
        config_content = _read_config_text(config_path)

        if config.cookie is not None:
            cookie = config.cookie.strip()
            if cookie and cookie not in ("***", "未配置", "your_cookie_here"):
                # 落盘前用 DPAPI 加密：Cookie 等价于账号完全控制权，
                # 不能以明文躺在用户目录里（见 backend/secret_store.py）。
                config_content = _upsert_toml_value(
                    config_content, "auth", "cookie", secret_store.seal(cookie)
                )

        if config.group_id is not None:
            group_id = config.group_id.strip()
            config_content = _upsert_toml_value(config_content, "auth", "group_id", group_id)

        if config.download_dir is not None:
            download_dir = config.download_dir.strip() or "downloads"
            config_content = _upsert_toml_value(config_content, "download", "dir", download_dir)

        if config.database_path is not None:
            database_path = config.database_path.strip()
            config_content = _upsert_toml_value(
                config_content,
                "database",
                "path",
                database_path,
                comment_if_empty=True,
            )

        with open(config_path, 'w', encoding='utf-8') as f:
            f.write(config_content)

        # 重置爬虫实例，强制重新加载配置
        crawler_registry.reset_crawler()
        clear_account_detect_cache()

        return {"message": "配置更新成功", "success": True}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"更新配置失败: {str(e)}")
