"""项目根目录后端启动入口。

实际 FastAPI 应用位于 backend.main；保留该文件用于兼容 `uv run main.py`。
打包为桌面应用时，由 Electron 主进程调用此入口。
"""


import sys
import os
import socket

import uvicorn


def _configure_stdio() -> None:
    """打包/隐藏控制台环境下强制 UTF-8 输出。

    Windows 隐藏控制台默认代码页可能是 GBK，后端启动阶段打印 emoji 会触发
    UnicodeEncodeError 并导致进程直接退出。errors="replace" 保证日志输出
    永远不会成为致命错误。
    """
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


_configure_stdio()


def _is_port_available(port: int, host: str = "127.0.0.1") -> bool:
    """检测端口是否可用"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(1)
            s.bind((host, port))
            return True
    except OSError:
        return False


def _find_available_port(start_port: int, max_attempts: int = 100) -> int:
    """从 start_port 开始查找可用端口"""
    for offset in range(max_attempts):
        candidate = start_port + offset
        if _is_port_available(candidate):
            return candidate
    return start_port


def main() -> None:
    """启动 FastAPI 后端服务。"""
    # 添加项目根目录到 Python 路径
    project_root = os.path.abspath(os.path.dirname(__file__))
    if project_root not in sys.path:
        sys.path.insert(0, project_root)

    from backend.main import app
    from backend.logger_config import ensure_configured, log_info

    ensure_configured()

    # 解析命令行参数
    port = 8208
    host = "127.0.0.1"  # 默认仅监听本地，更安全
    port_explicit = False
    if len(sys.argv) > 2 and sys.argv[1] == "--port":
        try:
            port = int(sys.argv[2])
            port_explicit = True
        except ValueError:
            port = 8208
    if len(sys.argv) > 4 and sys.argv[3] == "--host":
        host = sys.argv[4]

    # 未显式指定端口时，如被占用则自动查找可用端口。
    # 显式指定端口时必须严格使用（Electron 已探测并等待该端口），否则会导致前后端端口不一致。
    if not port_explicit and not _is_port_available(port, host):
        old_port = port
        port = _find_available_port(port)
        if port != old_port:
            print(f"端口 {old_port} 已占用，自动切换到端口 {port}")

    log_info(f"启动后端服务: host={host}, port={port}")
    config = uvicorn.Config(app, host=host, port=port, log_config=None, access_log=True)
    server = uvicorn.Server(config)
    app.state.uvicorn_server = server
    server.run()


if __name__ == "__main__":
    main()
