@echo off
REM =====================================================================
REM  ZsxqCrawler offline build (Windows cmd). 100% local. No network.
REM
REM  Strictly offline: npm --offline + npm_config_offline, pip --no-index,
REM  ELECTRON_SKIP_BINARY_DOWNLOAD, electron-builder electronDist + caches,
REM  npx --no-install, PUBLISH=never, CSC_IDENTITY_AUTO_DISCOVERY=false.
REM
REM  ASCII-only on purpose. Must be saved CRLF (see .gitattributes *.bat).
REM  This script NEVER calls the network. If a required local resource is
REM  missing it fails loudly instead of downloading it.
REM
REM  Usage:
REM    scripts\build-offline.bat [OFFLINE_DIR]
REM  Env toggles:
REM    OFFLINE_DIR        root of local caches   (default %CD%\.offline)
REM    VENV               python venv            (default %CD%\.venv-build)
REM    SKIP_NPM_CI        1=reuse node_modules, 0=offline `npm ci` (def 1)
REM    SKIP_PIP_INSTALL   1=reuse venv, 0=install from local wheels (def 1)
REM    SKIP_NSIS_PATCH    1=do not re-patch NSIS templates       (def 0)
REM    ELECTRON_DIST_DIR  local electron runtime dir             (def OFFLINE\electron-dist)
REM    PY                 python exe (default `python`, fallback `py`)
REM    SKIP_PIP_INSTALL=0 uses OFFLINE_DIR\wheels + --no-index + --no-build-isolation
REM
REM  Required local resources (must already exist; see printed warnings):
REM    node (>=22.12.0), npm, npx
REM    python 3.9+,  pip,  hatchling + project deps (in venv or wheelhouse)
REM    frontend\package-lock.json + populated npm cache  OR  SKIP_NPM_CI=1
REM    root package-lock.json      + populated npm cache  OR  SKIP_NPM_CI=1
REM    node_modules\app-builder-lib\templates\nsis\include  (for patch-nsis)
REM    %ELECTRON_DIST_DIR%\electron.exe (+ resources + locales + *.dll), or a
REM      local electron-v*-win32-x64.zip in %LOCALAPPDATA%\electron\Cache that
REM      scripts\prepare-electron-dist.ps1 extracts automatically
REM    electron-builder cache: nsis, nsis-3.0.4.1, nsis-resources-3.4.1,
REM                            winCodeSign, 7zip, downloads
REM    OFFLINE_DIR\wheels pip wheelhouse (only if SKIP_PIP_INSTALL=0)
REM    backend\zsxq-backend.spec
REM    frontend\out\ ; backend\dist\ ; assets\... produced by this script
REM
REM  Offline ffmpeg (optional, video download): set
REM    ZSXQ_FFMPEG_PATH=<local ffmpeg.exe>  ZSXQ_FFMPEG_LICENSE_PATH=<license>
REM    ZSXQ_REQUIRE_FFMPEG=1  (fail if not vendored)  OR  ZSXQ_VENDOR_FFMPEG=1
REM  (scripts\prepare-ffmpeg.js fetches NOTHING; it stages a local binary.)
REM =====================================================================

setlocal EnableExtensions
chcp 936 >nul

cd /d "%~dp0.."

REM ---------- paths ----------
if not "%~1"=="" set "OFFLINE_DIR=%~1"
if not defined OFFLINE_DIR set "OFFLINE_DIR=%CD%\.offline"
set "OFFLINE_DIR=%OFFLINE_DIR:"=%"
if not defined VENV set "VENV=%CD%\.venv-build"
if not defined ELECTRON_DIST_DIR set "ELECTRON_DIST_DIR=%OFFLINE_DIR%\electron-dist"
if not defined SKIP_NPM_CI set "SKIP_NPM_CI=1"
if not defined SKIP_PIP_INSTALL set "SKIP_PIP_INSTALL=1"
if not defined SKIP_NSIS_PATCH set "SKIP_NSIS_PATCH=0"

REM ---------- hard-disable ALL network ----------
set "npm_config_offline=true"
set "npm_config_prefer_offline=true"
set "npm_config_audit=false"
set "npm_config_fund=false"
set "npm_config_update_notifier=false"
set "npm_config_progress=false"
set "npm_config_strict_ssl=true"
if not defined npm_config_cache set "npm_config_cache=%LOCALAPPDATA%\npm-cache"
set "ELECTRON_SKIP_BINARY_DOWNLOAD=1"
if not defined ELECTRON_CACHE set "ELECTRON_CACHE=%LOCALAPPDATA%\electron\Cache"
if not defined ELECTRON_BUILDER_CACHE set "ELECTRON_BUILDER_CACHE=%LOCALAPPDATA%\electron-builder\Cache"
set "CSC_IDENTITY_AUTO_DISCOVERY=false"
set "WIN_CSC_LINK="
set "WIN_CSC_KEY_PASSWORD="
set "PUBLISH=never"
set "ELECTRON_PUBLISH=never"
set "PIP_NO_INDEX=1"
set "PIP_DISABLE_PIP_VERSION_CHECK=1"
set "PIP_FIND_LINKS=%OFFLINE_DIR%\wheels"
set "PIP_NO_BUILD_ISOLATION=1"
set "NEXT_PUBLIC_PACKAGED=true"

REM no proxies for offline builds
set "HTTP_PROXY="
set "HTTPS_PROXY="
set "http_proxy="
set "https_proxy="
set "ELECTRON_GET_USE_PROXY=0"
set "NO_PROXY=*"

REM ---------- python ----------
if not defined PY set "PY=python"
where %PY% >nul 2>nul
if errorlevel 1 set "PY=py"

goto :main

REM ---------- helpers ----------
:need
if not exist "%~1" (
    echo [WARN] missing local resource: %~1
    echo        %~2
)
exit /b 0

:die
echo.
echo [ERROR] %~1
endlocal
exit /b 1

REM Fail fast when a packaged exe is locked by a running app. Without this,
REM electron-builder dies later with an opaque EPERM/EBUSY while overwriting
REM dist\win-unpacked, which is the most common "packaging failed" cause.
:check_locked
if not exist "%~1" exit /b 0
powershell -NoProfile -Command "try { $f=[System.IO.File]::Open('%~f1',[System.IO.FileMode]::Open,[System.IO.FileAccess]::ReadWrite,[System.IO.FileShare]::None); $f.Close(); exit 0 } catch { exit 1 }" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] file is locked by a running process: %~1
    echo         Close the installed app / dist\win-unpacked processes, then retry.
    exit /b 1
)
exit /b 0

REM Remove the previous unpacked output before electron-builder runs. A fresh
REM 250MB exe is often scanned by antivirus / Everything / SearchIndexer, so the
REM delete can fail for tens of seconds. electron-builder does not retry: it
REM aborts with "EBUSY: resource busy or locked, rmdir ...". Retry here instead.
:clean_unpacked
set "UNPACKED=dist\win-unpacked"
set "CLEAN_TRIES=0"
:clean_unpacked_loop
if not exist "%UNPACKED%" exit /b 0
rmdir /s /q "%UNPACKED%" 2>nul
if not exist "%UNPACKED%" exit /b 0
set /a CLEAN_TRIES+=1
if %CLEAN_TRIES% geq 6 (
    echo [ERROR] cannot remove %UNPACKED%: still locked after 6 attempts ^(~60s^).
    echo         Likely a running app, antivirus scan, Everything/SearchIndexer,
    echo         or an Explorer window inside dist\win-unpacked.
    echo         Close them, or add this project folder to the AV exclusions.
    exit /b 1
)
echo [WARN] %UNPACKED% is locked, retrying in 10s ^(%CLEAN_TRIES%/6^)...
ping -n 11 127.0.0.1 >nul
goto :clean_unpacked_loop

:main

echo.
echo === Offline build (no network) ===
echo OFFLINE_DIR     = %OFFLINE_DIR%
echo VENV            = %VENV%
echo npm cache       = %npm_config_cache%
echo ELECTRON_DIST   = %ELECTRON_DIST_DIR%
echo electron cache  = %ELECTRON_CACHE%
echo e-builder cache = %ELECTRON_BUILDER_CACHE%
echo pip wheelhouse  = %PIP_FIND_LINKS%
echo SKIP_NPM_CI=%SKIP_NPM_CI%  SKIP_PIP_INSTALL=%SKIP_PIP_INSTALL%
echo.

REM ---------- preflight (warn, do not download) ----------
call :need "frontend\package-lock.json" "frontend lockfile"
call :need "package-lock.json" "root lockfile"
call :need "frontend\package.json" "frontend package.json"
call :need "package.json" "root package.json"
call :need "backend\zsxq-backend.spec" "PyInstaller spec"
call :need "%ELECTRON_DIST_DIR%\electron.exe" "local Electron runtime (electron.exe + resources + locales + dll)"
call :need "%ELECTRON_BUILDER_CACHE%" "electron-builder cache (nsis, winCodeSign, 7zip, downloads)"
call :need "%npm_config_cache%" "npm cache for --offline npm ci"
call :need "node_modules\app-builder-lib\templates\nsis\include" "app-builder-lib NSIS templates"
call :need "%PIP_FIND_LINKS%" "pip wheelhouse (only needed if SKIP_PIP_INSTALL=0)"
call :need "%VENV%\Scripts\python.exe" "pre-seeded venv .venv-build (or set SKIP_PIP_INSTALL=0 with wheelhouse)"
call :need "assets\icon.ico" "app icon"
call :need "docs\THIRD_PARTY_NOTICES.md" "third-party notices"
call :need "LICENSE" "LICENSE"
call :need "docs\COMMERCIAL_LICENSE.md" "commercial license"
call :need "zsxq_mcp.py" "zsxq_mcp.py"
call :need "mcp.svg" "mcp.svg"

REM node version sanity (no network)
node --version || goto :die_node
goto :node_ok
:die_node
echo [ERROR] node not found or failed. Node ^>=22.12.0 required (see package.json engines).
endlocal
exit /b 1
:node_ok

REM =============================================================
REM  [1/4] backend  (offline pip from local wheelhouse)
REM =============================================================
echo.
echo [1/4] Build backend (offline)

if exist "%VENV%\Scripts\python.exe" goto :venv_ok
echo Creating venv %VENV% ...
"%PY%" -m venv "%VENV%"
if errorlevel 1 goto :error
:venv_ok
set "PY=%VENV%\Scripts\python.exe"

if "%SKIP_PIP_INSTALL%"=="1" goto :skip_pip
echo offline pip install from %PIP_FIND_LINKS% ...
"%PY%" -m pip install --no-index --find-links "%PIP_FIND_LINKS%" --no-build-isolation hatchling
if errorlevel 1 goto :error
"%PY%" -m pip install --no-index --find-links "%PIP_FIND_LINKS%" --no-build-isolation pyinstaller pytest pytest-asyncio ruff
if errorlevel 1 goto :error
"%PY%" -m pip install --no-index --find-links "%PIP_FIND_LINKS%" --no-build-isolation -e .
if errorlevel 1 goto :error
goto :pip_done
:skip_pip
echo SKIP_PIP_INSTALL=1, reusing existing %VENV%
:pip_done

echo backend tests...
"%PY%" -m pytest tests -q
if errorlevel 1 goto :error

echo Ruff...
"%PY%" -m ruff check .
if errorlevel 1 goto :error

echo PyInstaller...
"%PY%" -m PyInstaller --clean --noconfirm --distpath backend\dist --workpath build\backend backend\zsxq-backend.spec
if errorlevel 1 goto :error

echo === backend done: backend\dist\zsxq-backend.exe ===

REM =============================================================
REM  [2/4] frontend  (offline npm ci + build)
REM =============================================================
echo.
echo [2/4] Build frontend (offline)

pushd frontend

if "%SKIP_NPM_CI%"=="1" goto :frontend_skip_ci
echo npm ci --offline in frontend ...
call npm.cmd ci --offline
if errorlevel 1 goto :frontend_error
goto :frontend_ci_done
:frontend_skip_ci
echo SKIP_NPM_CI=1, reusing frontend\node_modules
:frontend_ci_done

echo typecheck...
call npm.cmd run typecheck
if errorlevel 1 goto :frontend_error

echo frontend tests...
call npm.cmd test
if errorlevel 1 goto :frontend_error

echo ESLint...
call npm.cmd run lint
if errorlevel 1 goto :frontend_error

echo Next.js static export...
call npm.cmd run build
if errorlevel 1 goto :frontend_error

popd
echo === frontend done: frontend\out\ ===
goto :after_frontend

:frontend_error
popd
goto :error

:after_frontend

REM =============================================================
REM  [3/4] Electron deps  (offline npm ci)
REM =============================================================
echo.
echo [3/4] Install Electron deps (offline)

if "%SKIP_NPM_CI%"=="1" goto :root_skip_ci
echo npm ci --offline in root ...
call npm.cmd ci --offline
if errorlevel 1 goto :error
goto :root_ci_done
:root_skip_ci
echo SKIP_NPM_CI=1, reusing root node_modules
:root_ci_done

REM =============================================================
REM  [4/4] Package Electron  (offline electron-builder)
REM =============================================================
echo.
echo [4/4] Package Electron (offline)

REM Refuse to start packaging when a previous app/backend is still running from
REM dist\win-unpacked: Windows locks the exe and electron-builder cannot replace it.
call :check_locked "dist\win-unpacked\electron.exe"
if errorlevel 1 goto :error
call :check_locked "dist\win-unpacked\resources\backend\zsxq-backend.exe"
if errorlevel 1 goto :error

REM Remove stale unpacked output first, retrying while antivirus / indexers
REM release their scan handles. electron-builder aborts on EBUSY otherwise.
call :clean_unpacked
if errorlevel 1 goto :error

call npm.cmd run verify
if errorlevel 1 goto :error

call npm.cmd run release:check -- --platform win --arch x64
if errorlevel 1 goto :error

REM optional local ffmpeg (no download; see prepare-ffmpeg.js)
node scripts\prepare-ffmpeg.js
if errorlevel 1 goto :error

if "%SKIP_NSIS_PATCH%"=="0" (
    node scripts\patch-nsis.js
    if errorlevel 1 goto :error
    node scripts\patch-nsis.js --check
    if errorlevel 1 goto :error
)

REM electron-builder must never touch the network here. Without electronDist it
REM validates its download cache over HTTP (SHASUMS256.txt) and, on an offline
REM machine, blocks for the full 600s request timeout before failing. Stage the
REM runtime from an already-downloaded zip instead, and fail fast if that is
REM impossible (see AGENTS.md 1.5.1).
if exist "%ELECTRON_DIST_DIR%\electron.exe" goto :eb_with_dist
echo electronDist missing; staging from the local Electron cache (no network)
call powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\prepare-electron-dist.ps1" -Destination "%ELECTRON_DIST_DIR%"
if errorlevel 1 goto :electron_dist_missing
:eb_with_dist
echo electron-builder offline electronDist=%ELECTRON_DIST_DIR% ...
call npx.cmd --no-install electron-builder --win --x64 ^
    --config.electronDist="%ELECTRON_DIST_DIR%" ^
    --config.npmRebuild=false ^
    --publish=never
if errorlevel 1 goto :error
goto :eb_done

:electron_dist_missing
echo.
echo [ERROR] Local Electron runtime is not staged: %ELECTRON_DIST_DIR%
echo         Run scripts\prepare-offline-cache.bat on a networked machine first,
echo         or set ELECTRON_DIST_DIR to an extracted electron-v*-win32-x64 runtime.
goto :error

:eb_done

echo.
echo === Offline build complete ===
echo Output: dist\
echo   dist\ZsxqCrawler-Setup-*.exe
echo   dist\ZsxqCrawler-*-portable.exe
echo   dist\win-unpacked\
endlocal
exit /b 0

:error
echo.
echo [ERROR] offline build failed. Nothing was downloaded. See log above.
endlocal
exit /b 1
