# FFmpeg 自动安装功能说明

## 功能概述

媒体素材质量检测工具已集成 **FFmpeg 自动安装**功能,首次启动时会自动检测并提示安装。

## 自动检测机制

程序启动时会自动检测 FFmpeg 是否已安装:

```python
# 检测方法
ffmpeg -version
```

- ✓ **已安装**: 正常启动,直接使用
- ✗ **未安装**: 弹窗询问是否自动安装

## 支持的安装方式

### macOS
- **Homebrew** (推荐): `brew install ffmpeg`
- 如未安装 Homebrew,会提示手动安装方法

### Linux
- **APT** (Ubuntu/Debian): `sudo apt install ffmpeg`
- **YUM** (CentOS/RHEL): `sudo yum install ffmpeg`
- **DNF** (Fedora): `sudo dnf install ffmpeg`
- **Pacman** (Arch Linux): `sudo pacman -S ffmpeg`

程序会自动检测系统使用的包管理器

### Windows
- **Winget**: `winget install ffmpeg`
- **Chocolatey**: `choco install ffmpeg`
- 如未安装包管理器,会提示手动下载

## 使用方法

### 方法1: 首次启动自动安装

1. 启动程序: `python3 media_checker_ui.py`
2. 如未检测到 FFmpeg,会弹窗提示
3. 点击"是"开始自动安装
4. 输入管理员密码(如需要)
5. 等待安装完成

### 方法2: 菜单栏手动安装

1. 点击菜单栏 **工具**
2. 选择 **安装/更新 FFmpeg**
3. 按提示完成安装

### 方法3: 检查安装状态

1. 点击菜单栏 **工具**
2. 选择 **检查 FFmpeg 状态**
3. 查看当前 FFmpeg 版本信息

## 安装过程

自动安装时会显示实时进度窗口:

```
正在安装 FFmpeg,请稍候...
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
[实时输出安装日志]
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
✓ FFmpeg 安装成功!
```

## 权限要求

- **macOS/Linux**: 可能需要输入管理员密码(sudo)
- **Windows**: 需要管理员权限

## 安装后验证

安装完成后,程序会:
1. 自动验证 FFmpeg 是否可用
2. 如验证成功,启用扫描功能
3. 如验证失败,提示重启程序

## 手动安装方法

如自动安装失败,可手动安装:

### macOS
```bash
# 安装 Homebrew (如未安装)
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"

# 安装 FFmpeg
brew install ffmpeg
```

### Ubuntu/Debian
```bash
sudo apt update
sudo apt install ffmpeg
```

### CentOS/RHEL
```bash
sudo yum install epel-release
sudo yum install ffmpeg
```

### Arch Linux
```bash
sudo pacman -S ffmpeg
```

### Windows
```powershell
# 使用 Winget
winget install ffmpeg

# 或使用 Chocolatey
choco install ffmpeg

# 或手动下载
# 从 https://ffmpeg.org/download.html 下载并添加到 PATH
```

## 常见问题

### Q: 安装时提示"权限被拒绝"?
A: 需要输入管理员密码。macOS/Linux 使用 sudo 权限。

### Q: 安装后仍提示未找到 FFmpeg?
A: 
1. 重启程序
2. 检查 PATH 环境变量
3. 手动运行 `ffmpeg -version` 验证

### Q: 自动安装失败怎么办?
A: 
1. 查看安装日志了解错误原因
2. 尝试手动安装
3. 确保网络连接正常
4. 检查包管理器是否正确安装

### Q: 如何更新 FFmpeg?
A: 
1. 菜单栏 -> 工具 -> 安装/更新 FFmpeg
2. 会自动使用包管理器更新

### Q: 支持 FFmpeg 静态编译版本吗?
A: 是的,手动下载静态编译版本并添加到 PATH 即可。

## 技术实现

### 检测逻辑
```python
# 检测 FFmpeg 是否已安装
subprocess.run(['ffmpeg', '-version'], timeout=5)
```

### 包管理器检测
```python
# macOS: 检测 Homebrew
subprocess.run(['brew', '--version'])

# Linux: 检测 apt/yum/dnf/pacman
# Windows: 检测 winget/choco
```

### 安装执行
```python
# 使用 Popen 实时输出安装日志
process = subprocess.Popen(
    install_command,
    shell=True,
    stdout=subprocess.PIPE,
    stderr=subprocess.STDOUT
)
```

## 安全说明

- ✅ 仅使用系统官方包管理器
- ✅ 不下载第三方二进制文件
- ✅ 安装过程透明,显示所有日志
- ✅ 用户可随时取消安装

## 依赖要求

- Python 3.6+
- tkinter (GUI)
- 系统包管理器 (可选)
- 网络连接 (用于下载 FFmpeg)

## 文件位置

安装后的 FFmpeg 位置:

- **macOS (Homebrew)**: `/usr/local/bin/ffmpeg` 或 `/opt/homebrew/bin/ffmpeg`
- **Linux (APT)**: `/usr/bin/ffmpeg`
- **Windows**: 依赖包管理器安装位置

## 验证方法

安装完成后可运行:
```bash
ffmpeg -version
ffprobe -version
```

应输出版本信息,无报错。
