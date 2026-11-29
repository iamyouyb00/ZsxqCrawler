#!/bin/bash
# 后端 PyInstaller 打包脚本

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
cd "$PROJECT_ROOT"

echo "=== 开始打包后端 ==="

# 创建虚拟环境（如果不存在）
if [ ! -d ".venv-build" ]; then
    echo "创建构建虚拟环境..."
    python -m venv .venv-build
fi

# 激活虚拟环境
source .venv-build/Scripts/activate 2>/dev/null || source .venv-build/bin/activate

# 安装依赖
echo "安装依赖..."
pip install -q pyinstaller
# 直接从 pyproject.toml 安装运行时依赖，避免 grep 把 authors/readme/build-system 误当成依赖
pip install -q -e .

# 后端质量门禁：测试必须先通过，打包失败就不再产出安装包
echo "执行后端测试..."
python -m pytest tests -q

echo "执行 Ruff 检查..."
python -m ruff check .

# 打包（使用 spec，统一输出到 backend/dist）
echo "执行 PyInstaller 打包..."
pyinstaller \
    --clean \
    --noconfirm \
    --distpath backend/dist \
    --workpath build/backend \
    backend/zsxq-backend.spec

echo "=== 后端打包完成 ==="
echo "输出: backend/dist/zsxq-backend.exe（macOS/Linux 为 zsxq-backend）"
