@echo off
REM 后端 PyInstaller 打包脚本 (Windows)

echo === 开始打包后端 ===

REM 创建虚拟环境（如果不存在）
if not exist ".venv-build" (
    echo 创建构建虚拟环境...
    python -m venv .venv-build
)

REM 激活虚拟环境
call .venv-build\Scripts\activate.bat

REM 安装依赖
echo 安装依赖...
pip install -q pyinstaller
pip install -q requests tomli fastapi uvicorn pydantic loguru

REM 打包（使用 spec，统一输出到 backend\dist）
echo 执行 PyInstaller 打包...
pyinstaller ^
    --clean ^
    --noconfirm ^
    --distpath backend\dist ^
    --workpath build\backend ^
    backend\zsxq-backend.spec

echo === 后端打包完成 ===
echo 输出: backend\dist\zsxq-backend.exe
