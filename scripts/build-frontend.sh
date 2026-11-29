#!/bin/bash
# 前端静态导出脚本

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
cd "$PROJECT_ROOT/frontend"

echo "=== 开始构建前端 ==="

# 始终按锁文件恢复依赖，避免复用来源不明的 node_modules
echo "按前端锁文件安装依赖..."
npm ci

# 构建前显式执行质量门禁
echo "执行 TypeScript 类型检查..."
npm run typecheck

echo "执行前端原生测试..."
npm test

echo "执行 ESLint 检查..."
npm run lint

# 设置环境变量并构建
echo "执行 Next.js 静态导出..."
NEXT_PUBLIC_PACKAGED=true npm run build

echo "=== 前端构建完成 ==="
echo "输出目录: frontend/out/"
