#!/bin/bash
# 媒体素材质量检测工具启动脚本

cd "$(dirname "$0")"

# 检测 Python
if command -v python3 &> /dev/null; then
    PYTHON=python3
elif command -v python &> /dev/null; then
    PYTHON=python
else
    echo "错误: 未找到 Python,请先安装 Python 3"
    exit 1
fi

# 检测 FFmpeg
if ! command -v ffmpeg &> /dev/null; then
    echo "错误: 未找到 FFmpeg"
    echo "安装方法:"
    echo "  macOS: brew install ffmpeg"
    echo "  Ubuntu: sudo apt install ffmpeg"
    exit 1
fi

# 启动图形界面
echo "启动媒体素材质量检测工具..."
$PYTHON media_checker_ui.py
