# FFmpeg 安装方式详解

媒体素材质量检测工具提供 **4 种 FFmpeg 安装方式**,适应不同用户需求。

---

## 安装方式对比

| 安装方式 | 需要管理员权限 | 完整功能 | 推荐度 | 适用场景 |
|---------|-------------|---------|--------|---------|
| **包管理器** | ✅ 是 | ✅ 完整 | ⭐⭐⭐⭐⭐ | 有 Homebrew/APT/Winget 等 |
| **静态编译版** | ❌ 否 | ✅ 完整 | ⭐⭐⭐⭐ | 无包管理器或无权限 |
| **pip 安装** | ❌ 否 | ⚠️ 基础 | ⭐⭐⭐ | 快速测试、开发环境 |
| **手动安装** | ❌/✅ | ✅ 完整 | ⭐⭐ | 高级用户自定义 |

---

## 方式1: 包管理器安装 (推荐)

### macOS - Homebrew

```bash
# 安装 FFmpeg
brew install ffmpeg

# 验证安装
ffmpeg -version
```

**优点:**
- ✅ 自动处理依赖
- ✅ 方便更新 (`brew upgrade ffmpeg`)
- ✅ 官方维护,安全可靠

**缺点:**
- ❌ 需要先安装 Homebrew
- ❌ 需要 Xcode Command Line Tools

### Ubuntu/Debian - APT

```bash
sudo apt update
sudo apt install ffmpeg
```

### CentOS/RHEL - YUM

```bash
sudo yum install epel-release
sudo yum install ffmpeg
```

### Windows - Winget

```powershell
winget install ffmpeg
```

### Windows - Chocolatey

```powershell
choco install ffmpeg
```

---

## 方式2: 静态编译版本 (无需权限)

适合没有包管理器或没有管理员权限的用户。

### macOS

**下载地址:**
- https://evermeet.cx/ffmpeg/

**安装步骤:**
1. 程序自动下载并安装到 `.ffmpeg/` 目录
2. 或手动下载解压,放到 `/usr/local/bin/`

**支持的架构:**
- Intel (x86_64)
- Apple Silicon (M1/M2/M3)

### Linux

**下载地址:**
- https://johnvansickle.com/ffmpeg/

**支持的架构:**
- AMD64 (x86_64)
- ARM
- ARM64

**安装位置:**
程序目录下的 `.ffmpeg/` 文件夹

### Windows

**下载地址:**
- https://github.com/BtbN/FFmpeg-Builds/releases

**支持的架构:**
- Win64 (推荐)
- Win32

**安装步骤:**
1. 程序自动下载并解压
2. 或手动下载 zip 文件
3. 解压后将 `bin/ffmpeg.exe` 放到程序目录

---

## 方式3: pip 安装 (轻量级)

通过 Python 包管理器安装轻量级 FFmpeg。

```bash
# 安装 imageio-ffmpeg
pip install imageio-ffmpeg

# 或使用国内镜像
pip install imageio-ffmpeg -i https://pypi.tuna.tsinghua.edu.cn/simple
```

**优点:**
- ✅ 无需管理员权限
- ✅ 安装快速
- ✅ 跨平台

**缺点:**
- ⚠️ 功能受限 (仅基本编解码器)
- ⚠️ 版本可能较旧

**适用场景:**
- 快速测试
- 开发环境
- 仅需基本功能

---

## 方式4: 手动安装

### macOS

#### 方法1: MacPorts

```bash
sudo port install ffmpeg
```

#### 方法2: 手动下载

1. 访问 https://evermeet.cx/ffmpeg/
2. 下载 `ffmpeg.7z`
3. 解压: `7z x ffmpeg.7z`
4. 移动: `sudo mv ffmpeg /usr/local/bin/`
5. 设置权限: `sudo chmod +x /usr/local/bin/ffmpeg`

### Linux

#### 编译安装 (高级)

```bash
# 安装依赖
sudo apt-get install -y \
  autoconf automake build-essential \
  cmake git libass-dev libfreetype6-dev \
  libgnutls28-dev libmp3lame-dev \
  libsdl2-dev libtool libva-dev \
  libvdpau-dev libvorbis-dev libxcb1-dev \
  libxcb-shm0-dev libxcb-xfixes0-dev \
  pkg-config texinfo wget yasm \
  zlib1g-dev

# 下载源码
git clone https://git.ffmpeg.org/ffmpeg.git
cd ffmpeg

# 配置
./configure --enable-gpl --enable-libmp3lame --enable-libvorbis

# 编译
make -j$(nproc)
sudo make install
```

### Windows

#### 手动配置 PATH

1. 下载: https://github.com/BtbN/FFmpeg-Builds/releases
2. 解压到 `C:\ffmpeg`
3. 添加到 PATH:
   - 右键「此电脑」→ 属性
   - 高级系统设置 → 环境变量
   - 系统变量 → Path → 编辑
   - 新建 → 输入 `C:\ffmpeg\bin`
   - 确定保存

---

## 程序内安装流程

### 启动时自动检测

```
程序启动
  ↓
检测 FFmpeg
  ↓
├─ ✓ 系统已安装 → 直接使用
├─ ✓ 本地已安装 → 使用本地版本
└─ ✗ 未安装 → 弹窗询问
      ↓
  显示安装选项
      ↓
  ├─ 包管理器安装
  ├─ 静态版本下载
  ├─ pip 安装
  └─ 手动安装说明
```

### 菜单栏手动安装

```
菜单栏 → 工具 → 安装/更新 FFmpeg
  ↓
选择安装方式
  ↓
执行安装
  ↓
验证成功
```

---

## 安装位置

### 包管理器安装

- **macOS (Homebrew)**: `/usr/local/bin/ffmpeg` 或 `/opt/homebrew/bin/ffmpeg`
- **Linux (APT)**: `/usr/bin/ffmpeg`
- **Windows**: 依赖包管理器设置

### 静态编译版本

- **所有系统**: `程序目录/.ffmpeg/ffmpeg`

### pip 安装

- **位置**: Python site-packages 目录
- **程序会复制到**: `程序目录/.ffmpeg/ffmpeg`

---

## 验证安装

### 命令行验证

```bash
# 检查版本
ffmpeg -version

# 检查编解码器
ffmpeg -codecs

# 检查格式
ffmpeg -formats
```

### 程序内验证

菜单栏 → 工具 → 检查 FFmpeg 状态

---

## 更新 FFmpeg

### Homebrew

```bash
brew update
brew upgrade ffmpeg
```

### APT

```bash
sudo apt update
sudo apt install --only-upgrade ffmpeg
```

### 静态编译版本

程序内: 菜单栏 → 工具 → 安装/更新 FFmpeg

---

## 常见问题

### Q: 没有 Homebrew 怎么办?

**A:** 使用以下方式:
1. **静态编译版本** - 无需 Homebrew,直接下载
2. **pip 安装** - 通过 Python 包管理器
3. **手动下载** - 从官网下载静态编译版本

### Q: 没有管理员权限怎么办?

**A:** 使用:
- ✅ 静态编译版本 (推荐)
- ✅ pip 安装
- ❌ 包管理器安装 (需要 sudo)

### Q: pip 安装的 FFmpeg 功能够用吗?

**A:** 
- ✅ 基本的视频/音频检测:够用
- ❌ 特殊编解码器:可能不支持
- 建议使用静态编译版本获得完整功能

### Q: 静态编译版本安全吗?

**A:** 
- ✅ 来源于官方编译
- ✅ 无需编译,避免依赖问题
- ✅ 程序自动下载官方链接

### Q: 如何卸载静态版本?

**A:**
```bash
# 删除程序目录下的 .ffmpeg 文件夹
rm -rf .ffmpeg/
```

### Q: 多个 FFmpeg 版本冲突?

**A:**
- 程序优先使用本地版本 (`.ffmpeg/`)
- 不会影响系统版本
- 可同时存在多个版本

---

## 离线安装

适合无网络环境的电脑。

### 步骤:

1. **在有网络的电脑上下载:**
   - macOS: https://evermeet.cx/ffmpeg/getrelease/ffmpeg/zip
   - Linux: https://johnvansickle.com/ffmpeg/
   - Windows: https://github.com/BtbN/FFmpeg-Builds/releases

2. **复制到目标电脑:**
   - 创建 `.ffmpeg` 目录 (程序同级)
   - 将 `ffmpeg` 可执行文件放入

3. **启动程序:**
   - 自动检测到本地 FFmpeg

---

## 性能对比

| 安装方式 | 安装时间 | 磁盘占用 | 性能 |
|---------|---------|---------|------|
| Homebrew | ~5分钟 | ~200MB | 最优 |
| 静态版本 | ~1分钟 | ~80MB | 优 |
| pip | ~30秒 | ~40MB | 良 |
| 编译安装 | ~30分钟 | ~300MB | 最优 |

---

## 推荐选择

### 个人用户
- **有 Homebrew**: 使用包管理器
- **无 Homebrew**: 使用静态版本

### 企业环境
- **有权限**: 使用包管理器
- **无权限**: 使用静态版本

### 开发测试
- **快速验证**: pip 安装
- **完整功能**: 静态版本

### 离线环境
- **提前下载**: 静态版本 + 手动放置

---

## 技术支持

如遇到安装问题:
1. 查看程序安装日志
2. 检查网络连接
3. 尝试其他安装方式
4. 参考: https://ffmpeg.org/download.html
