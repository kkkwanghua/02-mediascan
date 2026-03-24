#!/bin/bash
# 媒体素材检测工具 v1.3.1 打包脚本

VERSION=$(python3 -c 'from version import VERSION; print(VERSION)')

echo "=========================================="
echo "媒体素材检测工具 v${VERSION} 打包脚本"
echo "=========================================="

# 清理旧的构建文件
echo "[1/3] 清理旧的构建文件..."
rm -rf build dist

# 使用 PyInstaller 打包
echo "[2/3] 开始打包..."
python3 -m PyInstaller --clean "媒体素材检测工具.spec"

# 检查打包结果
if [ -d "dist/媒体素材检测工具_v${VERSION}.app" ]; then
    echo "[3/3] 打包成功!"
    echo ""
    echo "=========================================="
    echo "打包完成!"
    echo "应用位置: dist/媒体素材检测工具_v${VERSION}.app"
    echo "=========================================="
    
    # 显示应用信息
    echo ""
    echo "应用信息:"
    ls -lh dist/
else
    echo "[3/3] 打包失败，请检查错误信息"
    exit 1
fi
