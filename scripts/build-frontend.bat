@echo off
setlocal
cd /d "%~dp0.."
REM ASCII-only script; quality gates must pass before Next.js static export.

echo === Build frontend ===
cd frontend
if errorlevel 1 goto :error

REM Always restore the exact lockfile tree; never reuse an unknown node_modules.
call npm.cmd ci
if errorlevel 1 goto :error

echo TypeScript typecheck...
call npm.cmd run typecheck
if errorlevel 1 goto :error

echo Frontend tests...
call npm.cmd test
if errorlevel 1 goto :error

echo ESLint...
call npm.cmd run lint
if errorlevel 1 goto :error

echo Next.js static export...
set NEXT_PUBLIC_PACKAGED=true
call npm.cmd run build
if errorlevel 1 goto :error
cd ..

echo === Frontend build complete: frontend\out\ ===
exit /b 0

:error
echo [ERROR] Frontend build failed.
exit /b 1
