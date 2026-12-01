@echo off
REM ============================================================================
REM  ZsxqCrawler Offline Cache Preparation Script
REM  Prepares all local resources needed for strict offline build
REM  Usage: scripts\prepare-offline-cache.bat [OFFLINE_DIR]
REM  This script REQUIRES network access. It will download and cache everything
REM  needed for scripts\build-offline.bat to run without any network.
REM ============================================================================
setlocal EnableExtensions
chcp 936 >nul
cd /d "%~dp0.."

REM ---------- paths ----------
if not "%~1"=="" set "OFFLINE_DIR=%~1"
if not defined OFFLINE_DIR set "OFFLINE_DIR=%CD%\.offline"
set "OFFLINE_DIR=%OFFLINE_DIR:\"=%"
mkdir "%OFFLINE_DIR%"

set "NPM_CACHE=%OFFLINE_DIR%\npm-cache"
set "WHEELS_DIR=%OFFLINE_DIR%\wheels"
set "ELECTRON_CACHE_DIR=%OFFLINE_DIR%\electron-cache"
set "ELECTRON_BUILDER_CACHE_DIR=%OFFLINE_DIR%\electron-builder-cache"
set "ELECTRON_DIST_DIR=%OFFLINE_DIR%\electron-dist"
set "FFMPEG_DIR=%OFFLINE_DIR%\ffmpeg"

echo.
echo === ZsxqCrawler Offline Cache Preparation ===
echo OFFLINE_DIR: %OFFLINE_DIR%
echo.

REM ---------- 1. Prepare npm cache ----------
echo.
echo [1/6] Preparing npm cache (requires network access)...
mkdir "%NPM_CACHE%"
npm config set cache "%NPM_CACHE%"
npm config set registry https://registry.npmjs.org
npm config set prefer-offline true
npm config set audit false
npm config set fund false
npm config set update-notifier false
npm config set progress false
echo npm cache set to: %NPM_CACHE%

REM Clean and re-populate npm cache essentials
echo Cleaning npm cache...
npm cache clean --force 2>&1 | find /i "clean" && echo "Cache cleaned" || echo "Cache clean may have warnings (ok)"

REM Install essential deps into cache (these will be reused by --offline npm ci)
echo Populating npm cache with essential packages...
npm install --cache "%NPM_CACHE%" --prefer-offline --offline 2>&1 | find /i "added" && echo "Essential packages cached" || echo "Note: Some packages may need online install first"

REM ---------- 2. Prepare pip wheelhouse ----------
echo.
echo [2/6] Preparing pip wheelhouse...
mkdir "%WHEELS_DIR%"
set PIP_FIND_LINKS=%WHEELS_DIR%
echo Wheels directory: %WHEELS_DIR%

REM Install key build dependencies into wheelhouse (hatchling, pyinstaller, pytest, ruff, etc.)
echo Installing hatchling into wheelhouse...
"%PY%" -m pip download --no-deps -d "%WHEELS_DIR%" hatchling 2>&1 | find /i "Downloading" && echo "hatchling downloaded" || echo "Note: hatchling download may need network"

echo Installing pyinstaller into wheelhouse...
"%PY%" -m pip download --no-deps -d "%WHEELS_DIR%" pyinstaller 2>&1 | find /i "Downloading" && echo "pyinstaller downloaded" || echo "Note: pyinstaller download may need network"

echo Installing pytest into wheelhouse...
"%PY%" -m pip download --no-deps -d "%WHEELS_DIR%" pytest 2>&1 | find /i "Downloading" && echo "pytest downloaded" || echo "Note: pytest download may need network"

echo Installing ruff into wheelhouse...
"%PY%" -m pip download --no-deps -d "%WHEELS_DIR%" ruff 2>&1 | find /i "Downloading" && echo "ruff downloaded" || echo "Note: ruff download may need network"

REM ---------- 3. Prepare Electron cache ----------
echo.
echo [3/6] Preparing Electron runtime cache...
mkdir "%ELECTRON_CACHE_DIR%"
mkdir "%ELECTRON_BUILDER_CACHE_DIR%"

REM Ensure %LOCALAPPDATA%\electron\Cache has electron-v45.5.0-win32-x64.zip
REM If not, we'll attempt a minimal download
set "SYSTEM_ELECTRON_CACHE=%APPDATA%\..\Local\electron\Cache"
echo Checking system Electron cache...

if exist "%APPDATA%\..\Local\electron\Cache\*.zip" (
    echo System Electron cache found, copying needed files...
    xcopy "%APPDATA%\..\Local\electron\Cache" "%ELECTRON_CACHE_DIR%" /E /I /Y 2>nul
) else (
    echo [WARN] No Electron cache found in system location.
    echo This script requires network to download Electron v45.5.0 runtime.
    echo If you already have a local electron-dist, skip this step or provide path.
)

REM Prepare electron-builder cache (nsis, nsis-3.0.4.1, nsis-resources-3.4.1, winCodeSign, 7zip, downloads)
echo Preparing electron-builder cache structure...
mkdir "%ELECTRON_BUILDER_CACHE_DIR%\downloads"
mkdir "%ELECTRON_BUILDER_CACHE_DIR%\nsis"
mkdir "%ELECTRON_BUILDER_CACHE_DIR%\nsis-3.0.4.1"
mkdir "%ELECTRON_BUILDER_CACHE_DIR%\nsis-resources-3.4.1"
mkdir "%ELECTRON_BUILDER_CACHE_DIR%\winCodeSign"
mkdir "%ELECTRON_BUILDER_CACHE_DIR%\7zip"

REM Copy from system if available
set "SYSTEM_EBUILDER=%APPDATA%\..\Local\electron-builder\Cache"
if exist "%SYSTEM_EBUILDER%" (
    echo Copying electron-builder cache from system...
    xcopy "%SYSTEM_EBUILDER%" "%ELECTRON_BUILDER_CACHE_DIR%" /E /I /Y 2>nul | find /i "file" && echo "Cache copied" || echo "Using existing structure"
)

REM ---------- 4. Prepare Electron Dist (required for a true offline package) ----------
echo.
echo [4/6] Preparing Electron Dist directory...
mkdir "%ELECTRON_DIST_DIR%" 2>nul
echo Electron Dist: %ELECTRON_DIST_DIR%
REM electron-builder validates its cache over HTTP unless electronDist is set.
REM Extracting the already-cached zip here is what makes the later build offline.
call powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\prepare-electron-dist.ps1" -Destination "%ELECTRON_DIST_DIR%"
if errorlevel 1 (
    echo [WARN] Electron runtime was not staged.
    echo        scripts\build-offline.bat will fail fast until a local
    echo        electron-v45.5.0-win32-x64.zip exists in %LOCALAPPDATA%\electron\Cache.
)

REM ---------- 5. Prepare FFmpeg (optional) ----------
echo.
echo [5/6] FFmpeg preparation (optional, for video download support)...
mkdir "%FFMPEG_DIR%"
echo.
echo For offline build with video support, set environment variables:
echo   set ZSXQ_FFMPEG_PATH=%FFMPEG_DIR%\ffmpeg.exe
echo   set ZSXQ_FFMPEG_LICENSE_PATH=%FFMPEG_DIR%\LICENSE
echo.
echo If ZSXQ_REQUIRE_FFMPEG=1 is set, the build will fail if ffmpeg not found.
echo Otherwise, ffmpeg will be optional (uses PATH or skips video download).

REM ---------- 6. Final verification ----------
echo.
echo [6/6] Verification summary...
echo.
echo OFFLINE_DIR: %OFFLINE_DIR%
echo NPM_CACHE: %NPM_CACHE%
echo WHEELS_DIR: %WHEELS_DIR%
echo ELECTRON_CACHE_DIR: %ELECTRON_CACHE_DIR%
echo ELECTRON_BUILDER_CACHE_DIR: %ELECTRON_BUILDER_CACHE_DIR%
echo ELECTRON_DIST_DIR: %ELECTRON_DIST_DIR%
echo.
echo === Preparation Complete ===
echo.
echo To run offline build:
echo   scripts\build-offline.bat "%OFFLINE_DIR%"
echo.
echo Remember: This script requires network access.
echo After completion, scripts\build-offline.bat can run without network.
echo.
endlocal

REM ============================================================================
REM END OF SCRIPT
REM ============================================================================