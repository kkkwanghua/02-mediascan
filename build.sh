#!/bin/bash
# 媒体素材检测工具统一打包脚本
# 优先使用 PyInstaller；若未安装则自动回退到纯标准库 standalone .app 打包器

set -e
cd "$(dirname "$0")"

PYTHON="${PYTHON_BIN:-python3}"
if [ -x "$HOME/.workbuddy/binaries/python/versions/3.13.12/bin/python3" ] && [ -z "${PYTHON_BIN:-}" ]; then
    PYTHON="$HOME/.workbuddy/binaries/python/versions/3.13.12/bin/python3"
fi

VERSION=$("$PYTHON" -c 'from version import VERSION; print(VERSION)')

echo "=========================================="
echo "媒体素材检测工具 v${VERSION} 打包脚本"
echo "=========================================="

echo "[1/3] 清理旧的构建文件..."
rm -rf build dist

if "$PYTHON" -c "import PyInstaller" >/dev/null 2>&1; then
    echo "[2/3] 检测到 PyInstaller，使用 spec 打包..."
    "$PYTHON" -m PyInstaller --clean "媒体素材检测工具.spec"
else
    echo "[2/3] 未安装 PyInstaller，使用内置纯标准库 standalone 打包器..."
    "$PYTHON" scripts/build_standalone.py
fi

if [ -d "dist/媒体素材检测工具_v${VERSION}.app" ]; then
    echo "[3/3] 打包成功!"
    echo "应用位置: dist/媒体素材检测工具_v${VERSION}.app"
    ls -lh dist/
else
    echo "[3/3] 打包失败，请检查错误信息"
    exit 1
fi
