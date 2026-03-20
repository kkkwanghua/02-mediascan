# 媒体素材检测工具 v1.3.0 打包说明

## 版本信息
- **版本号**: v1.3.0
- **打包日期**: 2026-03-20
- **打包平台**: macOS 12.7.6 (Darwin x86_64)
- **Python 版本**: 3.11.7
- **PyInstaller 版本**: 6.19.0

## 本次更新内容

### v1.3.0 (2026-03-20)
**修复问题:**
- ✅ 过滤 macOS 资源派生文件（以 `._` 开头）
- ✅ 过滤其他隐藏文件（以 `.` 开头）
- ✅ 修复停止扫描后的竞态条件
- ✅ 避免扫描无效的元数据文件

**技术改进:**
- 添加 `is_valid_video()` 过滤函数
- 在文件名检查中排除 macOS 特殊文件
- 在 `_check_single_file` 方法中增加三次 `stop_event` 检查
- 使用线程锁确保停止信号的原子性传递
- 同时修复手动模式和监控模式
- 提高扫描效率和准确性

### v1.2.1 (2026-03-19)
- 修复停止扫描后的竞态条件
- 增强多线程停止机制

### v1.2.0 (2026-03-19)
- 新增自动监控模式
- 新增持久化存储
- 双模式界面切换

### v1.1.0
- 基础扫描功能
- 坏帧、花帧、撕裂帧检测
- 结果导出

## 打包结果

### 应用信息
- **应用名称**: 媒体素材检测工具_v1.3.app
- **应用大小**: 78 MB
- **安装位置**: `dist/媒体素材检测工具_v1.3.app`
- **Bundle ID**: com.mediascan.v1.3
- **图标**: icon_v1.1.icns

### 包含内容
- ✅ 主程序 (media_checker_ui.py)
- ✅ 检测引擎 (media_checker.py)
- ✅ ffmpeg 静态二进制包 (ffmpeg_packages/)
- ✅ tkinter GUI 界面
- ✅ 所有依赖库

## 打包命令

### 方式一: 使用打包脚本（推荐）
```bash
cd /Users/admin/Documents/MRH/CodeBuddyCN/02-mediascan
bash build_v1.3.sh
```

### 方式二: 直接使用 PyInstaller
```bash
cd /Users/admin/Documents/MRH/CodeBuddyCN/02-mediascan
python3 -m PyInstaller --clean "媒体素材检测工具.spec"
```

## 打包配置文件

### PyInstaller Spec 配置
- **入口文件**: media_checker_ui.py
- **数据文件**: ffmpeg_packages/
- **应用名称**: 媒体素材检测工具
- **显示名称**: 媒体素材检测工具_v1.3.app
- **控制台模式**: False (GUI应用)
- **架构**: x86_64

### 依赖项
- tkinter (GUI)
- psutil (进程管理)
- imageio-ffmpeg (ffmpeg 包装)
- Pillow (图像处理)
- 其他标准库

## 测试建议

### 功能测试
1. **启动测试**
   - 双击应用，检查是否正常启动
   - 检查界面显示是否正常
   - 检查版本号显示为 v1.3.0

2. **手动模式测试**
   - 选择文件夹，开始扫描
   - 观察扫描进度和结果
   - **测试停止功能**（重点测试）
     - 点击停止扫描
     - 使用 `ps aux | grep ffmpeg` 检查是否还有 ffmpeg 进程
     - 确认停止后不会再出现新的 ffmpeg 进程
   - 导出报告

3. **自动监控测试**
   - 切换到自动监控模式
   - 启动监控，观察初始扫描
   - 添加新文件，观察自动检测
   - **测试停止功能**（重点测试）
     - 停止监控
     - 检查是否彻底停止，无残留进程
   - 测试重置记录功能
   - 重启应用，检查记录是否保留

4. **macOS 文件过滤测试**（v1.3 重点）
   - 监控包含 `._` 开头文件的目录
   - 确认不扫描 macOS 资源派生文件
   - 检查报告中只有真实的视频文件
   - 验证不再出现"moov atom not found"误报

5. **竞态条件测试**
   - 启动扫描，立即停止
   - 在活动监视器中观察 ffmpeg 进程
   - 确认所有 ffmpeg 进程在停止后立即消失
   - 等待 10-20 秒，确认没有新进程出现
   - 在监控模式下重复上述测试

### 性能测试
- 扫描大量文件（100+）
- 长时间运行稳定性
- 内存使用情况
- CPU 使用率

### 兼容性测试
- macOS 12.x (Monterey)
- macOS 13.x (Ventura)
- macOS 14.x (Sonoma)

## 分发说明

### 分发方式
1. **压缩打包**
   ```bash
   cd dist
   zip -r 媒体素材检测工具_v1.3.0_macOS.zip 媒体素材检测工具_v1.3.app
   ```

2. **DMG 打包**（可选）
   - 使用 Disk Utility 创建 DMG
   - 或使用 create-dmg 工具

### 系统要求
- macOS 12.0 或更高版本
- 约 100MB 可用磁盘空间（解压后）

### 安装方式
- 解压后将应用拖到 Applications 文件夹
- 或直接运行（首次可能需要右键打开）

## 已知问题

### macOS 安全提示
首次运行可能提示"无法打开，因为它来自身份不明的开发者"

**解决方法:**
1. 右键点击应用 → 选择"打开"
2. 或在系统偏好设置 → 安全性与隐私 → 点击"仍要打开"

### 权限要求
- 文件系统访问权限（扫描文件夹）
- 网络权限（下载 ffmpeg，如需要）

## 版本历史

### v1.3.0 (2026-03-20)
- 过滤 macOS 资源派生文件和隐藏文件
- 修复停止扫描后的竞态条件
- 避免扫描无效元数据文件
- 减少误报

### v1.2.2 (2026-03-20)
- 过滤 macOS 资源派生文件和隐藏文件
- 避免扫描无效元数据文件
- 减少误报

### v1.2.1 (2026-03-19)
- 修复停止扫描后的竞态条件
- 增强多线程停止机制

### v1.2.0 (2026-03-19)
- 新增自动监控模式
- 新增持久化存储
- 双模式界面切换

### v1.1.0
- 基础扫描功能
- 坏帧、花帧、撕裂帧检测
- 结果导出

## 文件清单

```
02-mediascan/
├── media_checker_ui.py          # 主程序 (v1.3.0)
├── media_checker.py             # 检测引擎
├── 媒体素材检测工具.spec        # PyInstaller 配置
├── build_v1.3.sh               # 打包脚本
├── icon_v1.1.icns              # 应用图标
├── ffmpeg_packages/            # ffmpeg 二进制包
├── dist/
│   └── 媒体素材检测工具_v1.3.app  # 打包后的应用 (78MB)
└── build/                      # 构建临时文件
```

## 技术细节

### macOS 资源派生文件过滤

**问题背景:**
macOS 在外部存储设备（如 U 盘、SD 卡、网络盘）上会自动创建以 `._` 开头的资源派生文件，这些文件存储元数据（如缩略图、标签等），不是真实的视频文件。

**解决方案:**
```python
def is_valid_video(f):
    if not f.is_file():
        return False
    if f.suffix.lower() not in video_exts:
        return False
    # 排除 macOS 资源派生文件（以 ._ 开头）
    if f.name.startswith('._'):
        return False
    # 排除其他隐藏文件（以 . 开头）
    if f.name.startswith('.'):
        return False
    return True
```

### 竞态条件修复原理

**问题场景:**
```
用户点击停止 → stop_event 被设置 → pkill ffmpeg
    ↓
但同时: 线程池任务 X 已通过初始检查 → 创建新的 MediaChecker → 启动新的 ffmpeg
    ↓
结果: 停止后仍有新的 ffmpeg 进程出现
```

**修复方案:**
```python
def _check_single_file(self, file_path: str):
    # 检查 1: 方法入口
    if self.stop_event.is_set():
        return None
    
    # 创建 checker
    local_checker = MediaChecker(...)
    
    # 检查 2: 添加到列表前（加锁）
    with self._checkers_lock:
        if self.stop_event.is_set():
            return None
        self._active_checkers.append(local_checker)
    
    try:
        # 检查 3: 启动 ffmpeg 前
        if self.stop_event.is_set():
            return None
        
        # 执行检查
        result = local_checker.check_file(file_path, self.stop_event)
        ...
    finally:
        # 清理
        with self._checkers_lock:
            self._active_checkers.remove(local_checker)
```

**关键点:**
1. 使用线程锁保护列表操作
2. 在锁内再次检查 stop_event
3. 在启动 ffmpeg 前最后检查一次
4. 确保停止信号的原子性传递

## 联系支持

如有问题，请检查：
1. macOS 版本是否符合要求
2. 是否有足够的磁盘空间
3. 是否授予了必要的权限
4. 查看控制台日志（如有错误）

---
**打包完成时间**: 2026-03-20 21:05
**打包人员**: CodeBuddy AI
**构建状态**: ✅ 成功
