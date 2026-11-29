@echo off
chcp 936 >nul
setlocal
REM 本文件必须保存为 GBK(CP936) 编码；UTF-8 会导致 cmd 解析中文行时错位
REM 切换到项目根目录，保证从任意目录启动都能正确解析相对路径
cd /d "%~dp0.."
REM 后端 PyInstaller 打包脚本 (Windows)

echo === 开始打包后端 ===

REM 创建虚拟环境（如果不存在）
if not exist ".venv-build" (
    echo 创建构建虚拟环境...
    where python >nul 2>nul
    if errorlevel 1 (
        py -m venv .venv-build
    ) else (
        python -m venv .venv-build
    )
    if errorlevel 1 goto :error
)

REM 激活虚拟环境
call .venv-build\Scripts\activate.bat
if errorlevel 1 goto :error

REM 安装依赖
echo 安装依赖...
python -m pip install -q pyinstaller pytest pytest-asyncio ruff
if errorlevel 1 goto :error
python -m pip install -q -e .
if errorlevel 1 goto :error

REM 质量门禁：后端测试与 Ruff 必须通过
echo 执行后端测试...
python -m pytest tests -q
if errorlevel 1 goto :error

echo 执行 Ruff 检查...
python -m ruff check .
if errorlevel 1 goto :error

REM 打包（使用 spec，统一输出到 backend\dist）
echo 执行 PyInstaller 打包...
python -m PyInstaller ^
    --clean ^
    --noconfirm ^
    --distpath backend\dist ^
    --workpath build\backend ^
    backend\zsxq-backend.spec
if errorlevel 1 goto :error

echo === 后端打包完成 ===
echo 输出: backend\dist\zsxq-backend.exe
exit /b 0

:error
echo.
echo [错误] 后端打包失败，请查看上方日志。
exit /b 1
