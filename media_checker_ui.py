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
from tkinter import ttk, filedialog, messagebox, scrolledtext
from concurrent.futures import ThreadPoolExecutor, as_completed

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


# 修复 SSL 证书验证问题
def create_ssl_context():
    """创建 SSL 上下文,忽略证书验证"""
    try:
        # 尝试创建未验证的 SSL 上下文
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    except Exception:
        return None


class FFmpegInstaller:
    """FFmpeg 安装管理器"""
    
    # 静态编译版本下载链接
    STATIC_DOWNLOAD_URLS = {
        'Darwin': {
            'intel': 'https://evermeet.cx/ffmpeg/getrelease/ffmpeg/zip',
            'arm': 'https://evermeet.cx/ffmpeg/getrelease/ffmpeg/zip'
        },
        'Linux': {
            'x86_64': 'https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz',
            'arm': 'https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-armhf-static.tar.xz'
        },
        'Windows': {
            'x86_64': 'https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip',
            'x86': 'https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win32-gpl.zip'
        }
    }
    
    @staticmethod
    def check_ffmpeg() -> bool:
        """检查离线安装的 FFmpeg/FFprobe 是否可用"""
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
    def get_install_command() -> Tuple[Optional[str], Optional[str]]:
        """
        获取安装命令
        
        Returns:
            (package_manager, install_command)
        """
        system = platform.system()
        
        if system == 'Darwin':  # macOS
            # 检查是否有 brew
            try:
                subprocess.run(['brew', '--version'], capture_output=True, timeout=5)
                return 'Homebrew', 'brew install ffmpeg'
            except (FileNotFoundError, subprocess.TimeoutExpired):
                return None, None
        
        elif system == 'Linux':
            # 检测包管理器
            package_managers = {
                'apt-get': ('APT', 'sudo apt-get update && sudo apt-get install -y ffmpeg'),
                'yum': ('YUM', 'sudo yum install -y ffmpeg'),
                'dnf': ('DNF', 'sudo dnf install -y ffmpeg'),
                'pacman': ('Pacman', 'sudo pacman -S --noconfirm ffmpeg'),
            }
            
            for pm, (name, cmd) in package_managers.items():
                try:
                    subprocess.run([pm, '--version'], capture_output=True, timeout=5)
                    return name, cmd
                except (FileNotFoundError, subprocess.TimeoutExpired):
                    continue
            
            return None, None
        
        elif system == 'Windows':
            # Windows 需要 winget 或 chocolatey
            try:
                subprocess.run(['winget', '--version'], capture_output=True, timeout=5)
                return 'Winget', 'winget install ffmpeg'
            except (FileNotFoundError, subprocess.TimeoutExpired):
                pass
            
            try:
                subprocess.run(['choco', '--version'], capture_output=True, timeout=5)
                return 'Chocolatey', 'choco install ffmpeg'
            except (FileNotFoundError, subprocess.TimeoutExpired):
                pass
            
            return None, None
        
        return None, None
    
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
    def install_static_ffmpeg(parent=None, progress_callback=None) -> bool:
        """
        安装静态编译的 FFmpeg
        
        Args:
            parent: 父窗口
            progress_callback: 进度回调函数
        
        Returns:
            是否成功
        """
        system = platform.system()
        arch = FFmpegInstaller.get_system_arch()
        
        # 获取下载链接
        if system not in FFmpegInstaller.STATIC_DOWNLOAD_URLS:
            if progress_callback:
                progress_callback(f"✗ 不支持的操作系统: {system}")
            return False
        
        arch_key = arch if arch in FFmpegInstaller.STATIC_DOWNLOAD_URLS[system] else list(FFmpegInstaller.STATIC_DOWNLOAD_URLS[system].keys())[0]
        download_url = FFmpegInstaller.STATIC_DOWNLOAD_URLS[system][arch_key]
        
        if progress_callback:
            progress_callback(f"系统: {system} {arch}")
            progress_callback(f"下载地址: {download_url}")
        
        # 创建安装目录
        ffmpeg_dir = FFmpegInstaller.get_local_ffmpeg_dir()
        ffmpeg_dir.mkdir(parents=True, exist_ok=True)
        
        try:
            if progress_callback:
                progress_callback("正在下载 FFmpeg...")
            
            # 下载文件
            download_path = ffmpeg_dir / 'ffmpeg_download'
            
            def download_with_progress(url, dest):
                """带进度的下载"""
                try:
                    if progress_callback:
                        progress_callback("连接服务器...")
                    
                    # 创建 SSL 上下文
                    ssl_context = create_ssl_context()
                    
                    # 创建请求
                    request = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
                    
                    # 打开 URL
                    if ssl_context:
                        response = urllib.request.urlopen(request, timeout=60, context=ssl_context)
                    else:
                        response = urllib.request.urlopen(request, timeout=60)
                    
                    total_size = int(response.headers.get('content-length', 0))
                    
                    if progress_callback:
                        if total_size > 0:
                            size_mb = total_size / (1024 * 1024)
                            progress_callback(f"文件大小: {size_mb:.1f} MB")
                        else:
                            progress_callback("开始下载...")
                    
                    block_size = 8192
                    downloaded = 0
                    
                    with open(dest, 'wb') as f:
                        while True:
                            buffer = response.read(block_size)
                            if not buffer:
                                break
                            downloaded += len(buffer)
                            f.write(buffer)
                            
                            if progress_callback and total_size > 0:
                                percent = (downloaded / total_size) * 100
                                if int(percent) % 10 == 0:  # 每10%更新一次
                                    progress_callback(f"下载中... {percent:.1f}%")
                    
                    if progress_callback:
                        progress_callback("✓ 下载完成")
                    
                except urllib.error.URLError as e:
                    if progress_callback:
                        progress_callback(f"✗ 网络错误: {e}")
                        progress_callback("提示: 可能需要检查网络或使用 VPN")
                    raise
                except Exception as e:
                    if progress_callback:
                        progress_callback(f"✗ 下载失败: {e}")
                    raise
            
            download_with_progress(download_url, download_path)
            
            if progress_callback:
                progress_callback("正在解压...")
            
            # 解压文件
            extracted = False
            
            # 尝试 ZIP 格式
            if download_path.suffix == '.zip' or str(download_path).endswith('.zip'):
                try:
                    with zipfile.ZipFile(download_path, 'r') as zip_ref:
                        if progress_callback:
                            progress_callback(f"ZIP 文件包含 {len(zip_ref.namelist())} 个文件")
                        
                        # 查找 ffmpeg 可执行文件
                        for member in zip_ref.namelist():
                            if 'ffmpeg' in member.lower() and (member.endswith('ffmpeg') or member.endswith('ffmpeg.exe')):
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
                                
                                extracted = True
                                if progress_callback:
                                    progress_callback("✓ 解压完成")
                                break
                except Exception as e:
                    if progress_callback:
                        progress_callback(f"ZIP 解压失败: {e}")
            
            # 尝试 TAR 格式
            if not extracted and (download_path.suffix in ['.tar', '.xz', '.gz'] or str(download_path).endswith(('.tar.xz', '.tar.gz'))):
                try:
                    with tarfile.open(download_path, 'r:*') as tar_ref:
                        if progress_callback:
                            progress_callback(f"TAR 文件包含 {len(tar_ref.getmembers())} 个文件")
                        
                        for member in tar_ref.getmembers():
                            if member.name.endswith('ffmpeg') and member.isfile():
                                if progress_callback:
                                    progress_callback(f"找到: {member.name}")
                                
                                # 提取文件
                                member.name = 'ffmpeg'
                                tar_ref.extract(member, ffmpeg_dir)
                                
                                # 设置可执行权限
                                ffmpeg_exe = ffmpeg_dir / 'ffmpeg'
                                if ffmpeg_exe.exists():
                                    os.chmod(ffmpeg_exe, 0o755)
                                    extracted = True
                                    if progress_callback:
                                        progress_callback("✓ 解压完成")
                                    break
                except Exception as e:
                    if progress_callback:
                        progress_callback(f"TAR 解压失败: {e}")
            
            # 清理下载文件
            if download_path.exists():
                try:
                    download_path.unlink()
                    if progress_callback:
                        progress_callback("✓ 清理临时文件")
                except Exception:
                    pass
            
            if not extracted:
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
    
    @staticmethod
    def install_via_pip(parent=None, progress_callback=None) -> bool:
        """
        通过 pip 安装 imageio-ffmpeg (轻量级 FFmpeg)
        
        Args:
            parent: 父窗口
            progress_callback: 进度回调函数
        
        Returns:
            是否成功
        """
        try:
            if progress_callback:
                progress_callback("正在通过 pip 安装 imageio-ffmpeg...")
            
            # 安装 imageio-ffmpeg
            result = subprocess.run(
                [sys.executable, '-m', 'pip', 'install', 'imageio-ffmpeg'],
                capture_output=True,
                text=True,
                timeout=120
            )
            
            if result.returncode == 0:
                # 获取 imageio-ffmpeg 路径
                try:
                    import imageio_ffmpeg
                    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
                    
                    # 创建符号链接或复制到本地目录
                    ffmpeg_dir = FFmpegInstaller.get_local_ffmpeg_dir()
                    ffmpeg_dir.mkdir(parents=True, exist_ok=True)
                    
                    target = ffmpeg_dir / ('ffmpeg.exe' if platform.system() == 'Windows' else 'ffmpeg')
                    
                    if not target.exists():
                        shutil.copy(ffmpeg_exe, target)
                        if platform.system() != 'Windows':
                            os.chmod(target, 0o755)
                    
                    if FFmpegInstaller.check_local_ffmpeg():
                        if progress_callback:
                            progress_callback("✓ 安装成功!")
                        return True
                    else:
                        if progress_callback:
                            progress_callback("✗ 安装失败")
                        return False
                        
                except ImportError:
                    if progress_callback:
                        progress_callback("✗ imageio-ffmpeg 安装失败")
                    return False
            else:
                if progress_callback:
                    progress_callback(f"✗ pip 安装失败: {result.stderr}")
                return False
                
        except Exception as e:
            if progress_callback:
                progress_callback(f"✗ 安装失败: {e}")
            return False
    
    @staticmethod
    def show_install_options(parent=None) -> Tuple[Optional[str], bool]:
        """
        显示安装选项对话框
        
        Returns:
            (选择的安装方式, 是否继续)
        """
        system = platform.system()
        
        # 创建选择对话框
        dialog = tk.Toplevel(parent)
        dialog.title("选择 FFmpeg 安装方式")
        dialog.geometry("550x450")
        dialog.transient(parent)
        dialog.grab_set()
        
        result = {'choice': None}
        
        # 创建共享的 StringVar
        choice_var = tk.StringVar(value='static')  # 默认选择静态版本
        
        # 说明文字
        ttk.Label(
            dialog, 
            text="请选择 FFmpeg 安装方式:", 
            font=('Arial', 11, 'bold')
        ).pack(pady=15)
        
        # 安装选项
        options_frame = ttk.Frame(dialog)
        options_frame.pack(fill=tk.X, padx=20, pady=10)
        
        # 选项1: 包管理器
        package_manager, _ = FFmpegInstaller.get_install_command()
        if package_manager:
            ttk.Radiobutton(
                options_frame,
                text=f"使用 {package_manager} 自动安装 (推荐)",
                variable=choice_var,
                value='package'
            ).pack(anchor=tk.W, pady=5)
            
            ttk.Label(
                options_frame,
                text="  • 需要管理员权限",
                foreground='gray'
            ).pack(anchor=tk.W)
        
        # 选项2: 静态编译版本
        ttk.Radiobutton(
            options_frame,
            text="下载静态编译版本 (无需管理员权限)",
            variable=choice_var,
            value='static'
        ).pack(anchor=tk.W, pady=5)
        
        ttk.Label(
            options_frame,
            text="  • 无需管理员权限",
            foreground='gray'
        ).pack(anchor=tk.W)
        ttk.Label(
            options_frame,
            text="  • 仅安装到程序目录",
            foreground='gray'
        ).pack(anchor=tk.W)
        
        # 选项3: pip 安装
        ttk.Radiobutton(
            options_frame,
            text="通过 pip 安装 imageio-ffmpeg (轻量级)",
            variable=choice_var,
            value='pip'
        ).pack(anchor=tk.W, pady=5)
        
        ttk.Label(
            options_frame,
            text="  • 轻量级,仅包含基本功能",
            foreground='gray'
        ).pack(anchor=tk.W)
        ttk.Label(
            options_frame,
            text="  • 适合快速测试",
            foreground='gray'
        ).pack(anchor=tk.W)
        
        # 选项4: 从项目内置安装包安装
        ttk.Radiobutton(
            options_frame,
            text="从项目内置安装包安装 (推荐)",
            variable=choice_var,
            value='local'
        ).pack(anchor=tk.W, pady=5)

        ttk.Label(
            options_frame,
            text="  • 使用软件内置的 FFmpeg 安装包",
            foreground='gray'
        ).pack(anchor=tk.W)
        ttk.Label(
            options_frame,
            text="  • 无需下载,适合离线环境",
            foreground='gray'
        ).pack(anchor=tk.W)

        # 选项5: 手动安装
        ttk.Radiobutton(
            options_frame,
            text="手动安装 (查看安装说明)",
            variable=choice_var,
            value='manual'
        ).pack(anchor=tk.W, pady=5)

        ttk.Label(
            options_frame,
            text="  • 显示详细的手动安装步骤",
            foreground='gray'
        ).pack(anchor=tk.W)
        
        # 按钮
        button_frame = ttk.Frame(dialog)
        button_frame.pack(pady=20)
        
        def on_ok():
            # 获取用户选择
            result['choice'] = choice_var.get()
            dialog.destroy()
        
        def on_cancel():
            result['choice'] = None
            dialog.destroy()
        
        ttk.Button(button_frame, text="确定", command=on_ok, width=15).pack(side=tk.LEFT, padx=10)
        ttk.Button(button_frame, text="取消", command=on_cancel, width=15).pack(side=tk.LEFT, padx=10)
        
        # 设置默认选择
        if package_manager:
            choice_var.set('package')
        else:
            choice_var.set('static')
        
        dialog.wait_window()
        
        return result['choice'], result['choice'] is not None
    
    @staticmethod
    def install_ffmpeg(parent=None) -> bool:
        """仅使用离线安装包安装 FFmpeg/FFprobe"""
        return FFmpegInstaller._install_from_local(parent)
    
    @staticmethod
    def _install_via_package_manager(parent=None) -> bool:
        """通过包管理器安装"""
        package_manager, install_cmd = FFmpegInstaller.get_install_command()
        
        if not install_cmd:
            messagebox.showerror("错误", "未检测到可用的包管理器")
            return False
        
        # 询问是否自动安装
        msg = (
            f"将使用 {package_manager} 安装 FFmpeg。\n\n"
            f"执行命令:\n{install_cmd}\n\n"
            "注意: 可能需要输入管理员密码"
        )
        
        if not messagebox.askyesno("安装 FFmpeg", msg):
            return False
        
        # 执行安装
        try:
            # 创建进度窗口
            progress_window = tk.Toplevel(parent)
            progress_window.title("安装 FFmpeg")
            progress_window.geometry("500x300")
            progress_window.transient(parent)
            progress_window.grab_set()
            
            ttk.Label(progress_window, text="正在安装 FFmpeg,请稍候...", font=('Arial', 10)).pack(pady=10)
            
            log_text = scrolledtext.ScrolledText(progress_window, height=15)
            log_text.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
            
            close_btn = ttk.Button(progress_window, text="关闭", state='disabled', command=progress_window.destroy)
            close_btn.pack(pady=10)
            
            # 执行安装命令
            def run_install():
                try:
                    process = subprocess.Popen(
                        install_cmd,
                        shell=True,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True
                    )
                    
                    for line in process.stdout:
                        log_text.insert(tk.END, line)
                        log_text.see(tk.END)
                        log_text.update()
                    
                    process.wait()
                    
                    if process.returncode == 0:
                        log_text.insert(tk.END, "\n\n✓ FFmpeg 安装成功!\n")
                        progress_window.after(0, lambda: messagebox.showinfo("成功", "FFmpeg 安装成功!"))
                        progress_window.after(0, lambda: close_btn.config(state='normal'))
                    else:
                        log_text.insert(tk.END, f"\n\n✗ 安装失败 (退出码: {process.returncode})\n")
                        progress_window.after(0, lambda: messagebox.showerror("失败", "FFmpeg 安装失败,请尝试其他安装方式"))
                        progress_window.after(0, lambda: close_btn.config(state='normal'))
                
                except Exception as e:
                    log_text.insert(tk.END, f"\n\n✗ 安装出错: {e}\n")
                    progress_window.after(0, lambda: messagebox.showerror("错误", f"安装出错: {e}"))
                    progress_window.after(0, lambda: close_btn.config(state='normal'))
            
            # 启动安装线程
            install_thread = threading.Thread(target=run_install, daemon=True)
            install_thread.start()
            
            return True
            
        except Exception as e:
            messagebox.showerror("错误", f"安装过程出错: {e}")
            return False
    
    @staticmethod
    def _install_static_version(parent=None) -> bool:
        """安装静态编译版本"""
        # 创建进度窗口
        progress_window = tk.Toplevel(parent)
        progress_window.title("安装 FFmpeg")
        progress_window.geometry("500x300")
        progress_window.transient(parent)
        progress_window.grab_set()
        
        ttk.Label(progress_window, text="正在安装 FFmpeg...", font=('Arial', 10)).pack(pady=10)
        
        log_text = scrolledtext.ScrolledText(progress_window, height=15)
        log_text.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        close_btn = ttk.Button(progress_window, text="关闭", state='disabled', command=progress_window.destroy)
        close_btn.pack(pady=10)
        
        result = {'success': False}
        
        def progress_callback(msg):
            log_text.insert(tk.END, msg + "\n")
            log_text.see(tk.END)
            log_text.update()
        
        def run_install():
            try:
                success = FFmpegInstaller.install_static_ffmpeg(parent, progress_callback)
                result['success'] = success
                
                if success:
                    progress_window.after(0, lambda: messagebox.showinfo("成功", "FFmpeg 安装成功!\n安装位置: " + str(FFmpegInstaller.get_local_ffmpeg_dir())))
                else:
                    progress_window.after(0, lambda: messagebox.showerror("失败", "FFmpeg 安装失败,请检查网络连接或尝试其他安装方式"))
                
                progress_window.after(0, lambda: close_btn.config(state='normal'))
                
            except Exception as e:
                progress_callback(f"✗ 安装失败: {e}")
                progress_window.after(0, lambda: messagebox.showerror("错误", f"安装失败: {e}"))
                progress_window.after(0, lambda: close_btn.config(state='normal'))
        
        # 启动安装线程
        install_thread = threading.Thread(target=run_install, daemon=True)
        install_thread.start()
        
        progress_window.wait_window()
        
        return result['success']
    
    @staticmethod
    def _install_via_pip(parent=None) -> bool:
        """通过 pip 安装"""
        # 创建进度窗口
        progress_window = tk.Toplevel(parent)
        progress_window.title("安装 FFmpeg")
        progress_window.geometry("500x300")
        progress_window.transient(parent)
        progress_window.grab_set()
        
        ttk.Label(progress_window, text="正在通过 pip 安装 FFmpeg...", font=('Arial', 10)).pack(pady=10)
        
        log_text = scrolledtext.ScrolledText(progress_window, height=15)
        log_text.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        close_btn = ttk.Button(progress_window, text="关闭", state='disabled', command=progress_window.destroy)
        close_btn.pack(pady=10)
        
        result = {'success': False}
        
        def progress_callback(msg):
            log_text.insert(tk.END, msg + "\n")
            log_text.see(tk.END)
            log_text.update()
        
        def run_install():
            try:
                success = FFmpegInstaller.install_via_pip(parent, progress_callback)
                result['success'] = success
                
                if success:
                    progress_window.after(0, lambda: messagebox.showinfo("成功", "FFmpeg 安装成功!"))
                else:
                    progress_window.after(0, lambda: messagebox.showerror("失败", "FFmpeg 安装失败"))
                
                progress_window.after(0, lambda: close_btn.config(state='normal'))
                
            except Exception as e:
                progress_callback(f"✗ 安装失败: {e}")
                progress_window.after(0, lambda: messagebox.showerror("错误", f"安装失败: {e}"))
                progress_window.after(0, lambda: close_btn.config(state='normal'))

        # 启动安装线程
        install_thread = threading.Thread(target=run_install, daemon=True)
        install_thread.start()

        progress_window.wait_window()

        return result['success']

    @staticmethod
    def _install_from_local(parent=None) -> bool:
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
            messagebox.showinfo("成功", f"FFmpeg 安装成功!\n安装位置: {ffmpeg_dir}")
            return True
        elif ffmpeg_exe.exists():
            messagebox.showerror("失败", f"仅安装到 ffmpeg，缺少 ffprobe\n安装位置: {ffmpeg_dir}")
            return False
        else:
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

    @staticmethod
    def _show_manual_instructions(parent=None):
        """显示手动安装说明"""
        system = platform.system()
        
        if system == 'Darwin':
            msg = (
                "macOS 手动安装 FFmpeg:\n\n"
                "方法1 - 使用 Homebrew (推荐):\n"
                "1. 安装 Homebrew:\n"
                "   /bin/bash -c \"$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)\"\n\n"
                "2. 安装 FFmpeg:\n"
                "   brew install ffmpeg\n\n"
                "方法2 - 下载静态编译版本:\n"
                "1. 访问: https://evermeet.cx/ffmpeg/\n"
                "2. 下载 ffmpeg.7z\n"
                "3. 解压并将 ffmpeg 放到 /usr/local/bin/\n\n"
                "方法3 - 使用 MacPorts:\n"
                "   sudo port install ffmpeg"
            )
        elif system == 'Linux':
            msg = (
                "Linux 手动安装 FFmpeg:\n\n"
                "Ubuntu/Debian:\n"
                "  sudo apt update\n"
                "  sudo apt install ffmpeg\n\n"
                "CentOS/RHEL:\n"
                "  sudo yum install epel-release\n"
                "  sudo yum install ffmpeg\n\n"
                "Fedora:\n"
                "  sudo dnf install ffmpeg\n\n"
                "Arch Linux:\n"
                "  sudo pacman -S ffmpeg\n\n"
                "或下载静态编译版本:\n"
                "https://johnvansickle.com/ffmpeg/"
            )
        else:
            msg = (
                "Windows 手动安装 FFmpeg:\n\n"
                "方法1 - 使用 Winget:\n"
                "  winget install ffmpeg\n\n"
                "方法2 - 使用 Chocolatey:\n"
                "  choco install ffmpeg\n\n"
                "方法3 - 手动下载:\n"
                "1. 访问: https://github.com/BtbN/FFmpeg-Builds/releases\n"
                "2. 下载 ffmpeg-master-latest-win64-gpl.zip\n"
                "3. 解压到任意目录 (如 C:\\ffmpeg)\n"
                "4. 将 C:\\ffmpeg\\bin 添加到系统 PATH\n\n"
                "添加到 PATH:\n"
                "  右键「此电脑」→ 属性 → 高级系统设置\n"
                "  → 环境变量 → 系统变量 → Path → 编辑\n"
                "  → 新建 → 输入路径 → 确定"
            )
        
        messagebox.showinfo("手动安装说明", msg)


class MediaCheckerGUI:
    """媒体文件检测器 GUI"""
    
    def __init__(self, root):
        self.root = root
        self.root.title("媒体素材检测工具 v1.2.0")
        self.root.geometry("900x700")
        self.root.minsize(800, 600)
        
        # 手动模式状态变量
        self.scan_path = tk.StringVar()
        self.is_scanning = False
        self.stop_event = threading.Event()  # 使用 Event 替代 flag
        self.checker = None
        self.scan_thread = None
        self.results = []
        self._results_lock = threading.Lock()  # 线程安全锁
        self._active_checkers = []  # 跟踪所有活跃的 checker 实例
        self._checkers_lock = threading.Lock()  # checker 列表的线程安全锁
        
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
        
        # 自动监控模式状态变量
        self.monitor_path = tk.StringVar()
        self.is_monitoring = False
        self.monitor_thread = None
        self.monitor_stop_event = threading.Event()
        self.scanned_files_set = set()  # 已扫描文件集合
        self.monitor_results = []  # 自动监控结果
        self.monitor_start_time = 0.0
        self.monitor_count = 0
        self.monitor_issue_count = 0
        self._monitor_lock = threading.Lock()  # 监控线程安全锁
        self._monitor_active_checkers = []  # 监控模式下活跃的 checker 列表
        self._monitor_checkers_lock = threading.Lock()  # 监控 checker 列表的线程安全锁
        
        # 持久化存储路径
        self.scanned_files_db = Path(__file__).parent / '.scanned_files.json'
        self._load_scanned_files()  # 加载已扫描文件记录
        
        # 创建界面
        self._create_widgets()
        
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
                "请将安装包放到 mediascan/ffmpeg_packages 目录后，\n"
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
                        workers=4,
                        use_gpu=False,
                        scan_profile='fast',
                        issue_abort_threshold=10
                    )
                    self.start_button.config(state='normal')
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
            "版本: 1.2.0\n\n"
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
            # FFmpeg 未安装,询问是否安装
            msg = (
                "检测到离线 FFmpeg/FFprobe 未安装。\n\n"
                "请将安装包放到 mediascan/ffmpeg_packages 目录。\n"
                "是否立即安装?"
            )
            
            if messagebox.askyesno("缺少依赖", msg):
                success = FFmpegInstaller.install_ffmpeg(self.root)
                
                if success:
                    # 安装后再次检查
                    if FFmpegInstaller.check_ffmpeg():
                        self.checker = MediaChecker(
                            workers=4,
                            use_gpu=False,
                            scan_profile='fast',
                            issue_abort_threshold=10
                        )
                        self._log("FFmpeg 安装成功")
                    else:
                        messagebox.showwarning("提示", "安装后请重启程序以使用 FFmpeg")
                        self.start_button.config(state='disabled')
                else:
                    self.start_button.config(state='disabled')
            else:
                # 用户取消安装
                self.start_button.config(state='disabled')
                messagebox.showinfo("提示", "请先准备离线安装包后再安装\n\n菜单栏 -> 工具 -> 安装/更新 FFmpeg")
        else:
            # FFmpeg 已安装,正常初始化
            try:
                self.checker = MediaChecker(
                    workers=4,
                    use_gpu=False,
                    scan_profile='fast',
                    issue_abort_threshold=10
                )
                self._log("FFmpeg 检测成功")
            except RuntimeError as e:
                messagebox.showerror("错误", str(e))
                self.start_button.config(state='disabled')
    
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
        
        self.start_button = ttk.Button(control_frame, text="开始扫描", command=self._start_scan, width=15)
        self.start_button.pack(side=tk.LEFT, padx=(0, 10))
        
        self.stop_button = ttk.Button(control_frame, text="停止扫描", command=self._stop_scan, width=15, state='disabled')
        self.stop_button.pack(side=tk.LEFT, padx=(0, 10))
        
        self.export_button = ttk.Button(control_frame, text="导出报告", command=self._export_report, width=15, state='disabled')
        self.export_button.pack(side=tk.LEFT, padx=(0, 10))
        self.export_log_button = ttk.Button(control_frame, text="下载运行日志", command=self._export_runtime_log, width=15, state='disabled')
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
        
        # ========== 结果列表 ==========
        result_frame = ttk.LabelFrame(parent, text="检测结果", padding="5")
        result_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 10))
        
        # 创建 Treeview
        columns = ('file', 'type', 'size', 'status', 'issues', 'timecodes')
        self.result_tree = ttk.Treeview(result_frame, columns=columns, show='headings', height=10)
        
        # 设置列
        self.result_tree.heading('file', text='文件名')
        self.result_tree.heading('type', text='类型')
        self.result_tree.heading('size', text='大小')
        self.result_tree.heading('status', text='状态')
        self.result_tree.heading('issues', text='问题')
        self.result_tree.heading('timecodes', text='时间码')
        
        self.result_tree.column('file', width=300, minwidth=200)
        self.result_tree.column('type', width=60, minwidth=50)
        self.result_tree.column('size', width=80, minwidth=60)
        self.result_tree.column('status', width=60, minwidth=50)
        self.result_tree.column('issues', width=240, minwidth=180)
        self.result_tree.column('timecodes', width=220, minwidth=180)
        
        # 滚动条
        scrollbar_y = ttk.Scrollbar(result_frame, orient=tk.VERTICAL, command=self.result_tree.yview)
        scrollbar_x = ttk.Scrollbar(result_frame, orient=tk.HORIZONTAL, command=self.result_tree.xview)
        self.result_tree.configure(yscrollcommand=scrollbar_y.set, xscrollcommand=scrollbar_x.set)
        
        # 布局
        self.result_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar_y.pack(side=tk.RIGHT, fill=tk.Y)
        
        # 双击查看详情
        self.result_tree.bind('<Double-1>', self._show_detail)
    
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
        
        # ========== 监控结果列表 ==========
        monitor_result_frame = ttk.LabelFrame(parent, text="监控结果", padding="5")
        monitor_result_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 10))
        
        # 创建 Treeview
        columns = ('file', 'type', 'size', 'status', 'issues', 'timecodes', 'time')
        self.monitor_result_tree = ttk.Treeview(monitor_result_frame, columns=columns, show='headings', height=10)
        
        # 设置列
        self.monitor_result_tree.heading('file', text='文件名')
        self.monitor_result_tree.heading('type', text='类型')
        self.monitor_result_tree.heading('size', text='大小')
        self.monitor_result_tree.heading('status', text='状态')
        self.monitor_result_tree.heading('issues', text='问题')
        self.monitor_result_tree.heading('timecodes', text='时间码')
        self.monitor_result_tree.heading('time', text='检测时间')
        
        self.monitor_result_tree.column('file', width=250, minwidth=200)
        self.monitor_result_tree.column('type', width=50, minwidth=40)
        self.monitor_result_tree.column('size', width=70, minwidth=50)
        self.monitor_result_tree.column('status', width=50, minwidth=40)
        self.monitor_result_tree.column('issues', width=200, minwidth=150)
        self.monitor_result_tree.column('timecodes', width=180, minwidth=120)
        self.monitor_result_tree.column('time', width=100, minwidth=80)
        
        # 滚动条
        scrollbar_y = ttk.Scrollbar(monitor_result_frame, orient=tk.VERTICAL, command=self.monitor_result_tree.yview)
        scrollbar_x = ttk.Scrollbar(monitor_result_frame, orient=tk.HORIZONTAL, command=self.monitor_result_tree.xview)
        self.monitor_result_tree.configure(yscrollcommand=scrollbar_y.set, xscrollcommand=scrollbar_x.set)
        
        # 布局
        self.monitor_result_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar_y.pack(side=tk.RIGHT, fill=tk.Y)
        
        # 双击查看详情
        self.monitor_result_tree.bind('<Double-1>', self._show_monitor_detail)
    
    def _browse_path(self):
        """浏览选择路径"""
        path = filedialog.askdirectory(title="选择扫描路径")
        if path:
            self.scan_path.set(path)
    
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
        
        # 更新按钮状态
        self.start_button.config(state='disabled')
        self.stop_button.config(state='normal')
        self.export_button.config(state='disabled')
        self.export_log_button.config(state='disabled')
        self.browse_button.config(state='disabled')
        
        # 更新检测器参数
        try:
            self.checker = MediaChecker(
                workers=4,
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
        self._log(f"参数: workers=4, recursive={self.recursive_var.get()}, scan_profile=fast, issue_abort_threshold=10, gpu=off")
        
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
            self.stop_button.config(state='disabled')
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
    
    def _check_single_file(self, file_path: str) -> Optional[Dict[str, Any]]:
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
            workers_count = 4
            self._log(f"使用 {workers_count} 个并发线程处理文件")
            
            completed_count = 0
            
            with ThreadPoolExecutor(max_workers=workers_count) as executor:
                # 提交所有任务
                future_to_file = {}
                for file_path in files:
                    if self.stop_event.is_set():
                        break
                    future = executor.submit(self._check_single_file, file_path)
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
        file_path = result['file']
        file_name = Path(file_path).name
        file_type = result.get('type', 'unknown')
        file_size = self.file_sizes.get(file_path, 0)
        
        status = "✓ 通过" if result['passed'] else "✗ 问题"
        issues = "; ".join(result.get('issues', []))
        tc = result.get('details', {}).get('timecodes_summary', {})
        timecodes = " | ".join(filter(None, [tc.get('bad_frames', ''), tc.get('glitch_frames', ''), tc.get('tearing_frames', '')]))
        
        # 添加到列表
        item_id = self.result_tree.insert('', tk.END, values=(
            file_name,
            file_type.upper(),
            self._format_size(file_size),
            status,
            issues[:100] + "..." if len(issues) > 100 else issues,
            timecodes[:120] + "..." if len(timecodes) > 120 else timecodes
        ))
        
        # 设置颜色
        if not result['passed']:
            self.result_tree.item(item_id, tags=('failed',))
            self.result_tree.tag_configure('failed', foreground='red')
        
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
        self._log(f"{status_icon} {file_name}")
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
        self.start_button.config(state='normal')
        self.stop_button.config(state='disabled')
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
        self.start_button.config(state='normal')
        self.stop_button.config(state='disabled')
        self.export_button.config(state='normal' if self.results else 'disabled')
        self.export_log_button.config(state='normal' if self.runtime_logs else 'disabled')
        self.browse_button.config(state='normal')
        
        # 显示总用时
        if self.results:
            self.time_label.config(text=f"总用时: {time_str}")
            self._log(f"用户中断扫描，已处理 {len(self.results)} 个文件，总用时: {time_str}")
    
    def _show_detail(self, event):
        """显示文件详情"""
        selection = self.result_tree.selection()
        if not selection:
            return
        
        item = selection[0]
        values = self.result_tree.item(item, 'values')
        file_name = values[0]
        
        # 查找完整结果
        for result in self.results:
            if Path(result['file']).name == file_name:
                self._show_detail_dialog(result)
                break
    
    def _show_detail_dialog(self, result: Dict[str, Any]):
        """显示详情对话框"""
        dialog = tk.Toplevel(self.root)
        dialog.title(f"文件详情 - {Path(result['file']).name}")
        dialog.geometry("700x500")
        dialog.transient(self.root)
        
        # 创建文本框
        text = scrolledtext.ScrolledText(dialog, wrap=tk.WORD, padx=10, pady=10)
        text.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        # 添加内容
        text.insert(tk.END, f"文件: {result['file']}\n")
        text.insert(tk.END, f"类型: {result['type']}\n")
        text.insert(tk.END, f"状态: {'通过' if result['passed'] else '有问题'}\n")
        text.insert(tk.END, f"检测时间: {result['timestamp']}\n")
        text.insert(tk.END, "\n" + "=" * 60 + "\n\n")
        
        # 媒体信息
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
        
        # 问题列表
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
        
        # 关闭按钮
        ttk.Button(dialog, text="关闭", command=dialog.destroy).pack(pady=10)
    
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
            
            with open(file_path, 'w', encoding='utf-8') as f:
                f.write("=" * 80 + "\n")
                f.write("媒体素材检测报告\n")
                f.write(f"生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
                f.write("=" * 80 + "\n\n")
                f.write(f"总计: {total} 个文件\n")
                f.write(f"通过: {passed} 个\n")
                f.write(f"问题: {failed} 个\n\n")
                
                if failed > 0:
                    f.write("-" * 80 + "\n")
                    f.write("问题文件详情:\n")
                    f.write("-" * 80 + "\n\n")
                    
                    for result in self.results:
                        if not result['passed']:
                            f.write(f"文件: {result['file']}\n")
                            f.write(f"类型: {result['type']}\n")
                            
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
        if not self.runtime_logs:
            messagebox.showwarning("警告", "没有可导出的运行日志")
            return
        file_path = filedialog.asksaveasfilename(
            title="保存运行日志",
            defaultextension=".log",
            filetypes=[("日志文件", "*.log"), ("文本文件", "*.txt"), ("所有文件", "*.*")]
        )
        if not file_path:
            return
        try:
            with open(file_path, 'w', encoding='utf-8') as f:
                f.write("MediaChecker Runtime Log\n")
                f.write(f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
                f.write(f"Files: {len(self.results)}\n")
                f.write("=" * 80 + "\n")
                for line in self.runtime_logs:
                    f.write(line + "\n")
                if self.results:
                    f.write("\n" + "=" * 80 + "\n")
                    f.write("Result Summary\n")
                    for result in self.results:
                        details = result.get('details', {})
                        f.write(
                            f"{result.get('file')} | passed={result.get('passed')} | "
                            f"issue_count={details.get('issue_count', 0)} | "
                            f"auto_abort={details.get('auto_abort', False)} | "
                            f"scan_seconds={details.get('scan_seconds', 0)}\n"
                        )
            messagebox.showinfo("成功", f"运行日志已保存至:\n{file_path}")
        except Exception as e:
            messagebox.showerror("错误", f"导出运行日志失败: {e}")
    
    # ==================== 自动监控模式相关方法 ====================
    
    def _load_scanned_files(self):
        """加载已扫描文件记录"""
        try:
            if self.scanned_files_db.exists():
                with open(self.scanned_files_db, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    self.scanned_files_set = set(data.get('scanned_files', []))
                    self._log(f"已加载 {len(self.scanned_files_set)} 个已扫描文件记录")
        except Exception as e:
            self._log(f"加载扫描记录失败: {e}", "WARN")
            self.scanned_files_set = set()
    
    def _save_scanned_files(self):
        """保存已扫描文件记录"""
        try:
            with self._monitor_lock:
                data = {
                    'scanned_files': list(self.scanned_files_set),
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
                self.scanned_files_set = set()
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
        self.monitor_count = 0
        self.monitor_issue_count = 0
        
        # 更新按钮状态
        self.toggle_monitor_button.config(text="停止监控")
        self.monitor_browse_button.config(state='disabled')
        self.export_monitor_button.config(state='disabled')
        
        # 更新状态标签
        self.monitor_status_label.config(text="状态: 监控中...", foreground='green')
        
        # 清空日志
        self.monitor_log_text.config(state='normal')
        self.monitor_log_text.delete(1.0, tk.END)
        self.monitor_log_text.config(state='disabled')
        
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
            
            # 更新状态标签
            self.monitor_status_label.config(text="状态: 已停止", foreground='orange')
            
            self._log_monitor("监控已停止")
    
    def _check_single_file(self, file_path: str) -> Optional[Dict[str, Any]]:
        """检测单个文件（用于多线程）"""
        # 第一次检查：快速返回
        if self.monitor_stop_event.is_set():
            return None
        
        file_name = Path(file_path).name
        self._log_monitor(f"检测文件: {file_name}")
        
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
                # 线程安全地记录已扫描
                with self._monitor_lock:
                    self.scanned_files_set.add(file_path)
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
                self.scanned_files_set.add(file_path)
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
            max_workers = 4  # 默认4个并行线程
            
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
            
            # 初始扫描：检测所有现有文件（排除已检测过的）
            self._log_monitor("初始扫描现有文件...")
            if recursive:
                initial_files = [str(f) for f in scan_path.rglob('*') if is_valid_video(f)]
            else:
                initial_files = [str(f) for f in scan_path.glob('*') if is_valid_video(f)]
            
            # 过滤已检测文件
            new_initial_files = [f for f in initial_files if f not in self.scanned_files_set]
            
            if new_initial_files:
                self._log_monitor(f"发现 {len(new_initial_files)} 个未检测文件，使用 {max_workers} 个线程并行检测...")
                
                # 使用线程池并行检测
                with ThreadPoolExecutor(max_workers=max_workers) as executor:
                    # 提交所有任务
                    future_to_file = {
                        executor.submit(self._check_single_file, file_path): file_path 
                        for file_path in new_initial_files
                    }
                    
                    # 等待任务完成或被中断
                    for future in as_completed(future_to_file):
                        if self.monitor_stop_event.is_set():
                            executor.shutdown(wait=False, cancel_futures=True)
                            break
                        
                        try:
                            future.result()  # 获取结果，触发异常（如果有）
                        except Exception as e:
                            file_path = future_to_file[future]
                            self._log_monitor(f"任务异常: {Path(file_path).name} - {e}", "ERROR")
                
                self._log_monitor(f"初始扫描完成")
            else:
                self._log_monitor(f"所有 {len(initial_files)} 个文件已检测过，跳过")
            
            self.root.after(0, lambda: self.monitor_scanned_label.config(text=f"已扫描: {len(self.scanned_files_set)} 个文件"))
            
            # 开始监控循环
            check_count = 0
            while not self.monitor_stop_event.is_set():
                check_count += 1
                self._log_monitor(f"第 {check_count} 次检查...")
                
                # 获取当前文件列表
                if recursive:
                    current_files = [str(f) for f in scan_path.rglob('*') if is_valid_video(f)]
                else:
                    current_files = [str(f) for f in scan_path.glob('*') if is_valid_video(f)]
                
                # 找出新文件
                new_files = [f for f in current_files if f not in self.scanned_files_set]
                
                if new_files:
                    self._log_monitor(f"发现 {len(new_files)} 个新文件，并行检测中...")
                    
                    # 使用线程池并行检测新文件
                    with ThreadPoolExecutor(max_workers=max_workers) as executor:
                        future_to_file = {
                            executor.submit(self._check_single_file, file_path): file_path 
                            for file_path in new_files
                        }
                        
                        for future in as_completed(future_to_file):
                            if self.monitor_stop_event.is_set():
                                executor.shutdown(wait=False, cancel_futures=True)
                                break
                            
                            try:
                                future.result()
                            except Exception as e:
                                file_path = future_to_file[future]
                                self._log_monitor(f"任务异常: {Path(file_path).name} - {e}", "ERROR")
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
        file_path = result['file']
        file_name = Path(file_path).name
        file_type = result.get('type', 'unknown')
        
        try:
            file_size = os.path.getsize(file_path)
        except Exception:
            file_size = 0
        
        status = "✓ 通过" if result['passed'] else "✗ 问题"
        issues = "; ".join(result.get('issues', []))
        tc = result.get('details', {}).get('timecodes_summary', {})
        timecodes = " | ".join(filter(None, [tc.get('bad_frames', ''), tc.get('glitch_frames', ''), tc.get('tearing_frames', '')]))
        check_time = datetime.now().strftime('%H:%M:%S')
        
        # 添加到列表
        item_id = self.monitor_result_tree.insert('', 0, values=(  # 插入到顶部
            file_name,
            file_type.upper(),
            self._format_size(file_size),
            status,
            issues[:80] + "..." if len(issues) > 80 else issues,
            timecodes[:100] + "..." if len(timecodes) > 100 else timecodes,
            check_time
        ))
        
        # 设置颜色
        if not result['passed']:
            self.monitor_result_tree.item(item_id, tags=('failed',))
            self.monitor_result_tree.tag_configure('failed', foreground='red')
        
        # 更新统计
        self.monitor_scanned_label.config(text=f"已扫描: {len(self.scanned_files_set)} 个文件")
        self.monitor_issue_label.config(text=f"发现问题: {self.monitor_issue_count} 个")
    
    def _clear_monitor_results(self):
        """清空监控结果"""
        if messagebox.askyesno("确认", "确定要清空所有监控结果吗？"):
            with self._monitor_lock:
                self.monitor_results = []
                self.scanned_files_set = set()
                self.monitor_count = 0
                self.monitor_issue_count = 0
            
            # 清空列表
            for item in self.monitor_result_tree.get_children():
                self.monitor_result_tree.delete(item)
            
            # 更新统计
            self.monitor_scanned_label.config(text="已扫描: 0 个文件")
            self.monitor_issue_label.config(text="发现问题: 0 个")
            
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
                    f.write("-" * 80 + "\n")
                    f.write("问题文件详情:\n")
                    f.write("-" * 80 + "\n\n")
                    
                    for result in self.monitor_results:
                        if not result['passed']:
                            f.write(f"文件: {result['file']}\n")
                            f.write(f"类型: {result['type']}\n")
                            f.write(f"检测时间: {result['timestamp']}\n")
                            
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
    
    def _show_monitor_detail(self, event):
        """显示监控结果详情"""
        selection = self.monitor_result_tree.selection()
        if not selection:
            return
        
        item = selection[0]
        values = self.monitor_result_tree.item(item, 'values')
        file_name = values[0]
        
        # 查找完整结果
        for result in self.monitor_results:
            if Path(result['file']).name == file_name:
                self._show_detail_dialog(result)
                break


def main():
    """主函数"""
    root = tk.Tk()
    app = MediaCheckerGUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()
