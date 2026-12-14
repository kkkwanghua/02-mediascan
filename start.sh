#!/bin/bash
# 媒体素材质量检测工具启动脚本（自动优先选择支持 Tk 8.6+ 的 Python 3，兼容内置离线 FFmpeg）

set -e
cd "$(dirname "$0")"

find_modern_python() {
    local candidates=(
        "$HOME/.workbuddy/binaries/python/versions/3.13.12/bin/python3"
        "/opt/homebrew/bin/python3"
        "/usr/local/bin/python3"
        "/Library/Frameworks/Python.framework/Versions/Current/bin/python3"
        "$(command -v python3 2>/dev/null || true)"
        "$(command -v python 2>/dev/null || true)"
    )

    for py in "${candidates[@]}"; do
        if [ -n "$py" ] && [ -x "$py" ]; then
            if "$py" -c 'import tkinter; exit(0 if tkinter.TkVersion >= 8.6 else 1)' >/dev/null 2>&1; then
                echo "$py"
                return 0
            fi
        fi
    done
    return 1
}

PYTHON="$(find_modern_python || true)"
if [ -z "$PYTHON" ]; then
    echo "错误: 未找到支持 Tk 8.6+ 的 Python 3 环境。"
    echo "macOS 系统自带的 /usr/bin/python3 (Tk 8.5) 存在闪退问题，请安装新版 Python 3 (如 python.org 或 Homebrew)。"
    exit 1
fi

echo "使用 Python: $PYTHON"
echo "启动媒体素材质量检测工具（首次运行将自动从 ffmpeg_packages/ 离线解压 FFmpeg）..."
exec "$PYTHON" media_checker_ui.py
