#!/bin/bash
# 前端静态导出脚本

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
cd "$PROJECT_ROOT/frontend"

echo "=== 开始构建前端 ==="

# 安装依赖
if [ ! -d "node_modules" ]; then
    echo "安装前端依赖..."
    npm install
fi

# 设置环境变量并构建
echo "执行 Next.js 静态导出..."
NEXT_PUBLIC_PACKAGED=true npm run build

echo "=== 前端构建完成 ==="
echo "输出目录: frontend/out/"
