# FFmpeg 离线安装说明

当前版本: `1.3.5`

本项目只使用一种 FFmpeg 安装方式:

- 使用项目目录 `ffmpeg_packages/` 中的内置静态安装包
- 自动离线安装到程序目录 `.ffmpeg/`
- 同时要求并安装 `ffmpeg` 和 `ffprobe`
- 只要任意一个缺失,程序启动时就会自动尝试修复安装

## 安装触发条件

程序启动时会检查:

```bash
.ffmpeg/ffmpeg
.ffmpeg/ffprobe
```

结果:
- 两者都存在: 直接启动
- 任意一个缺失: 自动执行离线安装

## 安装包放置位置

将静态编译压缩包放到:

```text
ffmpeg_packages/
```

支持的压缩格式:
- `.zip`
- `.tar.gz`
- `.tar.xz`
- `.tar`
- `.7z`

## 安装结果

离线安装成功后,程序目录会生成:

```text
.ffmpeg/ffmpeg
.ffmpeg/ffprobe
```

## 验证方式

可手动检查:

```bash
.ffmpeg/ffmpeg -version
.ffmpeg/ffprobe -version
```

或在 GUI 中使用:

```text
工具 -> 检查 FFmpeg 状态
```

## 当前约束

- 不再使用 Homebrew、APT、Winget、Chocolatey
- 不再使用 pip 安装
- 不再从网络下载 FFmpeg
- 适用于断网和受限环境
