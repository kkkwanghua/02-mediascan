# 安装指南

当前版本: `1.5.0`

## 离线安装模型

本工具内置静态编译 FFmpeg 离线安装包，无需网络、无需 Homebrew、无需管理员权限：

- 离线安装包位于项目目录 `ffmpeg_packages/`
- 首次启动若未检测到可用的 `ffmpeg` 和 `ffprobe`，程序会自动流式解压到用户可写缓存目录：
  - **macOS**: `~/Library/Caches/MediaScan/ffmpeg/`
  - **Windows**: `%LOCALAPPDATA%\MediaScan\Cache\ffmpeg\`
  - **Linux**: `~/.cache/mediascan/ffmpeg/`
- 即使打包为只读 macOS `.app` 应用，也能正常完成首次离线解压与运行

## 启动方式

```bash
./start.sh
```

或直接使用带 Tk 8.6+ 的 Python 3 启动：

```bash
python3 media_checker_ui.py
```

> 提示：macOS 系统自带的 `/usr/bin/python3`（Tk 8.5）在启动图形界面时会发生崩溃，推荐使用 `./start.sh` 自动选择兼容的 Python 3 环境。

## 失败排查

如果启动提示依赖安装失败，请检查：

1. `ffmpeg_packages/` 中是否存在 `.zip` / `.tar.gz` / `.tar.xz` / `.7z` 安装包
2. 压缩包内是否包含 `ffmpeg` 和 `ffprobe` 两个可执行文件
3. 可通过菜单栏「工具 -> 检查 FFmpeg 状态」查看实际解析路径，或点击「工具 -> 安装/更新 FFmpeg」手动重新解压
