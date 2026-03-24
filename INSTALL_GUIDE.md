# 安装指南

当前版本: `1.3.0`

## 安装模型

本工具当前只支持一种依赖安装方式:

- 项目内置静态安装包
- 离线安装
- 安装到项目目录 `.ffmpeg/`
- 同时安装 `ffmpeg` 和 `ffprobe`

## 安装步骤

1. 将 FFmpeg 静态编译压缩包放到 `ffmpeg_packages/`
2. 启动程序:

```bash
python3 media_checker_ui.py
```

3. 程序会自动检查 `ffmpeg` 和 `ffprobe`
4. 如果任意一个缺失,会自动执行离线安装

## 目录说明

```text
02-mediascan/
├── media_checker_ui.py
├── media_checker.py
├── ffmpeg_packages/   # 放置静态安装包
└── .ffmpeg/           # 自动安装后的 ffmpeg / ffprobe
```

## 成功判定

安装完成后,以下两个文件都应存在:

```text
.ffmpeg/ffmpeg
.ffmpeg/ffprobe
```

## 失败排查

如果安装失败,优先检查:

1. `ffmpeg_packages/` 是否存在可用压缩包
2. 压缩包内是否同时包含 `ffmpeg` 和 `ffprobe`
3. 当前目录是否有写入 `.ffmpeg/` 的权限

## 不再支持的旧方式

以下旧文档方式已废弃:

- Homebrew
- APT / YUM / DNF / Pacman
- Winget / Chocolatey
- pip 安装
- 在线下载
- 手动配置系统 PATH
