# -*- coding: utf-8 -*-
"""MCP 接入域路由（从 `backend/main.py` 拆分出的第三个 APIRouter 域）。

包含：MCP 图标静态资源、MCP 接入提示词生成。两者只依赖 `packaged_path`
与标准库，不碰任务状态与数据库连接，所以整块搬走。
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
from typing import List, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from .packaged_path import get_data_dir, get_output_dir, get_project_root

router = APIRouter(prefix="/api", tags=["mcp"])

project_root = get_project_root()
data_dir = get_data_dir()


def find_default_mcp_database_path() -> Optional[str]:
    """为 MCP 选择默认项目输出数据库，不再默认读取项目根目录 zsxq.db。"""
    topics_candidates: List[str] = []
    all_output_candidates: List[str] = []
    output_dir = get_output_dir()
    databases_dir = os.path.join(output_dir, "databases")
    if os.path.isdir(databases_dir):
        for dirpath, _, filenames in os.walk(databases_dir):
            for filename in filenames:
                lower_name = filename.lower()
                full_path = os.path.join(dirpath, filename)
                if (
                    lower_name.endswith(".db")
                    and (
                        lower_name.startswith("zsxq_topics_")
                        or lower_name.startswith("zsxq_files_")
                        or lower_name.startswith("zsxq_columns_")
                    )
                ):
                    all_output_candidates.append(full_path)
                if lower_name.startswith("zsxq_topics_") and lower_name.endswith(".db"):
                    topics_candidates.append(full_path)

    if topics_candidates:
        topics_candidates.sort(key=lambda path: os.path.getmtime(path), reverse=True)
        for candidate in topics_candidates:
            try:
                with sqlite3.connect(candidate) as conn:
                    count = conn.execute("SELECT COUNT(*) FROM topics").fetchone()[0]
                if count > 0:
                    return candidate
            except Exception:
                continue

    if all_output_candidates:
        all_output_candidates.sort(key=lambda path: os.path.getmtime(path), reverse=True)
        return all_output_candidates[0]

    return None


def build_mcp_install_prompt(script_path: str, database_path: Optional[str], python_command: str,
                             data_dir_path: Optional[str] = None) -> str:
    """生成可复制给 AI 的 MCP 配置提示词。"""
    args = [script_path]
    if data_dir_path:
        args.extend(["--data-dir", data_dir_path])
    toml_args = ",\n  ".join(json.dumps(item, ensure_ascii=False) for item in args)
    json_config = json.dumps(
        {
            "mcpServers": {
                "zsxq-data": {
                    "command": python_command,
                    "args": args,
                }
            }
        },
        ensure_ascii=False,
        indent=2,
    )
    db_note = (
        f"- 已发现项目输出数据库示例：{database_path}（配置时通常不需要写入 --db，脚本会自动从数据目录的 output/databases 发现全部群组）"
        if database_path
        else "- 当前未发现项目输出数据库；请先确认数据目录的 output/databases 下存在 zsxq_topics_*.db、zsxq_files_*.db 或 zsxq_columns_*.db。"
    )
    data_note = f"- 数据目录：{data_dir_path}" if data_dir_path else "- 数据目录：脚本所在项目目录"

    return f"""你是我的本地开发助手。请帮我配置并启用一个独立的知识星球数据库 MCP。

已知文件路径：
- MCP 脚本：{script_path}
{data_note}
{db_note}
- 推荐 Python 命令：{python_command}

目标：
把 zsxq_mcp.py 配置为本地 stdio MCP 服务，服务名统一使用 zsxq-data，让当前 AI 客户端可以通过 MCP 只读分析知识星球 SQLite 数据库。默认不要绑定项目根目录 zsxq.db，也不要固定某一个群组库；让脚本自动从数据目录的 output/databases 发现全部群组。

请按以下步骤执行：

1. 检查 MCP 脚本是否存在：{script_path}
2. 检查 Python 是否可用。优先使用上面的推荐 Python 命令；如果不可用，再尝试 python 或 python3。
3. 找到当前 AI 客户端的 MCP 配置文件，例如：
   - Codex: 用户主目录下的 .codex/config.toml
   - Claude Desktop: claude_desktop_config.json
   - Cursor / Windsurf / 其他客户端：按当前客户端 MCP 配置规则处理
4. 新增或更新名为 zsxq-data 的 MCP 服务；如果已存在，请更新原配置，不要重复添加。

如果客户端使用 TOML 配置，配置应等价于：

[mcp_servers.zsxq-data]
type = "stdio"
command = {json.dumps(python_command, ensure_ascii=False)}
args = [
  {toml_args}
]

如果客户端使用 JSON 配置，配置应等价于：

{json_config}

5. 保存配置后，检查配置语法是否有效，不要破坏已有 MCP 服务。
6. 提醒我重启或重新加载 AI 客户端，让 zsxq-data MCP 生效。
7. 重启后，请优先调用 zsxq-data 的 list_groups、list_databases、group_database_stats、compare_project_schema、database_stats 验证连接。

使用规则：
- 默认只读分析。
- 多群组分析优先使用 list_groups、group_database_stats、search_topics_all_groups、get_topic_detail_any_group。
- 单库分析再使用 list_databases、compare_project_schema、schema_summary、database_stats、search_topics、get_topic_detail。
- 只有必要时才使用 query_sql。
- query_sql 只能执行 SELECT、WITH、EXPLAIN、安全 PRAGMA。
- 禁止 INSERT、UPDATE、DELETE、DROP、ALTER、CREATE 等写入或结构变更操作。

如果 MCP 工具没有出现，请不要编造结果，请排查脚本路径、数据库路径、Python 命令、配置语法和客户端重启状态。"""


@router.get("/assets/mcp.svg")
def get_mcp_icon():
    """读取项目根目录下的 MCP 图标。"""
    icon_path = os.path.join(project_root, "mcp.svg")
    if not os.path.isfile(icon_path):
        raise HTTPException(status_code=404, detail="MCP icon not found")
    return FileResponse(icon_path, media_type="image/svg+xml")


@router.get("/mcp/prompt")
def get_mcp_prompt():
    """生成用于接入 MCP 的复制提示词。"""
    script_path = os.path.join(project_root, "zsxq_mcp.py")
    database_path = find_default_mcp_database_path()
    # 打包后 sys.executable 是后端 exe，不能作为 Python 解释器启动 MCP 脚本
    if getattr(sys, "frozen", False):
        python_command = shutil.which("python") or shutil.which("python3") or "python"
    else:
        python_command = sys.executable or "python"
    return {
        "project_root": project_root,
        "script_path": script_path,
        "database_path": database_path,
        "data_dir": data_dir,
        "python_command": python_command,
        "prompt": build_mcp_install_prompt(script_path, database_path, python_command, data_dir),
    }