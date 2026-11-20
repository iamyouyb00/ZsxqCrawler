@echo off
setlocal
REM 仅生成 Windows 绿色免安装版（portable exe）

echo ========================================
echo   ZsxqCrawler 绿色免安装版打包
echo ========================================

call scripts\build-backend.bat
if errorlevel 1 goto :error

cd frontend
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

if not exist node_modules\electron (
    call npm install electron electron-builder --save-dev
    if errorlevel 1 goto :error
)

echo 生成便携版 exe...
call npx electron-builder --win portable --x64
if errorlevel 1 goto :error

echo.
echo ========================================
echo   打包完成！
echo   输出: dist\ZsxqCrawler-*-portable.exe
echo   数据保存在 portable exe 同级目录（output、config.toml）
echo ========================================
pause
exit /b 0

:error
echo.
echo [错误] 打包失败，请查看上方日志。
pause
exit /b 1
