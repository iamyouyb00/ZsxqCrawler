@echo off
chcp 936 >nul
setlocal
REM 本文件必须保存为 GBK(CP936) 编码；UTF-8 会导致 cmd 解析中文行时错位
REM 切换到项目根目录，保证从任意目录启动都能正确解析相对路径
cd /d "%~dp0.."
REM 前端静态导出脚本 (Windows)

echo === 开始构建前端 ===

cd frontend
if errorlevel 1 goto :error

if not exist node_modules (
    echo 安装前端依赖...
    call npm install
    if errorlevel 1 goto :error
)

echo 执行 Next.js 静态导出...
set NEXT_PUBLIC_PACKAGED=true
call npm run build
if errorlevel 1 goto :error
cd ..

echo === 前端构建完成 ===
echo 输出目录: frontend/out/
exit /b 0

:error
echo [错误] 前端构建失败
exit /b 1
