#!/bin/bash
# 完整打包脚本：后端 + 前端 + Electron 安装包（当前平台）

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
cd "$PROJECT_ROOT"

echo "========================================"
echo "  ZsxqCrawler 桌面应用完整打包脚本"
echo "========================================"

# 1. 打包后端
echo ""
echo "[1/4] 打包后端..."
bash scripts/build-backend.sh

# 2. 构建前端
echo ""
echo "[2/4] 构建前端..."
bash scripts/build-frontend.sh

# 3. 按锁文件安装 Electron 构建依赖
echo ""
echo "[3/4] 安装 Electron 构建依赖..."
npm ci

# 4. 验证并打包 Electron 应用（按当前平台）
echo ""
echo "[4/4] 验证并打包 Electron 应用..."
npm run verify
npm run release:check
node scripts/prepare-ffmpeg.js

# Windows（含 Git Bash）需要给 NSIS 模板打补丁，并在打包前验证补丁状态
case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*)
        echo "应用并校验 NSIS 补丁..."
        node scripts/patch-nsis.js
        node scripts/patch-nsis.js --check
        ;;
esac
npx --no-install electron-builder

echo ""
echo "========================================"
echo "  打包完成！"
echo "  输出目录: dist/"
echo "  Windows: ZsxqCrawler-Setup-*.exe（安装版）"
echo "           ZsxqCrawler-*-portable.exe（绿色免安装版）"
echo "  macOS:   ZsxqCrawler-*.dmg"
echo "  Linux:   ZsxqCrawler-*.AppImage"
echo "========================================"
