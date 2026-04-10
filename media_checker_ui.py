#!/usr/bin/env python3
"""
媒体素材检测工具 - GUI 版本
支持检测:
- 视频文件: 黑帧、冻结帧

使用 FFmpeg 进行高效处理,速度极快
"""

import os
import sys
import json
import subprocess
import threading
import platform
import time
import urllib.request
import ssl
import zipfile
import tarfile
import shutil
import traceback
from pathlib import Path
from typing import List, Dict, Any, Tuple, Optional
from datetime import datetime
import re
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext, simpledialog
from concurrent.futures import ThreadPoolExecutor, as_completed

from version import VERSION

# 内存监控
def get_memory_usage_mb() -> float:
    """获取当前进程内存使用量(MB)"""
    try:
        import resource
        import platform
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # macOS 返回字节，Linux 返回 KB
        if platform.system() == 'Darwin':
            return rss / 1024.0 / 1024.0  # macOS: 字节 -> MB
        else:
            return rss / 1024.0  # Linux: KB -> MB
    except Exception:
        try:
            import psutil
            return psutil.Process().memory_info().rss / 1024.0 / 1024.0
        except Exception:
            return 0.0

# 导入核心检测模块
from media_checker import MediaChecker

class FFmpegInstaller:
    """FFmpeg 安装管理器"""
    
    @staticmethod
    def check_ffmpeg() -> bool:
        """检查内置离线 FFmpeg/FFprobe 是否可用。"""
        return FFmpegInstaller.check_local_ffmpeg()
    
    @staticmethod
    def get_system_arch() -> str:
        """获取系统架构"""
        machine = platform.machine().lower()
        if machine in ['x86_64', 'amd64']:
            return 'x86_64'
        elif machine in ['arm64', 'aarch64']:
            return 'arm'
        elif machine.startswith('arm'):
            return 'arm'
        elif machine in ['i386', 'i686', 'x86']:
            return 'x86'
        return 'x86_64'  # 默认
    
    @staticmethod
    def get_local_ffmpeg_dir() -> Path:
        """获取本地 FFmpeg 安装目录"""
        if getattr(sys, 'frozen', False):
            resource_dir = Path(sys._MEIPASS)
        else:
            resource_dir = Path(__file__).parent
        return resource_dir / '.ffmpeg'
    
    @staticmethod
    def check_local_ffmpeg() -> bool:
        """检查本地安装的 FFmpeg 与 FFprobe"""
        ffmpeg_dir = FFmpegInstaller.get_local_ffmpeg_dir()
        ffmpeg_exe = ffmpeg_dir / ('ffmpeg.exe' if platform.system() == 'Windows' else 'ffmpeg')
        ffprobe_exe = ffmpeg_dir / ('ffprobe.exe' if platform.system() == 'Windows' else 'ffprobe')
        
        if ffmpeg_exe.exists() and ffprobe_exe.exists():
            # 添加到 PATH
            os.environ['PATH'] = str(ffmpeg_dir) + os.pathsep + os.environ.get('PATH', '')
            return True
        
        return False
    
    @staticmethod
    def install_ffmpeg(parent=None, silent: bool = False) -> bool:
        """仅使用项目内置静态安装包安装 FFmpeg/FFprobe。"""
        return FFmpegInstaller._install_from_local(parent, silent=silent)

    @staticmethod
    def _install_from_local(parent=None, silent: bool = False) -> bool:
        """从项目内置安装包安装 FFmpeg"""
        if getattr(sys, 'frozen', False):
            resource_dir = Path(sys._MEIPASS)
        else:
            resource_dir = Path(__file__).parent

        packages_dir = resource_dir / 'ffmpeg_packages'

        # 查找安装包
        supported_extensions = ('.zip', '.tar.gz', '.tar.xz', '.tar', '.7z')
        package_files = []

        if packages_dir.exists():
            for f in packages_dir.iterdir():
                if f.is_file():
                    if f.suffix in supported_extensions or str(f).endswith(supported_extensions):
                        package_files.append(f)

        if not package_files:
            if not silent:
                messagebox.showerror(
                    "未找到安装包",
                    f"未在以下目录找到 FFmpeg 安装包:\n{packages_dir}\n\n"
                    "请将 FFmpeg 压缩包 (.zip/.tar.gz) 放到该目录下"
                )
            return False

        # 处理所有找到的安装包
        all_success = True
        for file_path in package_files:
            try:
                FFmpegInstaller.install_static_ffmpeg_from_local(str(file_path), None)
            except Exception as e:
                print(f"处理 {file_path} 失败: {e}")

        # 验证安装
        ffmpeg_dir = FFmpegInstaller.get_local_ffmpeg_dir()
        ffmpeg_exe = ffmpeg_dir / ('ffmpeg.exe' if platform.system() == 'Windows' else 'ffmpeg')
        ffprobe_exe = ffmpeg_dir / ('ffprobe.exe' if platform.system() == 'Windows' else 'ffprobe')

        if ffmpeg_exe.exists() and ffprobe_exe.exists():
            if not silent:
                messagebox.showinfo("成功", f"FFmpeg 安装成功!\n安装位置: {ffmpeg_dir}")
            return True
        elif ffmpeg_exe.exists():
            if not silent:
                messagebox.showerror("失败", f"仅安装到 ffmpeg，缺少 ffprobe\n安装位置: {ffmpeg_dir}")
            return False
        else:
            if not silent:
                messagebox.showerror("失败", "FFmpeg 安装失败,请检查安装包是否正确")
            return False

    @staticmethod
    def install_static_ffmpeg_from_local(local_file_path: str, progress_callback=None) -> bool:
        """
        从本地文件安装静态编译的 FFmpeg

        Args:
            local_file_path: 本地 FFmpeg 压缩包路径
            progress_callback: 进度回调函数

        Returns:
            是否成功
        """
        if progress_callback:
            progress_callback(f"本地文件: {local_file_path}")

        # 创建安装目录
        ffmpeg_dir = FFmpegInstaller.get_local_ffmpeg_dir()
        ffmpeg_dir.mkdir(parents=True, exist_ok=True)

        # 使用本地文件
        download_path = Path(local_file_path)

        if not download_path.exists():
            if progress_callback:
                progress_callback(f"✗ 文件不存在: {local_file_path}")
            return False

        if progress_callback:
            progress_callback(f"文件大小: {download_path.stat().st_size / (1024*1024):.1f} MB")

        try:
            if progress_callback:
                progress_callback("正在解压...")

            # 解压文件
            extracted_ffmpeg = False
            extracted_ffprobe = False

            # 尝试 ZIP 格式
            if str(download_path).endswith('.zip'):
                try:
                    with zipfile.ZipFile(download_path, 'r') as zip_ref:
                        if progress_callback:
                            progress_callback(f"ZIP 文件包含 {len(zip_ref.namelist())} 个文件")

                        # 查找 ffmpeg 和 ffprobe 可执行文件
                        for member in zip_ref.namelist():
                            member_lower = member.lower()
                            # 提取 ffmpeg
                            if 'ffmpeg' in member_lower and member_lower.endswith(('ffmpeg', 'ffmpeg.exe')) and 'ffprobe' not in member_lower:
                                if progress_callback:
                                    progress_callback(f"找到: {member}")

                                # 提取到目标目录
                                source = zip_ref.open(member)
                                target = ffmpeg_dir / ('ffmpeg.exe' if platform.system() == 'Windows' else 'ffmpeg')
                                with open(target, 'wb') as f:
                                    f.write(source.read())

                                # 设置可执行权限
                                if platform.system() != 'Windows':
                                    os.chmod(target, 0o755)

                                extracted_ffmpeg = True
                                
                            # 提取 ffprobe
                            elif 'ffprobe' in member_lower and member_lower.endswith(('ffprobe', 'ffprobe.exe')):
                                if progress_callback:
                                    progress_callback(f"找到: {member}")

                                # 提取到目标目录
                                source = zip_ref.open(member)
                                target = ffmpeg_dir / ('ffprobe.exe' if platform.system() == 'Windows' else 'ffprobe')
                                with open(target, 'wb') as f:
                                    f.write(source.read())

                                # 设置可执行权限
                                if platform.system() != 'Windows':
                                    os.chmod(target, 0o755)

                                extracted_ffprobe = True

                        if extracted_ffmpeg or extracted_ffprobe:
                            if progress_callback:
                                progress_callback(f"✓ 解压完成 (ffmpeg: {'✓' if extracted_ffmpeg else '✗'}, ffprobe: {'✓' if extracted_ffprobe else '✗'})")
                            
                except Exception as e:
                    if progress_callback:
                        progress_callback(f"ZIP 解压失败: {e}")

            # 尝试 TAR 格式
            if not (extracted_ffmpeg and extracted_ffprobe) and str(download_path).endswith(('.tar.gz', '.tar.xz', '.tar')):
                try:
                    with tarfile.open(download_path, 'r:*') as tar_ref:
                        if progress_callback:
                            progress_callback(f"TAR 文件包含 {len(tar_ref.getmembers())} 个文件")

                        for member in tar_ref.getmembers():
                            if not member.isfile():
                                continue
                            
                            member_name = member.name.lower()
                            
                            # 提取 ffmpeg
                            if member_name.endswith('ffmpeg') and 'ffprobe' not in member_name:
                                if progress_callback:
                                    progress_callback(f"找到: {member.name}")

                                # 提取文件
                                member.name = 'ffmpeg'
                                tar_ref.extract(member, ffmpeg_dir)

                                # 设置可执行权限
                                ffmpeg_exe = ffmpeg_dir / 'ffmpeg'
                                if ffmpeg_exe.exists():
                                    os.chmod(ffmpeg_exe, 0o755)
                                    extracted_ffmpeg = True
                                    
                            # 提取 ffprobe
                            elif member_name.endswith('ffprobe'):
                                if progress_callback:
                                    progress_callback(f"找到: {member.name}")

                                # 提取文件
                                member.name = 'ffprobe'
                                tar_ref.extract(member, ffmpeg_dir)

                                # 设置可执行权限
                                ffprobe_exe = ffmpeg_dir / 'ffprobe'
                                if ffprobe_exe.exists():
                                    os.chmod(ffprobe_exe, 0o755)
                                    extracted_ffprobe = True

                        if extracted_ffmpeg or extracted_ffprobe:
                            if progress_callback:
                                progress_callback(f"✓ 解压完成 (ffmpeg: {'✓' if extracted_ffmpeg else '✗'}, ffprobe: {'✓' if extracted_ffprobe else '✗'})")
                            
                except Exception as e:
                    if progress_callback:
                        progress_callback(f"TAR 解压失败: {e}")

            # 尝试 7z 格式
            if not (extracted_ffmpeg and extracted_ffprobe) and str(download_path).endswith('.7z'):
                import subprocess as sp
                try:
                    # 使用 7z 解压
                    result = sp.run(
                        ['7z', 'x', str(download_path), f'-o{ffmpeg_dir}', '-y'],
                        capture_output=True, text=True, timeout=60
                    )

                    # 查找 ffmpeg 和 ffprobe 可执行文件
                    for item in ffmpeg_dir.rglob('*'):
                        if item.is_file():
                            if item.name.lower() == 'ffmpeg':
                                # 重命名为标准名称
                                target = ffmpeg_dir / 'ffmpeg'
                                if item != target:
                                    if target.exists():
                                        target.unlink()
                                    item.rename(target)
                                os.chmod(target, 0o755)
                                extracted_ffmpeg = True
                            elif item.name.lower() == 'ffprobe':
                                target = ffmpeg_dir / 'ffprobe'
                                if item != target:
                                    if target.exists():
                                        target.unlink()
                                    item.rename(target)
                                os.chmod(target, 0o755)
                                extracted_ffprobe = True

                    if extracted_ffmpeg or extracted_ffprobe:
                        if progress_callback:
                            progress_callback(f"✓ 解压完成 (ffmpeg: {'✓' if extracted_ffmpeg else '✗'}, ffprobe: {'✓' if extracted_ffprobe else '✗'})")
                            
                except Exception as e:
                    if progress_callback:
                        progress_callback(f"7z 解压失败: {e}")

            if not extracted_ffmpeg:
                if progress_callback:
                    progress_callback("✗ 未找到 ffmpeg 可执行文件")
                return False

            # 验证安装
            if progress_callback:
                progress_callback("正在验证安装...")

            if FFmpegInstaller.check_local_ffmpeg():
                if progress_callback:
                    progress_callback(f"✓ 安装成功!")
                    progress_callback(f"安装位置: {ffmpeg_dir}")
                return True
            else:
                if progress_callback:
                    progress_callback("✗ 验证失败")
                return False

        except Exception as e:
            if progress_callback:
                progress_callback(f"✗ 安装失败: {e}")
            return False

class MediaCheckerGUI:
    """媒体文件检测器 GUI"""
    
    def __init__(self, root):
        self.root = root
        self.root.title(f"媒体素材检测工具 v{VERSION}")
        self.root.geometry("1200x760")
        self.root.minsize(900, 600)
        
        # 手动模式状态变量
        self.scan_path = tk.StringVar()
        self.is_scanning = False
        self.stop_event = threading.Event()  # 使用 Event 替代 flag
        self.checker = None
        self.scan_thread = None
        self.results = []
        self._result_tree_items = {}
        self._results_lock = threading.Lock()  # 线程安全锁
        self._active_checkers = []  # 跟踪所有活跃的 checker 实例
        self._checkers_lock = threading.Lock()  # checker 列表的线程安全锁
        self.manual_review_filter_var = tk.StringVar(value='未审核')
        
        # 进度统计
        self.total_files = 0
        self.scanned_files = 0
        self.total_size = 0
        self.scanned_size = 0
        self.file_sizes = {}  # 文件大小缓存
        self.scan_start_time = 0.0
        self.current_file_size = 0
        self.current_file_start_time = 0.0
        self.runtime_logs = []
        self.monitor_runtime_logs = []
        
        # 自动监控模式状态变量
        self.monitor_path = tk.StringVar()
        self.is_monitoring = False
        self.monitor_thread = None
        self.monitor_stop_event = threading.Event()
        self.scanned_files_set = set()  # 已扫描文件集合
        self.scanned_files_meta = {}  # 已扫描文件元数据
        self.monitor_pending_files = {}  # 等待稳定的文件状态
        self.monitor_results = []  # 自动监控结果
        self._monitor_result_tree_items = {}
        self.monitor_review_filter_var = tk.StringVar(value='未审核')
        self.monitor_start_time = 0.0
        self.monitor_count = 0
        self.monitor_issue_count = 0
        self._monitor_lock = threading.Lock()  # 监控线程安全锁
        self._monitor_active_checkers = []  # 监控模式下活跃的 checker 列表
        self._monitor_checkers_lock = threading.Lock()  # 监控 checker 列表的线程安全锁
        
        # 持久化存储路径
        self.scanned_files_db = Path(__file__).parent / '.scanned_files.json'
        self.review_status_db = Path(__file__).parent / '.review_status.json'
        self.review_records = {}
        self._load_scanned_files()  # 加载已扫描文件记录
        self._load_review_records()
        
        # 创建界面
        self._create_widgets()
        self._init_result_tree_interactions()
        
        # 创建菜单栏
        self._create_menu()
        
        # 初始化检测器
        self._init_checker()
    
    def _create_menu(self):
        """创建菜单栏"""
        menubar = tk.Menu(self.root)
        self.root.config(menu=menubar)
        
        # 文件菜单
        file_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="文件", menu=file_menu)
        file_menu.add_command(label="选择扫描路径", command=self._browse_path)
        file_menu.add_separator()
        file_menu.add_command(label="导出报告", command=self._export_report)
        file_menu.add_command(label="下载运行日志", command=self._export_runtime_log)
        file_menu.add_separator()
        file_menu.add_command(label="退出", command=self.root.quit)
        
        # 工具菜单
        tools_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="工具", menu=tools_menu)
        tools_menu.add_command(label="检查 FFmpeg 状态", command=self._check_ffmpeg_status)
        tools_menu.add_command(label="安装/更新 FFmpeg", command=self._install_ffmpeg)
        
        # 帮助菜单
        help_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="帮助", menu=help_menu)
        help_menu.add_command(label="使用说明", command=self._show_help)
        help_menu.add_command(label="关于", command=self._show_about)
    
    def _check_ffmpeg_status(self):
        """检查 FFmpeg 状态"""
        if FFmpegInstaller.check_ffmpeg():
            ffmpeg_dir = FFmpegInstaller.get_local_ffmpeg_dir()
            try:
                result = subprocess.run(
                    [str(ffmpeg_dir / ('ffmpeg.exe' if platform.system() == 'Windows' else 'ffmpeg')), '-version'],
                    capture_output=True,
                    text=True,
                    timeout=5
                )
                version_line = result.stdout.split('\n')[0]
                messagebox.showinfo("FFmpeg 状态", f"✓ 离线 FFmpeg/FFprobe 已安装\n位置: {ffmpeg_dir}\n\n{version_line}")
            except Exception as e:
                messagebox.showinfo("FFmpeg 状态", "✓ 离线 FFmpeg/FFprobe 已安装")
        else:
            msg = (
                "✗ 离线 FFmpeg/FFprobe 未安装\n\n"
                "请将内置静态安装包放到 mediascan/ffmpeg_packages 目录后，\n"
                "点击「工具 -> 安装/更新 FFmpeg」执行离线安装。"
            )
            messagebox.showwarning("FFmpeg 状态", msg)
    
    def _install_ffmpeg(self):
        """离线安装 FFmpeg/FFprobe"""
        if FFmpegInstaller.check_ffmpeg() and not messagebox.askyesno("确认", "离线 FFmpeg/FFprobe 已安装,是否重新安装?"):
            return
        FFmpegInstaller.install_ffmpeg(self.root)
        
        # 安装后重新检查
        if FFmpegInstaller.check_ffmpeg():
            if not self.checker:
                try:
                    self.checker = MediaChecker(
                        workers=1,
                        use_gpu=False,
                        scan_profile='fast',
                        issue_abort_threshold=10
                    )
                    self._set_manual_scan_button_state(scanning=False, enabled=True)
                except Exception as e:
                    messagebox.showerror("错误", f"初始化失败: {e}")
    
    def _show_help(self):
        """显示帮助"""
        help_window = tk.Toplevel(self.root)
        help_window.title("使用说明")
        help_window.geometry("600x500")
        help_window.transient(self.root)
        
        help_text = scrolledtext.ScrolledText(help_window, wrap=tk.WORD, padx=10, pady=10)
        help_text.pack(fill=tk.BOTH, expand=True)
        
        help_content = """
媒体素材检测工具 - 使用说明

【快速开始】
1. 点击"浏览..."选择要扫描的文件夹
2. 点击"开始扫描"开始检测
3. 查看结果列表,双击查看详细信息
4. 点击"导出报告"保存检测结果

【扫描选项】
• 递归扫描子目录: 是否扫描子文件夹
• 并发线程数: 同时处理的文件数量(建议2-8)

【支持格式】
视频: .mp4, .mov, .avi, .mkv, .mxf, .wmv, .flv, .webm, .m4v

【检测内容】
视频文件:
  ✓ 坏帧检测 - 解码错误、数据损坏
  ✓ 花帧检测 - 画面马赛克、异常
  ✓ 撕裂帧检测 - 画面撕裂、交错

【进度显示】
进度条按文件大小百分比计算,更准确反映实际处理进度。

【常见问题】
Q: 如何安装 FFmpeg?
A: 菜单栏 -> 工具 -> 安装/更新 FFmpeg

Q: 扫描速度如何?
A: 使用 FFmpeg 专用滤镜,比传统方法快10-100倍。
   10分钟1080p视频仅需8秒。

Q: 如何停止扫描?
A: 点击"停止扫描"按钮,会立即终止当前检测。
        """
        
        help_text.insert(tk.END, help_content)
        help_text.config(state='disabled')
        
        ttk.Button(help_window, text="关闭", command=help_window.destroy).pack(pady=10)
    
    def _show_about(self):
        """显示关于"""
        about_text = (
            "媒体素材检测工具\n\n"
            f"版本: {VERSION}\n\n"
            "功能:\n"
            "• 手动模式: 文件夹扫描检测\n"
            "• 自动监控: 持续监控新文件\n"
            "• 视频坏帧、花帧、撕裂帧检测\n"
            "• 多线程并发扫描\n"
            "• 批量扫描,实时进度\n"
            "• 详细报告导出\n\n"
            "技术:\n"
            "• 基于 FFmpeg 高效滤镜\n"
            "• Python 3 + tkinter GUI\n"
            "• 多线程并发处理\n\n"
            "作者: Media Checker Team"
        )
        messagebox.showinfo("关于", about_text)
    
    def _init_checker(self):
        """初始化检测器"""
        # 1. 首先检查本地 FFmpeg (静态编译版本)
        if FFmpegInstaller.check_local_ffmpeg():
            self._log("使用本地安装的 FFmpeg")
        
        # 2. 检查离线 FFmpeg/FFprobe 是否已安装
        if not FFmpegInstaller.check_ffmpeg():
            self._log("检测到 FFmpeg/FFprobe 缺失，开始自动离线安装")
            success = FFmpegInstaller.install_ffmpeg(self.root, silent=True)
            if success and FFmpegInstaller.check_ffmpeg():
                self.checker = MediaChecker(
                    workers=1,
                    use_gpu=False,
                    scan_profile='fast',
                    issue_abort_threshold=10
                )
                self._log("FFmpeg/FFprobe 自动离线安装成功")
            else:
                self._set_manual_scan_button_state(scanning=False, enabled=False)
                self._log(
                    "FFmpeg/FFprobe 自动离线安装失败，请确认 ffmpeg_packages 目录中包含可用的静态安装包。",
                    "ERROR",
                )
                self.status_label.config(text="依赖安装失败")
        else:
            # FFmpeg 已安装,正常初始化
            try:
                self.checker = MediaChecker(
                    workers=1,
                    use_gpu=False,
                    scan_profile='fast',
                    issue_abort_threshold=10
                )
                self._log("FFmpeg 检测成功")
            except RuntimeError as e:
                messagebox.showerror("错误", str(e))
                self._set_manual_scan_button_state(scanning=False, enabled=False)
    
    def _create_widgets(self):
        """创建界面组件"""
        # 主框架
        main_frame = ttk.Frame(self.root, padding="10")
        main_frame.pack(fill=tk.BOTH, expand=True)
        
        # ========== 创建 Notebook（模式切换） ==========
        self.notebook = ttk.Notebook(main_frame)
        self.notebook.pack(fill=tk.BOTH, expand=True)
        
        # 创建手动模式 Tab
        manual_tab = ttk.Frame(self.notebook, padding="10")
        self.notebook.add(manual_tab, text="手动模式")
        
        # 创建自动监控模式 Tab
        auto_tab = ttk.Frame(self.notebook, padding="10")
        self.notebook.add(auto_tab, text="自动监控")
        
        # ========== 手动模式 UI ==========
        self._create_manual_mode_ui(manual_tab)
        
        # ========== 自动监控模式 UI ==========
        self._create_auto_mode_ui(auto_tab)
    
    def _create_manual_mode_ui(self, parent):
        """创建手动模式 UI"""
        # ========== 路径选择 ==========
        path_frame = ttk.LabelFrame(parent, text="扫描路径", padding="5")
        path_frame.pack(fill=tk.X, pady=(0, 10))
        
        path_input_frame = ttk.Frame(path_frame)
        path_input_frame.pack(fill=tk.X)
        
        ttk.Label(path_input_frame, text="路径:").pack(side=tk.LEFT, padx=(0, 5))
        
        path_entry = ttk.Entry(path_input_frame, textvariable=self.scan_path, width=60)
        path_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 5))
        
        self.browse_button = ttk.Button(path_input_frame, text="浏览...", command=self._browse_path)
        self.browse_button.pack(side=tk.LEFT, padx=(0, 5))
        
        # ========== 扫描选项 ==========
        options_frame = ttk.LabelFrame(parent, text="扫描选项", padding="5")
        options_frame.pack(fill=tk.X, pady=(0, 10))
        
        # 递归扫描
        self.recursive_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(options_frame, text="递归扫描子目录", variable=self.recursive_var).pack(side=tk.LEFT, padx=(0, 20))
        
        # GPU硬件加速
        ttk.Label(options_frame, text="检测模式: 默认 FAST", foreground='gray').pack(side=tk.LEFT)
        
        # ========== 检测参数 ==========
        params_frame = ttk.LabelFrame(parent, text="检测参数", padding="5")
        params_frame.pack(fill=tk.X, pady=(0, 10))
        
        # 参数行
        params_row = ttk.Frame(params_frame)
        params_row.pack(fill=tk.X, pady=(0, 5))
        
        ttk.Label(params_row, text="检测类型: 坏帧、花帧、撕裂帧").pack(side=tk.LEFT, padx=(0, 10))
        ttk.Label(params_row, text="(自动检测视频解码错误和画面异常)", foreground='gray').pack(side=tk.LEFT)
        
        # ========== 控制按钮 ==========
        control_frame = ttk.Frame(parent)
        control_frame.pack(fill=tk.X, pady=(0, 10))
        
        self.scan_toggle_button = ttk.Button(control_frame, text="开始扫描", command=self._toggle_scan, width=15)
        self.scan_toggle_button.pack(side=tk.LEFT, padx=(0, 10))
        
        self.export_button = ttk.Button(control_frame, text="导出报告", command=self._export_report, width=15, state='disabled')
        self.export_button.pack(side=tk.LEFT, padx=(0, 10))
        self.export_log_button = ttk.Button(control_frame, text="导出诊断", command=self._export_manual_diagnostics, width=15, state='disabled')
        self.export_log_button.pack(side=tk.LEFT, padx=(0, 10))
        
        # ========== 进度显示 ==========
        progress_frame = ttk.LabelFrame(parent, text="扫描进度", padding="5")
        progress_frame.pack(fill=tk.X, pady=(0, 10))
        
        # 进度信息
        info_frame = ttk.Frame(progress_frame)
        info_frame.pack(fill=tk.X, pady=(0, 5))
        
        self.status_label = ttk.Label(info_frame, text="就绪")
        self.status_label.pack(side=tk.LEFT)
        
        self.progress_info_label = ttk.Label(info_frame, text="")
        self.progress_info_label.pack(side=tk.RIGHT)
        
        # 进度条
        self.progress_bar = ttk.Progressbar(progress_frame, mode='determinate', length=100)
        self.progress_bar.pack(fill=tk.X, pady=(0, 5))
        
        # 详细进度
        detail_frame = ttk.Frame(progress_frame)
        detail_frame.pack(fill=tk.X)
        
        self.file_count_label = ttk.Label(detail_frame, text="文件: 0/0")
        self.file_count_label.pack(side=tk.LEFT, padx=(0, 20))
        
        self.size_label = ttk.Label(detail_frame, text="大小: 0 MB / 0 MB")
        self.size_label.pack(side=tk.LEFT, padx=(0, 20))
        
        self.passed_label = ttk.Label(detail_frame, text="通过: 0")
        self.passed_label.pack(side=tk.LEFT, padx=(0, 20))
        
        self.failed_label = ttk.Label(detail_frame, text="问题: 0", foreground='red')
        self.failed_label.pack(side=tk.LEFT)
        
        self.time_label = ttk.Label(detail_frame, text="")
        self.time_label.pack(side=tk.LEFT, padx=(20, 0))
        
        # ========== 问题素材列表 ==========
        result_frame = ttk.LabelFrame(parent, text="问题素材", padding="5")
        result_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 10))

        result_toolbar = ttk.Frame(result_frame)
        result_toolbar.pack(fill=tk.X, pady=(0, 5))
        ttk.Label(result_toolbar, text="审核筛选:").pack(side=tk.LEFT, padx=(0, 5))
        manual_filter = ttk.Combobox(
            result_toolbar,
            textvariable=self.manual_review_filter_var,
            values=('全部', '未审核', '已判通过', '已判问题'),
            state='readonly',
            width=10,
        )
        manual_filter.pack(side=tk.LEFT)
        manual_filter.bind('<<ComboboxSelected>>', lambda _event: self._refresh_manual_result_tree())
        
        # 创建 Treeview
        columns = ('file', 'issues', 'timecodes', 'review')
        self.result_tree = ttk.Treeview(result_frame, columns=columns, show='headings', height=10)
        
        # 设置列
        self.result_tree.heading('file', text='文件名')
        self.result_tree.heading('issues', text='问题')
        self.result_tree.heading('timecodes', text='时间码')
        self.result_tree.heading('review', text='审核状态')
        
        self.result_tree.column('file', width=460, minwidth=220, stretch=False)
        self.result_tree.column('issues', width=340, minwidth=200, stretch=False)
        self.result_tree.column('timecodes', width=320, minwidth=180, stretch=False)
        self.result_tree.column('review', width=120, minwidth=90, anchor=tk.CENTER, stretch=False)
        
        # 滚动条
        scrollbar_y = ttk.Scrollbar(result_frame, orient=tk.VERTICAL, command=self.result_tree.yview)
        scrollbar_x = ttk.Scrollbar(result_frame, orient=tk.HORIZONTAL, command=self.result_tree.xview)
        self.result_tree.configure(yscrollcommand=scrollbar_y.set, xscrollcommand=scrollbar_x.set)
        
        # 布局
        self.result_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar_y.pack(side=tk.RIGHT, fill=tk.Y)
        scrollbar_x.pack(side=tk.BOTTOM, fill=tk.X)
        
    def _create_auto_mode_ui(self, parent):
        """创建自动监控模式 UI"""
        # ========== 监控路径选择 ==========
        monitor_path_frame = ttk.LabelFrame(parent, text="监控路径", padding="5")
        monitor_path_frame.pack(fill=tk.X, pady=(0, 10))
        
        monitor_path_input_frame = ttk.Frame(monitor_path_frame)
        monitor_path_input_frame.pack(fill=tk.X)
        
        ttk.Label(monitor_path_input_frame, text="路径:").pack(side=tk.LEFT, padx=(0, 5))
        
        monitor_path_entry = ttk.Entry(monitor_path_input_frame, textvariable=self.monitor_path, width=60)
        monitor_path_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 5))
        
        self.monitor_browse_button = ttk.Button(monitor_path_input_frame, text="浏览...", command=self._browse_monitor_path)
        self.monitor_browse_button.pack(side=tk.LEFT, padx=(0, 5))
        
        # ========== 监控选项 ==========
        monitor_options_frame = ttk.LabelFrame(parent, text="监控选项", padding="5")
        monitor_options_frame.pack(fill=tk.X, pady=(0, 10))
        
        # 递归监控
        self.monitor_recursive_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(monitor_options_frame, text="递归监控子目录", variable=self.monitor_recursive_var).pack(side=tk.LEFT, padx=(0, 20))
        
        # 监控间隔
        ttk.Label(monitor_options_frame, text="监控间隔:").pack(side=tk.LEFT, padx=(0, 5))
        self.monitor_interval_var = tk.IntVar(value=10)
        interval_spinbox = ttk.Spinbox(monitor_options_frame, from_=5, to=60, textvariable=self.monitor_interval_var, width=5)
        interval_spinbox.pack(side=tk.LEFT, padx=(0, 5))
        ttk.Label(monitor_options_frame, text="秒").pack(side=tk.LEFT)
        
        # ========== 控制按钮 ==========
        monitor_control_frame = ttk.Frame(parent)
        monitor_control_frame.pack(fill=tk.X, pady=(0, 10))
        
        self.toggle_monitor_button = ttk.Button(monitor_control_frame, text="启动监控", command=self._toggle_monitor, width=15)
        self.toggle_monitor_button.pack(side=tk.LEFT, padx=(0, 10))
        
        self.clear_monitor_button = ttk.Button(monitor_control_frame, text="清空结果", command=self._clear_monitor_results, width=15)
        self.clear_monitor_button.pack(side=tk.LEFT, padx=(0, 10))
        
        self.export_monitor_button = ttk.Button(monitor_control_frame, text="导出报告", command=self._export_monitor_report, width=15, state='disabled')
        self.export_monitor_button.pack(side=tk.LEFT, padx=(0, 10))

        self.export_monitor_log_button = ttk.Button(monitor_control_frame, text="导出诊断", command=self._export_monitor_diagnostics, width=15, state='disabled')
        self.export_monitor_log_button.pack(side=tk.LEFT, padx=(0, 10))
        
        # ========== 监控状态 ==========
        monitor_status_frame = ttk.LabelFrame(parent, text="监控状态", padding="5")
        monitor_status_frame.pack(fill=tk.X, pady=(0, 10))
        
        status_grid = ttk.Frame(monitor_status_frame)
        status_grid.pack(fill=tk.X)
        
        # 状态标签
        self.monitor_status_label = ttk.Label(status_grid, text="状态: 未启动", font=('Arial', 10, 'bold'))
        self.monitor_status_label.grid(row=0, column=0, columnspan=4, sticky=tk.W, pady=5)
        
        self.monitor_scanned_label = ttk.Label(status_grid, text="已扫描: 0 个文件")
        self.monitor_scanned_label.grid(row=1, column=0, sticky=tk.W, padx=(0, 20), pady=2)
        
        self.monitor_issue_label = ttk.Label(status_grid, text="发现问题: 0 个", foreground='red')
        self.monitor_issue_label.grid(row=1, column=1, sticky=tk.W, padx=(0, 20), pady=2)
        
        self.monitor_last_check_label = ttk.Label(status_grid, text="上次检查: -")
        self.monitor_last_check_label.grid(row=1, column=2, sticky=tk.W, pady=2)
        
        self.monitor_uptime_label = ttk.Label(status_grid, text="运行时长: -")
        self.monitor_uptime_label.grid(row=1, column=3, sticky=tk.W, padx=(20, 0), pady=2)
        
        # ========== 实时日志 ==========
        monitor_log_frame = ttk.LabelFrame(parent, text="监控日志", padding="5")
        monitor_log_frame.pack(fill=tk.X, pady=(0, 10))
        
        self.monitor_log_text = scrolledtext.ScrolledText(monitor_log_frame, height=8, wrap=tk.WORD, state='disabled')
        self.monitor_log_text.pack(fill=tk.BOTH, expand=True)
        
        # ========== 问题素材列表 ==========
        monitor_result_frame = ttk.LabelFrame(parent, text="问题素材", padding="5")
        monitor_result_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 10))

        monitor_result_toolbar = ttk.Frame(monitor_result_frame)
        monitor_result_toolbar.pack(fill=tk.X, pady=(0, 5))
        ttk.Label(monitor_result_toolbar, text="审核筛选:").pack(side=tk.LEFT, padx=(0, 5))
        monitor_filter = ttk.Combobox(
            monitor_result_toolbar,
            textvariable=self.monitor_review_filter_var,
            values=('全部', '未审核', '已判通过', '已判问题'),
            state='readonly',
            width=10,
        )
        monitor_filter.pack(side=tk.LEFT)
        monitor_filter.bind('<<ComboboxSelected>>', lambda _event: self._refresh_monitor_result_tree())
        
        # 创建 Treeview
        columns = ('file', 'issues', 'timecodes', 'review', 'time')
        self.monitor_result_tree = ttk.Treeview(monitor_result_frame, columns=columns, show='headings', height=10)
        
        # 设置列
        self.monitor_result_tree.heading('file', text='文件名')
        self.monitor_result_tree.heading('issues', text='问题')
        self.monitor_result_tree.heading('timecodes', text='时间码')
        self.monitor_result_tree.heading('review', text='审核状态')
        self.monitor_result_tree.heading('time', text='检测时间')
        
        self.monitor_result_tree.column('file', width=420, minwidth=220, stretch=False)
        self.monitor_result_tree.column('issues', width=300, minwidth=180, stretch=False)
        self.monitor_result_tree.column('timecodes', width=280, minwidth=140, stretch=False)
        self.monitor_result_tree.column('review', width=120, minwidth=90, anchor=tk.CENTER, stretch=False)
        self.monitor_result_tree.column('time', width=160, minwidth=80, stretch=False)
        
        # 滚动条
        scrollbar_y = ttk.Scrollbar(monitor_result_frame, orient=tk.VERTICAL, command=self.monitor_result_tree.yview)
        scrollbar_x = ttk.Scrollbar(monitor_result_frame, orient=tk.HORIZONTAL, command=self.monitor_result_tree.xview)
        self.monitor_result_tree.configure(yscrollcommand=scrollbar_y.set, xscrollcommand=scrollbar_x.set)
        
        # 布局
        self.monitor_result_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar_y.pack(side=tk.RIGHT, fill=tk.Y)
        scrollbar_x.pack(side=tk.BOTTOM, fill=tk.X)
        
    def _browse_path(self):
        """浏览选择路径"""
        path = filedialog.askdirectory(title="选择扫描路径")
        if path:
            self.scan_path.set(path)

    def _init_result_tree_interactions(self):
        """初始化结果列表交互"""
        self.manual_result_menu = tk.Menu(self.root, tearoff=0)
        self.manual_result_menu.add_command(label="查看素材问题详情", command=self._show_detail)
        self.manual_open_with_menu = tk.Menu(self.manual_result_menu, tearoff=0)
        self._populate_open_with_menu(self.manual_open_with_menu, self._open_selected_manual_with_player)
        self.manual_result_menu.add_cascade(label="打开方式", menu=self.manual_open_with_menu)
        self.manual_result_menu.add_separator()
        self.manual_result_menu.add_command(label="标记为通过", command=self._mark_selected_manual_passed)
        self.manual_result_menu.add_command(label="标记为问题", command=self._mark_selected_manual_problem)
        self.manual_result_menu.add_command(label="编辑审核备注", command=self._edit_selected_manual_review_note)
        self.manual_result_menu.add_separator()
        self.manual_result_menu.add_command(label="在文件夹中显示", command=self._reveal_selected_manual_result)

        self.monitor_result_menu = tk.Menu(self.root, tearoff=0)
        self.monitor_result_menu.add_command(label="查看素材问题详情", command=self._show_monitor_detail)
        self.monitor_open_with_menu = tk.Menu(self.monitor_result_menu, tearoff=0)
        self._populate_open_with_menu(self.monitor_open_with_menu, self._open_selected_monitor_with_player)
        self.monitor_result_menu.add_cascade(label="打开方式", menu=self.monitor_open_with_menu)
        self.monitor_result_menu.add_separator()
        self.monitor_result_menu.add_command(label="标记为通过", command=self._mark_selected_monitor_passed)
        self.monitor_result_menu.add_command(label="标记为问题", command=self._mark_selected_monitor_problem)
        self.monitor_result_menu.add_command(label="编辑审核备注", command=self._edit_selected_monitor_review_note)
        self.monitor_result_menu.add_separator()
        self.monitor_result_menu.add_command(label="在文件夹中显示", command=self._reveal_selected_monitor_result)

        self.result_tree.bind('<Double-1>', self._play_selected_manual_result)
        self.monitor_result_tree.bind('<Double-1>', self._play_selected_monitor_result)

        for sequence in ('<Button-2>', '<Button-3>', '<Control-Button-1>'):
            self.result_tree.bind(
                sequence,
                lambda event, tree=self.result_tree, result_items=self._result_tree_items, menu=self.manual_result_menu:
                    self._show_result_context_menu(event, tree, result_items, menu)
            )
            self.monitor_result_tree.bind(
                sequence,
                lambda event, tree=self.monitor_result_tree, result_items=self._monitor_result_tree_items, menu=self.monitor_result_menu:
                    self._show_result_context_menu(event, tree, result_items, menu)
            )

    def _get_tree_result(self, tree: ttk.Treeview, result_items: Dict[str, Dict[str, Any]], item_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        if not item_id:
            selection = tree.selection()
            if not selection:
                return None
            item_id = selection[0]
        return result_items.get(item_id)

    def _select_tree_item_from_event(self, event, tree: ttk.Treeview) -> Optional[str]:
        item_id = tree.identify_row(event.y)
        if not item_id:
            return None
        tree.focus(item_id)
        tree.selection_set(item_id)
        tree.see(item_id)
        return item_id

    def _play_result_media(self, result: Dict[str, Any]):
        self._open_result_media_with_player(result, 'default')

    def _get_open_with_options(self) -> List[Tuple[str, str]]:
        system = platform.system()
        if system == 'Darwin':
            return [
                ('系统默认', 'default'),
                ('QuickTime Player', 'mac_app:QuickTime Player'),
                ('IINA', 'mac_app:IINA'),
                ('VLC', 'mac_app:VLC'),
                ('MPV', 'mac_app:mpv'),
                ('选择其他播放器...', 'custom_picker'),
            ]
        if system == 'Windows':
            return [
                ('系统默认', 'default'),
                ('VLC', 'win_exe:vlc'),
                ('MPV', 'win_exe:mpv'),
                ('选择其他播放器...', 'custom_picker'),
            ]
        return [
            ('系统默认', 'default'),
            ('VLC', 'linux_cmd:vlc'),
            ('MPV', 'linux_cmd:mpv'),
            ('选择其他播放器...', 'custom_picker'),
        ]

    def _populate_open_with_menu(self, menu: tk.Menu, callback):
        for label, player_id in self._get_open_with_options():
            menu.add_command(label=label, command=lambda pid=player_id: callback(pid))

    def _choose_custom_player(self) -> Optional[str]:
        system = platform.system()
        if system == 'Darwin':
            app_path = filedialog.askdirectory(title='选择播放器应用（.app）')
            if not app_path:
                return None
            if not app_path.lower().endswith('.app'):
                messagebox.showwarning("提示", "请选择 .app 播放器应用")
                return None
            return f'custom_app:{app_path}'
        player_path = filedialog.askopenfilename(title='选择播放器可执行文件')
        if not player_path:
            return None
        return f'custom_exec:{player_path}'

    def _open_result_media_with_player(self, result: Dict[str, Any], player_id: str):
        file_path = result.get('file')
        if not file_path:
            messagebox.showerror("错误", "无法获取素材文件路径")
            return
        if not Path(file_path).exists():
            messagebox.showerror("错误", f"素材文件不存在:\n{file_path}")
            return
        selected_player = player_id
        if selected_player == 'custom_picker':
            selected_player = self._choose_custom_player()
            if not selected_player:
                return
        try:
            system = platform.system()
            if selected_player == 'default':
                if system == 'Darwin':
                    cmd = ['open', file_path]
                elif system == 'Windows':
                    os.startfile(file_path)  # type: ignore[attr-defined]
                    return
                else:
                    cmd = ['xdg-open', file_path]
            elif selected_player.startswith('mac_app:'):
                app_name = selected_player.split(':', 1)[1]
                cmd = ['open', '-a', app_name, file_path]
            elif selected_player.startswith('custom_app:'):
                app_path = selected_player.split(':', 1)[1]
                cmd = ['open', '-a', app_path, file_path]
            elif selected_player.startswith('win_exe:'):
                exe_name = selected_player.split(':', 1)[1]
                cmd = [exe_name, file_path]
            elif selected_player.startswith('linux_cmd:'):
                exe_name = selected_player.split(':', 1)[1]
                cmd = [exe_name, file_path]
            elif selected_player.startswith('custom_exec:'):
                exec_path = selected_player.split(':', 1)[1]
                cmd = [exec_path, file_path]
            else:
                messagebox.showerror("错误", f"不支持的播放器配置: {selected_player}")
                return

            subprocess.run(cmd, check=True, capture_output=True, text=True)
        except subprocess.CalledProcessError as e:
            error_message = (e.stderr or e.stdout or str(e)).strip()
            messagebox.showerror("错误", f"打开素材失败:\n{error_message}")
        except Exception as e:
            messagebox.showerror("错误", f"打开素材失败:\n{e}")

    def _reveal_result_media(self, result: Dict[str, Any]):
        file_path = result.get('file')
        if not file_path:
            messagebox.showerror("错误", "无法获取素材文件路径")
            return
        if not Path(file_path).exists():
            messagebox.showerror("错误", f"素材文件不存在:\n{file_path}")
            return
        try:
            subprocess.run(['open', '-R', file_path], check=True, capture_output=True, text=True)
        except subprocess.CalledProcessError as e:
            error_message = (e.stderr or e.stdout or str(e)).strip()
            messagebox.showerror("错误", f"在文件夹中显示失败:\n{error_message}")
        except Exception as e:
            messagebox.showerror("错误", f"在文件夹中显示失败:\n{e}")

    def _show_result_context_menu(self, event, tree: ttk.Treeview, result_items: Dict[str, Dict[str, Any]], menu: tk.Menu):
        item_id = self._select_tree_item_from_event(event, tree)
        if not item_id:
            return
        if not self._get_tree_result(tree, result_items, item_id):
            return
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _play_selected_manual_result(self, event):
        item_id = self._select_tree_item_from_event(event, self.result_tree)
        if not item_id:
            return 'break'
        result = self._get_tree_result(self.result_tree, self._result_tree_items, item_id)
        if result:
            self._play_result_media(result)
        return 'break'

    def _play_selected_monitor_result(self, event):
        item_id = self._select_tree_item_from_event(event, self.monitor_result_tree)
        if not item_id:
            return 'break'
        result = self._get_tree_result(self.monitor_result_tree, self._monitor_result_tree_items, item_id)
        if result:
            self._play_result_media(result)
        return 'break'

    def _reveal_selected_manual_result(self):
        result = self._get_tree_result(self.result_tree, self._result_tree_items)
        if result:
            self._reveal_result_media(result)

    def _reveal_selected_monitor_result(self):
        result = self._get_tree_result(self.monitor_result_tree, self._monitor_result_tree_items)
        if result:
            self._reveal_result_media(result)

    def _open_selected_manual_with_player(self, player_id: str):
        result = self._get_tree_result(self.result_tree, self._result_tree_items)
        if result:
            self._open_result_media_with_player(result, player_id)

    def _open_selected_monitor_with_player(self, player_id: str):
        result = self._get_tree_result(self.monitor_result_tree, self._monitor_result_tree_items)
        if result:
            self._open_result_media_with_player(result, player_id)

    def _extract_result_file_snapshot(self, result: Dict[str, Any]) -> Dict[str, Any]:
        diagnostics = result.get('details', {}).get('diagnostics', {})
        file_snapshot = diagnostics.get('file_snapshot')
        if isinstance(file_snapshot, dict):
            return file_snapshot
        return self._build_file_state(result.get('file', ''))

    def _review_record_matches_result(self, record: Dict[str, Any], result: Dict[str, Any]) -> bool:
        snapshot = self._extract_result_file_snapshot(result)
        if not snapshot:
            return False
        return (
            int(record.get('size_bytes', -1)) == int(snapshot.get('size_bytes', -2)) and
            str(record.get('modified_at') or '') == str(snapshot.get('modified_at') or '')
        )

    def _ensure_result_review_fields(self, result: Dict[str, Any]) -> Dict[str, Any]:
        result.setdefault('review_status', '')
        result.setdefault('review_timestamp', '')
        result.setdefault('review_note', '')
        result.setdefault('review_mode', '')
        record = self.review_records.get(str(result.get('file')))
        if record and self._review_record_matches_result(record, result):
            result['review_status'] = record.get('review_status', '') or ''
            result['review_timestamp'] = record.get('review_timestamp', '') or ''
            result['review_note'] = record.get('review_note', '') or ''
            result['review_mode'] = record.get('review_mode', '') or ''
        return result

    def _get_review_display(self, result: Dict[str, Any]) -> str:
        status = result.get('review_status') or ''
        if status == '通过':
            mode = result.get('review_mode') or 'manual'
            return '人工通过' if mode == 'manual' else f'{mode}通过'
        if status == '问题':
            mode = result.get('review_mode') or 'manual'
            return '人工问题' if mode == 'manual' else f'{mode}问题'
        return '未审核'

    def _matches_review_filter(self, result: Dict[str, Any], filter_value: str) -> bool:
        status = result.get('review_status') or ''
        if filter_value == '全部':
            return True
        if filter_value == '未审核':
            return not status
        if filter_value == '已判通过':
            return status == '通过'
        if filter_value == '已判问题':
            return status == '问题'
        return True

    def _get_review_summary_counts(self, results: List[Dict[str, Any]]) -> Dict[str, int]:
        summary = {'unreviewed': 0, 'passed': 0, 'problem': 0}
        for result in results:
            self._ensure_result_review_fields(result)
            status = result.get('review_status') or ''
            if status == '通过':
                summary['passed'] += 1
            elif status == '问题':
                summary['problem'] += 1
            else:
                summary['unreviewed'] += 1
        return summary

    def _result_row_values(self, result: Dict[str, Any], include_time: bool = False) -> Tuple[str, ...]:
        file_name = Path(result['file']).name
        issues = "; ".join(result.get('issues', []))
        tc = result.get('details', {}).get('timecodes_summary', {})
        timecodes = " | ".join(filter(None, [tc.get('bad_frames', ''), tc.get('glitch_frames', ''), tc.get('tearing_frames', '')]))
        values = [
            file_name,
            issues[:100] + "..." if len(issues) > 100 else issues,
            timecodes[:120] + "..." if len(timecodes) > 120 else timecodes,
            self._get_review_display(result),
        ]
        if include_time:
            values.append(result.get('detected_at', ''))
        return tuple(values)

    def _refresh_manual_result_tree(self):
        for item in self.result_tree.get_children():
            self.result_tree.delete(item)
        self._result_tree_items.clear()
        current_filter = self.manual_review_filter_var.get()
        for result in self.results:
            self._ensure_result_review_fields(result)
            if result.get('passed'):
                continue
            if not self._matches_review_filter(result, current_filter):
                continue
            item_id = self.result_tree.insert('', tk.END, values=self._result_row_values(result))
            self._result_tree_items[item_id] = result

    def _refresh_monitor_result_tree(self):
        for item in self.monitor_result_tree.get_children():
            self.monitor_result_tree.delete(item)
        self._monitor_result_tree_items.clear()
        current_filter = self.monitor_review_filter_var.get()
        for result in reversed(self.monitor_results):
            self._ensure_result_review_fields(result)
            if result.get('passed'):
                continue
            if not self._matches_review_filter(result, current_filter):
                continue
            item_id = self.monitor_result_tree.insert('', tk.END, values=self._result_row_values(result, include_time=True))
            self._monitor_result_tree_items[item_id] = result

    def _load_review_records(self):
        try:
            if not self.review_status_db.exists():
                return
            with open(self.review_status_db, 'r', encoding='utf-8') as f:
                data = json.load(f)
            records = data.get('records', {})
            if isinstance(records, dict):
                self.review_records = {
                    str(path): record for path, record in records.items()
                    if isinstance(record, dict)
                }
            self._log(f"已加载 {len(self.review_records)} 条人工审核记录")
        except Exception as e:
            self.review_records = {}
            self._log(f"加载人工审核记录失败: {e}", "WARN")

    def _save_review_records(self):
        try:
            data = {
                'records': self.review_records,
                'last_update': datetime.now().isoformat(),
                'total_count': len(self.review_records),
            }
            with open(self.review_status_db, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
        except Exception as e:
            self._log(f"保存人工审核记录失败: {e}", "ERROR")

    def _set_result_review_status(self, result: Dict[str, Any], status: str, note: Optional[str] = None):
        self._ensure_result_review_fields(result)
        result['review_status'] = status
        result['review_timestamp'] = datetime.now().isoformat()
        result['review_mode'] = 'manual'
        if note is not None:
            result['review_note'] = note.strip()
        snapshot = self._extract_result_file_snapshot(result)
        self.review_records[str(result.get('file'))] = {
            'review_status': result.get('review_status', ''),
            'review_timestamp': result.get('review_timestamp', ''),
            'review_note': result.get('review_note', ''),
            'review_mode': result.get('review_mode', 'manual'),
            'size_bytes': int(snapshot.get('size_bytes', 0) or 0),
            'modified_at': snapshot.get('modified_at', ''),
        }
        self._save_review_records()
        file_name = Path(result.get('file', '')).name
        note_suffix = f" | 备注: {result.get('review_note', '')}" if result.get('review_note') else ""
        self._log(f"人工审核: {file_name} -> {status}{note_suffix}")
        self._refresh_manual_result_tree()
        self._refresh_monitor_result_tree()

    def _edit_result_review_note(self, result: Dict[str, Any]):
        self._ensure_result_review_fields(result)
        note = simpledialog.askstring(
            "审核备注",
            f"为 {Path(result.get('file', '')).name} 输入审核备注:",
            initialvalue=result.get('review_note', ''),
            parent=self.root,
        )
        if note is None:
            return
        current_status = result.get('review_status') or ''
        if current_status:
            self._set_result_review_status(result, current_status, note=note)
        else:
            result['review_note'] = note.strip()
            result['review_timestamp'] = result.get('review_timestamp', '')
            snapshot = self._extract_result_file_snapshot(result)
            self.review_records[str(result.get('file'))] = {
                'review_status': '',
                'review_timestamp': result.get('review_timestamp', ''),
                'review_note': result.get('review_note', ''),
                'review_mode': result.get('review_mode', 'manual'),
                'size_bytes': int(snapshot.get('size_bytes', 0) or 0),
                'modified_at': snapshot.get('modified_at', ''),
            }
            self._save_review_records()
            self._log(f"更新审核备注: {Path(result.get('file', '')).name}")
            self._refresh_manual_result_tree()
            self._refresh_monitor_result_tree()

    def _mark_selected_manual_passed(self):
        result = self._get_tree_result(self.result_tree, self._result_tree_items)
        if result:
            self._set_result_review_status(result, '通过')

    def _mark_selected_manual_problem(self):
        result = self._get_tree_result(self.result_tree, self._result_tree_items)
        if result:
            self._set_result_review_status(result, '问题')

    def _edit_selected_manual_review_note(self):
        result = self._get_tree_result(self.result_tree, self._result_tree_items)
        if result:
            self._edit_result_review_note(result)

    def _mark_selected_monitor_passed(self):
        result = self._get_tree_result(self.monitor_result_tree, self._monitor_result_tree_items)
        if result:
            self._set_result_review_status(result, '通过')

    def _mark_selected_monitor_problem(self):
        result = self._get_tree_result(self.monitor_result_tree, self._monitor_result_tree_items)
        if result:
            self._set_result_review_status(result, '问题')

    def _edit_selected_monitor_review_note(self):
        result = self._get_tree_result(self.monitor_result_tree, self._monitor_result_tree_items)
        if result:
            self._edit_result_review_note(result)

    def _toggle_scan(self):
        """切换手动模式下的扫描状态"""
        if self.is_scanning:
            self._stop_scan()
        else:
            self._start_scan()

    def _set_manual_scan_button_state(self, scanning: bool, enabled: bool = True):
        """统一维护手动模式扫描按钮的文本和可用状态"""
        self.scan_toggle_button.config(
            text="停止扫描" if scanning else "开始扫描",
            state='normal' if enabled else 'disabled',
        )
    
    def _log(self, message: str, level: str = "INFO"):
        """增强日志记录，包含内存信息"""
        timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]
        mem_mb = get_memory_usage_mb()
        log_entry = f"[{timestamp}] [{level}] [MEM:{mem_mb:.0f}MB] {message}"
        self.runtime_logs.append(log_entry)
        
        # 同时输出到控制台（方便调试崩溃问题）
        print(log_entry, flush=True)
        
        # 如果内存超过阈值，记录警告
        if mem_mb > 2000:  # 超过2GB
            warning = f"[{timestamp}] [WARN] 内存使用过高: {mem_mb:.0f}MB"
            self.runtime_logs.append(warning)
            print(warning, flush=True)
    
    def _format_size(self, size_bytes: int) -> str:
        """格式化文件大小"""
        for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
            if size_bytes < 1024.0:
                return f"{size_bytes:.1f} {unit}"
            size_bytes /= 1024.0
        return f"{size_bytes:.1f} PB"

    def _sync_scanned_file_index(self):
        self.scanned_files_set = set(self.scanned_files_meta.keys())

    def _collect_file_state(self, file_path: str) -> Optional[Dict[str, Any]]:
        try:
            stat = Path(file_path).stat()
            return {
                'path': file_path,
                'size_bytes': int(stat.st_size),
                'modified_ns': int(getattr(stat, 'st_mtime_ns', int(stat.st_mtime * 1_000_000_000))),
                'modified_at': datetime.fromtimestamp(stat.st_mtime).isoformat(),
            }
        except Exception:
            return None

    def _matches_scanned_record(self, file_path: str, file_state: Dict[str, Any]) -> bool:
        record = self.scanned_files_meta.get(file_path)
        if not record:
            return False
        return (
            int(record.get('size_bytes', -1)) == int(file_state.get('size_bytes', -2)) and
            int(record.get('modified_ns', -1)) == int(file_state.get('modified_ns', -2))
        )

    def _remember_scanned_file(self, file_path: str, file_state: Dict[str, Any], result: Optional[Dict[str, Any]] = None):
        record = {
            'path': file_path,
            'size_bytes': int(file_state.get('size_bytes', 0)),
            'modified_ns': int(file_state.get('modified_ns', 0)),
            'modified_at': file_state.get('modified_at'),
            'scanned_at': datetime.now().isoformat(),
        }
        if result is not None:
            details = result.get('details', {})
            diagnostics = details.get('diagnostics', {})
            record.update({
                'passed': bool(result.get('passed')),
                'issue_count': int(details.get('issue_count', 0)),
                'failure_stage': diagnostics.get('failure_stage'),
            })
        self.scanned_files_meta[file_path] = record
        self._sync_scanned_file_index()

    def _recommend_worker_count_from_sizes(self, size_values: List[int]) -> int:
        max_size = max(size_values) if size_values else 0
        gb = max_size / (1024 ** 3) if max_size else 0.0
        if gb >= 300:
            return 1
        if gb >= 100:
            return 2
        if gb >= 40:
            return 3
        return 4

    def _recommend_worker_count_for_files(self, file_paths: List[str], size_lookup: Optional[Dict[str, int]] = None) -> int:
        size_values = []
        for file_path in file_paths:
            if size_lookup and file_path in size_lookup:
                size_values.append(int(size_lookup.get(file_path, 0)))
            else:
                file_state = self._collect_file_state(file_path)
                size_values.append(int(file_state.get('size_bytes', 0)) if file_state else 0)
        return self._recommend_worker_count_from_sizes(size_values)

    def _monitor_stability_window_seconds(self) -> int:
        return max(20, int(self.monitor_interval_var.get()) * 2)

    def _get_monitor_ready_files(self, current_files: List[str]) -> List[Tuple[str, Dict[str, Any]]]:
        now = time.time()
        stability_window = self._monitor_stability_window_seconds()
        ready_files = []
        current_set = set(current_files)

        for missing_path in list(self.monitor_pending_files.keys()):
            if missing_path not in current_set:
                self.monitor_pending_files.pop(missing_path, None)

        for file_path in current_files:
            file_state = self._collect_file_state(file_path)
            if not file_state:
                continue

            if self._matches_scanned_record(file_path, file_state):
                self.monitor_pending_files.pop(file_path, None)
                continue

            pending = self.monitor_pending_files.get(file_path)
            is_rescan = file_path in self.scanned_files_meta

            if not pending:
                self.monitor_pending_files[file_path] = {
                    **file_state,
                    'first_seen_ts': now,
                    'last_change_ts': now,
                    'unchanged_polls': 0,
                }
                state_label = "文件变化，等待稳定后重扫" if is_rescan else "发现新文件，等待稳定"
                self._log_monitor(f"{state_label}: {Path(file_path).name} ({self._format_size(file_state['size_bytes'])})")
                continue

            if (
                int(pending.get('size_bytes', -1)) != int(file_state.get('size_bytes', -2)) or
                int(pending.get('modified_ns', -1)) != int(file_state.get('modified_ns', -2))
            ):
                pending.update(file_state)
                pending['last_change_ts'] = now
                pending['unchanged_polls'] = 0
                continue

            pending['unchanged_polls'] = int(pending.get('unchanged_polls', 0)) + 1
            idle_seconds = now - float(pending.get('last_change_ts', now))
            if pending['unchanged_polls'] >= 2 and idle_seconds >= stability_window:
                ready_files.append((file_path, dict(file_state)))
                self.monitor_pending_files.pop(file_path, None)
                action = "重新进入扫描队列" if is_rescan else "文件已稳定，进入扫描队列"
                self._log_monitor(f"{action}: {Path(file_path).name} ({self._format_size(file_state['size_bytes'])}, 静置 {int(idle_seconds)}s)")

        return ready_files

    def _get_checker_paths(self) -> Dict[str, Any]:
        info = {
            'bundled_ffmpeg_dir': str(FFmpegInstaller.get_local_ffmpeg_dir()),
            'bundled_ffmpeg_present': FFmpegInstaller.check_local_ffmpeg(),
        }
        if self.checker:
            info['checker_ffmpeg_path'] = self.checker.ffmpeg_path
            info['checker_ffprobe_path'] = self.checker.ffprobe_path
        return info

    def _result_summary(self, result: Dict[str, Any]) -> Dict[str, Any]:
        details = result.get('details', {})
        return {
            'file': result.get('file'),
            'type': result.get('type'),
            'timestamp': result.get('timestamp'),
            'passed': result.get('passed'),
            'issues': result.get('issues', []),
            'issue_count': details.get('issue_count', 0),
            'auto_abort': details.get('auto_abort', False),
            'scan_seconds': details.get('scan_seconds', 0),
            'timecodes_summary': details.get('timecodes_summary', {}),
        }

    def _build_diagnostic_payload(self, mode: str) -> Dict[str, Any]:
        if mode == 'monitor':
            results = list(self.monitor_results)
            logs = list(self.monitor_runtime_logs)
            session = {
                'mode': 'monitor',
                'path': self.monitor_path.get(),
                'recursive': self.monitor_recursive_var.get(),
                'interval_seconds': self.monitor_interval_var.get(),
                'stability_window_seconds': self._monitor_stability_window_seconds(),
                'is_monitoring': self.is_monitoring,
                'monitor_count': self.monitor_count,
                'monitor_issue_count': self.monitor_issue_count,
                'scanned_files_count': len(self.scanned_files_set),
                'pending_files_count': len(self.monitor_pending_files),
                'started_at': datetime.fromtimestamp(self.monitor_start_time).isoformat() if self.monitor_start_time > 0 else None,
            }
        else:
            results = list(self.results)
            logs = list(self.runtime_logs)
            session = {
                'mode': 'manual',
                'path': self.scan_path.get(),
                'recursive': self.recursive_var.get(),
                'is_scanning': self.is_scanning,
                'total_files': self.total_files,
                'scanned_files': self.scanned_files,
                'total_size_bytes': self.total_size,
                'scanned_size_bytes': self.scanned_size,
                'started_at': datetime.fromtimestamp(self.scan_start_time).isoformat() if self.scan_start_time > 0 else None,
            }

        failed_results = [result for result in results if not result.get('passed')]
        passed_count = sum(1 for result in results if result.get('passed'))

        return {
            'exported_at': datetime.now().isoformat(),
            'app': {
                'name': 'MediaChecker',
                'version': VERSION,
                'cwd': os.getcwd(),
                'frozen': bool(getattr(sys, 'frozen', False)),
                'python_version': sys.version,
                'platform': {
                    'system': platform.system(),
                    'release': platform.release(),
                    'version': platform.version(),
                    'machine': platform.machine(),
                },
                'memory_mb': round(get_memory_usage_mb(), 2),
                'ffmpeg': self._get_checker_paths(),
            },
            'session': session,
            'summary': {
                'total_results': len(results),
                'passed_results': passed_count,
                'failed_results': len(failed_results),
            },
            'logs': logs,
            'results_summary': [self._result_summary(result) for result in results],
            'failed_results': failed_results,
        }

    def _export_diagnostics(self, mode: str):
        payload = self._build_diagnostic_payload(mode)
        if not payload['logs'] and not payload['results_summary']:
            messagebox.showwarning("警告", "没有可导出的诊断信息")
            return

        file_path = filedialog.asksaveasfilename(
            title="保存诊断信息",
            defaultextension=".json",
            filetypes=[("JSON 文件", "*.json"), ("文本文件", "*.txt"), ("所有文件", "*.*")],
        )
        if not file_path:
            return

        try:
            with open(file_path, 'w', encoding='utf-8') as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            if mode == 'monitor':
                self._log_monitor(f"诊断信息已导出: {file_path}")
            else:
                self._log(f"诊断信息已导出: {file_path}")
            messagebox.showinfo("成功", f"诊断信息已保存至:\n{file_path}")
        except Exception as e:
            messagebox.showerror("错误", f"导出诊断信息失败: {e}")

    def _export_manual_diagnostics(self):
        self._export_diagnostics('manual')

    def _export_monitor_diagnostics(self):
        self._export_diagnostics('monitor')
    
    def _format_duration(self, seconds: float) -> str:
        """格式化时长"""
        if seconds < 60:
            return f"{seconds:.1f}秒"
        elif seconds < 3600:
            minutes = int(seconds // 60)
            secs = int(seconds % 60)
            return f"{minutes}分{secs}秒"
        else:
            hours = int(seconds // 3600)
            minutes = int((seconds % 3600) // 60)
            secs = int(seconds % 60)
            return f"{hours}时{minutes}分{secs}秒"
    
    def _start_scan(self):
        """开始扫描"""
        path = self.scan_path.get()
        if not path:
            messagebox.showwarning("警告", "请选择扫描路径")
            return
        
        if not Path(path).exists():
            messagebox.showerror("错误", f"路径不存在: {path}")
            return
        
        # 重置状态
        self.is_scanning = True
        self.stop_event.clear()  # 清除停止标志
        self.results = []
        self.scanned_files = 0
        self.scanned_size = 0
        self.file_sizes = {}
        self.scan_start_time = time.time()
        self.current_file_size = 0
        self.current_file_start_time = 0.0
        self.runtime_logs = []
        
        # 清空结果列表
        for item in self.result_tree.get_children():
            self.result_tree.delete(item)
        self._result_tree_items.clear()
        
        # 更新按钮状态
        self._set_manual_scan_button_state(scanning=True, enabled=True)
        self.export_button.config(state='disabled')
        self.export_log_button.config(state='disabled')
        self.browse_button.config(state='disabled')
        
        # 更新检测器参数
        try:
            self.checker = MediaChecker(
                workers=1,
                use_gpu=False,
                scan_profile='fast',
                issue_abort_threshold=10
            )
        except Exception as e:
            messagebox.showerror("错误", str(e))
            self._reset_ui()
            return
        
        # 更新状态
        self.status_label.config(text="扫描中...")
        self.progress_bar['value'] = 0
        self._schedule_progress_tick()
        
        self._log(f"开始扫描: {path}")
        self._log(f"参数: workers=auto, recursive={self.recursive_var.get()}, scan_profile=fast, issue_abort_threshold=10, gpu=off")
        
        # 启动扫描线程
        self.scan_thread = threading.Thread(target=self._scan_worker, args=(path,), daemon=True)
        self.scan_thread.start()

    def _schedule_progress_tick(self):
        if not self.is_scanning:
            return
        display_size = self.scanned_size
        if self.current_file_size > 0 and self.total_size > 0:
            elapsed = max(0.0, time.time() - self.current_file_start_time)
            scanned_elapsed = max(0.001, time.time() - self.scan_start_time)
            historic_throughput = (self.scanned_size / scanned_elapsed) if self.scanned_size > 0 else 0.0
            fallback_throughput = self.current_file_size / 180.0
            throughput = max(historic_throughput, fallback_throughput, 1024 * 1024)
            estimated_current = min(self.current_file_size * 0.999, elapsed * throughput)
            display_size = min(self.total_size, self.scanned_size + estimated_current)
        progress_percent = (display_size / self.total_size * 100) if self.total_size > 0 else 0
        if self.current_file_size > 0 and progress_percent >= 98.5:
            if self.progress_bar.cget('mode') != 'indeterminate':
                self.progress_bar.configure(mode='indeterminate')
                self.progress_bar.start(20)
            self.progress_info_label.config(text=f"{progress_percent:.1f}% (深度分析中)")
        else:
            if self.progress_bar.cget('mode') != 'determinate':
                self.progress_bar.stop()
                self.progress_bar.configure(mode='determinate')
            self.progress_bar['value'] = progress_percent
            self.progress_info_label.config(text=f"{progress_percent:.1f}%")
        self.size_label.config(text=f"大小: {self._format_size(int(display_size))} / {self._format_size(self.total_size)}")
        self.root.after(300, self._schedule_progress_tick)
    
    def _stop_scan(self):
        """停止扫描"""
        if self.is_scanning:
            self.stop_event.set()  # 立即设置停止标志
            
            # 终止所有活跃的 checker 实例中的 ffmpeg 进程
            with self._checkers_lock:
                for checker in self._active_checkers:
                    try:
                        checker.stop()
                    except Exception as e:
                        print(f"终止 checker 失败: {e}")
                self._active_checkers.clear()
            
            if self.checker:
                self.checker.stop()  # 终止主 checker 的 ffmpeg 进程
            
            # 强制终止所有 ffmpeg 进程（确保立即停止）
            self._kill_all_ffmpeg()
            
            self.status_label.config(text="已停止")
            self._set_manual_scan_button_state(scanning=False, enabled=False)
            self._log("用户请求停止扫描")
    
    def _kill_all_ffmpeg(self):
        """强制终止所有 ffmpeg 进程"""
        import signal
        try:
            # 使用 pkill 终止所有 ffmpeg 进程
            subprocess.run(['pkill', '-9', '-f', 'ffmpeg'], 
                          capture_output=True, timeout=2)
            self._log("已强制终止所有 ffmpeg 进程")
        except Exception as e:
            self._log(f"终止 ffmpeg 进程时出错: {e}", "WARN")
    
    def _check_single_manual_file(self, file_path: str) -> Optional[Dict[str, Any]]:
        """检查单个文件（供线程池调用）- 每个线程使用独立的 MediaChecker 实例"""
        # 第一次检查：快速返回
        if self.stop_event.is_set():
            return None
        
        # 为每个线程创建独立的 MediaChecker 实例（线程安全）
        local_checker = MediaChecker(
            workers=1,
            use_gpu=False,
            scan_profile='fast',
            issue_abort_threshold=10
        )
        
        # 将 checker 添加到活跃列表（加锁）
        with self._checkers_lock:
            # 第二次检查：确保在添加到列表前没有被停止
            if self.stop_event.is_set():
                return None
            self._active_checkers.append(local_checker)
        
        try:
            # 第三次检查：在启动 ffmpeg 前
            if self.stop_event.is_set():
                return None
                
            file_size = self.file_sizes.get(file_path, 0)
            self._log(f"检测文件: {Path(file_path).name} ({self._format_size(file_size)})")
            
            result = local_checker.check_file(file_path, self.stop_event)
            
            if result:
                self._log(
                    f"完成: {Path(file_path).name} | passed={result.get('passed')} | "
                    f"issues={result.get('details', {}).get('issue_count', 0)} | "
                    f"seconds={result.get('details', {}).get('scan_seconds', 0):.1f}"
                )
            return result
            
        except Exception as e:
            self._log(f"检查失败: {Path(file_path).name} - {e}", "ERROR")
            return {
                'file': file_path,
                'type': 'video',
                'timestamp': datetime.now().isoformat(),
                'issues': [f'检查异常: {str(e)[:100]}'],
                'details': {},
                'passed': False
            }
        finally:
            # 从活跃列表中移除
            with self._checkers_lock:
                try:
                    self._active_checkers.remove(local_checker)
                except ValueError:
                    pass
    
    def _scan_worker(self, path: str):
        """扫描工作线程 - 支持并发处理"""
        try:
            self._log(f"扫描线程启动", "INFO")
            
            # 只查找视频文件
            video_exts = {'.mp4', '.mov', '.avi', '.mkv', '.mxf', '.wmv', '.flv', '.webm', '.m4v'}
            
            scan_path = Path(path)
            recursive = self.recursive_var.get()
            
            self._log(f"开始收集文件列表: {path}, recursive={recursive}")
            
            # 过滤函数：排除 macOS 资源派生文件（._开头）和其他隐藏文件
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
            
            if recursive:
                files = [str(f) for f in scan_path.rglob('*') if is_valid_video(f)]
            else:
                files = [str(f) for f in scan_path.glob('*') if is_valid_video(f)]
            
            if not files:
                self._log("未找到视频文件", "WARN")
                self.root.after(0, lambda: messagebox.showinfo("提示", "未找到视频文件"))
                self.root.after(0, self._reset_ui)
                return
            
            # 计算总文件大小
            self.total_files = len(files)
            self.total_size = 0
            
            self._log(f"计算文件大小: 共{self.total_files}个文件")
            
            for file_path in files:
                try:
                    size = os.path.getsize(file_path)
                    self.file_sizes[file_path] = size
                    self.total_size += size
                except Exception as e:
                    self._log(f"获取文件大小失败: {file_path} - {e}", "WARN")
                    self.file_sizes[file_path] = 0
            
            self._log(f"找到 {self.total_files} 个视频文件, 总大小: {self._format_size(self.total_size)}")
            
            # 更新初始进度
            self.root.after(0, self._update_progress_init)
            
            # ============ 并发处理部分 ============
            workers_count = self._recommend_worker_count_for_files(files, self.file_sizes)
            self._log(f"使用 {workers_count} 个并发线程处理文件")
            
            completed_count = 0
            
            with ThreadPoolExecutor(max_workers=workers_count) as executor:
                # 提交所有任务
                future_to_file = {}
                for file_path in files:
                    if self.stop_event.is_set():
                        break
                    future = executor.submit(self._check_single_manual_file, file_path)
                    future_to_file[future] = file_path
                
                # 处理完成的任务
                for future in as_completed(future_to_file):
                    if self.stop_event.is_set():
                        self._log("收到停止信号，取消剩余任务", "WARN")
                        executor.shutdown(wait=False, cancel_futures=True)
                        break
                    
                    file_path = future_to_file[future]
                    try:
                        result = future.result()
                        if result:
                            with self._results_lock:
                                self.results.append(result)
                                completed_count += 1
                            
                            # 更新进度
                            file_size = self.file_sizes.get(file_path, 0)
                            with self._results_lock:
                                self.scanned_files = completed_count
                                self.scanned_size += file_size
                            
                            # 线程安全的 UI 更新
                            self.root.after(0, lambda r=result: self._update_result(r))
                            
                    except Exception as e:
                        self._log(f"任务执行异常: {Path(file_path).name} - {e}", "ERROR")
                    
                    # 每50个文件检查一次内存
                    if completed_count % 50 == 0 and completed_count > 0:
                        mem_mb = get_memory_usage_mb()
                        self._log(f"进度检查点: 已处理 {completed_count}/{self.total_files} 文件, 内存: {mem_mb:.0f}MB")
            
            # 扫描完成
            if not self.stop_event.is_set():
                self._log(f"扫描完成，共处理 {completed_count} 个文件")
                self.root.after(0, self._scan_complete)
            else:
                self.root.after(0, self._reset_ui)
                
        except Exception as e:
            error_trace = traceback.format_exc()
            self._log(f"扫描线程崩溃: {e}\n{error_trace}", "CRITICAL")
            self.root.after(0, lambda: messagebox.showerror("错误", f"扫描失败: {e}\n\n详细信息请查看日志"))
            self.root.after(0, self._reset_ui)
    
    def _update_progress_init(self):
        """初始化进度显示"""
        self.file_count_label.config(text=f"文件: 0/{self.total_files}")
        self.size_label.config(text=f"大小: {self._format_size(0)} / {self._format_size(self.total_size)}")
        self.passed_label.config(text="通过: 0")
        self.failed_label.config(text="问题: 0")
    
    def _update_result(self, result: Dict[str, Any]):
        """更新单个文件结果"""
        self._ensure_result_review_fields(result)

        if not result['passed']:
            self._refresh_manual_result_tree()
        
        # 更新进度条
        progress_percent = (self.scanned_size / self.total_size * 100) if self.total_size > 0 else 0
        if self.progress_bar.cget('mode') != 'determinate':
            self.progress_bar.stop()
            self.progress_bar.configure(mode='determinate')
        self.progress_bar['value'] = progress_percent
        
        # 更新进度信息
        self.file_count_label.config(text=f"文件: {self.scanned_files}/{self.total_files}")
        self.size_label.config(text=f"大小: {self._format_size(self.scanned_size)} / {self._format_size(self.total_size)}")
        self.progress_info_label.config(text=f"{progress_percent:.1f}%")
        
        # 更新统计
        passed = sum(1 for r in self.results if r['passed'])
        failed = len(self.results) - passed
        self.passed_label.config(text=f"通过: {passed}")
        self.failed_label.config(text=f"问题: {failed}")
        
        # 日志
        status_icon = "✓" if result['passed'] else "✗"
        self._log(f"{status_icon} {Path(result['file']).name}")
        if not result['passed']:
            for issue in result['issues']:
                self._log(f"    ⚠ {issue}")
    
    def _scan_complete(self):
        """扫描完成"""
        self.is_scanning = False
        
        # 计算总用时
        total_time = time.time() - self.scan_start_time if self.scan_start_time > 0 else 0
        time_str = self._format_duration(total_time)
        
        # 更新状态
        self.status_label.config(text="扫描完成")
        self.progress_bar.stop()
        self.progress_bar.configure(mode='determinate')
        self.progress_bar['value'] = 100
        self.progress_info_label.config(text="100%")
        
        # 更新按钮
        self._set_manual_scan_button_state(scanning=False, enabled=True)
        self.export_button.config(state='normal')
        self.export_log_button.config(state='normal')
        self.browse_button.config(state='normal')
        
        # 统计
        total = len(self.results)
        passed = sum(1 for r in self.results if r['passed'])
        failed = total - passed
        
        # 更新问题标签，添加总用时
        self.failed_label.config(text=f"问题: {failed}")
        self.time_label.config(text=f"总用时: {time_str}")
        
        self._log(f"扫描完成! 总计: {total}, 通过: {passed}, 问题: {failed}, 总用时: {time_str}")
        
        # 显示提示
        if failed > 0:
            messagebox.showwarning("扫描完成", f"扫描完成!\n\n总计: {total} 个文件\n通过: {passed} 个\n问题: {failed} 个\n总用时: {time_str}")
        else:
            messagebox.showinfo("扫描完成", f"扫描完成!\n\n总计: {total} 个文件\n全部通过!\n总用时: {time_str}")
    
    def _reset_ui(self):
        """重置 UI 状态"""
        self.is_scanning = False
        
        # 计算总用时
        total_time = time.time() - self.scan_start_time if self.scan_start_time > 0 else 0
        time_str = self._format_duration(total_time)
        
        self.status_label.config(text=f"已停止 - 总用时: {time_str}")
        self.current_file_size = 0
        self.current_file_start_time = 0.0
        self.progress_bar.stop()
        self.progress_bar.configure(mode='determinate')
        self._set_manual_scan_button_state(scanning=False, enabled=True)
        self.export_button.config(state='normal' if self.results else 'disabled')
        self.export_log_button.config(state='normal' if self.runtime_logs else 'disabled')
        self.browse_button.config(state='normal')
        
        # 显示总用时
        if self.results:
            self.time_label.config(text=f"总用时: {time_str}")
            self._log(f"用户中断扫描，已处理 {len(self.results)} 个文件，总用时: {time_str}")
    
    def _show_detail(self, event=None):
        """显示文件详情"""
        result = self._get_tree_result(self.result_tree, self._result_tree_items)
        if result:
            self._show_detail_dialog(result)
    
    def _show_detail_dialog(self, result: Dict[str, Any]):
        """显示详情对话框"""
        self._ensure_result_review_fields(result)
        dialog = tk.Toplevel(self.root)
        dialog.title(f"文件详情 - {Path(result['file']).name}")
        dialog.geometry("700x500")
        dialog.transient(self.root)
        
        # 创建文本框
        text = scrolledtext.ScrolledText(dialog, wrap=tk.WORD, padx=10, pady=10)
        text.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        def render_detail():
            text.config(state='normal')
            text.delete('1.0', tk.END)
            text.insert(tk.END, f"文件: {result['file']}\n")
            text.insert(tk.END, f"类型: {result['type']}\n")
            text.insert(tk.END, f"机器检测: {'通过' if result['passed'] else '有问题'}\n")
            text.insert(tk.END, f"审核状态: {self._get_review_display(result)}\n")
            if result.get('review_timestamp'):
                text.insert(tk.END, f"审核时间: {result['review_timestamp']}\n")
            if result.get('review_note'):
                text.insert(tk.END, f"审核备注: {result['review_note']}\n")
            text.insert(tk.END, f"检测时间: {result['timestamp']}\n")
            text.insert(tk.END, "\n" + "=" * 60 + "\n\n")

            if 'media_info' in result.get('details', {}):
                info = result['details']['media_info']
                text.insert(tk.END, "媒体信息:\n")
                if info.get('duration'):
                    text.insert(tk.END, f"  时长: {info['duration']:.1f} 秒\n")
                if info.get('video_codec'):
                    text.insert(tk.END, f"  视频编码: {info['video_codec']}\n")
                    text.insert(tk.END, f"  分辨率: {info['width']}x{info['height']}\n")
                    if info.get('fps'):
                        text.insert(tk.END, f"  帧率: {info['fps']:.2f} fps\n")
                if info.get('audio_codec'):
                    text.insert(tk.END, f"  音频编码: {info['audio_codec']}\n")
                if info.get('bit_rate'):
                    text.insert(tk.END, f"  比特率: {info['bit_rate'] / 1000:.0f} kbps\n")
                text.insert(tk.END, "\n")

            if result['issues']:
                text.insert(tk.END, "问题列表:\n")
                for i, issue in enumerate(result['issues'], 1):
                    text.insert(tk.END, f"  {i}. {issue}\n")
                text.insert(tk.END, "\n")

            details = result.get('details', {})
            timecodes = details.get('timecodes_summary', {})
            if any(timecodes.values()):
                text.insert(tk.END, "问题时间码:\n")
                if timecodes.get('bad_frames'):
                    text.insert(tk.END, f"  - 坏帧: {timecodes['bad_frames']}\n")
                if timecodes.get('glitch_frames'):
                    text.insert(tk.END, f"  - 花帧: {timecodes['glitch_frames']}\n")
                if timecodes.get('tearing_frames'):
                    text.insert(tk.END, f"  - 撕裂帧: {timecodes['tearing_frames']}\n")
                text.insert(tk.END, "\n")

            glitch_frames = details.get('glitch_frames', {})
            if glitch_frames.get('black_segments'):
                text.insert(tk.END, "黑场异常片段:\n")
                for seg in glitch_frames['black_segments'][:20]:
                    text.insert(tk.END, f"  - {seg['start_tc']} ~ {seg['end_tc']} (时长: {seg['duration']:.3f}s)\n")
                text.insert(tk.END, "\n")

            if glitch_frames.get('freeze_segments'):
                text.insert(tk.END, "冻结异常片段:\n")
                for seg in glitch_frames['freeze_segments'][:20]:
                    text.insert(tk.END, f"  - {seg['start_tc']} ~ {seg['end_tc']} (时长: {seg['duration']:.3f}s)\n")
                text.insert(tk.END, "\n")

            text.config(state='disabled')

        render_detail()

        button_row = ttk.Frame(dialog)
        button_row.pack(fill=tk.X, padx=10, pady=(0, 10))
        ttk.Button(button_row, text="播放素材", command=lambda: self._play_result_media(result)).pack(side=tk.LEFT)
        ttk.Button(button_row, text="标记为通过", command=lambda: (self._set_result_review_status(result, '通过'), render_detail())).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(button_row, text="标记为问题", command=lambda: (self._set_result_review_status(result, '问题'), render_detail())).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(button_row, text="编辑备注", command=lambda: (self._edit_result_review_note(result), render_detail())).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(button_row, text="关闭", command=dialog.destroy).pack(side=tk.RIGHT)
    
    def _export_report(self):
        """导出报告"""
        if not self.results:
            messagebox.showwarning("警告", "没有扫描结果")
            return
        
        # 选择保存路径
        file_path = filedialog.asksaveasfilename(
            title="保存报告",
            defaultextension=".txt",
            filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")]
        )
        
        if not file_path:
            return
        
        try:
            # 生成报告
            total = len(self.results)
            passed = sum(1 for r in self.results if r['passed'])
            failed = total - passed
            flagged_results = [r for r in self.results if not r['passed']]
            review_summary = self._get_review_summary_counts(flagged_results)
            
            with open(file_path, 'w', encoding='utf-8') as f:
                f.write("=" * 80 + "\n")
                f.write("媒体素材检测报告\n")
                f.write(f"生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
                f.write("=" * 80 + "\n\n")
                f.write(f"总计: {total} 个文件\n")
                f.write(f"通过: {passed} 个\n")
                f.write(f"问题: {failed} 个\n\n")
                if failed > 0:
                    f.write("人工审核统计:\n")
                    f.write(f"  - 未审核: {review_summary['unreviewed']} 个\n")
                    f.write(f"  - 人工通过: {review_summary['passed']} 个\n")
                    f.write(f"  - 人工问题: {review_summary['problem']} 个\n\n")
                
                if failed > 0:
                    f.write("-" * 80 + "\n")
                    f.write("问题文件详情:\n")
                    f.write("-" * 80 + "\n\n")
                    
                    for result in self.results:
                        if not result['passed']:
                            self._ensure_result_review_fields(result)
                            f.write(f"文件: {result['file']}\n")
                            f.write(f"类型: {result['type']}\n")
                            f.write(f"审核状态: {self._get_review_display(result)}\n")
                            if result.get('review_note'):
                                f.write(f"审核备注: {result['review_note']}\n")
                            
                            if result['issues']:
                                f.write("问题:\n")
                                for issue in result['issues']:
                                    f.write(f"  - {issue}\n")
                            timecodes = result.get('details', {}).get('timecodes_summary', {})
                            if any(timecodes.values()):
                                f.write("时间码:\n")
                                if timecodes.get('bad_frames'):
                                    f.write(f"  - 坏帧: {timecodes['bad_frames']}\n")
                                if timecodes.get('glitch_frames'):
                                    f.write(f"  - 花帧: {timecodes['glitch_frames']}\n")
                                if timecodes.get('tearing_frames'):
                                    f.write(f"  - 撕裂帧: {timecodes['tearing_frames']}\n")
                            
                            f.write("\n")
                
                f.write("=" * 80 + "\n")
                f.write("检测完成\n")
                f.write("=" * 80 + "\n")
            
            self._log(f"报告已导出: {file_path}")
            messagebox.showinfo("成功", f"报告已保存至:\n{file_path}")
            
        except Exception as e:
            messagebox.showerror("错误", f"导出失败: {e}")

    def _export_runtime_log(self):
        self._export_manual_diagnostics()
    
    # ==================== 自动监控模式相关方法 ====================
    
    def _load_scanned_files(self):
        """加载已扫描文件记录"""
        try:
            if self.scanned_files_db.exists():
                with open(self.scanned_files_db, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    loaded_meta = {}
                    if isinstance(data.get('scanned_files_meta'), dict):
                        loaded_meta = {
                            str(path): meta
                            for path, meta in data.get('scanned_files_meta', {}).items()
                            if isinstance(meta, dict)
                        }
                    else:
                        legacy_files = data.get('scanned_files', [])
                        if isinstance(legacy_files, list):
                            loaded_meta = {
                                str(path): {'path': str(path), 'legacy': True}
                                for path in legacy_files
                                if isinstance(path, str)
                            }
                    self.scanned_files_meta = loaded_meta
                    self._sync_scanned_file_index()
                    self._log(f"已加载 {len(self.scanned_files_set)} 个已扫描文件记录")
        except Exception as e:
            self._log(f"加载扫描记录失败: {e}", "WARN")
            self.scanned_files_meta = {}
            self._sync_scanned_file_index()
    
    def _save_scanned_files(self):
        """保存已扫描文件记录"""
        try:
            with self._monitor_lock:
                data = {
                    'scanned_files': list(self.scanned_files_set),
                    'scanned_files_meta': self.scanned_files_meta,
                    'last_update': datetime.now().isoformat(),
                    'total_count': len(self.scanned_files_set)
                }
            
            with open(self.scanned_files_db, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
        except Exception as e:
            self._log(f"保存扫描记录失败: {e}", "ERROR")
    
    def _reset_scanned_files(self):
        """重置已扫描文件记录"""
        if messagebox.askyesno("确认", "确定要清空所有已扫描文件记录吗？\n\n这将导致所有文件都会被重新检测。"):
            with self._monitor_lock:
                self.scanned_files_meta = {}
                self.monitor_pending_files = {}
                self._sync_scanned_file_index()
            self._save_scanned_files()
            self._log_monitor("已清空扫描记录")
            messagebox.showinfo("成功", "扫描记录已清空")
    
    def _browse_monitor_path(self):
        """浏览选择监控路径"""
        path = filedialog.askdirectory(title="选择监控路径")
        if path:
            self.monitor_path.set(path)
    
    def _log_monitor(self, message: str, level: str = "INFO"):
        """记录监控日志"""
        timestamp = datetime.now().strftime('%H:%M:%S')
        log_entry = f"[{timestamp}] [{level}] {message}"
        self.monitor_runtime_logs.append(log_entry)
        
        # 更新日志文本框
        self.monitor_log_text.config(state='normal')
        self.monitor_log_text.insert(tk.END, log_entry + "\n")
        self.monitor_log_text.see(tk.END)
        self.monitor_log_text.config(state='disabled')
    
    def _toggle_monitor(self):
        """切换监控状态"""
        if self.is_monitoring:
            self._stop_monitor()
        else:
            self._start_monitor()
    
    def _start_monitor(self):
        """启动自动监控"""
        path = self.monitor_path.get()
        if not path:
            messagebox.showwarning("警告", "请选择监控路径")
            return
        
        if not Path(path).exists():
            messagebox.showerror("错误", f"路径不存在: {path}")
            return
        
        # 重置状态
        self.is_monitoring = True
        self.monitor_stop_event.clear()
        self.monitor_start_time = time.time()
        
        # 注意：不清空已扫描文件集合，保留持久化记录
        # 只清空当前会话的结果
        self.monitor_results = []
        self.monitor_runtime_logs = []
        self.monitor_pending_files = {}
        self._monitor_result_tree_items.clear()
        self.monitor_count = 0
        self.monitor_issue_count = 0
        
        # 更新按钮状态
        self.toggle_monitor_button.config(text="停止监控")
        self.monitor_browse_button.config(state='disabled')
        self.export_monitor_button.config(state='disabled')
        self.export_monitor_log_button.config(state='disabled')
        
        # 更新状态标签
        self.monitor_status_label.config(text="状态: 监控中...", foreground='green')
        
        # 清空日志
        self.monitor_log_text.config(state='normal')
        self.monitor_log_text.delete(1.0, tk.END)
        self.monitor_log_text.config(state='disabled')
        for item in self.monitor_result_tree.get_children():
            self.monitor_result_tree.delete(item)
        
        self._log_monitor(f"启动监控: {path}")
        self._log_monitor(f"监控间隔: {self.monitor_interval_var.get()} 秒")
        self._log_monitor(f"递归模式: {'是' if self.monitor_recursive_var.get() else '否'}")
        self._log_monitor(f"已记录文件: {len(self.scanned_files_set)} 个")
        
        # 启动监控线程
        self.monitor_thread = threading.Thread(target=self._monitor_worker, args=(path,), daemon=True)
        self.monitor_thread.start()
        
        # 启动运行时长更新
        self._update_monitor_uptime()
        
        self._log_monitor("监控线程已启动")
    
    def _stop_monitor(self):
        """停止自动监控"""
        if self.is_monitoring:
            self.monitor_stop_event.set()
            self.is_monitoring = False
            
            # 终止所有活跃的 checker 实例中的 ffmpeg 进程
            with self._monitor_checkers_lock:
                for checker in self._monitor_active_checkers:
                    try:
                        checker.stop()
                    except Exception as e:
                        print(f"终止监控 checker 失败: {e}")
                self._monitor_active_checkers.clear()
            
            # 强制终止所有 ffmpeg 进程
            self._kill_all_ffmpeg()
            
            # 更新按钮状态
            self.toggle_monitor_button.config(text="启动监控")
            self.monitor_browse_button.config(state='normal')
            self.export_monitor_button.config(state='normal' if self.monitor_results else 'disabled')
            self.export_monitor_log_button.config(state='normal' if self.monitor_runtime_logs or self.monitor_results else 'disabled')
            
            # 更新状态标签
            self.monitor_status_label.config(text="状态: 已停止", foreground='orange')
            
            self._log_monitor("监控已停止")
    
    def _check_single_monitor_file(self, file_path: str, file_state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """检测单个文件（用于多线程）"""
        # 第一次检查：快速返回
        if self.monitor_stop_event.is_set():
            return None
        
        file_name = Path(file_path).name
        self._log_monitor(f"检测文件: {file_name} ({self._format_size(file_state.get('size_bytes', 0))})")
        
        # 创建独立的检测器实例
        local_checker = MediaChecker(
            workers=1,
            use_gpu=False,
            scan_profile='fast',
            issue_abort_threshold=10
        )
        
        # 将 checker 添加到活跃列表（加锁）
        with self._monitor_checkers_lock:
            # 第二次检查：确保在添加到列表前没有被停止
            if self.monitor_stop_event.is_set():
                return None
            self._monitor_active_checkers.append(local_checker)
        
        try:
            # 第三次检查：在启动 ffmpeg 前
            if self.monitor_stop_event.is_set():
                return None
                
            result = local_checker.check_file(file_path, self.monitor_stop_event)
            
            if result:
                result['detected_at'] = datetime.now().strftime('%H:%M:%S')
                # 线程安全地记录已扫描
                with self._monitor_lock:
                    self._remember_scanned_file(file_path, file_state, result)
                    self.monitor_results.append(result)
                    self.monitor_count += 1
                    
                    if not result['passed']:
                        self.monitor_issue_count += 1
                        self._log_monitor(f"✗ 发现问题: {file_name}", "WARN")
                    else:
                        self._log_monitor(f"✓ 通过: {file_name}")
                
                # 保存记录
                self._save_scanned_files()
                
                # 更新 UI（必须在主线程）
                self.root.after(0, lambda r=result: self._update_monitor_result(r))
                
                return result
        except Exception as e:
            self._log_monitor(f"检测失败: {file_name} - {e}", "ERROR")
            with self._monitor_lock:
                self._remember_scanned_file(file_path, file_state)
            self._save_scanned_files()
        finally:
            # 从活跃列表中移除
            with self._monitor_checkers_lock:
                try:
                    self._monitor_active_checkers.remove(local_checker)
                except ValueError:
                    pass
        
        return None
    
    def _monitor_worker(self, path: str):
        """监控工作线程"""
        try:
            video_exts = {'.mp4', '.mov', '.avi', '.mkv', '.mxf', '.wmv', '.flv', '.webm', '.m4v'}
            scan_path = Path(path)
            recursive = self.monitor_recursive_var.get()
            interval = self.monitor_interval_var.get()
            
            # 过滤函数：排除 macOS 资源派生文件（._开头）和其他隐藏文件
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
            
            self._log_monitor("开始轮询文件变化，新增或变化的文件会在稳定后自动扫描")
            check_count = 0
            while not self.monitor_stop_event.is_set():
                check_count += 1
                self._log_monitor(f"第 {check_count} 次检查...")
                
                # 获取当前文件列表
                if recursive:
                    current_files = [str(f) for f in scan_path.rglob('*') if is_valid_video(f)]
                else:
                    current_files = [str(f) for f in scan_path.glob('*') if is_valid_video(f)]
                
                ready_files = self._get_monitor_ready_files(current_files)
                
                if ready_files:
                    workers_count = self._recommend_worker_count_from_sizes(
                        [int(file_state.get('size_bytes', 0)) for _, file_state in ready_files]
                    )
                    self._log_monitor(f"本轮有 {len(ready_files)} 个稳定文件待扫描，使用 {workers_count} 个线程")
                    
                    with ThreadPoolExecutor(max_workers=workers_count) as executor:
                        future_to_file = {
                            executor.submit(self._check_single_monitor_file, file_path, file_state): (file_path, file_state)
                            for file_path, file_state in ready_files
                        }
                        
                        for future in as_completed(future_to_file):
                            if self.monitor_stop_event.is_set():
                                executor.shutdown(wait=False, cancel_futures=True)
                                break
                            
                            try:
                                future.result()
                            except Exception as e:
                                file_path, _file_state = future_to_file[future]
                                self._log_monitor(f"任务异常: {Path(file_path).name} - {e}", "ERROR")
                else:
                    pending_count = len(self.monitor_pending_files)
                    if pending_count > 0:
                        self._log_monitor(f"未发现可扫描的新文件，仍有 {pending_count} 个文件等待稳定")
                    else:
                        self._log_monitor("未发现新文件")
                
                # 更新上次检查时间和扫描计数
                last_check_time = datetime.now().strftime('%H:%M:%S')
                self.root.after(0, lambda t=last_check_time: self.monitor_last_check_label.config(text=f"上次检查: {t}"))
                self.root.after(0, lambda: self.monitor_scanned_label.config(text=f"已扫描: {len(self.scanned_files_set)} 个文件"))
                
                # 等待下一次检查
                for _ in range(interval):
                    if self.monitor_stop_event.is_set():
                        break
                    time.sleep(1)
            
            self._log_monitor("监控线程退出")
            
        except Exception as e:
            error_trace = traceback.format_exc()
            self._log_monitor(f"监控线程异常: {e}", "CRITICAL")
            print(error_trace, flush=True)
            self.root.after(0, lambda: messagebox.showerror("错误", f"监控异常: {e}"))
            self.root.after(0, self._stop_monitor)
    
    def _update_monitor_uptime(self):
        """更新监控运行时长"""
        if not self.is_monitoring:
            return
        
        elapsed = time.time() - self.monitor_start_time
        hours = int(elapsed // 3600)
        minutes = int((elapsed % 3600) // 60)
        seconds = int(elapsed % 60)
        
        if hours > 0:
            uptime_str = f"{hours}时{minutes}分{seconds}秒"
        elif minutes > 0:
            uptime_str = f"{minutes}分{seconds}秒"
        else:
            uptime_str = f"{seconds}秒"
        
        self.monitor_uptime_label.config(text=f"运行时长: {uptime_str}")
        
        # 每1秒更新一次
        self.root.after(1000, self._update_monitor_uptime)
    
    def _update_monitor_result(self, result: Dict[str, Any]):
        """更新监控结果"""
        self._ensure_result_review_fields(result)

        if not result['passed']:
            self._refresh_monitor_result_tree()
        
        # 更新统计
        self.monitor_scanned_label.config(text=f"已扫描: {len(self.scanned_files_set)} 个文件")
        self.monitor_issue_label.config(text=f"发现问题: {self.monitor_issue_count} 个")
        self.export_monitor_button.config(state='normal' if self.monitor_results else 'disabled')
        self.export_monitor_log_button.config(state='normal')
    
    def _clear_monitor_results(self):
        """清空监控结果"""
        if messagebox.askyesno("确认", "确定要清空所有监控结果吗？"):
            with self._monitor_lock:
                self.monitor_results = []
                self.scanned_files_meta = {}
                self.monitor_pending_files = {}
                self._sync_scanned_file_index()
                self.monitor_count = 0
                self.monitor_issue_count = 0
            
            # 清空列表
            for item in self.monitor_result_tree.get_children():
                self.monitor_result_tree.delete(item)
            self._monitor_result_tree_items.clear()
            
            # 更新统计
            self.monitor_scanned_label.config(text="已扫描: 0 个文件")
            self.monitor_issue_label.config(text="发现问题: 0 个")
            self.export_monitor_button.config(state='disabled')
            self.export_monitor_log_button.config(state='normal' if self.monitor_runtime_logs else 'disabled')
            
            self._log_monitor("已清空监控结果")
    
    def _export_monitor_report(self):
        """导出监控报告"""
        if not self.monitor_results:
            messagebox.showwarning("警告", "没有监控结果")
            return
        
        # 选择保存路径
        file_path = filedialog.asksaveasfilename(
            title="保存监控报告",
            defaultextension=".txt",
            filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")]
        )
        
        if not file_path:
            return
        
        try:
            # 生成报告
            total = len(self.monitor_results)
            passed = sum(1 for r in self.monitor_results if r['passed'])
            failed = total - passed
            flagged_results = [r for r in self.monitor_results if not r['passed']]
            review_summary = self._get_review_summary_counts(flagged_results)
            
            monitor_duration = time.time() - self.monitor_start_time if self.monitor_start_time > 0 else 0
            
            with open(file_path, 'w', encoding='utf-8') as f:
                f.write("=" * 80 + "\n")
                f.write("媒体素材自动监控报告\n")
                f.write(f"生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
                f.write("=" * 80 + "\n\n")
                f.write(f"监控路径: {self.monitor_path.get()}\n")
                f.write(f"监控时长: {self._format_duration(monitor_duration)}\n")
                f.write(f"扫描文件: {len(self.scanned_files_set)} 个\n")
                f.write(f"检测结果: {total} 个\n")
                f.write(f"通过: {passed} 个\n")
                f.write(f"问题: {failed} 个\n\n")
                if failed > 0:
                    f.write("人工审核统计:\n")
                    f.write(f"  - 未审核: {review_summary['unreviewed']} 个\n")
                    f.write(f"  - 人工通过: {review_summary['passed']} 个\n")
                    f.write(f"  - 人工问题: {review_summary['problem']} 个\n\n")
                
                if failed > 0:
                    f.write("-" * 80 + "\n")
                    f.write("问题文件详情:\n")
                    f.write("-" * 80 + "\n\n")
                    
                    for result in self.monitor_results:
                        if not result['passed']:
                            self._ensure_result_review_fields(result)
                            f.write(f"文件: {result['file']}\n")
                            f.write(f"类型: {result['type']}\n")
                            f.write(f"检测时间: {result['timestamp']}\n")
                            f.write(f"审核状态: {self._get_review_display(result)}\n")
                            if result.get('review_note'):
                                f.write(f"审核备注: {result['review_note']}\n")
                            
                            if result['issues']:
                                f.write("问题:\n")
                                for issue in result['issues']:
                                    f.write(f"  - {issue}\n")
                            
                            timecodes = result.get('details', {}).get('timecodes_summary', {})
                            if any(timecodes.values()):
                                f.write("时间码:\n")
                                if timecodes.get('bad_frames'):
                                    f.write(f"  - 坏帧: {timecodes['bad_frames']}\n")
                                if timecodes.get('glitch_frames'):
                                    f.write(f"  - 花帧: {timecodes['glitch_frames']}\n")
                                if timecodes.get('tearing_frames'):
                                    f.write(f"  - 撕裂帧: {timecodes['tearing_frames']}\n")
                            
                            f.write("\n")
                
                f.write("=" * 80 + "\n")
                f.write("监控报告结束\n")
                f.write("=" * 80 + "\n")
            
            self._log_monitor(f"报告已导出: {file_path}")
            messagebox.showinfo("成功", f"监控报告已保存至:\n{file_path}")
            
        except Exception as e:
            messagebox.showerror("错误", f"导出失败: {e}")
    
    def _show_monitor_detail(self, event=None):
        """显示监控结果详情"""
        result = self._get_tree_result(self.monitor_result_tree, self._monitor_result_tree_items)
        if result:
            self._show_detail_dialog(result)


def main():
    """主函数"""
    root = tk.Tk()
    app = MediaCheckerGUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()
