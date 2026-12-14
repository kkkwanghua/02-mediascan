# FFmpeg 离线安装说明

当前版本: `1.5.0`

本项目内置 `ffmpeg_packages/` 静态压缩包，支持完全离线部署与只读 `.app` 运行：

- 查找优先级：打包内置 `.ffmpeg/` → 脚本目录 `.ffmpeg/` → 用户缓存目录（macOS `~/Library/Caches/MediaScan/ffmpeg/`）→ 系统 `PATH`
- 若缺失 `ffmpeg` 或 `ffprobe`，GUI 首次启动时会自动从 `ffmpeg_packages/` 流式解压到用户缓存目录，无需网络或写入 `.app` 包内部
- 支持的压缩格式：`.zip`、`.tar.gz`、`.tar.xz`、`.tar`、`.7z`

## 验证方式

在 GUI 菜单栏中点击：

```text
工具 -> 检查 FFmpeg 状态
```

或点击「工具 -> 安装/更新 FFmpeg」手动重新解压。
