@echo off
chcp 936 >nul
setlocal
REM 本文件必须保存为 GBK(CP936) 编码；UTF-8 会导致 cmd 解析中文行时错位
REM 切换到项目根目录，保证从任意目录启动都能正确解析相对路径
cd /d "%~dp0.."
REM ZsxqCrawler 桌面应用完整打包脚本 (Windows)

echo ========================================
echo   ZsxqCrawler 桌面应用完整打包脚本 (Windows)
echo ========================================

REM 1. 打包后端
echo.
echo [1/4] 打包后端...
call scripts\build-backend.bat
if errorlevel 1 goto :error

REM 2. 构建前端（含 typecheck/test/lint 门禁）
echo.
echo [2/4] 构建前端...
call scripts\build-frontend.bat
if errorlevel 1 goto :error

REM 3. 安装 Electron 依赖
echo.
echo [3/4] 安装 Electron 依赖...
if "%SKIP_NPM_CI%"=="1" (
  echo SKIP_NPM_CI=1, reusing existing node_modules
) else (
  call npm.cmd ci --prefer-offline
  if errorlevel 1 goto :error
)

REM 4. Verify and package Electron app (NSIS + portable)
echo.
echo [4/4] 打包 Electron 应用...
call npm.cmd run verify
if errorlevel 1 goto :error
call npm.cmd run release:check -- --platform win --arch x64
if errorlevel 1 goto :error
node scripts\prepare-ffmpeg.js
if errorlevel 1 goto :error
node scripts\patch-nsis.js
if errorlevel 1 goto :error
node scripts\patch-nsis.js --check
if errorlevel 1 goto :error
call npx --no-install electron-builder --win --x64 --publish=never
if errorlevel 1 goto :error

echo.
echo ========================================
echo   打包完成！
echo   输出目录: dist\
echo   - ZsxqCrawler-Setup-*.exe       安装版
echo   - ZsxqCrawler-*-portable.exe    绿色免安装版
echo ========================================
exit /b 0

:error
echo.
echo [HINT] No network or npm ci failed? Use scripts\build-offline.bat (100%% offline).
echo [错误] 打包失败，请查看上方日志。
exit /b 1
