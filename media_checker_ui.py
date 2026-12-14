#!/usr/bin/env python3
"""
媒体素材检测工具 - GUI 版本
支持检测:
- 视频文件: 坏帧、花帧、撕裂帧/过度交错
- 支持手动扫描与自动监控双模式、人工审核与可配置单条扫描时长（1-90分钟或全片）

使用 FFmpeg 进行高效处理
"""

from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
import copy
from datetime import datetime
import json
import os
from pathlib import Path
import platform
import queue
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, simpledialog, ttk
import traceback
from typing import Any, Callable, Dict, List, Optional, Tuple
import zipfile

import drop_target
from media_checker import (
    DEFAULT_AUDIO_DROPOUT_MS,
    DEFAULT_SCAN_MINUTES,
    MAX_SCAN_MINUTES,
    MIN_SCAN_MINUTES,
    MediaChecker,
    collect_audio_files,
    collect_video_files,
    compute_ffmpeg_threads,
    enable_fault_handler,
    extract_result_timecodes,
    find_ffmpeg,
    find_ffprobe,
    format_scan_window_label,
    get_app_data_dir,
    get_ffmpeg_cache_dir,
    get_player_cache_dir,
    log_crash,
    normalize_max_scan_minutes,
    recommend_worker_count,
)
from version import VERSION

MAX_LOG_ENTRIES = 5000
MAX_MONITOR_LOG_LINES = 2000

SCAN_PROFILE_LABELS = {
    'turbo': '极速 (TURBO 仅关键帧)',
    'fast': '快速 (FAST 推荐)',
    'balanced': '均衡 (BALANCED)',
    'full': '深度 (FULL 全帧)',
}
LABEL_TO_SCAN_PROFILE = {v: k for k, v in SCAN_PROFILE_LABELS.items()}
WORKER_MODE_OPTIONS = ('自动', '1', '2', '4', '6', '8')


def get_memory_usage_mb() -> float:
    """获取当前进程内存使用量 (MB)"""
    try:
        import resource
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if platform.system() == 'Darwin':
            return rss / 1024.0 / 1024.0
        return rss / 1024.0
    except Exception:
        try:
            import psutil
            return psutil.Process().memory_info().rss / 1024.0 / 1024.0
        except Exception:
            return 0.0


def atomic_write_json(target_path: Path, data: Any) -> None:
    """原子写入 JSON 文件（同目录临时文件 + os.replace），防止并发或崩溃导致损坏"""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target_path.name}.", suffix=".tmp", dir=str(target_path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(str(tmp_path), str(target_path))
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except Exception:
            pass
        raise


def _prepend_to_path_once(directory: Path) -> None:
    dir_str = str(directory)
    current = os.environ.get('PATH', '')
    parts = current.split(os.pathsep) if current else []
    if dir_str not in parts:
        os.environ['PATH'] = dir_str + (os.pathsep + current if current else '')


class FFmpegInstaller:
    """FFmpeg 离线安装与路径管理器（解压至用户可写缓存目录，兼容只读 .app）"""

    @staticmethod
    def _resource_dir() -> Path:
        if getattr(sys, 'frozen', False):
            meipass = getattr(sys, '_MEIPASS', None)
            if meipass:
                return Path(meipass)
            return Path(sys.executable).resolve().parent
        return Path(__file__).resolve().parent

    @staticmethod
    def get_local_ffmpeg_dir() -> Path:
        """获取可写的离线 FFmpeg 解压缓存目录"""
        return get_ffmpeg_cache_dir()

    @staticmethod
    def get_bundled_ffmpeg_dir() -> Path:
        """获取打包内置的只读 .ffmpeg 目录"""
        return FFmpegInstaller._resource_dir() / '.ffmpeg'

    @staticmethod
    def get_packages_dir() -> Path:
        """获取离线压缩包目录 ffmpeg_packages"""
        return FFmpegInstaller._resource_dir() / 'ffmpeg_packages'

    @staticmethod
    def _exe_names() -> Tuple[str, str]:
        if platform.system() == 'Windows':
            return 'ffmpeg.exe', 'ffprobe.exe'
        return 'ffmpeg', 'ffprobe'

    @staticmethod
    def check_local_ffmpeg() -> bool:
        """检查内置 .ffmpeg 或用户缓存目录中是否已有 ffmpeg 与 ffprobe"""
        ffmpeg_name, ffprobe_name = FFmpegInstaller._exe_names()
        for candidate_dir in (FFmpegInstaller.get_bundled_ffmpeg_dir(), FFmpegInstaller.get_local_ffmpeg_dir()):
            ffmpeg_exe = candidate_dir / ffmpeg_name
            ffprobe_exe = candidate_dir / ffprobe_name
            if ffmpeg_exe.is_file() and ffprobe_exe.is_file():
                _prepend_to_path_once(candidate_dir)
                return True
        return False

    @staticmethod
    def check_ffmpeg() -> bool:
        """检查离线安装或系统 PATH 中的 FFmpeg/FFprobe 是否均可用"""
        if FFmpegInstaller.check_local_ffmpeg():
            return True
        ffmpeg_bin = find_ffmpeg()
        ffprobe_bin = find_ffprobe()
        ffmpeg_ok = Path(ffmpeg_bin).is_file() or bool(shutil.which(ffmpeg_bin))
        ffprobe_ok = Path(ffprobe_bin).is_file() or bool(shutil.which(ffprobe_bin))
        return ffmpeg_ok and ffprobe_ok

    @staticmethod
    def get_system_arch() -> str:
        machine = platform.machine().lower()
        if machine in ('x86_64', 'amd64'):
            return 'x86_64'
        if machine in ('arm64', 'aarch64') or machine.startswith('arm'):
            return 'arm'
        if machine in ('i386', 'i686', 'x86'):
            return 'x86'
        return 'x86_64'

    @staticmethod
    def install_ffmpeg(parent=None, silent: bool = False) -> bool:
        """仅使用项目内置静态安装包离线安装 FFmpeg/FFprobe"""
        return FFmpegInstaller._install_from_local(parent, silent=silent)

    @staticmethod
    def _install_from_local(parent=None, silent: bool = False) -> bool:
        packages_dir = FFmpegInstaller.get_packages_dir()
        supported_suffixes = ('.zip', '.tar.gz', '.tar.xz', '.tar', '.7z')
        package_files: List[Path] = []

        if packages_dir.exists():
            for f in sorted(packages_dir.iterdir()):
                if f.is_file() and str(f).lower().endswith(supported_suffixes):
                    package_files.append(f)

        if not package_files:
            if not silent:
                messagebox.showerror(
                    "未找到安装包",
                    f"未在以下目录找到 FFmpeg 安装包:\n{packages_dir}\n\n"
                    "请将 FFmpeg 压缩包 (.zip/.tar.gz) 放到该目录下",
                    parent=parent,
                )
            return False

        for file_path in package_files:
            try:
                FFmpegInstaller.install_static_ffmpeg_from_local(str(file_path), None)
            except Exception as e:
                print(f"处理 {file_path} 失败: {e}")

        ffmpeg_dir = FFmpegInstaller.get_local_ffmpeg_dir()
        ffmpeg_name, ffprobe_name = FFmpegInstaller._exe_names()
        ffmpeg_exe = ffmpeg_dir / ffmpeg_name
        ffprobe_exe = ffmpeg_dir / ffprobe_name

        if ffmpeg_exe.is_file() and ffprobe_exe.is_file():
            _prepend_to_path_once(ffmpeg_dir)
            if not silent:
                messagebox.showinfo("成功", f"FFmpeg 安装成功!\n安装位置: {ffmpeg_dir}", parent=parent)
            return True
        if ffmpeg_exe.is_file():
            if not silent:
                messagebox.showerror("失败", f"仅安装到 ffmpeg，缺少 ffprobe\n安装位置: {ffmpeg_dir}", parent=parent)
            return False
        if not silent:
            messagebox.showerror("失败", "FFmpeg 安装失败，请检查安装包是否正确", parent=parent)
        return False

    @staticmethod
    def _stream_copy_to_file(src_fileobj, target_path: Path) -> None:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        with open(target_path, 'wb') as dst:
            shutil.copyfileobj(src_fileobj, dst, length=1024 * 1024)
        if platform.system() != 'Windows':
            os.chmod(target_path, 0o755)

    @staticmethod
    def install_static_ffmpeg_from_local(
        local_file_path: str,
        progress_callback=None,
        target_dir: Optional[Path] = None,
    ) -> bool:
        """从本地压缩包流式解压静态编译的 ffmpeg / ffprobe 到可写目录"""
        if progress_callback:
            progress_callback(f"本地文件: {local_file_path}")

        ffmpeg_dir = Path(target_dir) if target_dir is not None else FFmpegInstaller.get_local_ffmpeg_dir()
        ffmpeg_dir.mkdir(parents=True, exist_ok=True)

        archive_path = Path(local_file_path)
        if not archive_path.is_file():
            if progress_callback:
                progress_callback(f"✗ 文件不存在: {local_file_path}")
            return False

        ffmpeg_name, ffprobe_name = FFmpegInstaller._exe_names()
        extracted_ffmpeg = False
        extracted_ffprobe = False

        try:
            lower_path = str(archive_path).lower()

            if lower_path.endswith('.zip'):
                with zipfile.ZipFile(archive_path, 'r') as zip_ref:
                    for member in zip_ref.infolist():
                        if member.is_dir():
                            continue
                        base = Path(member.filename).name.lower()
                        if base in ('ffmpeg', 'ffmpeg.exe'):
                            with zip_ref.open(member, 'r') as src:
                                FFmpegInstaller._stream_copy_to_file(src, ffmpeg_dir / ffmpeg_name)
                            extracted_ffmpeg = True
                        elif base in ('ffprobe', 'ffprobe.exe'):
                            with zip_ref.open(member, 'r') as src:
                                FFmpegInstaller._stream_copy_to_file(src, ffmpeg_dir / ffprobe_name)
                            extracted_ffprobe = True

            elif lower_path.endswith(('.tar.gz', '.tar.xz', '.tar')):
                with tarfile.open(archive_path, 'r:*') as tar_ref:
                    for member in tar_ref.getmembers():
                        if not member.isfile():
                            continue
                        base = Path(member.name).name.lower()
                        if base in ('ffmpeg', 'ffmpeg.exe'):
                            src = tar_ref.extractfile(member)
                            if src is not None:
                                with src:
                                    FFmpegInstaller._stream_copy_to_file(src, ffmpeg_dir / ffmpeg_name)
                                extracted_ffmpeg = True
                        elif base in ('ffprobe', 'ffprobe.exe'):
                            src = tar_ref.extractfile(member)
                            if src is not None:
                                with src:
                                    FFmpegInstaller._stream_copy_to_file(src, ffmpeg_dir / ffprobe_name)
                                extracted_ffprobe = True

            elif lower_path.endswith('.7z'):
                with tempfile.TemporaryDirectory(prefix='mediascan_7z_') as tmp_dir:
                    subprocess.run(
                        ['7z', 'x', str(archive_path), f'-o{tmp_dir}', '-y'],
                        capture_output=True, text=True, timeout=60, check=False
                    )
                    for item in Path(tmp_dir).rglob('*'):
                        if not item.is_file():
                            continue
                        base = item.name.lower()
                        if base in ('ffmpeg', 'ffmpeg.exe'):
                            with open(item, 'rb') as src:
                                FFmpegInstaller._stream_copy_to_file(src, ffmpeg_dir / ffmpeg_name)
                            extracted_ffmpeg = True
                        elif base in ('ffprobe', 'ffprobe.exe'):
                            with open(item, 'rb') as src:
                                FFmpegInstaller._stream_copy_to_file(src, ffmpeg_dir / ffprobe_name)
                            extracted_ffprobe = True

            if not (extracted_ffmpeg or extracted_ffprobe):
                if progress_callback:
                    progress_callback("✗ 压缩包中未找到 ffmpeg 或 ffprobe 可执行文件")
                return False

            _prepend_to_path_once(ffmpeg_dir)
            if progress_callback:
                progress_callback(
                    f"✓ 解压完成 (ffmpeg: {'✓' if extracted_ffmpeg else '-'}, "
                    f"ffprobe: {'✓' if extracted_ffprobe else '-'}) -> {ffmpeg_dir}"
                )
            return True

        except Exception as e:
            if progress_callback:
                progress_callback(f"✗ 安装失败: {e}")
            return False


class IINAPlayerManager:
    """离线内置 IINA 播放器管理器（支持本机复用、离线自动解压与 iina-cli 时间码精准跳转）"""

    @staticmethod
    def get_local_player_dir() -> Path:
        return get_player_cache_dir()

    @staticmethod
    def get_packages_dir() -> Path:
        return FFmpegInstaller._resource_dir() / 'player_packages'

    @staticmethod
    def _is_valid_iina_app(app_path: Path) -> bool:
        return (app_path / 'Contents' / 'MacOS' / 'IINA').is_file()

    @staticmethod
    def get_iina_cli(app_path: Path) -> Optional[Path]:
        cli = app_path / 'Contents' / 'MacOS' / 'iina-cli'
        if cli.is_file():
            if os.name != 'nt' and not os.access(cli, os.X_OK):
                try:
                    os.chmod(cli, 0o755)
                except Exception:
                    pass
            return cli
        return None

    @staticmethod
    def find_iina_app(prefer_system: bool = True) -> Optional[Path]:
        """按优先级查找可用的 IINA.app（系统已装 / 用户离线缓存 / 内置目录）"""
        candidates: List[Path] = []
        if prefer_system and platform.system() == 'Darwin':
            candidates.extend([
                Path('/Applications/IINA.app'),
                Path.home() / 'Applications' / 'IINA.app',
            ])
        candidates.extend([
            IINAPlayerManager.get_local_player_dir() / 'IINA.app',
            IINAPlayerManager.get_packages_dir() / 'IINA.app',
            FFmpegInstaller._resource_dir() / 'IINA.app',
        ])
        for cand in candidates:
            if IINAPlayerManager._is_valid_iina_app(cand):
                return cand
        return None

    @staticmethod
    def _extract_archive(archive_path: Path, target_dir: Path) -> Optional[Path]:
        """在 macOS 上优先使用 ditto 解压 .zip 以完整保留 Framework 符号链接与官方签名"""
        target_dir.mkdir(parents=True, exist_ok=True)
        stage_dir = Path(tempfile.mkdtemp(prefix='mediascan_iina_', dir=str(target_dir)))
        try:
            lower = str(archive_path).lower()
            if lower.endswith('.zip'):
                if platform.system() == 'Darwin' and shutil.which('ditto'):
                    r = subprocess.run(
                        ['ditto', '-x', '-k', str(archive_path), str(stage_dir)],
                        capture_output=True, text=True, timeout=180, check=False,
                    )
                    if r.returncode != 0:
                        raise RuntimeError(r.stderr.strip() or 'ditto 解压 IINA.zip 失败')
                else:
                    with zipfile.ZipFile(archive_path, 'r') as zf:
                        zf.extractall(stage_dir)
            elif lower.endswith(('.tar.gz', '.tar.xz', '.tar')):
                with tarfile.open(archive_path, 'r:*') as tf:
                    tf.extractall(stage_dir)
            else:
                return None

            found_app: Optional[Path] = None
            direct = stage_dir / 'IINA.app'
            if IINAPlayerManager._is_valid_iina_app(direct):
                found_app = direct
            else:
                for p in stage_dir.rglob('IINA.app'):
                    if IINAPlayerManager._is_valid_iina_app(p):
                        found_app = p
                        break

            if found_app is None:
                return None

            dst_app = target_dir / 'IINA.app'
            if dst_app.exists():
                shutil.rmtree(dst_app, ignore_errors=True)
            shutil.move(str(found_app), str(dst_app))

            if platform.system() == 'Darwin':
                try:
                    subprocess.run(['xattr', '-cr', str(dst_app)], capture_output=True, timeout=30, check=False)
                except Exception:
                    pass
                for bin_name in ('IINA', 'iina-cli'):
                    bin_p = dst_app / 'Contents' / 'MacOS' / bin_name
                    if bin_p.is_file():
                        try:
                            os.chmod(bin_p, 0o755)
                        except Exception:
                            pass

            return dst_app if IINAPlayerManager._is_valid_iina_app(dst_app) else None
        finally:
            shutil.rmtree(stage_dir, ignore_errors=True)

    @staticmethod
    def ensure_iina_app(parent=None, silent: bool = False, force_extract: bool = False) -> Optional[Path]:
        """获取可用的 IINA.app；若本机与缓存均不存在，则从内置 player_packages/ 自动离线解压"""
        if not force_extract:
            existing = IINAPlayerManager.find_iina_app(prefer_system=True)
            if existing is not None:
                return existing

        packages_dir = IINAPlayerManager.get_packages_dir()
        archive: Optional[Path] = None
        if packages_dir.is_dir():
            for name in ('IINA.zip', 'iina.zip'):
                cand = packages_dir / name
                if cand.is_file():
                    archive = cand
                    break
            if archive is None:
                for item in sorted(packages_dir.iterdir()):
                    if item.is_file() and str(item).lower().endswith(('.zip', '.tar.gz', '.tar.xz', '.tar')):
                        archive = item
                        break

        if archive is None:
            if not silent:
                messagebox.showwarning(
                    "未找到内置 IINA",
                    f"未检测到本机 IINA，且未在以下目录找到离线安装包:\n{packages_dir}\n\n"
                    "请将 IINA.zip 放入该目录后再试。",
                    parent=parent,
                )
            return None

        try:
            extracted = IINAPlayerManager._extract_archive(archive, IINAPlayerManager.get_local_player_dir())
            if extracted is not None:
                if not silent:
                    messagebox.showinfo("成功", f"内置 IINA 已就绪:\n{extracted}", parent=parent)
                return extracted
        except Exception as e:
            if not silent:
                messagebox.showerror("解压失败", f"离线解压内置 IINA 失败:\n{e}", parent=parent)
            return None

        if not silent:
            messagebox.showerror("解压失败", "离线压缩包中未找到有效的 IINA.app", parent=parent)
        return None

    @staticmethod
    def build_launch_command(
        file_path: str,
        iina_app: Path,
        start_seconds: Optional[float] = None,
    ) -> Tuple[List[str], bool]:
        """
        构造 IINA 启动命令，返回 (cmd, use_popen)。
        当存在 iina-cli 时优先使用 iina-cli --no-stdin（支持 --mpv-start 精准跳转时间码）。
        """
        cli = IINAPlayerManager.get_iina_cli(iina_app)
        if cli is not None:
            cmd = [str(cli), '--no-stdin']
            if start_seconds is not None and start_seconds > 0.0:
                cmd.append(f'--mpv-start={start_seconds:.2f}')
            cmd.append(file_path)
            return cmd, True
        return ['open', '-a', str(iina_app), file_path], False


class MediaCheckerGUI:
    """媒体文件检测器 GUI（全主线程 Tk 更新 + 独立进程组管理）"""

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(f"媒体素材检测工具 v{VERSION}")
        self.root.geometry("1220x790")
        self.root.minsize(960, 640)

        self._closing = False
        self._ui_queue: queue.Queue = queue.Queue()
        self._log_lock = threading.Lock()
        self._disk_write_lock = threading.Lock()
        self._mem_warn_level_mb = 2048

        # 持久化路径（用户可写应用数据目录）
        self.app_data_dir = get_app_data_dir()
        self.config_db = self.app_data_dir / 'config.json'
        self.scanned_files_db = self.app_data_dir / 'scanned_files.json'
        self.review_status_db = self.app_data_dir / 'review_status.json'
        self._migrate_legacy_data_files()

        # 共享检测参数配置
        self._config = self._load_config()
        self.scan_profile_var = tk.StringVar(
            value=SCAN_PROFILE_LABELS.get(self._config.get('scan_profile', 'fast'), SCAN_PROFILE_LABELS['fast'])
        )
        self.max_scan_minutes_var = tk.IntVar(
            value=int(self._config.get('max_scan_minutes', DEFAULT_SCAN_MINUTES))
        )
        self.scan_full_video_var = tk.BooleanVar(
            value=bool(self._config.get('scan_full_video', False))
        )
        self.worker_mode_var = tk.StringVar(
            value=str(self._config.get('worker_mode', '自动'))
        )
        self.use_gpu_var = tk.BooleanVar(
            value=bool(self._config.get('use_gpu', False))
        )

        # 手动模式状态变量
        self.scan_path = tk.StringVar()
        self.recursive_var = tk.BooleanVar(value=bool(self._config.get('recursive', True)))
        self.is_scanning = False
        self.stop_event = threading.Event()
        self.checker: Optional[MediaChecker] = None
        self.manual_checker: Optional[MediaChecker] = None
        self.scan_thread: Optional[threading.Thread] = None
        self.results: List[Dict[str, Any]] = []
        self._result_tree_items: Dict[str, Dict[str, Any]] = {}
        self._results_lock = threading.Lock()
        self.manual_review_filter_var = tk.StringVar(value='未审核')

        # 进度统计
        self.total_files = 0
        self.scanned_files = 0
        self.total_size = 0
        self.scanned_size = 0
        self.file_sizes: Dict[str, int] = {}
        self.scan_start_time = 0.0
        self._active_file_progress: Dict[str, Dict[str, Any]] = {}
        self._scan_phase_text = "就绪"
        self.runtime_logs: deque = deque(maxlen=MAX_LOG_ENTRIES)
        self.monitor_runtime_logs: deque = deque(maxlen=MAX_LOG_ENTRIES)

        # 自动监控模式状态变量
        self.monitor_path = tk.StringVar()
        self.monitor_recursive_var = tk.BooleanVar(value=bool(self._config.get('monitor_recursive', True)))
        self.monitor_interval_var = tk.IntVar(value=int(self._config.get('monitor_interval', 10)))
        self.is_monitoring = False
        self.monitor_thread: Optional[threading.Thread] = None
        self.monitor_stop_event = threading.Event()
        self.monitor_checker: Optional[MediaChecker] = None
        self.scanned_files_set = set()
        self.scanned_files_meta: Dict[str, Dict[str, Any]] = {}
        self.monitor_pending_files: Dict[str, Dict[str, Any]] = {}
        self.monitor_results: List[Dict[str, Any]] = []
        self._monitor_result_tree_items: Dict[str, Dict[str, Any]] = {}
        self.monitor_review_filter_var = tk.StringVar(value='未审核')
        self.monitor_start_time = 0.0
        self.monitor_count = 0
        self.monitor_issue_count = 0
        self._monitor_active_progress: Dict[str, Dict[str, Any]] = {}
        self._monitor_base_status = "状态: 未启动"
        self._monitor_lock = threading.Lock()

        # 音频检测 (WAV) 模式状态变量（与视频完全隔离）
        self.audio_scan_path = tk.StringVar()
        self.audio_recursive_var = tk.BooleanVar(value=bool(self._config.get('audio_recursive', True)))
        self.audio_dropout_ms_var = tk.IntVar(value=int(self._config.get('audio_dropout_ms', DEFAULT_AUDIO_DROPOUT_MS)))
        self.audio_detect_glitch_var = tk.BooleanVar(value=bool(self._config.get('audio_detect_glitch', True)))
        self.audio_worker_mode_var = tk.StringVar(value=str(self._config.get('audio_worker_mode', '自动')))
        self.is_audio_scanning = False
        self.audio_stop_event = threading.Event()
        self.audio_checker: Optional[MediaChecker] = None
        self.audio_scan_thread: Optional[threading.Thread] = None
        self.audio_results: List[Dict[str, Any]] = []
        self._audio_result_tree_items: Dict[str, Dict[str, Any]] = {}
        self._audio_lock = threading.Lock()
        self.audio_review_filter_var = tk.StringVar(value='未审核')
        self.audio_total_files = 0
        self.audio_scanned_files = 0
        self.audio_total_size = 0
        self.audio_scanned_size = 0
        self.audio_file_sizes: Dict[str, int] = {}
        self.audio_scan_start_time = 0.0
        self._audio_active_progress: Dict[str, Dict[str, Any]] = {}
        self._audio_phase_text = "就绪"
        self.audio_runtime_logs: deque = deque(maxlen=MAX_LOG_ENTRIES)

        self.review_records: Dict[str, Dict[str, Any]] = {}
        self._load_scanned_files()
        self._load_review_records()

        self._create_widgets()
        self._init_result_tree_interactions()
        self._create_menu()
        self._sync_scan_duration_widgets()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._init_checker()
        self._poll_ui_queue()
        self.root.after(200, self._setup_native_drop)

    # ==================== macOS 原生拖放 ====================

    def _setup_native_drop(self, retry: int = 0) -> None:
        if self._closing:
            return
        ok_manual = drop_target.enable_drop(
            self.root,
            self.manual_path_entry,
            lambda paths: self._enqueue_ui(lambda p=paths: self._apply_dropped_manual_paths(p)),
        )
        ok_monitor = drop_target.enable_drop(
            self.root,
            self.monitor_path_entry,
            lambda paths: self._enqueue_ui(lambda p=paths: self._apply_dropped_monitor_paths(p)),
        )
        ok_audio = drop_target.enable_drop(
            self.root,
            self.audio_path_entry,
            lambda paths: self._enqueue_ui(lambda p=paths: self._apply_dropped_audio_paths(p)),
        )
        if ok_manual or ok_monitor or ok_audio:
            self.notebook.bind(
                '<<NotebookTabChanged>>',
                lambda _e: self.root.after_idle(drop_target.sync_all),
                add='+',
            )
            self._log("已启用 macOS 原生拖放：可直接将文件夹或媒体文件拖入路径栏")
        elif platform.system() == 'Darwin' and retry < 5:
            self.root.after(250, lambda: self._setup_native_drop(retry + 1))

    def _apply_dropped_audio_paths(self, paths: Tuple[str, ...]) -> None:
        if self.is_audio_scanning:
            self._log_audio("当前正在扫描音频中，忽略拖入路径", "WARN")
            return
        for raw_path in paths:
            p = Path(raw_path)
            if p.exists():
                self.audio_scan_path.set(str(p))
                self._log_audio(f"拖入音频扫描路径: {p}")
                return

    def _apply_dropped_manual_paths(self, paths: Tuple[str, ...]) -> None:
        if self.is_scanning:
            self._log("当前正在扫描中，忽略拖入路径", "WARN")
            return
        for raw_path in paths:
            p = Path(raw_path)
            if p.exists():
                self.scan_path.set(str(p))
                self._log(f"拖入扫描路径: {p}")
                return

    def _apply_dropped_monitor_paths(self, paths: Tuple[str, ...]) -> None:
        if self.is_monitoring:
            self._log_monitor("当前正在监控中，请先停止监控后再更换路径", "WARN")
            return
        for raw_path in paths:
            p = Path(raw_path)
            if not p.exists():
                continue
            target_dir = p if p.is_dir() else p.parent
            self.monitor_path.set(str(target_dir))
            self._log_monitor(f"拖入监控路径: {target_dir}")
            return

    # ==================== 线程安全 UI 队列与生命周期 ====================

    def _enqueue_ui(self, func: Callable[[], None]) -> None:
        if self._closing:
            return
        self._ui_queue.put(func)

    def _poll_ui_queue(self) -> None:
        if self._closing:
            return
        processed = 0
        while processed < 200:
            try:
                callback = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                callback()
            except tk.TclError:
                return
            except Exception as e:
                log_crash(f"UI 队列回调异常: {e}", exc_info=True)
            processed += 1
        if not self._closing:
            try:
                self.root.after(80, self._poll_ui_queue)
            except tk.TclError:
                pass

    def _on_close(self) -> None:
        """关闭窗口时安全终止所有正在运行的子进程并保存配置"""
        self._closing = True
        self._save_config()

        self.stop_event.set()
        self.monitor_stop_event.set()
        self.audio_stop_event.set()
        self.is_scanning = False
        self.is_monitoring = False
        self.is_audio_scanning = False

        for checker in (self.manual_checker, self.monitor_checker, self.audio_checker, self.checker):
            if checker is not None:
                try:
                    checker.stop()
                except Exception:
                    pass

        try:
            self.root.destroy()
        except tk.TclError:
            pass

    # ==================== 配置与数据迁移 ====================

    def _migrate_legacy_data_files(self) -> None:
        """首次升级至 v1.5.0 时将脚本目录下的旧记录迁移到用户数据目录"""
        legacy_dir = Path(__file__).resolve().parent
        migrations = (
            (legacy_dir / '.scanned_files.json', self.scanned_files_db),
            (legacy_dir / '.review_status.json', self.review_status_db),
        )
        for src, dst in migrations:
            if src.is_file() and not dst.exists():
                try:
                    shutil.copy2(str(src), str(dst))
                except Exception:
                    pass

    def _load_config(self) -> Dict[str, Any]:
        defaults = {
            'scan_profile': 'fast',
            'max_scan_minutes': DEFAULT_SCAN_MINUTES,
            'scan_full_video': False,
            'worker_mode': '自动',
            'use_gpu': False,
            'recursive': True,
            'monitor_recursive': True,
            'monitor_interval': 10,
            'audio_recursive': True,
            'audio_dropout_ms': DEFAULT_AUDIO_DROPOUT_MS,
            'audio_detect_glitch': True,
            'audio_worker_mode': '自动',
        }
        try:
            if self.config_db.is_file():
                with open(self.config_db, 'r', encoding='utf-8') as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    defaults.update(loaded)
        except Exception:
            pass

        minutes = normalize_max_scan_minutes(defaults.get('max_scan_minutes'))
        defaults['max_scan_minutes'] = minutes if minutes is not None else DEFAULT_SCAN_MINUTES
        if defaults.get('scan_profile') not in SCAN_PROFILE_LABELS:
            defaults['scan_profile'] = 'fast'
        if str(defaults.get('worker_mode', '自动')) not in WORKER_MODE_OPTIONS:
            defaults['worker_mode'] = '自动'
        if str(defaults.get('audio_worker_mode', '自动')) not in WORKER_MODE_OPTIONS:
            defaults['audio_worker_mode'] = '自动'
        defaults['use_gpu'] = bool(defaults.get('use_gpu', False))
        defaults['audio_recursive'] = bool(defaults.get('audio_recursive', True))
        defaults['audio_detect_glitch'] = bool(defaults.get('audio_detect_glitch', True))
        try:
            defaults['audio_dropout_ms'] = max(5, min(500, int(defaults.get('audio_dropout_ms', DEFAULT_AUDIO_DROPOUT_MS))))
        except (TypeError, ValueError):
            defaults['audio_dropout_ms'] = DEFAULT_AUDIO_DROPOUT_MS
        try:
            defaults['monitor_interval'] = max(5, min(60, int(defaults.get('monitor_interval', 10))))
        except (TypeError, ValueError):
            defaults['monitor_interval'] = 10
        return defaults

    def _get_safe_scan_profile(self) -> str:
        try:
            label = self.scan_profile_var.get()
        except tk.TclError:
            return 'fast'
        return LABEL_TO_SCAN_PROFILE.get(label, 'fast')

    def _get_safe_max_scan_minutes(self) -> Optional[int]:
        try:
            if self.scan_full_video_var.get():
                return None
            raw = int(self.max_scan_minutes_var.get())
        except (tk.TclError, ValueError):
            raw = DEFAULT_SCAN_MINUTES
            try:
                self.max_scan_minutes_var.set(raw)
            except tk.TclError:
                pass
        clamped = max(MIN_SCAN_MINUTES, min(MAX_SCAN_MINUTES, raw))
        if clamped != raw:
            try:
                self.max_scan_minutes_var.set(clamped)
            except tk.TclError:
                pass
        return clamped

    def _get_safe_monitor_interval(self) -> int:
        try:
            raw = int(self.monitor_interval_var.get())
        except (tk.TclError, ValueError):
            raw = 10
            try:
                self.monitor_interval_var.set(raw)
            except tk.TclError:
                pass
        clamped = max(5, min(60, raw))
        if clamped != raw:
            try:
                self.monitor_interval_var.set(clamped)
            except tk.TclError:
                pass
        return clamped

    def _get_safe_worker_mode(self) -> str:
        try:
            val = str(self.worker_mode_var.get())
        except tk.TclError:
            return '自动'
        return val if val in WORKER_MODE_OPTIONS else '自动'

    def _get_safe_audio_worker_mode(self) -> str:
        try:
            val = str(self.audio_worker_mode_var.get())
        except tk.TclError:
            return '自动'
        return val if val in WORKER_MODE_OPTIONS else '自动'

    def _get_safe_audio_dropout_ms(self) -> int:
        try:
            raw = int(self.audio_dropout_ms_var.get())
        except (tk.TclError, ValueError):
            raw = DEFAULT_AUDIO_DROPOUT_MS
            try:
                self.audio_dropout_ms_var.set(raw)
            except tk.TclError:
                pass
        clamped = max(5, min(500, raw))
        if clamped != raw:
            try:
                self.audio_dropout_ms_var.set(clamped)
            except tk.TclError:
                pass
        return clamped

    def _save_config(self, *_args) -> None:
        try:
            minutes_val = DEFAULT_SCAN_MINUTES
            try:
                minutes_val = max(MIN_SCAN_MINUTES, min(MAX_SCAN_MINUTES, int(self.max_scan_minutes_var.get())))
            except (tk.TclError, ValueError):
                pass
            cfg = {
                'scan_profile': self._get_safe_scan_profile(),
                'max_scan_minutes': minutes_val,
                'scan_full_video': bool(self.scan_full_video_var.get()),
                'worker_mode': self._get_safe_worker_mode(),
                'use_gpu': bool(self.use_gpu_var.get()),
                'recursive': bool(self.recursive_var.get()),
                'monitor_recursive': bool(self.monitor_recursive_var.get()),
                'monitor_interval': self._get_safe_monitor_interval(),
                'audio_recursive': bool(self.audio_recursive_var.get()),
                'audio_dropout_ms': self._get_safe_audio_dropout_ms(),
                'audio_detect_glitch': bool(self.audio_detect_glitch_var.get()),
                'audio_worker_mode': self._get_safe_audio_worker_mode(),
            }
            with self._disk_write_lock:
                atomic_write_json(self.config_db, cfg)
        except Exception:
            pass

    def _sync_scan_duration_widgets(self, *_args) -> None:
        is_full = bool(self.scan_full_video_var.get())
        state = 'disabled' if is_full else 'normal'
        for spinbox in getattr(self, '_scan_duration_spinboxes', []):
            try:
                spinbox.config(state=state)
            except tk.TclError:
                pass
        self._save_config()

    # ==================== 菜单与帮助 ====================

    def _create_menu(self):
        menubar = tk.Menu(self.root)
        self.root.config(menu=menubar)

        file_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="文件", menu=file_menu)
        file_menu.add_command(label="选择扫描文件夹", command=self._browse_path)
        file_menu.add_command(label="选择单个视频文件", command=self._browse_single_file)
        file_menu.add_separator()
        file_menu.add_command(label="导出报告", command=self._export_active_report)
        file_menu.add_command(label="下载运行日志", command=self._export_runtime_log)
        file_menu.add_separator()
        file_menu.add_command(label="退出", command=self._on_close)

        tools_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="工具", menu=tools_menu)
        tools_menu.add_command(label="检查 FFmpeg 状态", command=self._check_ffmpeg_status)
        tools_menu.add_command(label="安装/更新 FFmpeg", command=self._install_ffmpeg)
        tools_menu.add_separator()
        tools_menu.add_command(label="检查内置 IINA 状态", command=self._check_iina_status)
        tools_menu.add_command(label="解压/修复内置 IINA", command=self._install_iina)
        tools_menu.add_separator()
        tools_menu.add_command(label="重置自动监控历史记录", command=self._reset_scanned_files)

        help_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="帮助", menu=help_menu)
        help_menu.add_command(label="使用说明", command=self._show_help)
        help_menu.add_command(label="关于", command=self._show_about)

    def _active_mode(self) -> str:
        try:
            idx = self.notebook.index(self.notebook.select())
            if idx == 1:
                return 'monitor'
            if idx == 2:
                return 'audio'
            return 'manual'
        except Exception:
            return 'manual'

    def _export_active_report(self):
        mode = self._active_mode()
        if mode == 'monitor':
            self._export_monitor_report()
        elif mode == 'audio':
            self._export_audio_report()
        else:
            self._export_report()

    def _export_runtime_log(self):
        self._export_diagnostics(self._active_mode())

    def _check_iina_status(self):
        iina_app = IINAPlayerManager.find_iina_app(prefer_system=True)
        if iina_app is not None:
            cli = IINAPlayerManager.get_iina_cli(iina_app)
            cli_note = f"支持时间码精准跳转 ({cli.name})" if cli else "未检测到 iina-cli（仅支持从头播放）"
            messagebox.showinfo(
                "内置 IINA 状态",
                f"✓ IINA 可用\n位置: {iina_app}\n跳转能力: {cli_note}",
                parent=self.root,
            )
        else:
            messagebox.showwarning(
                "内置 IINA 状态",
                f"尚未就绪。\n离线包目录: {IINAPlayerManager.get_packages_dir()}\n"
                "首次右键播放时将自动离线解压，或点击「工具 -> 解压/修复内置 IINA」。",
                parent=self.root,
            )

    def _install_iina(self):
        IINAPlayerManager.ensure_iina_app(parent=self.root, silent=False, force_extract=True)

    def _check_ffmpeg_status(self):
        if FFmpegInstaller.check_ffmpeg():
            ffmpeg_bin = find_ffmpeg()
            ffprobe_bin = find_ffprobe()
            try:
                result = subprocess.run(
                    [ffmpeg_bin, '-version'],
                    capture_output=True,
                    text=True,
                    timeout=5
                )
                version_line = result.stdout.split('\n')[0] if result.stdout else ''
                messagebox.showinfo(
                    "FFmpeg 状态",
                    f"✓ FFmpeg/FFprobe 可用\n"
                    f"ffmpeg: {ffmpeg_bin}\n"
                    f"ffprobe: {ffprobe_bin}\n\n"
                    f"{version_line}"
                )
            except Exception:
                messagebox.showinfo("FFmpeg 状态", f"✓ FFmpeg/FFprobe 可用\n位置: {ffmpeg_bin}")
        else:
            msg = (
                "✗ FFmpeg/FFprobe 未安装\n\n"
                f"请将内置静态安装包放到以下目录后，\n{FFmpegInstaller.get_packages_dir()}\n"
                "点击「工具 -> 安装/更新 FFmpeg」执行离线安装。"
            )
            messagebox.showwarning("FFmpeg 状态", msg)

    def _set_scan_controls_availability(self, enabled: bool) -> None:
        if not self.is_scanning:
            self._set_manual_scan_button_state(scanning=False, enabled=enabled)
        if not self.is_monitoring:
            self.toggle_monitor_button.config(state='normal' if enabled else 'disabled')
        if not self.is_audio_scanning and hasattr(self, 'audio_scan_toggle_button'):
            self._set_audio_scan_button_state(scanning=False, enabled=enabled)

    def _install_ffmpeg(self):
        if FFmpegInstaller.check_local_ffmpeg() and not messagebox.askyesno(
            "确认", "离线 FFmpeg/FFprobe 已安装，是否重新从安装包解压覆盖?"
        ):
            return
        FFmpegInstaller.install_ffmpeg(self.root)

        if FFmpegInstaller.check_ffmpeg():
            try:
                self.checker = self._create_checker()
                self._set_scan_controls_availability(True)
                self.status_label.config(text="就绪")
            except Exception as e:
                messagebox.showerror("错误", f"初始化失败: {e}")

    def _show_help(self):
        help_window = tk.Toplevel(self.root)
        help_window.title("使用说明")
        help_window.geometry("620x520")
        help_window.transient(self.root)

        help_text = scrolledtext.ScrolledText(help_window, wrap=tk.WORD, padx=10, pady=10)
        help_text.pack(fill=tk.BOTH, expand=True)

        help_content = f"""
媒体素材检测工具 v{VERSION} - 使用说明

【视频检测（手动扫描 / 自动监控）】
1. 点击「浏览文件夹...」或「选文件...」（或直接拖入）选择视频素材路径
2. 设置「单条时长」（1-90 分钟，默认 5 分钟；勾选「全片不限」则扫描整条视频）
3. 选择「检测档位」（极速 TURBO / 快速 FAST / 均衡 BALANCED / 深度 FULL）
4. 点击「开始扫描」，问题素材会实时显示在下方列表中
5. 审核操作统一在右键菜单完成：内置 IINA 跳转异常点播放 (-2s)、从头播放、查看详情、标记通过/问题、定位文件

【音频检测 (WAV)】
• 专为独立录音设备录制的 .wav / .bwf（含多轨 Poly WAV）设计，默认全片扫描。
• 检测项：WAV/RF64 文件头截断、FFmpeg 解码硬错误、实际解码时长截断、中途绝对数字零中断（自动排除全程未启用空轨，高亮多轨同步中断）以及可选数字爆音/坏块白噪检测。

【内置离线 IINA 与时间码跳转】
• 支持无网络环境自动解压内置 IINA（若本机已安装 /Applications/IINA.app 则优先复用）。
• 右键「内置 IINA 跳转异常点播放 (-2s)」可直接定位到首个异常时间码前 2 秒开始回放；详情弹窗中可任选异常时间码逐点跳转。

【数据与缓存目录】
• 配置文件、扫描历史与审核记录：{self.app_data_dir}
• 离线 FFmpeg 缓存：{FFmpegInstaller.get_local_ffmpeg_dir()}
• 离线 IINA 缓存：{IINAPlayerManager.get_local_player_dir()}
        """

        help_text.insert(tk.END, help_content.strip())
        help_text.config(state='disabled')
        ttk.Button(help_window, text="关闭", command=help_window.destroy).pack(pady=10)

    def _show_about(self):
        about_text = (
            "媒体素材检测工具\n\n"
            f"版本: v{VERSION}\n\n"
            "功能:\n"
            "• 视频手动扫描 / 自动监控（含静默截断检测）\n"
            "• 独立音频检测 (WAV/BWF 多轨全片中断与坏块排查)\n"
            "• 离线内置 FFmpeg 与 IINA 播放器（支持异常时间码前 2 秒跳转）\n"
            "• 人工复核标记与详细报告/诊断导出\n\n"
            f"数据目录: {self.app_data_dir}\n"
            f"FFmpeg 缓存: {FFmpegInstaller.get_local_ffmpeg_dir()}\n"
            f"IINA 缓存: {IINAPlayerManager.get_local_player_dir()}"
        )
        messagebox.showinfo("关于", about_text)

    def _create_checker(
        self,
        scan_profile: Optional[str] = None,
        max_scan_minutes: Any = 'USE_UI',
        use_gpu: Optional[bool] = None,
        ffmpeg_threads: Optional[int] = None,
    ) -> MediaChecker:
        profile = scan_profile if scan_profile is not None else self._get_safe_scan_profile()
        minutes = self._get_safe_max_scan_minutes() if max_scan_minutes == 'USE_UI' else max_scan_minutes
        gpu_flag = bool(self.use_gpu_var.get()) if use_gpu is None else bool(use_gpu)
        return MediaChecker(
            workers=1,
            use_gpu=gpu_flag,
            scan_profile=profile,
            issue_abort_threshold=10,
            max_scan_minutes=minutes,
            ffmpeg_threads=ffmpeg_threads,
        )

    def _init_checker(self):
        """初始化检测器并自动执行离线 FFmpeg 安装"""
        if FFmpegInstaller.check_local_ffmpeg():
            self._log(f"使用本地 FFmpeg: {find_ffmpeg()}")

        if not FFmpegInstaller.check_ffmpeg():
            self._log("检测到 FFmpeg/FFprobe 缺失，开始自动离线安装")
            success = FFmpegInstaller.install_ffmpeg(self.root, silent=True)
            if success and FFmpegInstaller.check_ffmpeg():
                try:
                    self.checker = self._create_checker()
                    self._log(f"FFmpeg/FFprobe 自动离线安装成功: {self.checker.ffmpeg_path}")
                except Exception as e:
                    self._set_scan_controls_availability(False)
                    self._log(f"FFmpeg 初始化失败: {e}", "ERROR")
                    self.status_label.config(text="依赖初始化失败")
            else:
                self._set_scan_controls_availability(False)
                self._log(
                    f"FFmpeg/FFprobe 自动离线安装失败，请确认 {FFmpegInstaller.get_packages_dir()} 中包含可用的静态安装包。",
                    "ERROR",
                )
                self.status_label.config(text="依赖安装失败")
        else:
            try:
                self.checker = self._create_checker()
                self._log(f"FFmpeg 检测成功: {self.checker.ffmpeg_path}")
            except RuntimeError as e:
                messagebox.showerror("错误", str(e))
                self._set_scan_controls_availability(False)
                self.status_label.config(text="依赖不可用")

    # ==================== UI 构建 ====================

    def _create_widgets(self):
        self._scan_duration_spinboxes: List[ttk.Spinbox] = []

        main_frame = ttk.Frame(self.root, padding="10")
        main_frame.pack(fill=tk.BOTH, expand=True)

        self.notebook = ttk.Notebook(main_frame)
        self.notebook.pack(fill=tk.BOTH, expand=True)

        manual_tab = ttk.Frame(self.notebook, padding="10")
        self.notebook.add(manual_tab, text="视频手动扫描")

        auto_tab = ttk.Frame(self.notebook, padding="10")
        self.notebook.add(auto_tab, text="视频自动监控")

        audio_tab = ttk.Frame(self.notebook, padding="10")
        self.notebook.add(audio_tab, text="音频检测 (WAV)")

        self._create_manual_mode_ui(manual_tab)
        self._create_auto_mode_ui(auto_tab)
        self._create_audio_mode_ui(audio_tab)

    def _add_shared_scan_controls(self, parent_frame: ttk.Frame) -> None:
        """在手动与监控选项栏中添加共享的扫描时长（1-90分钟/全片）、档位、并发与硬件解码控件"""
        ttk.Label(parent_frame, text="单条时长:").pack(side=tk.LEFT, padx=(0, 4))
        duration_spinbox = ttk.Spinbox(
            parent_frame,
            from_=MIN_SCAN_MINUTES,
            to=MAX_SCAN_MINUTES,
            textvariable=self.max_scan_minutes_var,
            width=4,
            command=self._save_config,
        )
        duration_spinbox.pack(side=tk.LEFT, padx=(0, 3))
        duration_spinbox.bind('<FocusOut>', self._save_config)
        self._scan_duration_spinboxes.append(duration_spinbox)
        ttk.Label(parent_frame, text="分钟").pack(side=tk.LEFT, padx=(0, 6))

        full_cb = ttk.Checkbutton(
            parent_frame,
            text="全片不限",
            variable=self.scan_full_video_var,
            command=self._sync_scan_duration_widgets,
        )
        full_cb.pack(side=tk.LEFT, padx=(0, 14))

        ttk.Label(parent_frame, text="检测档位:").pack(side=tk.LEFT, padx=(0, 4))
        profile_combo = ttk.Combobox(
            parent_frame,
            textvariable=self.scan_profile_var,
            values=tuple(SCAN_PROFILE_LABELS.values()),
            state='readonly',
            width=20,
        )
        profile_combo.pack(side=tk.LEFT, padx=(0, 14))
        profile_combo.bind('<<ComboboxSelected>>', self._save_config)

        ttk.Label(parent_frame, text="并发:").pack(side=tk.LEFT, padx=(0, 4))
        worker_combo = ttk.Combobox(
            parent_frame,
            textvariable=self.worker_mode_var,
            values=WORKER_MODE_OPTIONS,
            state='readonly',
            width=5,
        )
        worker_combo.pack(side=tk.LEFT, padx=(0, 12))
        worker_combo.bind('<<ComboboxSelected>>', self._save_config)

        ttk.Checkbutton(
            parent_frame,
            text="GPU 硬件解码",
            variable=self.use_gpu_var,
            command=self._save_config,
        ).pack(side=tk.LEFT)

    def _create_manual_mode_ui(self, parent):
        # ========== 路径选择 ==========
        path_frame = ttk.LabelFrame(parent, text="扫描路径（可直接拖入文件夹或视频文件）", padding="5")
        path_frame.pack(fill=tk.X, pady=(0, 8))

        path_input_frame = ttk.Frame(path_frame)
        path_input_frame.pack(fill=tk.X)

        ttk.Label(path_input_frame, text="路径:").pack(side=tk.LEFT, padx=(0, 5))
        self.manual_path_entry = ttk.Entry(path_input_frame, textvariable=self.scan_path, width=60)
        self.manual_path_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 5))

        self.browse_button = ttk.Button(path_input_frame, text="浏览文件夹...", command=self._browse_path)
        self.browse_button.pack(side=tk.LEFT, padx=(0, 5))

        self.browse_file_button = ttk.Button(path_input_frame, text="选文件...", command=self._browse_single_file)
        self.browse_file_button.pack(side=tk.LEFT)

        # ========== 扫描选项 ==========
        options_frame = ttk.LabelFrame(parent, text="扫描选项", padding="5")
        options_frame.pack(fill=tk.X, pady=(0, 8))

        options_row = ttk.Frame(options_frame)
        options_row.pack(fill=tk.X)

        ttk.Checkbutton(
            options_row,
            text="递归扫描子目录",
            variable=self.recursive_var,
            command=self._save_config,
        ).pack(side=tk.LEFT, padx=(0, 18))

        self._add_shared_scan_controls(options_row)

        # ========== 检测说明 ==========
        params_frame = ttk.LabelFrame(parent, text="检测范围", padding="5")
        params_frame.pack(fill=tk.X, pady=(0, 8))

        params_row = ttk.Frame(params_frame)
        params_row.pack(fill=tk.X)

        ttk.Label(params_row, text="检测类型: 坏帧、花帧、撕裂帧/过度交错").pack(side=tk.LEFT, padx=(0, 10))
        ttk.Label(
            params_row,
            text="(快速档跳过B帧保留全部参考帧；极速档仅解关键帧可提速5-15倍；并发自动匹配多核CPU)",
            foreground='gray',
        ).pack(side=tk.LEFT)

        # ========== 控制按钮 ==========
        control_frame = ttk.Frame(parent)
        control_frame.pack(fill=tk.X, pady=(0, 8))

        self.scan_toggle_button = ttk.Button(control_frame, text="开始扫描", command=self._toggle_scan, width=14)
        self.scan_toggle_button.pack(side=tk.LEFT, padx=(0, 8))

        self.export_button = ttk.Button(control_frame, text="导出报告", command=self._export_report, width=12, state='disabled')
        self.export_button.pack(side=tk.LEFT, padx=(0, 8))

        self.export_log_button = ttk.Button(control_frame, text="导出诊断", command=self._export_manual_diagnostics, width=12, state='disabled')
        self.export_log_button.pack(side=tk.LEFT, padx=(0, 8))

        ttk.Button(control_frame, text="清空日志", command=self._clear_manual_log, width=10).pack(side=tk.LEFT)

        # ========== 进度与速度状态 ==========
        progress_frame = ttk.LabelFrame(parent, text="扫描进度与状态", padding="6")
        progress_frame.pack(fill=tk.X, pady=(0, 8))

        info_frame = ttk.Frame(progress_frame)
        info_frame.pack(fill=tk.X, pady=(0, 4))

        self.status_label = ttk.Label(info_frame, text="就绪", font=('Arial', 11, 'bold'))
        self.status_label.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.progress_info_label = ttk.Label(info_frame, text="0.0%", font=('Arial', 11, 'bold'))
        self.progress_info_label.pack(side=tk.RIGHT, padx=(10, 0))

        self.progress_bar = ttk.Progressbar(progress_frame, mode='determinate', maximum=100, length=100)
        self.progress_bar.pack(fill=tk.X, pady=(0, 5))

        detail_frame = ttk.Frame(progress_frame)
        detail_frame.pack(fill=tk.X)

        self.file_count_label = ttk.Label(detail_frame, text="文件: 0/0")
        self.file_count_label.pack(side=tk.LEFT, padx=(0, 16))

        self.size_label = ttk.Label(detail_frame, text="大小: 0 MB / 0 MB")
        self.size_label.pack(side=tk.LEFT, padx=(0, 16))

        self.speed_label = ttk.Label(detail_frame, text="速度: -")
        self.speed_label.pack(side=tk.LEFT, padx=(0, 16))

        self.passed_label = ttk.Label(detail_frame, text="通过: 0", foreground='#1f7a1f')
        self.passed_label.pack(side=tk.LEFT, padx=(0, 14))

        self.failed_label = ttk.Label(detail_frame, text="问题: 0", foreground='red')
        self.failed_label.pack(side=tk.LEFT, padx=(0, 16))

        self.time_label = ttk.Label(detail_frame, text="已用: -")
        self.time_label.pack(side=tk.LEFT)

        # ========== 问题素材列表 + 实时运行日志（上下可拖动分栏） ==========
        manual_paned = ttk.PanedWindow(parent, orient=tk.VERTICAL)
        manual_paned.pack(fill=tk.BOTH, expand=True)

        result_frame = ttk.LabelFrame(manual_paned, text="问题素材（右键播放/查看详情/审核）", padding="5")
        manual_paned.add(result_frame, weight=3)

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

        # 使用 grid 容器确保横/纵滚动条正确排版
        tree_container = ttk.Frame(result_frame)
        tree_container.pack(fill=tk.BOTH, expand=True)
        tree_container.rowconfigure(0, weight=1)
        tree_container.columnconfigure(0, weight=1)

        columns = ('file', 'issues', 'timecodes', 'review')
        self.result_tree = ttk.Treeview(tree_container, columns=columns, show='headings', height=8)
        self.result_tree.heading('file', text='文件名')
        self.result_tree.heading('issues', text='问题')
        self.result_tree.heading('timecodes', text='时间码')
        self.result_tree.heading('review', text='审核状态')

        self.result_tree.column('file', width=440, minwidth=200, stretch=False)
        self.result_tree.column('issues', width=360, minwidth=200, stretch=False)
        self.result_tree.column('timecodes', width=300, minwidth=160, stretch=False)
        self.result_tree.column('review', width=110, minwidth=90, anchor=tk.CENTER, stretch=False)

        scrollbar_y = ttk.Scrollbar(tree_container, orient=tk.VERTICAL, command=self.result_tree.yview)
        scrollbar_x = ttk.Scrollbar(tree_container, orient=tk.HORIZONTAL, command=self.result_tree.xview)
        self.result_tree.configure(yscrollcommand=scrollbar_y.set, xscrollcommand=scrollbar_x.set)

        self.result_tree.grid(row=0, column=0, sticky='nsew')
        scrollbar_y.grid(row=0, column=1, sticky='ns')
        scrollbar_x.grid(row=1, column=0, sticky='ew')

        log_frame = ttk.LabelFrame(manual_paned, text="实时日志", padding="5")
        manual_paned.add(log_frame, weight=1)

        self.manual_log_text = scrolledtext.ScrolledText(
            log_frame,
            height=6,
            wrap=tk.WORD,
            state='disabled',
            font=('Menlo', 11) if platform.system() == 'Darwin' else ('Consolas', 10),
        )
        self.manual_log_text.pack(fill=tk.BOTH, expand=True)

    def _create_auto_mode_ui(self, parent):
        # ========== 监控路径选择 ==========
        monitor_path_frame = ttk.LabelFrame(parent, text="监控路径（可直接拖入文件夹）", padding="5")
        monitor_path_frame.pack(fill=tk.X, pady=(0, 8))

        monitor_path_input_frame = ttk.Frame(monitor_path_frame)
        monitor_path_input_frame.pack(fill=tk.X)

        ttk.Label(monitor_path_input_frame, text="路径:").pack(side=tk.LEFT, padx=(0, 5))
        self.monitor_path_entry = ttk.Entry(monitor_path_input_frame, textvariable=self.monitor_path, width=60)
        self.monitor_path_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 5))

        self.monitor_browse_button = ttk.Button(monitor_path_input_frame, text="浏览...", command=self._browse_monitor_path)
        self.monitor_browse_button.pack(side=tk.LEFT)

        # ========== 监控选项 ==========
        monitor_options_frame = ttk.LabelFrame(parent, text="监控选项", padding="5")
        monitor_options_frame.pack(fill=tk.X, pady=(0, 8))

        opt_row1 = ttk.Frame(monitor_options_frame)
        opt_row1.pack(fill=tk.X, pady=(0, 4))

        ttk.Checkbutton(
            opt_row1,
            text="递归监控子目录",
            variable=self.monitor_recursive_var,
            command=self._save_config,
        ).pack(side=tk.LEFT, padx=(0, 18))

        ttk.Label(opt_row1, text="监控间隔:").pack(side=tk.LEFT, padx=(0, 4))
        interval_spinbox = ttk.Spinbox(
            opt_row1,
            from_=5,
            to=60,
            textvariable=self.monitor_interval_var,
            width=4,
            command=self._save_config,
        )
        interval_spinbox.pack(side=tk.LEFT, padx=(0, 4))
        interval_spinbox.bind('<FocusOut>', self._save_config)
        ttk.Label(opt_row1, text="秒").pack(side=tk.LEFT)

        opt_row2 = ttk.Frame(monitor_options_frame)
        opt_row2.pack(fill=tk.X)
        self._add_shared_scan_controls(opt_row2)

        # ========== 控制按钮 ==========
        monitor_control_frame = ttk.Frame(parent)
        monitor_control_frame.pack(fill=tk.X, pady=(0, 8))

        self.toggle_monitor_button = ttk.Button(monitor_control_frame, text="启动监控", command=self._toggle_monitor, width=14)
        self.toggle_monitor_button.pack(side=tk.LEFT, padx=(0, 8))

        self.clear_monitor_button = ttk.Button(monitor_control_frame, text="清空结果", command=self._clear_monitor_results, width=12)
        self.clear_monitor_button.pack(side=tk.LEFT, padx=(0, 8))

        self.reset_history_button = ttk.Button(monitor_control_frame, text="重置监控历史", command=self._reset_scanned_files, width=14)
        self.reset_history_button.pack(side=tk.LEFT, padx=(0, 8))

        self.export_monitor_button = ttk.Button(monitor_control_frame, text="导出报告", command=self._export_monitor_report, width=12, state='disabled')
        self.export_monitor_button.pack(side=tk.LEFT, padx=(0, 8))

        self.export_monitor_log_button = ttk.Button(monitor_control_frame, text="导出诊断", command=self._export_monitor_diagnostics, width=12, state='disabled')
        self.export_monitor_log_button.pack(side=tk.LEFT)

        # ========== 监控状态 ==========
        monitor_status_frame = ttk.LabelFrame(parent, text="监控状态", padding="5")
        monitor_status_frame.pack(fill=tk.X, pady=(0, 8))

        status_grid = ttk.Frame(monitor_status_frame)
        status_grid.pack(fill=tk.X)

        self.monitor_status_label = ttk.Label(status_grid, text="状态: 未启动", font=('Arial', 10, 'bold'))
        self.monitor_status_label.grid(row=0, column=0, columnspan=4, sticky=tk.W, pady=(0, 4))

        self.monitor_scanned_label = ttk.Label(status_grid, text=f"已扫描: {len(self.scanned_files_set)} 个文件")
        self.monitor_scanned_label.grid(row=1, column=0, sticky=tk.W, padx=(0, 20), pady=2)

        self.monitor_issue_label = ttk.Label(status_grid, text="发现问题: 0 个", foreground='red')
        self.monitor_issue_label.grid(row=1, column=1, sticky=tk.W, padx=(0, 20), pady=2)

        self.monitor_last_check_label = ttk.Label(status_grid, text="上次检查: -")
        self.monitor_last_check_label.grid(row=1, column=2, sticky=tk.W, pady=2)

        self.monitor_uptime_label = ttk.Label(status_grid, text="运行时长: -")
        self.monitor_uptime_label.grid(row=1, column=3, sticky=tk.W, padx=(20, 0), pady=2)

        # ========== 实时日志 ==========
        monitor_log_frame = ttk.LabelFrame(parent, text="监控日志", padding="5")
        monitor_log_frame.pack(fill=tk.X, pady=(0, 8))

        self.monitor_log_text = scrolledtext.ScrolledText(monitor_log_frame, height=7, wrap=tk.WORD, state='disabled')
        self.monitor_log_text.pack(fill=tk.BOTH, expand=True)

        # ========== 问题素材列表 ==========
        monitor_result_frame = ttk.LabelFrame(parent, text="问题素材（右键播放/查看详情/审核）", padding="5")
        monitor_result_frame.pack(fill=tk.BOTH, expand=True)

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

        monitor_tree_container = ttk.Frame(monitor_result_frame)
        monitor_tree_container.pack(fill=tk.BOTH, expand=True)
        monitor_tree_container.rowconfigure(0, weight=1)
        monitor_tree_container.columnconfigure(0, weight=1)

        columns = ('file', 'issues', 'timecodes', 'review', 'time')
        self.monitor_result_tree = ttk.Treeview(monitor_tree_container, columns=columns, show='headings', height=10)
        self.monitor_result_tree.heading('file', text='文件名')
        self.monitor_result_tree.heading('issues', text='问题')
        self.monitor_result_tree.heading('timecodes', text='时间码')
        self.monitor_result_tree.heading('review', text='审核状态')
        self.monitor_result_tree.heading('time', text='检测时间')

        self.monitor_result_tree.column('file', width=400, minwidth=200, stretch=False)
        self.monitor_result_tree.column('issues', width=320, minwidth=180, stretch=False)
        self.monitor_result_tree.column('timecodes', width=260, minwidth=140, stretch=False)
        self.monitor_result_tree.column('review', width=110, minwidth=90, anchor=tk.CENTER, stretch=False)
        self.monitor_result_tree.column('time', width=130, minwidth=80, stretch=False)

        scrollbar_y = ttk.Scrollbar(monitor_tree_container, orient=tk.VERTICAL, command=self.monitor_result_tree.yview)
        scrollbar_x = ttk.Scrollbar(monitor_tree_container, orient=tk.HORIZONTAL, command=self.monitor_result_tree.xview)
        self.monitor_result_tree.configure(yscrollcommand=scrollbar_y.set, xscrollcommand=scrollbar_x.set)

        self.monitor_result_tree.grid(row=0, column=0, sticky='nsew')
        scrollbar_y.grid(row=0, column=1, sticky='ns')
        scrollbar_x.grid(row=1, column=0, sticky='ew')

    def _create_audio_mode_ui(self, parent):
        # ========== 音频扫描路径 ==========
        path_frame = ttk.LabelFrame(parent, text="录音 WAV 路径（可直接拖入文件夹或 WAV 文件）", padding="5")
        path_frame.pack(fill=tk.X, pady=(0, 8))

        path_input_frame = ttk.Frame(path_frame)
        path_input_frame.pack(fill=tk.X)

        ttk.Label(path_input_frame, text="路径:").pack(side=tk.LEFT, padx=(0, 5))
        self.audio_path_entry = ttk.Entry(path_input_frame, textvariable=self.audio_scan_path, width=60)
        self.audio_path_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 5))

        self.audio_browse_button = ttk.Button(path_input_frame, text="浏览文件夹...", command=self._browse_audio_path)
        self.audio_browse_button.pack(side=tk.LEFT, padx=(0, 5))

        self.audio_browse_file_button = ttk.Button(path_input_frame, text="选文件...", command=self._browse_audio_file)
        self.audio_browse_file_button.pack(side=tk.LEFT)

        # ========== 音频扫描选项 ==========
        options_frame = ttk.LabelFrame(parent, text="音频检测选项", padding="5")
        options_frame.pack(fill=tk.X, pady=(0, 8))

        options_row = ttk.Frame(options_frame)
        options_row.pack(fill=tk.X)

        ttk.Checkbutton(
            options_row,
            text="递归扫描子目录",
            variable=self.audio_recursive_var,
            command=self._save_config,
        ).pack(side=tk.LEFT, padx=(0, 18))

        ttk.Label(options_row, text="数字零中断阈值:").pack(side=tk.LEFT, padx=(0, 4))
        dropout_spin = ttk.Spinbox(
            options_row,
            from_=5,
            to=500,
            increment=5,
            textvariable=self.audio_dropout_ms_var,
            width=5,
            command=self._save_config,
        )
        dropout_spin.pack(side=tk.LEFT, padx=(0, 3))
        dropout_spin.bind('<FocusOut>', self._save_config)
        ttk.Label(options_row, text="ms").pack(side=tk.LEFT, padx=(0, 16))

        ttk.Checkbutton(
            options_row,
            text="检测数字爆音/坏块白噪",
            variable=self.audio_detect_glitch_var,
            command=self._save_config,
        ).pack(side=tk.LEFT, padx=(0, 16))

        ttk.Label(options_row, text="并发:").pack(side=tk.LEFT, padx=(0, 4))
        audio_worker_combo = ttk.Combobox(
            options_row,
            textvariable=self.audio_worker_mode_var,
            values=WORKER_MODE_OPTIONS,
            state='readonly',
            width=5,
        )
        audio_worker_combo.pack(side=tk.LEFT)
        audio_worker_combo.bind('<<ComboboxSelected>>', self._save_config)

        # ========== 检测说明 ==========
        params_frame = ttk.LabelFrame(parent, text="检测范围", padding="5")
        params_frame.pack(fill=tk.X, pady=(0, 8))

        params_row = ttk.Frame(params_frame)
        params_row.pack(fill=tk.X)

        ttk.Label(params_row, text="全片检测 WAV/BWF 录音文件:").pack(side=tk.LEFT, padx=(0, 8))
        ttk.Label(
            params_row,
            text="文件头截断、解码硬错误、时长提前中断、中途/多轨同步绝对数字零中断（自动排除全程空轨）、可选数字坏块爆音",
            foreground='gray',
        ).pack(side=tk.LEFT)

        # ========== 控制按钮 ==========
        control_frame = ttk.Frame(parent)
        control_frame.pack(fill=tk.X, pady=(0, 8))

        self.audio_scan_toggle_button = ttk.Button(
            control_frame, text="开始扫描", command=self._toggle_audio_scan, width=14
        )
        self.audio_scan_toggle_button.pack(side=tk.LEFT, padx=(0, 8))

        self.audio_export_button = ttk.Button(
            control_frame, text="导出报告", command=self._export_audio_report, width=12, state='disabled'
        )
        self.audio_export_button.pack(side=tk.LEFT, padx=(0, 8))

        self.audio_export_log_button = ttk.Button(
            control_frame, text="导出诊断", command=self._export_audio_diagnostics, width=12, state='disabled'
        )
        self.audio_export_log_button.pack(side=tk.LEFT, padx=(0, 8))

        ttk.Button(control_frame, text="清空日志", command=self._clear_audio_log, width=10).pack(side=tk.LEFT)

        # ========== 进度与速度状态 ==========
        progress_frame = ttk.LabelFrame(parent, text="音频扫描进度与状态", padding="6")
        progress_frame.pack(fill=tk.X, pady=(0, 8))

        info_frame = ttk.Frame(progress_frame)
        info_frame.pack(fill=tk.X, pady=(0, 4))

        self.audio_status_label = ttk.Label(info_frame, text="就绪", font=('Arial', 11, 'bold'))
        self.audio_status_label.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.audio_progress_info_label = ttk.Label(info_frame, text="0.0%", font=('Arial', 11, 'bold'))
        self.audio_progress_info_label.pack(side=tk.RIGHT, padx=(10, 0))

        self.audio_progress_bar = ttk.Progressbar(progress_frame, mode='determinate', maximum=100, length=100)
        self.audio_progress_bar.pack(fill=tk.X, pady=(0, 5))

        detail_frame = ttk.Frame(progress_frame)
        detail_frame.pack(fill=tk.X)

        self.audio_file_count_label = ttk.Label(detail_frame, text="文件: 0/0")
        self.audio_file_count_label.pack(side=tk.LEFT, padx=(0, 16))

        self.audio_size_label = ttk.Label(detail_frame, text="大小: 0 MB / 0 MB")
        self.audio_size_label.pack(side=tk.LEFT, padx=(0, 16))

        self.audio_speed_label = ttk.Label(detail_frame, text="速度: -")
        self.audio_speed_label.pack(side=tk.LEFT, padx=(0, 16))

        self.audio_passed_label = ttk.Label(detail_frame, text="通过: 0", foreground='#1f7a1f')
        self.audio_passed_label.pack(side=tk.LEFT, padx=(0, 14))

        self.audio_failed_label = ttk.Label(detail_frame, text="问题: 0", foreground='red')
        self.audio_failed_label.pack(side=tk.LEFT, padx=(0, 16))

        self.audio_time_label = ttk.Label(detail_frame, text="已用: -")
        self.audio_time_label.pack(side=tk.LEFT)

        # ========== 问题音频列表 + 实时日志 ==========
        audio_paned = ttk.PanedWindow(parent, orient=tk.VERTICAL)
        audio_paned.pack(fill=tk.BOTH, expand=True)

        result_frame = ttk.LabelFrame(audio_paned, text="问题音频（右键播放/查看详情/审核）", padding="5")
        audio_paned.add(result_frame, weight=3)

        result_toolbar = ttk.Frame(result_frame)
        result_toolbar.pack(fill=tk.X, pady=(0, 5))
        ttk.Label(result_toolbar, text="审核筛选:").pack(side=tk.LEFT, padx=(0, 5))
        audio_filter = ttk.Combobox(
            result_toolbar,
            textvariable=self.audio_review_filter_var,
            values=('全部', '未审核', '已判通过', '已判问题'),
            state='readonly',
            width=10,
        )
        audio_filter.pack(side=tk.LEFT)
        audio_filter.bind('<<ComboboxSelected>>', lambda _event: self._refresh_audio_result_tree())

        tree_container = ttk.Frame(result_frame)
        tree_container.pack(fill=tk.BOTH, expand=True)
        tree_container.rowconfigure(0, weight=1)
        tree_container.columnconfigure(0, weight=1)

        columns = ('file', 'issues', 'timecodes', 'review')
        self.audio_result_tree = ttk.Treeview(tree_container, columns=columns, show='headings', height=8)
        self.audio_result_tree.heading('file', text='文件名')
        self.audio_result_tree.heading('issues', text='问题')
        self.audio_result_tree.heading('timecodes', text='时间码')
        self.audio_result_tree.heading('review', text='审核状态')

        self.audio_result_tree.column('file', width=440, minwidth=200, stretch=False)
        self.audio_result_tree.column('issues', width=380, minwidth=200, stretch=False)
        self.audio_result_tree.column('timecodes', width=280, minwidth=160, stretch=False)
        self.audio_result_tree.column('review', width=110, minwidth=90, anchor=tk.CENTER, stretch=False)

        a_scroll_y = ttk.Scrollbar(tree_container, orient=tk.VERTICAL, command=self.audio_result_tree.yview)
        a_scroll_x = ttk.Scrollbar(tree_container, orient=tk.HORIZONTAL, command=self.audio_result_tree.xview)
        self.audio_result_tree.configure(yscrollcommand=a_scroll_y.set, xscrollcommand=a_scroll_x.set)

        self.audio_result_tree.grid(row=0, column=0, sticky='nsew')
        a_scroll_y.grid(row=0, column=1, sticky='ns')
        a_scroll_x.grid(row=1, column=0, sticky='ew')

        log_frame = ttk.LabelFrame(audio_paned, text="音频扫描日志", padding="5")
        audio_paned.add(log_frame, weight=1)

        self.audio_log_text = scrolledtext.ScrolledText(
            log_frame,
            height=6,
            wrap=tk.WORD,
            state='disabled',
            font=('Menlo', 11) if platform.system() == 'Darwin' else ('Consolas', 10),
        )
        self.audio_log_text.pack(fill=tk.BOTH, expand=True)

    def _browse_audio_path(self):
        path = filedialog.askdirectory(title="选择 WAV 录音文件夹")
        if path:
            self.audio_scan_path.set(path)

    def _browse_audio_file(self):
        path = filedialog.askopenfilename(
            title="选择单个音频文件",
            filetypes=[
                ("WAV/BWF 录音文件", "*.wav *.bwf"),
                ("音频文件", "*.wav *.bwf *.aif *.aiff *.flac *.mp3 *.m4a *.aac"),
                ("所有文件", "*.*"),
            ],
        )
        if path:
            self.audio_scan_path.set(path)

    def _browse_path(self):
        path = filedialog.askdirectory(title="选择扫描文件夹")
        if path:
            self.scan_path.set(path)

    def _browse_single_file(self):
        path = filedialog.askopenfilename(
            title="选择单个视频文件",
            filetypes=[
                ("视频文件", "*.mp4 *.mov *.avi *.mkv *.mxf *.wmv *.flv *.webm *.m4v"),
                ("所有文件", "*.*"),
            ],
        )
        if path:
            self.scan_path.set(path)

    # ==================== 列表右键菜单与播放/定位 ====================

    def _build_context_menu(
        self,
        detail_cmd,
        play_jump_cmd,
        play_start_cmd,
        open_with_cb,
        mark_passed_cmd,
        mark_problem_cmd,
        edit_note_cmd,
        reveal_cmd,
    ) -> tk.Menu:
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="使用 IINA 跳转异常点播放 (-2s)", command=play_jump_cmd)
        menu.add_command(label="使用 IINA 从头播放", command=play_start_cmd)
        open_with_menu = tk.Menu(menu, tearoff=0)
        self._populate_open_with_menu(open_with_menu, open_with_cb)
        menu.add_cascade(label="打开方式", menu=open_with_menu)
        menu.add_separator()
        menu.add_command(label="查看素材问题详情", command=detail_cmd)
        menu.add_separator()
        menu.add_command(label="标记为通过", command=mark_passed_cmd)
        menu.add_command(label="标记为问题", command=mark_problem_cmd)
        menu.add_command(label="编辑审核备注", command=edit_note_cmd)
        menu.add_separator()
        menu.add_command(label="在文件夹中显示", command=reveal_cmd)
        return menu

    def _init_result_tree_interactions(self):
        self.manual_result_menu = self._build_context_menu(
            detail_cmd=self._show_detail,
            play_jump_cmd=lambda: self._open_selected_manual_with_player('iina_builtin', seek_anomaly=True),
            play_start_cmd=lambda: self._open_selected_manual_with_player('iina_builtin', seek_anomaly=False),
            open_with_cb=lambda pid: self._open_selected_manual_with_player(pid, seek_anomaly=True),
            mark_passed_cmd=self._mark_selected_manual_passed,
            mark_problem_cmd=self._mark_selected_manual_problem,
            edit_note_cmd=self._edit_selected_manual_review_note,
            reveal_cmd=self._reveal_selected_manual_result,
        )

        self.monitor_result_menu = self._build_context_menu(
            detail_cmd=self._show_monitor_detail,
            play_jump_cmd=lambda: self._open_selected_monitor_with_player('iina_builtin', seek_anomaly=True),
            play_start_cmd=lambda: self._open_selected_monitor_with_player('iina_builtin', seek_anomaly=False),
            open_with_cb=lambda pid: self._open_selected_monitor_with_player(pid, seek_anomaly=True),
            mark_passed_cmd=self._mark_selected_monitor_passed,
            mark_problem_cmd=self._mark_selected_monitor_problem,
            edit_note_cmd=self._edit_selected_monitor_review_note,
            reveal_cmd=self._reveal_selected_monitor_result,
        )

        self.audio_result_menu = self._build_context_menu(
            detail_cmd=self._show_audio_detail,
            play_jump_cmd=lambda: self._open_selected_audio_with_player('iina_builtin', seek_anomaly=True),
            play_start_cmd=lambda: self._open_selected_audio_with_player('iina_builtin', seek_anomaly=False),
            open_with_cb=lambda pid: self._open_selected_audio_with_player(pid, seek_anomaly=True),
            mark_passed_cmd=self._mark_selected_audio_passed,
            mark_problem_cmd=self._mark_selected_audio_problem,
            edit_note_cmd=self._edit_selected_audio_review_note,
            reveal_cmd=self._reveal_selected_audio_result,
        )

        # 审核界面不启用双击播放，所有播放操作统一收口至右键菜单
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
            self.audio_result_tree.bind(
                sequence,
                lambda event, tree=self.audio_result_tree, result_items=self._audio_result_tree_items, menu=self.audio_result_menu:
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

    @staticmethod
    def _compute_seek_start_seconds(result: Dict[str, Any], target_seconds: Optional[float] = None, lead_in: float = 2.0) -> Optional[float]:
        """计算异常点前 2 秒的起始跳转秒数；若无时间码则返回 None"""
        if target_seconds is not None:
            return max(0.0, float(target_seconds) - lead_in)
        tcs = extract_result_timecodes(result)
        if not tcs:
            return None
        return max(0.0, float(tcs[0][1]) - lead_in)

    def _play_result_media(self, result: Dict[str, Any], seek_anomaly: bool = True, target_seconds: Optional[float] = None):
        player_id = 'iina_builtin' if platform.system() == 'Darwin' else 'default'
        self._open_result_media_with_player(result, player_id, seek_anomaly=seek_anomaly, target_seconds=target_seconds)

    def _get_open_with_options(self) -> List[Tuple[str, str]]:
        system = platform.system()
        if system == 'Darwin':
            return [
                ('IINA（内置/本机，支持全格式与跳转）', 'iina_builtin'),
                ('系统默认', 'default'),
                ('QuickTime Player', 'mac_app:QuickTime Player'),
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

    def _open_result_media_with_player(
        self,
        result: Dict[str, Any],
        player_id: str,
        seek_anomaly: bool = False,
        target_seconds: Optional[float] = None,
    ):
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

        start_sec = (
            self._compute_seek_start_seconds(result, target_seconds=target_seconds)
            if (seek_anomaly or target_seconds is not None)
            else None
        )

        try:
            system = platform.system()
            use_popen = False
            if selected_player == 'iina_builtin':
                iina_app = IINAPlayerManager.ensure_iina_app(parent=self.root, silent=True)
                if iina_app is None:
                    messagebox.showwarning(
                        "内置 IINA 不可用",
                        f"未找到本机或内置 IINA，请确认 {IINAPlayerManager.get_packages_dir()} 中包含 IINA.zip。\n"
                        "将尝试使用系统默认播放器打开。",
                        parent=self.root,
                    )
                    selected_player = 'default'
                else:
                    cmd, use_popen = IINAPlayerManager.build_launch_command(
                        file_path, iina_app=iina_app, start_seconds=start_sec
                    )
                    if use_popen:
                        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    else:
                        subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=10)
                    return

            if selected_player == 'default':
                if system == 'Darwin':
                    cmd = ['open', file_path]
                elif system == 'Windows':
                    os.startfile(file_path)  # type: ignore[attr-defined]
                    return
                else:
                    cmd = ['xdg-open', file_path]
                    use_popen = True
            elif selected_player.startswith('mac_app:'):
                app_name = selected_player.split(':', 1)[1]
                if app_name.lower() == 'iina':
                    iina_app = IINAPlayerManager.ensure_iina_app(parent=self.root, silent=True)
                    if iina_app is not None:
                        cmd, use_popen = IINAPlayerManager.build_launch_command(
                            file_path, iina_app=iina_app, start_seconds=start_sec
                        )
                    else:
                        cmd = ['open', '-a', app_name, file_path]
                elif app_name.lower() == 'vlc' and start_sec is not None and start_sec > 0:
                    cmd = ['open', '-a', app_name, file_path, '--args', f'--start-time={int(start_sec)}']
                elif app_name.lower() == 'mpv' and start_sec is not None and start_sec > 0:
                    mpv_bin = shutil.which('mpv')
                    if mpv_bin:
                        cmd = [mpv_bin, f'--start={start_sec:.2f}', file_path]
                        use_popen = True
                    else:
                        cmd = ['open', '-a', app_name, file_path, '--args', f'--start={start_sec:.2f}']
                else:
                    cmd = ['open', '-a', app_name, file_path]
            elif selected_player.startswith('custom_app:'):
                app_path = selected_player.split(':', 1)[1]
                cmd = ['open', '-a', app_path, file_path]
            elif selected_player.startswith(('win_exe:', 'linux_cmd:', 'custom_exec:')):
                exec_path = selected_player.split(':', 1)[1]
                base_lower = Path(exec_path).name.lower()
                if 'mpv' in base_lower and start_sec is not None and start_sec > 0:
                    cmd = [exec_path, f'--start={start_sec:.2f}', file_path]
                elif 'vlc' in base_lower and start_sec is not None and start_sec > 0:
                    cmd = [exec_path, f'--start-time={int(start_sec)}', file_path]
                else:
                    cmd = [exec_path, file_path]
                use_popen = True
            else:
                messagebox.showerror("错误", f"不支持的播放器配置: {selected_player}")
                return

            if use_popen:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=10)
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
        path_obj = Path(file_path)
        if not path_obj.exists():
            messagebox.showerror("错误", f"素材文件不存在:\n{file_path}")
            return
        try:
            system = platform.system()
            if system == 'Darwin':
                subprocess.run(['open', '-R', file_path], check=True, capture_output=True, text=True, timeout=10)
            elif system == 'Windows':
                subprocess.Popen(['explorer', '/select,', str(path_obj)])
            else:
                subprocess.Popen(['xdg-open', str(path_obj.parent)])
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

    def _reveal_selected_manual_result(self):
        result = self._get_tree_result(self.result_tree, self._result_tree_items)
        if result:
            self._reveal_result_media(result)

    def _reveal_selected_monitor_result(self):
        result = self._get_tree_result(self.monitor_result_tree, self._monitor_result_tree_items)
        if result:
            self._reveal_result_media(result)

    def _reveal_selected_audio_result(self):
        result = self._get_tree_result(self.audio_result_tree, self._audio_result_tree_items)
        if result:
            self._reveal_result_media(result)

    def _open_selected_manual_with_player(self, player_id: str, seek_anomaly: bool = True):
        result = self._get_tree_result(self.result_tree, self._result_tree_items)
        if result:
            self._open_result_media_with_player(result, player_id, seek_anomaly=seek_anomaly)

    def _open_selected_monitor_with_player(self, player_id: str, seek_anomaly: bool = True):
        result = self._get_tree_result(self.monitor_result_tree, self._monitor_result_tree_items)
        if result:
            self._open_result_media_with_player(result, player_id, seek_anomaly=seek_anomaly)

    def _open_selected_audio_with_player(self, player_id: str, seek_anomaly: bool = True):
        result = self._get_tree_result(self.audio_result_tree, self._audio_result_tree_items)
        if result:
            self._open_result_media_with_player(result, player_id, seek_anomaly=seek_anomaly)

    # ==================== 人工审核状态 ====================

    def _extract_result_file_snapshot(self, result: Dict[str, Any]) -> Dict[str, Any]:
        diagnostics = result.get('details', {}).get('diagnostics', {})
        file_snapshot = diagnostics.get('file_snapshot')
        if isinstance(file_snapshot, dict):
            return file_snapshot
        return self._collect_file_state(result.get('file', '')) or {}

    def _review_record_matches_result(self, record: Dict[str, Any], result: Dict[str, Any]) -> bool:
        snapshot = self._extract_result_file_snapshot(result)
        if not snapshot:
            return False
        return (
            int(record.get('size_bytes', -1)) == int(snapshot.get('size_bytes', -2))
            and str(record.get('modified_at') or '') == str(snapshot.get('modified_at') or '')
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
        timecodes = " | ".join(filter(None, [
            tc.get('audio_dropouts', ''),
            tc.get('audio_glitches', ''),
            tc.get('bad_frames', ''),
            tc.get('glitch_frames', ''),
            tc.get('tearing_frames', ''),
            tc.get('truncation', ''),
        ]))
        values = [
            file_name,
            issues[:100] + "..." if len(issues) > 100 else issues,
            timecodes[:120] + "..." if len(timecodes) > 120 else timecodes,
            self._get_review_display(result),
        ]
        if include_time:
            values.append(result.get('detected_at', ''))
        return tuple(values)

    def _append_manual_result_row(self, result: Dict[str, Any]) -> None:
        """增量追加单条手动扫描问题结果，避免 O(N^2) 全量重建"""
        self._ensure_result_review_fields(result)
        if result.get('passed') or result.get('cancelled'):
            return
        if not self._matches_review_filter(result, self.manual_review_filter_var.get()):
            return
        item_id = self.result_tree.insert('', tk.END, values=self._result_row_values(result))
        self._result_tree_items[item_id] = result

    def _append_audio_result_row(self, result: Dict[str, Any]) -> None:
        """增量追加单条音频扫描问题结果"""
        self._ensure_result_review_fields(result)
        if result.get('passed') or result.get('cancelled'):
            return
        if not self._matches_review_filter(result, self.audio_review_filter_var.get()):
            return
        item_id = self.audio_result_tree.insert('', tk.END, values=self._result_row_values(result))
        self._audio_result_tree_items[item_id] = result

    def _prepend_monitor_result_row(self, result: Dict[str, Any]) -> None:
        """增量在顶部插入单条自动监控问题结果"""
        self._ensure_result_review_fields(result)
        if result.get('passed') or result.get('cancelled'):
            return
        if not self._matches_review_filter(result, self.monitor_review_filter_var.get()):
            return
        item_id = self.monitor_result_tree.insert('', 0, values=self._result_row_values(result, include_time=True))
        self._monitor_result_tree_items[item_id] = result

    def _refresh_manual_result_tree(self):
        for item in self.result_tree.get_children():
            self.result_tree.delete(item)
        self._result_tree_items.clear()
        current_filter = self.manual_review_filter_var.get()
        with self._results_lock:
            snapshot = list(self.results)
        for result in snapshot:
            self._ensure_result_review_fields(result)
            if result.get('passed') or result.get('cancelled'):
                continue
            if not self._matches_review_filter(result, current_filter):
                continue
            item_id = self.result_tree.insert('', tk.END, values=self._result_row_values(result))
            self._result_tree_items[item_id] = result

    def _refresh_audio_result_tree(self):
        if not hasattr(self, 'audio_result_tree'):
            return
        for item in self.audio_result_tree.get_children():
            self.audio_result_tree.delete(item)
        self._audio_result_tree_items.clear()
        current_filter = self.audio_review_filter_var.get()
        with self._audio_lock:
            snapshot = list(self.audio_results)
        for result in snapshot:
            self._ensure_result_review_fields(result)
            if result.get('passed') or result.get('cancelled'):
                continue
            if not self._matches_review_filter(result, current_filter):
                continue
            item_id = self.audio_result_tree.insert('', tk.END, values=self._result_row_values(result))
            self._audio_result_tree_items[item_id] = result

    def _refresh_monitor_result_tree(self):
        for item in self.monitor_result_tree.get_children():
            self.monitor_result_tree.delete(item)
        self._monitor_result_tree_items.clear()
        current_filter = self.monitor_review_filter_var.get()
        with self._monitor_lock:
            snapshot = list(self.monitor_results)
        for result in reversed(snapshot):
            self._ensure_result_review_fields(result)
            if result.get('passed') or result.get('cancelled'):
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
                'records': copy.deepcopy(self.review_records),
                'last_update': datetime.now().isoformat(),
                'total_count': len(self.review_records),
            }
            with self._disk_write_lock:
                atomic_write_json(self.review_status_db, data)
        except Exception as e:
            self._log(f"保存人工审核记录失败: {e}", "ERROR")

    def _set_result_review_status(self, result: Dict[str, Any], status: str, note: Optional[str] = None):
        self._ensure_result_review_fields(result)
        result['review_status'] = status
        result['review_timestamp'] = datetime.now().isoformat()
        result['review_mode'] = 'manual'
        if note is not None:
            result['review_note'] = note.strip()
        snapshot = self._extract_result_file_snapshot(result) or {}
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
        self._refresh_audio_result_tree()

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
            snapshot = self._extract_result_file_snapshot(result) or {}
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
            self._refresh_audio_result_tree()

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

    def _mark_selected_audio_passed(self):
        result = self._get_tree_result(self.audio_result_tree, self._audio_result_tree_items)
        if result:
            self._set_result_review_status(result, '通过')

    def _mark_selected_audio_problem(self):
        result = self._get_tree_result(self.audio_result_tree, self._audio_result_tree_items)
        if result:
            self._set_result_review_status(result, '问题')

    def _edit_selected_audio_review_note(self):
        result = self._get_tree_result(self.audio_result_tree, self._audio_result_tree_items)
        if result:
            self._edit_result_review_note(result)

    # ==================== 日志与工具方法 ====================

    def _toggle_scan(self):
        if self.is_scanning:
            self._stop_scan()
        else:
            self._start_scan()

    def _set_manual_scan_button_state(self, scanning: bool, enabled: bool = True):
        self.scan_toggle_button.config(
            text="停止扫描" if scanning else "开始扫描",
            state='normal' if enabled else 'disabled',
        )

    def _clear_manual_log(self):
        if hasattr(self, 'manual_log_text'):
            self.manual_log_text.config(state='normal')
            self.manual_log_text.delete('1.0', tk.END)
            self.manual_log_text.config(state='disabled')

    def _append_manual_log_widget(self, display_entry: str) -> None:
        if self._closing or not hasattr(self, 'manual_log_text'):
            return
        self.manual_log_text.config(state='normal')
        self.manual_log_text.insert(tk.END, display_entry + "\n")
        try:
            line_count = int(self.manual_log_text.index('end-1c').split('.')[0])
            if line_count > MAX_MONITOR_LOG_LINES:
                excess = line_count - MAX_MONITOR_LOG_LINES
                self.manual_log_text.delete('1.0', f'{excess + 1}.0')
        except Exception:
            pass
        self.manual_log_text.see(tk.END)
        self.manual_log_text.config(state='disabled')

    def _log(self, message: str, level: str = "INFO"):
        timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]
        short_ts = timestamp[11:19]
        mem_mb = get_memory_usage_mb()
        log_entry = f"[{timestamp}] [{level}] [MEM:{mem_mb:.0f}MB] {message}"
        ui_entry = f"[{short_ts}] [{level}] {message}" if level != "INFO" else f"[{short_ts}] {message}"
        with self._log_lock:
            self.runtime_logs.append(log_entry)
            warn_entry = None
            if mem_mb >= self._mem_warn_level_mb:
                warn_entry = f"[{timestamp}] [WARN] 进程峰值内存达到新水位: {mem_mb:.0f}MB"
                self.runtime_logs.append(warn_entry)
                self._mem_warn_level_mb = int(mem_mb) + 512
        print(log_entry, flush=True)
        if warn_entry:
            print(warn_entry, flush=True)
        if hasattr(self, 'manual_log_text'):
            self._enqueue_ui(lambda entry=ui_entry: self._append_manual_log_widget(entry))

    def _format_size(self, size_bytes: int) -> str:
        size = float(size_bytes)
        for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
            if size < 1024.0:
                return f"{size:.1f} {unit}"
            size /= 1024.0
        return f"{size:.1f} PB"

    def _format_duration(self, seconds: float) -> str:
        if seconds < 60:
            return f"{seconds:.1f}秒"
        if seconds < 3600:
            minutes = int(seconds // 60)
            secs = int(seconds % 60)
            return f"{minutes}分{secs}秒"
        hours = int(seconds // 3600)
        minutes = int((seconds % 3600) // 60)
        secs = int(seconds % 60)
        return f"{hours}时{minutes}分{secs}秒"

    def _sync_scanned_file_index(self):
        self.scanned_files_set = set(self.scanned_files_meta.keys())

    def _collect_file_state(self, file_path: str) -> Optional[Dict[str, Any]]:
        if not file_path:
            return None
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
            int(record.get('size_bytes', -1)) == int(file_state.get('size_bytes', -2))
            and int(record.get('modified_ns', -1)) == int(file_state.get('modified_ns', -2))
        )

    def _remember_scanned_file(self, file_path: str, file_state: Dict[str, Any], result: Optional[Dict[str, Any]] = None):
        record: Dict[str, Any] = {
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
                'scan_window_minutes': details.get('scan_window_minutes'),
            })
        self.scanned_files_meta[file_path] = record
        self._sync_scanned_file_index()

    def _recommend_worker_count_from_sizes(self, size_values: List[int], worker_mode: str = '自动') -> int:
        if worker_mode != '自动':
            try:
                return max(1, min(8, int(worker_mode)))
            except (TypeError, ValueError):
                pass
        return recommend_worker_count(size_values)

    def _recommend_worker_count_for_files(
        self,
        file_paths: List[str],
        size_lookup: Optional[Dict[str, int]] = None,
        worker_mode: str = '自动',
    ) -> int:
        size_values = []
        for file_path in file_paths:
            if size_lookup and file_path in size_lookup:
                size_values.append(int(size_lookup.get(file_path, 0)))
            else:
                file_state = self._collect_file_state(file_path)
                size_values.append(int(file_state.get('size_bytes', 0)) if file_state else 0)
        count = self._recommend_worker_count_from_sizes(size_values, worker_mode=worker_mode)
        return max(1, min(count, len(file_paths))) if file_paths else count

    def _monitor_stability_window_seconds(self, interval_seconds: Optional[int] = None) -> int:
        interval = interval_seconds if interval_seconds is not None else self._get_safe_monitor_interval()
        return max(20, int(interval) * 2)

    def _get_monitor_ready_files(
        self,
        current_files: List[str],
        interval_seconds: int,
    ) -> List[Tuple[str, Dict[str, Any]]]:
        now = time.time()
        stability_window = self._monitor_stability_window_seconds(interval_seconds)
        ready_files: List[Tuple[str, Dict[str, Any]]] = []
        current_set = set(current_files)

        with self._monitor_lock:
            for missing_path in list(self.monitor_pending_files.keys()):
                if missing_path not in current_set:
                    self.monitor_pending_files.pop(missing_path, None)

        for file_path in current_files:
            if self.monitor_stop_event.is_set():
                break
            file_state = self._collect_file_state(file_path)
            if not file_state:
                continue

            with self._monitor_lock:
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
                    msg = f"{state_label}: {Path(file_path).name} ({self._format_size(file_state['size_bytes'])})"
                elif (
                    int(pending.get('size_bytes', -1)) != int(file_state.get('size_bytes', -2))
                    or int(pending.get('modified_ns', -1)) != int(file_state.get('modified_ns', -2))
                ):
                    pending.update(file_state)
                    pending['last_change_ts'] = now
                    pending['unchanged_polls'] = 0
                    msg = None
                else:
                    pending['unchanged_polls'] = int(pending.get('unchanged_polls', 0)) + 1
                    idle_seconds = now - float(pending.get('last_change_ts', now))
                    if pending['unchanged_polls'] >= 2 and idle_seconds >= stability_window:
                        ready_files.append((file_path, dict(file_state)))
                        self.monitor_pending_files.pop(file_path, None)
                        action = "重新进入扫描队列" if is_rescan else "文件已稳定，进入扫描队列"
                        msg = (
                            f"{action}: {Path(file_path).name} "
                            f"({self._format_size(file_state['size_bytes'])}, 静置 {int(idle_seconds)}s)"
                        )
                    else:
                        msg = None

            if msg:
                self._log_monitor(msg)

        return ready_files

    # ==================== 诊断与导出 ====================

    def _get_checker_paths(self) -> Dict[str, Any]:
        info: Dict[str, Any] = {
            'ffmpeg_cache_dir': str(FFmpegInstaller.get_local_ffmpeg_dir()),
            'bundled_ffmpeg_dir': str(FFmpegInstaller.get_bundled_ffmpeg_dir()),
            'local_ffmpeg_present': FFmpegInstaller.check_local_ffmpeg(),
            'resolved_ffmpeg': find_ffmpeg(),
            'resolved_ffprobe': find_ffprobe(),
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
            'cancelled': result.get('cancelled', False),
            'issues': result.get('issues', []),
            'issue_count': details.get('issue_count', 0),
            'auto_abort': details.get('auto_abort', False),
            'scan_seconds': details.get('scan_seconds', 0),
            'scan_window_minutes': details.get('scan_window_minutes'),
            'scan_window_label': details.get('scan_window_label'),
            'truncated_to_scan_window': details.get('truncated_to_scan_window', False),
            'timecodes_summary': details.get('timecodes_summary', {}),
        }

    def _build_diagnostic_payload(self, mode: str) -> Dict[str, Any]:
        scan_profile = self._get_safe_scan_profile()
        max_scan_minutes = self._get_safe_max_scan_minutes()
        if mode == 'monitor':
            with self._monitor_lock:
                results = list(self.monitor_results)
                scanned_count = len(self.scanned_files_set)
                pending_count = len(self.monitor_pending_files)
                mon_count = self.monitor_count
                mon_issues = self.monitor_issue_count
            with self._log_lock:
                logs = list(self.monitor_runtime_logs)
            interval = self._get_safe_monitor_interval()
            session = {
                'mode': 'monitor',
                'path': self.monitor_path.get(),
                'recursive': self.monitor_recursive_var.get(),
                'interval_seconds': interval,
                'stability_window_seconds': self._monitor_stability_window_seconds(interval),
                'scan_profile': scan_profile,
                'max_scan_minutes': max_scan_minutes,
                'scan_window_label': format_scan_window_label(max_scan_minutes),
                'is_monitoring': self.is_monitoring,
                'monitor_count': mon_count,
                'monitor_issue_count': mon_issues,
                'scanned_files_count': scanned_count,
                'pending_files_count': pending_count,
                'started_at': datetime.fromtimestamp(self.monitor_start_time).isoformat() if self.monitor_start_time > 0 else None,
            }
        elif mode == 'audio':
            with self._audio_lock:
                results = list(self.audio_results)
            with self._log_lock:
                logs = list(self.audio_runtime_logs)
            session = {
                'mode': 'audio',
                'path': self.audio_scan_path.get(),
                'recursive': self.audio_recursive_var.get(),
                'min_dropout_ms': self._get_safe_audio_dropout_ms(),
                'detect_glitch': bool(self.audio_detect_glitch_var.get()),
                'worker_mode': self._get_safe_audio_worker_mode(),
                'is_scanning': self.is_audio_scanning,
                'total_files': self.audio_total_files,
                'scanned_files': self.audio_scanned_files,
                'total_size_bytes': self.audio_total_size,
                'scanned_size_bytes': self.audio_scanned_size,
                'started_at': datetime.fromtimestamp(self.audio_scan_start_time).isoformat() if self.audio_scan_start_time > 0 else None,
            }
        else:
            with self._results_lock:
                results = list(self.results)
            with self._log_lock:
                logs = list(self.runtime_logs)
            session = {
                'mode': 'manual',
                'path': self.scan_path.get(),
                'recursive': self.recursive_var.get(),
                'scan_profile': scan_profile,
                'max_scan_minutes': max_scan_minutes,
                'scan_window_label': format_scan_window_label(max_scan_minutes),
                'is_scanning': self.is_scanning,
                'total_files': self.total_files,
                'scanned_files': self.scanned_files,
                'total_size_bytes': self.total_size,
                'scanned_size_bytes': self.scanned_size,
                'started_at': datetime.fromtimestamp(self.scan_start_time).isoformat() if self.scan_start_time > 0 else None,
            }

        failed_results = [r for r in results if not r.get('passed') and not r.get('cancelled')]
        passed_count = sum(1 for r in results if r.get('passed'))

        return {
            'exported_at': datetime.now().isoformat(),
            'app': {
                'name': 'MediaChecker',
                'version': VERSION,
                'cwd': os.getcwd(),
                'app_data_dir': str(self.app_data_dir),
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
            'results_summary': [self._result_summary(r) for r in results],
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
            elif mode == 'audio':
                self._log_audio(f"诊断信息已导出: {file_path}")
            else:
                self._log(f"诊断信息已导出: {file_path}")
            messagebox.showinfo("成功", f"诊断信息已保存至:\n{file_path}")
        except Exception as e:
            messagebox.showerror("错误", f"导出诊断信息失败: {e}")

    def _export_manual_diagnostics(self):
        self._export_diagnostics('manual')

    def _export_monitor_diagnostics(self):
        self._export_diagnostics('monitor')

    def _export_audio_diagnostics(self):
        self._export_diagnostics('audio')

    # ==================== 手动扫描流程 ====================

    def _start_scan(self):
        path = self.scan_path.get().strip()
        if not path:
            messagebox.showwarning("警告", "请选择扫描路径")
            return
        if not Path(path).exists():
            messagebox.showerror("错误", f"路径不存在: {path}")
            return

        # 在主线程中快照所有 UI 选项，后台线程绝不读取 Tk 变量
        recursive = bool(self.recursive_var.get())
        scan_profile = self._get_safe_scan_profile()
        max_scan_minutes = self._get_safe_max_scan_minutes()
        worker_mode = self._get_safe_worker_mode()
        use_gpu = bool(self.use_gpu_var.get())
        self._save_config()

        try:
            self.manual_checker = self._create_checker(
                scan_profile=scan_profile,
                max_scan_minutes=max_scan_minutes,
                use_gpu=use_gpu,
            )
            self.checker = self.manual_checker
        except Exception as e:
            messagebox.showerror("错误", str(e))
            return

        self.is_scanning = True
        self.stop_event.clear()
        with self._results_lock:
            self.results = []
            self.total_files = 0
            self.scanned_files = 0
            self.total_size = 0
            self.scanned_size = 0
            self.file_sizes = {}
            self._active_file_progress = {}
            self._scan_phase_text = "正在扫描目录，收集视频文件…"
        self.scan_start_time = time.time()
        with self._log_lock:
            self.runtime_logs.clear()

        for item in self.result_tree.get_children():
            self.result_tree.delete(item)
        self._result_tree_items.clear()
        self._clear_manual_log()

        self._set_manual_scan_button_state(scanning=True, enabled=True)
        self.export_button.config(state='disabled')
        self.export_log_button.config(state='disabled')
        self.browse_button.config(state='disabled')
        self.browse_file_button.config(state='disabled')
        self.file_count_label.config(text="文件: 0/0")
        self.size_label.config(text="大小: 0 B / 0 B")
        self.speed_label.config(text="速度: 计算中…")
        self.passed_label.config(text="通过: 0")
        self.failed_label.config(text="问题: 0")
        self.time_label.config(text="已用: 0.0秒")

        window_label = format_scan_window_label(max_scan_minutes)
        self.status_label.config(text=f"正在收集视频文件…（{SCAN_PROFILE_LABELS[scan_profile]} | {window_label}）")
        self.progress_bar.stop()
        self.progress_bar.configure(mode='determinate')
        self.progress_bar['value'] = 0
        self.progress_info_label.config(text="0.0%")
        self._schedule_progress_tick()

        self._log(f"=== 开始扫描 ===")
        self._log(f"目标路径: {path}")
        self._log(
            f"配置: 递归={'是' if recursive else '否'} | 档位={SCAN_PROFILE_LABELS[scan_profile]} | "
            f"单条时长={window_label} | 并发={worker_mode} | GPU={'开' if use_gpu else '关'}"
        )

        self.scan_thread = threading.Thread(
            target=self._scan_worker,
            args=(path, recursive, self.manual_checker, worker_mode),
            daemon=True,
        )
        self.scan_thread.start()

    @staticmethod
    def _short_tc(seconds: float) -> str:
        secs = max(0, int(seconds))
        h = secs // 3600
        m = (secs % 3600) // 60
        s = secs % 60
        if h > 0:
            return f"{h:02d}:{m:02d}:{s:02d}"
        return f"{m:02d}:{s:02d}"

    def _schedule_progress_tick(self):
        if not self.is_scanning or self._closing:
            return
        with self._results_lock:
            scanned_size = self.scanned_size
            total_size = self.total_size
            scanned_files = self.scanned_files
            total_files = self.total_files
            active_items = list(self._active_file_progress.values())
            phase_text = self._scan_phase_text

        elapsed = max(0.001, time.time() - self.scan_start_time) if self.scan_start_time > 0 else 0.001
        in_flight_size = sum(
            float(item.get('size', 0)) * (float(item.get('percent', 0.0)) / 100.0)
            for item in active_items
        )
        display_size = min(float(total_size), float(scanned_size) + in_flight_size) if total_size > 0 else float(scanned_size)

        if total_size > 0:
            progress_percent = min(99.9, (display_size / total_size) * 100.0)
        elif total_files > 0:
            frac_files = scanned_files + sum(float(item.get('percent', 0.0)) / 100.0 for item in active_items)
            progress_percent = min(99.9, (frac_files / total_files) * 100.0)
        else:
            progress_percent = 0.0

        # 简洁实时状态文案（不堆砌截断文件名，完整文件名保留在下方实时日志中）
        if active_items:
            if len(active_items) == 1:
                it = active_items[0]
                stage = it.get('stage', '扫描中')
                pct = float(it.get('percent', 0.0))
                spd = float(it.get('speed_x', 0.0))
                cur_sec = float(it.get('current_seconds', 0.0))
                tot_sec = float(it.get('total_seconds', 0.0))
                idx_num = min(total_files, scanned_files + 1) if total_files > 0 else 1
                if stage == 'probe':
                    status_line = f"正在扫描 {idx_num}/{total_files} | 读取媒体信息…"
                else:
                    tc_part = f" {self._short_tc(cur_sec)}/{self._short_tc(tot_sec)}" if tot_sec > 0 else ""
                    spd_part = f" | {spd:.1f}x" if spd > 0 else ""
                    status_line = f"正在扫描 {idx_num}/{total_files} |{tc_part} ({pct:.0f}%){spd_part}"
            else:
                avg_pct = sum(float(it.get('percent', 0.0)) for it in active_items) / len(active_items)
                status_line = f"并发扫描 {len(active_items)} 路中 | 已完成 {scanned_files}/{total_files} (在扫平均 {avg_pct:.0f}%)"
        else:
            status_line = phase_text

        # 实时速度（FFmpeg 倍速 + 吞吐 MB/s）
        total_speed_x = sum(float(it.get('speed_x', 0.0)) for it in active_items if float(it.get('speed_x', 0.0)) > 0)
        mb_per_sec = (display_size / (1024.0 * 1024.0)) / elapsed if elapsed >= 0.4 else 0.0
        speed_parts = []
        if total_speed_x > 0:
            speed_parts.append(f"{total_speed_x:.1f}x")
        if mb_per_sec >= 0.1:
            speed_parts.append(f"{mb_per_sec:.1f} MB/s")
        speed_text = f"速度: {' / '.join(speed_parts)}" if speed_parts else "速度: 计算中…"

        # 已用时长 + 预计剩余时间
        elapsed_str = self._format_duration(elapsed)
        if progress_percent >= 1.5 and elapsed >= 1.0:
            eta_seconds = elapsed * (100.0 - progress_percent) / progress_percent
            time_text = f"已用: {elapsed_str}  |  预计剩余: {self._format_duration(eta_seconds)}"
        else:
            time_text = f"已用: {elapsed_str}"

        if self.progress_bar.cget('mode') != 'determinate':
            self.progress_bar.stop()
            self.progress_bar.configure(mode='determinate')
        self.progress_bar['value'] = progress_percent
        self.status_label.config(text=status_line)
        self.progress_info_label.config(text=f"{progress_percent:.1f}%")
        self.file_count_label.config(text=f"文件: {scanned_files}/{total_files}")
        self.size_label.config(text=f"大小: {self._format_size(int(display_size))} / {self._format_size(total_size)}")
        self.speed_label.config(text=speed_text)
        self.time_label.config(text=time_text)
        self.root.after(250, self._schedule_progress_tick)

    def _stop_scan(self):
        """仅停止手动扫描实例启动的 FFmpeg 子进程（绝不影响自动监控或系统其他进程）"""
        if self.is_scanning:
            self.stop_event.set()
            if self.manual_checker is not None:
                try:
                    self.manual_checker.stop()
                except Exception as e:
                    self._log(f"终止手动扫描子进程时出错: {e}", "WARN")
            self.status_label.config(text="正在停止，清理检测进程…")
            self._set_manual_scan_button_state(scanning=False, enabled=False)
            self._log("用户请求停止扫描")

    def _check_single_manual_file(self, checker: MediaChecker, file_path: str) -> Optional[Dict[str, Any]]:
        if self.stop_event.is_set():
            return None

        file_name = Path(file_path).name
        file_size = self.file_sizes.get(file_path, 0)
        self._log(f"开始检测: {file_name} ({self._format_size(file_size)})")

        with self._results_lock:
            self._active_file_progress[file_path] = {
                'name': file_name,
                'size': file_size,
                'stage': 'probe',
                'percent': 0.0,
                'current_seconds': 0.0,
                'total_seconds': 0.0,
                'speed_x': 0.0,
            }

        def _on_progress(info: Dict[str, Any]) -> None:
            with self._results_lock:
                entry = self._active_file_progress.get(file_path)
                if entry is not None:
                    entry.update(info)

        try:
            result = checker.check_file(file_path, self.stop_event, progress_callback=_on_progress)
            if not result or result.get('cancelled') or self.stop_event.is_set():
                return None

            details = result.get('details', {})
            scan_sec = float(details.get('scan_seconds', 0.0))
            status_mark = "✓ 通过" if result.get('passed') else f"✗ 问题({details.get('issue_count', 0)}处)"
            self._log(f"{status_mark}: {file_name} (耗时 {scan_sec:.1f}s)")
            if not result.get('passed'):
                for issue in result.get('issues', []):
                    self._log(f"    ⚠ {issue}", "WARN")
            return result
        except Exception as e:
            if self.stop_event.is_set():
                return None
            self._log(f"检查失败: {file_name} - {e}", "ERROR")
            return {
                'file': file_path,
                'type': 'video',
                'timestamp': datetime.now().isoformat(),
                'issues': [f'检查异常: {str(e)[:100]}'],
                'details': {},
                'passed': False,
                'cancelled': False,
            }
        finally:
            with self._results_lock:
                self._active_file_progress.pop(file_path, None)

    def _scan_worker(self, path: str, recursive: bool, checker: MediaChecker, worker_mode: str = '自动'):
        try:
            self._log(f"开始收集文件列表: {path}, recursive={recursive}")
            files = collect_video_files(path, recursive=recursive, stop_event=self.stop_event)

            if self.stop_event.is_set():
                self._enqueue_ui(self._reset_ui)
                return

            if not files:
                self._log("未找到视频文件", "WARN")
                self._enqueue_ui(lambda: messagebox.showinfo("提示", "未找到视频文件"))
                self._enqueue_ui(self._reset_ui)
                return

            file_sizes: Dict[str, int] = {}
            total_size = 0
            for file_path in files:
                if self.stop_event.is_set():
                    self._enqueue_ui(self._reset_ui)
                    return
                try:
                    size = os.path.getsize(file_path)
                except Exception as e:
                    self._log(f"获取文件大小失败: {file_path} - {e}", "WARN")
                    size = 0
                file_sizes[file_path] = size
                total_size += size

            with self._results_lock:
                self.total_files = len(files)
                self.total_size = total_size
                self.file_sizes = file_sizes
                self._scan_phase_text = f"准备并发检测 {len(files)} 个视频文件…"

            self._log(f"找到 {len(files)} 个视频文件，总大小: {self._format_size(total_size)}")
            self._enqueue_ui(self._update_progress_init)

            workers_count = self._recommend_worker_count_for_files(files, file_sizes, worker_mode=worker_mode)
            checker.ffmpeg_threads = compute_ffmpeg_threads(workers_count)
            self._log(
                f"调度策略: {workers_count} 路并发，每路 FFmpeg -threads {checker.ffmpeg_threads} "
                f"(本机 {os.cpu_count() or 4} 逻辑核心)"
            )

            completed_count = 0
            executor = ThreadPoolExecutor(max_workers=workers_count)
            try:
                future_to_file = {}
                for file_path in files:
                    if self.stop_event.is_set():
                        break
                    future = executor.submit(self._check_single_manual_file, checker, file_path)
                    future_to_file[future] = file_path

                for future in as_completed(future_to_file):
                    if self.stop_event.is_set():
                        self._log("收到停止信号，取消剩余任务", "WARN")
                        break

                    file_path = future_to_file[future]
                    try:
                        result = future.result()
                        if result and not result.get('cancelled'):
                            file_size = file_sizes.get(file_path, 0)
                            with self._results_lock:
                                self.results.append(result)
                                completed_count += 1
                                self.scanned_files = completed_count
                                self.scanned_size += file_size
                            self._enqueue_ui(lambda r=result: self._update_result(r))
                    except Exception as e:
                        self._log(f"任务执行异常: {Path(file_path).name} - {e}", "ERROR")

                    if completed_count > 0 and completed_count % 50 == 0:
                        mem_mb = get_memory_usage_mb()
                        self._log(f"进度检查点: 已处理 {completed_count}/{len(files)} 文件, 峰值内存: {mem_mb:.0f}MB")
            finally:
                cancelled_run = self.stop_event.is_set()
                executor.shutdown(wait=not cancelled_run, cancel_futures=cancelled_run)

            if not self.stop_event.is_set():
                self._log(f"扫描完成，共处理 {completed_count} 个文件")
                self._enqueue_ui(self._scan_complete)
            else:
                self._enqueue_ui(self._reset_ui)

        except Exception as e:
            error_trace = traceback.format_exc()
            self._log(f"扫描线程崩溃: {e}\n{error_trace}", "CRITICAL")
            err_msg = str(e)
            self._enqueue_ui(lambda msg=err_msg: messagebox.showerror("错误", f"扫描失败: {msg}\n\n详细信息请导出诊断日志查看"))
            self._enqueue_ui(self._reset_ui)

    def _update_progress_init(self):
        with self._results_lock:
            total_files = self.total_files
            total_size = self.total_size
        self.file_count_label.config(text=f"文件: 0/{total_files}")
        self.size_label.config(text=f"大小: {self._format_size(0)} / {self._format_size(total_size)}")
        self.passed_label.config(text="通过: 0")
        self.failed_label.config(text="问题: 0")

    def _update_result(self, result: Dict[str, Any]):
        self._append_manual_result_row(result)

        with self._results_lock:
            scanned_size = self.scanned_size
            total_size = self.total_size
            scanned_files = self.scanned_files
            total_files = self.total_files
            passed = sum(1 for r in self.results if r.get('passed'))
            failed = sum(1 for r in self.results if not r.get('passed') and not r.get('cancelled'))

        self.file_count_label.config(text=f"文件: {scanned_files}/{total_files}")
        self.passed_label.config(text=f"通过: {passed}")
        self.failed_label.config(text=f"问题: {failed}")
        if total_size > 0 and scanned_files == total_files:
            self.progress_bar['value'] = 100.0
            self.progress_info_label.config(text="100.0%")
            self.size_label.config(text=f"大小: {self._format_size(scanned_size)} / {self._format_size(total_size)}")

    def _scan_complete(self):
        self.is_scanning = False
        total_time = time.time() - self.scan_start_time if self.scan_start_time > 0 else 0.0
        time_str = self._format_duration(total_time)

        with self._results_lock:
            results_snapshot = list(self.results)
            total_size = self.total_size
            self._active_file_progress.clear()
        total = len(results_snapshot)
        passed = sum(1 for r in results_snapshot if r.get('passed'))
        failed = sum(1 for r in results_snapshot if not r.get('passed') and not r.get('cancelled'))
        truncated_count = sum(1 for r in results_snapshot if r.get('details', {}).get('truncated_to_scan_window'))

        avg_mb_s = (total_size / (1024.0 * 1024.0)) / max(0.1, total_time) if total_size > 0 else 0.0
        status_suffix = f"（其中 {truncated_count} 条按时长上限截断扫描）" if truncated_count > 0 else ""
        self.status_label.config(text=f"扫描完成: 共 {total} 个文件，通过 {passed}，问题 {failed}{status_suffix}")
        self.progress_bar.stop()
        self.progress_bar.configure(mode='determinate')
        self.progress_bar['value'] = 100
        self.progress_info_label.config(text="100.0%")
        self.speed_label.config(text=f"平均速度: {avg_mb_s:.1f} MB/s" if avg_mb_s >= 0.1 else "速度: -")

        self._set_manual_scan_button_state(scanning=False, enabled=True)
        self.export_button.config(state='normal' if total > 0 else 'disabled')
        self.export_log_button.config(state='normal')
        self.browse_button.config(state='normal')
        self.browse_file_button.config(state='normal')

        self.passed_label.config(text=f"通过: {passed}")
        self.failed_label.config(text=f"问题: {failed}")
        self.time_label.config(text=f"总用时: {time_str}")
        self._log(f"=== 扫描完成 === 总计: {total}, 通过: {passed}, 问题: {failed}, 总用时: {time_str}")

        trunc_msg = f"\n注: 有 {truncated_count} 个长视频仅扫描了片头指定时长。" if truncated_count > 0 else ""
        if failed > 0:
            messagebox.showwarning(
                "扫描完成",
                f"扫描完成!\n\n总计: {total} 个文件\n通过: {passed} 个\n问题: {failed} 个\n总用时: {time_str}{trunc_msg}",
            )
        else:
            messagebox.showinfo(
                "扫描完成",
                f"扫描完成!\n\n总计: {total} 个文件\n全部通过!\n总用时: {time_str}{trunc_msg}",
            )

    def _reset_ui(self):
        self.is_scanning = False
        total_time = time.time() - self.scan_start_time if self.scan_start_time > 0 else 0.0
        time_str = self._format_duration(total_time)

        with self._results_lock:
            self._active_file_progress.clear()
            has_results = bool(self.results)
            result_count = len(self.results)

        self.status_label.config(text=f"已停止（已处理 {result_count} 个文件，用时 {time_str}）")
        self.speed_label.config(text="速度: -")
        self.progress_bar.stop()
        self.progress_bar.configure(mode='determinate')
        self._set_manual_scan_button_state(scanning=False, enabled=bool(self.checker))
        with self._log_lock:
            has_logs = bool(self.runtime_logs)
        self.export_button.config(state='normal' if has_results else 'disabled')
        self.export_log_button.config(state='normal' if has_logs else 'disabled')
        self.browse_button.config(state='normal')
        self.browse_file_button.config(state='normal')

        if has_results:
            self.time_label.config(text=f"总用时: {time_str}")
            self._log(f"用户中断扫描，已处理 {result_count} 个文件，总用时: {time_str}")

    # ==================== 详情对话框与报告导出 ====================

    def _show_detail(self, event=None):
        result = self._get_tree_result(self.result_tree, self._result_tree_items)
        if result:
            self._show_detail_dialog(result)

    def _show_detail_dialog(self, result: Dict[str, Any]):
        self._ensure_result_review_fields(result)
        dialog = tk.Toplevel(self.root)
        dialog.title(f"文件详情 - {Path(result['file']).name}")
        dialog.geometry("720x520")
        dialog.transient(self.root)

        text = scrolledtext.ScrolledText(dialog, wrap=tk.WORD, padx=10, pady=10)
        text.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        def render_detail():
            text.config(state='normal')
            text.delete('1.0', tk.END)
            details = result.get('details', {})
            text.insert(tk.END, f"文件: {result['file']}\n")
            text.insert(tk.END, f"类型: {result.get('type', 'video')}\n")
            text.insert(tk.END, f"机器检测: {'通过' if result.get('passed') else '有问题'}\n")
            text.insert(tk.END, f"审核状态: {self._get_review_display(result)}\n")
            if result.get('review_timestamp'):
                text.insert(tk.END, f"审核时间: {result['review_timestamp']}\n")
            if result.get('review_note'):
                text.insert(tk.END, f"审核备注: {result['review_note']}\n")
            text.insert(tk.END, f"检测时间: {result.get('timestamp', '')}\n")
            if details.get('scan_window_label'):
                trunc_text = "（已按上限截断，未覆盖全片）" if details.get('truncated_to_scan_window') else "（已覆盖全片）"
                text.insert(tk.END, f"扫描范围: {details['scan_window_label']} {trunc_text}\n")
            if details.get('scan_profile'):
                text.insert(tk.END, f"检测档位: {details['scan_profile']}\n")
            text.insert(tk.END, "\n" + "=" * 60 + "\n\n")

            if 'media_info' in details:
                info = details['media_info']
                text.insert(tk.END, "媒体信息:\n")
                if info.get('duration'):
                    text.insert(tk.END, f"  时长: {info['duration']:.2f} 秒\n")
                if info.get('video_codec'):
                    text.insert(tk.END, f"  视频编码: {info['video_codec']}\n")
                    text.insert(tk.END, f"  分辨率: {info['width']}x{info['height']}\n")
                    if info.get('fps'):
                        text.insert(tk.END, f"  帧率: {info['fps']:.2f} fps\n")
                if info.get('audio_codec'):
                    text.insert(tk.END, f"  音频编码: {info['audio_codec']}\n")
                if info.get('sample_rate'):
                    text.insert(tk.END, f"  采样率: {info['sample_rate']} Hz\n")
                if info.get('channels'):
                    text.insert(tk.END, f"  声道/音轨数: {info['channels']}\n")
                if info.get('bits_per_sample'):
                    text.insert(tk.END, f"  位深: {info['bits_per_sample']} bit\n")
                if info.get('bit_rate'):
                    text.insert(tk.END, f"  比特率: {info['bit_rate'] / 1000:.0f} kbps\n")
                text.insert(tk.END, "\n")

            audio_analysis = details.get('audio_analysis')
            if isinstance(audio_analysis, dict):
                text.insert(tk.END, "音频全片分析:\n")
                text.insert(tk.END, f"  实际解码时长: {audio_analysis.get('decoded_seconds', 0):.3f} 秒\n")
                active_ch = audio_analysis.get('active_channels') or []
                empty_ch = audio_analysis.get('empty_channels') or []
                text.insert(tk.END, f"  有效音轨: {active_ch if active_ch else '无（全轨全零）'}\n")
                if empty_ch:
                    text.insert(tk.END, f"  已自动忽略的未录音空轨: {empty_ch}\n")
                text.insert(tk.END, f"  数字零中断阈值: {audio_analysis.get('min_dropout_ms', DEFAULT_AUDIO_DROPOUT_MS)} ms\n\n")

            if result.get('issues'):
                text.insert(tk.END, "问题列表:\n")
                for i, issue in enumerate(result['issues'], 1):
                    text.insert(tk.END, f"  {i}. {issue}\n")
                text.insert(tk.END, "\n")

            timecodes = details.get('timecodes_summary', {})
            if any(timecodes.values()):
                text.insert(tk.END, "问题时间码:\n")
                if timecodes.get('audio_dropouts'):
                    text.insert(tk.END, f"  - 音频数字零中断: {timecodes['audio_dropouts']}\n")
                if timecodes.get('audio_glitches'):
                    text.insert(tk.END, f"  - 音频数字爆音/坏块: {timecodes['audio_glitches']}\n")
                if timecodes.get('bad_frames'):
                    text.insert(tk.END, f"  - 坏帧/解码错误: {timecodes['bad_frames']}\n")
                if timecodes.get('glitch_frames'):
                    text.insert(tk.END, f"  - 花帧: {timecodes['glitch_frames']}\n")
                if timecodes.get('tearing_frames'):
                    text.insert(tk.END, f"  - 撕裂帧: {timecodes['tearing_frames']}\n")
                if timecodes.get('truncation'):
                    text.insert(tk.END, f"  - 截断/提前中断: {timecodes['truncation']}\n")
                text.insert(tk.END, "\n")

            if isinstance(audio_analysis, dict) and audio_analysis.get('dropouts'):
                text.insert(tk.END, "音频数字零中断明细:\n")
                for d in audio_analysis['dropouts'][:40]:
                    ch_txt = MediaChecker._format_channel_list(d.get('channels') or [])
                    tag = " [多轨同步]" if d.get('multi_track_sync') else ""
                    text.insert(
                        tk.END,
                        f"  - {d['start_tc']} ~ {d['end_tc']} (持续 {d['duration']:.3f}s) | {ch_txt}{tag}\n",
                    )
                text.insert(tk.END, "\n")

            if isinstance(audio_analysis, dict) and audio_analysis.get('glitches'):
                text.insert(tk.END, "音频爆音/坏块明细:\n")
                for g in audio_analysis['glitches'][:30]:
                    text.insert(tk.END, f"  - {g['start_tc']} | 第{g['channel']}轨 (满幅跳变 {g.get('jumps', 0)} 次)\n")
                text.insert(tk.END, "\n")

            glitch_frames = details.get('glitch_frames', {})
            if glitch_frames.get('black_segments'):
                text.insert(tk.END, "黑场片段:\n")
                for seg in glitch_frames['black_segments'][:20]:
                    text.insert(tk.END, f"  - {seg['start_tc']} ~ {seg['end_tc']} (时长: {seg['duration']:.3f}s)\n")
                text.insert(tk.END, "\n")

            text.config(state='disabled')

        render_detail()

        # 若存在异常时间点，提供逐点跳转栏（默认跳至异常点前 2 秒）
        anomaly_points = extract_result_timecodes(result)
        selected_tc_var = tk.StringVar()
        tc_lookup: Dict[str, float] = {}
        if anomaly_points:
            jump_row = ttk.Frame(dialog)
            jump_row.pack(fill=tk.X, padx=10, pady=(0, 8))
            ttk.Label(jump_row, text="异常时间点:").pack(side=tk.LEFT, padx=(0, 6))
            tc_labels = []
            for label, sec, tc_str in anomaly_points[:50]:
                display = f"{tc_str} | {label}"
                tc_labels.append(display)
                tc_lookup[display] = sec
            selected_tc_var.set(tc_labels[0])
            tc_combo = ttk.Combobox(jump_row, textvariable=selected_tc_var, values=tc_labels, state='readonly', width=44)
            tc_combo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))

            def _jump_selected():
                sec = tc_lookup.get(selected_tc_var.get())
                self._play_result_media(result, seek_anomaly=True, target_seconds=sec)

            ttk.Button(jump_row, text="IINA 跳转播放 (-2s)", command=_jump_selected).pack(side=tk.LEFT)

        button_row = ttk.Frame(dialog)
        button_row.pack(fill=tk.X, padx=10, pady=(0, 10))
        ttk.Button(
            button_row,
            text="IINA 从头播放",
            command=lambda: self._play_result_media(result, seek_anomaly=False),
        ).pack(side=tk.LEFT)
        ttk.Button(button_row, text="标记为通过", command=lambda: (self._set_result_review_status(result, '通过'), render_detail())).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(button_row, text="标记为问题", command=lambda: (self._set_result_review_status(result, '问题'), render_detail())).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(button_row, text="编辑备注", command=lambda: (self._edit_result_review_note(result), render_detail())).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(button_row, text="关闭", command=dialog.destroy).pack(side=tk.RIGHT)

    def _write_text_report(
        self,
        file_path: str,
        title: str,
        results: List[Dict[str, Any]],
        extra_header_lines: Optional[List[str]] = None,
    ) -> None:
        total = len(results)
        passed = sum(1 for r in results if r.get('passed'))
        failed_results = [r for r in results if not r.get('passed') and not r.get('cancelled')]
        failed = len(failed_results)
        truncated_count = sum(1 for r in results if r.get('details', {}).get('truncated_to_scan_window'))
        window_labels = sorted({
            r.get('details', {}).get('scan_window_label')
            for r in results
            if r.get('details', {}).get('scan_window_label')
        })
        review_summary = self._get_review_summary_counts(failed_results)

        with open(file_path, 'w', encoding='utf-8') as f:
            f.write("=" * 80 + "\n")
            f.write(f"{title}\n")
            f.write(f"生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write("=" * 80 + "\n\n")
            if extra_header_lines:
                for line in extra_header_lines:
                    f.write(f"{line}\n")
            f.write(f"总计: {total} 个文件\n")
            f.write(f"通过: {passed} 个\n")
            f.write(f"问题: {failed} 个\n")
            if window_labels:
                f.write(f"单条扫描时长策略: {', '.join(window_labels)}\n")
            if truncated_count > 0:
                f.write(f"按时长上限截断扫描的文件: {truncated_count} 个（仅检测了片头指定时长，非全片）\n")
            f.write("\n")

            if failed > 0:
                f.write("人工审核统计:\n")
                f.write(f"  - 未审核: {review_summary['unreviewed']} 个\n")
                f.write(f"  - 人工通过: {review_summary['passed']} 个\n")
                f.write(f"  - 人工问题: {review_summary['problem']} 个\n\n")
                f.write("-" * 80 + "\n")
                f.write("问题文件详情:\n")
                f.write("-" * 80 + "\n\n")

                for result in failed_results:
                    self._ensure_result_review_fields(result)
                    details = result.get('details', {})
                    f.write(f"文件: {result['file']}\n")
                    f.write(f"类型: {result.get('type', 'video')}\n")
                    if result.get('timestamp'):
                        f.write(f"检测时间: {result['timestamp']}\n")
                    if details.get('scan_window_label'):
                        trunc_note = "（已截断）" if details.get('truncated_to_scan_window') else "（已覆盖全片）"
                        f.write(f"扫描范围: {details['scan_window_label']} {trunc_note}\n")
                    f.write(f"审核状态: {self._get_review_display(result)}\n")
                    if result.get('review_note'):
                        f.write(f"审核备注: {result['review_note']}\n")
                    if result.get('issues'):
                        f.write("问题:\n")
                        for issue in result['issues']:
                            f.write(f"  - {issue}\n")
                    timecodes = details.get('timecodes_summary', {})
                    if any(timecodes.values()):
                        f.write("时间码:\n")
                        if timecodes.get('audio_dropouts'):
                            f.write(f"  - 音频数字零中断: {timecodes['audio_dropouts']}\n")
                        if timecodes.get('audio_glitches'):
                            f.write(f"  - 音频爆音/坏块: {timecodes['audio_glitches']}\n")
                        if timecodes.get('bad_frames'):
                            f.write(f"  - 坏帧/解码错误: {timecodes['bad_frames']}\n")
                        if timecodes.get('glitch_frames'):
                            f.write(f"  - 花帧: {timecodes['glitch_frames']}\n")
                        if timecodes.get('tearing_frames'):
                            f.write(f"  - 撕裂帧: {timecodes['tearing_frames']}\n")
                        if timecodes.get('truncation'):
                            f.write(f"  - 截断/提前中断: {timecodes['truncation']}\n")
                    f.write("\n")

            f.write("=" * 80 + "\n")
            f.write("报告结束\n")
            f.write("=" * 80 + "\n")

    def _export_report(self):
        with self._results_lock:
            results_snapshot = list(self.results)
        if not results_snapshot:
            messagebox.showwarning("警告", "没有扫描结果")
            return

        file_path = filedialog.asksaveasfilename(
            title="保存报告",
            defaultextension=".txt",
            filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")]
        )
        if not file_path:
            return

        try:
            self._write_text_report(file_path, "媒体素材检测报告", results_snapshot)
            self._log(f"报告已导出: {file_path}")
            messagebox.showinfo("成功", f"报告已保存至:\n{file_path}")
        except Exception as e:
            messagebox.showerror("错误", f"导出失败: {e}")

    # ==================== 自动监控模式 ====================

    def _load_scanned_files(self):
        try:
            if not self.scanned_files_db.exists():
                return
            with open(self.scanned_files_db, 'r', encoding='utf-8') as f:
                data = json.load(f)
            loaded_meta: Dict[str, Dict[str, Any]] = {}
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
        try:
            with self._monitor_lock:
                data = {
                    'scanned_files': list(self.scanned_files_set),
                    'scanned_files_meta': copy.deepcopy(self.scanned_files_meta),
                    'last_update': datetime.now().isoformat(),
                    'total_count': len(self.scanned_files_set),
                }
            with self._disk_write_lock:
                atomic_write_json(self.scanned_files_db, data)
        except Exception as e:
            self._log(f"保存扫描记录失败: {e}", "ERROR")

    def _reset_scanned_files(self):
        if messagebox.askyesno("确认", "确定要清空所有自动监控已扫描历史记录吗？\n\n这会导致监控目录内的视频在下次轮询时被重新检测。"):
            with self._monitor_lock:
                self.scanned_files_meta = {}
                self.monitor_pending_files = {}
                self._sync_scanned_file_index()
            self._save_scanned_files()
            self.monitor_scanned_label.config(text="已扫描: 0 个文件")
            self._log_monitor("已重置自动监控历史记录")
            messagebox.showinfo("成功", "自动监控历史记录已清空")

    def _browse_monitor_path(self):
        path = filedialog.askdirectory(title="选择监控路径")
        if path:
            self.monitor_path.set(path)

    def _append_monitor_log_widget(self, log_entry: str) -> None:
        if self._closing:
            return
        self.monitor_log_text.config(state='normal')
        self.monitor_log_text.insert(tk.END, log_entry + "\n")
        try:
            line_count = int(self.monitor_log_text.index('end-1c').split('.')[0])
            if line_count > MAX_MONITOR_LOG_LINES:
                excess = line_count - MAX_MONITOR_LOG_LINES
                self.monitor_log_text.delete('1.0', f'{excess + 1}.0')
        except Exception:
            pass
        self.monitor_log_text.see(tk.END)
        self.monitor_log_text.config(state='disabled')

    def _log_monitor(self, message: str, level: str = "INFO"):
        """线程安全的监控日志记录"""
        timestamp = datetime.now().strftime('%H:%M:%S')
        log_entry = f"[{timestamp}] [{level}] {message}"
        with self._log_lock:
            self.monitor_runtime_logs.append(log_entry)
        self._enqueue_ui(lambda entry=log_entry: self._append_monitor_log_widget(entry))

    def _toggle_monitor(self):
        if self.is_monitoring:
            self._stop_monitor()
        else:
            self._start_monitor()

    def _start_monitor(self):
        path = self.monitor_path.get().strip()
        if not path:
            messagebox.showwarning("警告", "请选择监控路径")
            return
        if not Path(path).exists():
            messagebox.showerror("错误", f"路径不存在: {path}")
            return

        # 主线程快照监控参数
        recursive = bool(self.monitor_recursive_var.get())
        interval = self._get_safe_monitor_interval()
        scan_profile = self._get_safe_scan_profile()
        max_scan_minutes = self._get_safe_max_scan_minutes()
        worker_mode = self._get_safe_worker_mode()
        use_gpu = bool(self.use_gpu_var.get())
        self._save_config()

        try:
            self.monitor_checker = self._create_checker(
                scan_profile=scan_profile,
                max_scan_minutes=max_scan_minutes,
                use_gpu=use_gpu,
            )
            self.checker = self.monitor_checker
        except Exception as e:
            messagebox.showerror("错误", str(e))
            return

        self.is_monitoring = True
        self.monitor_stop_event.clear()
        self.monitor_start_time = time.time()

        with self._monitor_lock:
            self.monitor_results = []
            self.monitor_pending_files = {}
            self._monitor_active_progress = {}
            self.monitor_count = 0
            self.monitor_issue_count = 0
            scanned_total = len(self.scanned_files_set)
        with self._log_lock:
            self.monitor_runtime_logs.clear()
        self._monitor_result_tree_items.clear()

        self.toggle_monitor_button.config(text="停止监控")
        self.monitor_browse_button.config(state='disabled')
        self.export_monitor_button.config(state='disabled')
        self.export_monitor_log_button.config(state='disabled')

        window_label = format_scan_window_label(max_scan_minutes)
        self._monitor_base_status = f"状态: 监控中…（{SCAN_PROFILE_LABELS[scan_profile]} | {window_label}）"
        self.monitor_status_label.config(
            text=self._monitor_base_status,
            foreground='green',
        )

        self.monitor_log_text.config(state='normal')
        self.monitor_log_text.delete('1.0', tk.END)
        self.monitor_log_text.config(state='disabled')
        for item in self.monitor_result_tree.get_children():
            self.monitor_result_tree.delete(item)

        self._log_monitor(f"启动监控: {path}")
        self._log_monitor(
            f"配置: 间隔 {interval}s | 递归={'是' if recursive else '否'} | "
            f"档位={SCAN_PROFILE_LABELS[scan_profile]} | 时长={window_label} | "
            f"并发={worker_mode} | GPU={'开' if use_gpu else '关'} | 已有历史记录 {scanned_total} 个"
        )

        self.monitor_thread = threading.Thread(
            target=self._monitor_worker,
            args=(path, recursive, interval, self.monitor_checker, worker_mode),
            daemon=True,
        )
        self.monitor_thread.start()
        self._update_monitor_uptime()
        self._log_monitor("监控线程已启动")

    def _stop_monitor(self):
        """仅停止自动监控实例的 FFmpeg 子进程，不影响手动扫描或系统其他进程"""
        if self.is_monitoring:
            self.monitor_stop_event.set()
            self.is_monitoring = False

            if self.monitor_checker is not None:
                try:
                    self.monitor_checker.stop()
                except Exception as e:
                    self._log_monitor(f"终止监控子进程时出错: {e}", "WARN")

            self.toggle_monitor_button.config(text="启动监控", state='normal' if self.checker else 'disabled')
            self.monitor_browse_button.config(state='normal')
            with self._monitor_lock:
                has_results = bool(self.monitor_results)
            with self._log_lock:
                has_logs = bool(self.monitor_runtime_logs)
            self.export_monitor_button.config(state='normal' if has_results else 'disabled')
            self.export_monitor_log_button.config(state='normal' if (has_logs or has_results) else 'disabled')
            self.monitor_status_label.config(text="状态: 已停止", foreground='orange')
            self._log_monitor("监控已停止")

    def _check_single_monitor_file(
        self,
        checker: MediaChecker,
        file_path: str,
        file_state: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        if self.monitor_stop_event.is_set():
            return None

        file_name = Path(file_path).name
        self._log_monitor(f"检测文件: {file_name} ({self._format_size(file_state.get('size_bytes', 0))})")

        with self._monitor_lock:
            self._monitor_active_progress[file_path] = {
                'name': file_name,
                'stage': 'probe',
                'percent': 0.0,
                'current_seconds': 0.0,
                'total_seconds': 0.0,
                'speed_x': 0.0,
            }

        def _on_mon_progress(info: Dict[str, Any]) -> None:
            with self._monitor_lock:
                entry = self._monitor_active_progress.get(file_path)
                if entry is not None:
                    entry.update(info)

        try:
            result = checker.check_file(file_path, self.monitor_stop_event, progress_callback=_on_mon_progress)
            # 若任务被中断取消，绝不写入已扫描历史，保证下次重启监控时能重新扫描
            if not result or result.get('cancelled') or self.monitor_stop_event.is_set():
                return None

            result['detected_at'] = datetime.now().strftime('%H:%M:%S')
            with self._monitor_lock:
                self._remember_scanned_file(file_path, file_state, result)
                self.monitor_results.append(result)
                self.monitor_count += 1
                if not result.get('passed'):
                    self.monitor_issue_count += 1
                    log_line = (f"✗ 发现问题: {file_name}", "WARN")
                else:
                    log_line = (f"✓ 通过: {file_name}", "INFO")

            self._log_monitor(*log_line)
            self._save_scanned_files()
            self._enqueue_ui(lambda r=result: self._update_monitor_result(r))
            return result
        except Exception as e:
            if self.monitor_stop_event.is_set():
                return None
            self._log_monitor(f"检测失败: {file_name} - {e}", "ERROR")
            return None
        finally:
            with self._monitor_lock:
                self._monitor_active_progress.pop(file_path, None)

    def _monitor_worker(self, path: str, recursive: bool, interval: int, checker: MediaChecker, worker_mode: str = '自动'):
        try:
            self._log_monitor("开始轮询文件变化，新增或变化的文件会在稳定后自动扫描")
            check_count = 0
            while not self.monitor_stop_event.is_set():
                check_count += 1
                self._log_monitor(f"第 {check_count} 次检查...")

                current_files = collect_video_files(path, recursive=recursive, stop_event=self.monitor_stop_event)
                if self.monitor_stop_event.is_set():
                    break

                ready_files = self._get_monitor_ready_files(current_files, interval)

                if ready_files:
                    workers_count = min(
                        len(ready_files),
                        self._recommend_worker_count_from_sizes(
                            [int(file_state.get('size_bytes', 0)) for _, file_state in ready_files],
                            worker_mode=worker_mode,
                        ),
                    )
                    checker.ffmpeg_threads = compute_ffmpeg_threads(workers_count)
                    self._log_monitor(
                        f"本轮有 {len(ready_files)} 个稳定文件待扫描，使用 {workers_count} 路并发 "
                        f"(-threads {checker.ffmpeg_threads})"
                    )

                    executor = ThreadPoolExecutor(max_workers=workers_count)
                    try:
                        future_to_file = {
                            executor.submit(self._check_single_monitor_file, checker, file_path, file_state): file_path
                            for file_path, file_state in ready_files
                        }
                        for future in as_completed(future_to_file):
                            if self.monitor_stop_event.is_set():
                                break
                            try:
                                future.result()
                            except Exception as e:
                                fp = future_to_file[future]
                                self._log_monitor(f"任务异常: {Path(fp).name} - {e}", "ERROR")
                    finally:
                        cancelled_run = self.monitor_stop_event.is_set()
                        executor.shutdown(wait=not cancelled_run, cancel_futures=cancelled_run)
                else:
                    with self._monitor_lock:
                        pending_count = len(self.monitor_pending_files)
                    if pending_count > 0:
                        self._log_monitor(f"未发现可扫描的新文件，仍有 {pending_count} 个文件等待稳定")
                    else:
                        self._log_monitor("未发现新文件")

                last_check_time = datetime.now().strftime('%H:%M:%S')
                with self._monitor_lock:
                    scanned_count = len(self.scanned_files_set)
                self._enqueue_ui(
                    lambda t=last_check_time, c=scanned_count: (
                        self.monitor_last_check_label.config(text=f"上次检查: {t}"),
                        self.monitor_scanned_label.config(text=f"已扫描: {c} 个文件"),
                    )
                )

                # 使用 Event.wait 代替循环 sleep，停止时立即唤醒
                self.monitor_stop_event.wait(timeout=interval)

            self._log_monitor("监控线程退出")

        except Exception as e:
            error_trace = traceback.format_exc()
            self._log_monitor(f"监控线程异常: {e}", "CRITICAL")
            print(error_trace, flush=True)
            err_msg = str(e)
            self._enqueue_ui(lambda msg=err_msg: messagebox.showerror("错误", f"监控异常: {msg}"))
            self._enqueue_ui(self._stop_monitor)

    def _update_monitor_uptime(self):
        if not self.is_monitoring or self._closing:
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

        with self._monitor_lock:
            active_items = list(self._monitor_active_progress.values())
        if active_items:
            if len(active_items) == 1:
                it = active_items[0]
                if it.get('stage') == 'probe':
                    mon_status = "状态: 正在读取 1 个文件媒体信息…"
                else:
                    pct = float(it.get('percent', 0.0))
                    spd = float(it.get('speed_x', 0.0))
                    cur_sec = float(it.get('current_seconds', 0.0))
                    tot_sec = float(it.get('total_seconds', 0.0))
                    tc_part = f" {self._short_tc(cur_sec)}/{self._short_tc(tot_sec)}" if tot_sec > 0 else ""
                    spd_part = f" | {spd:.1f}x" if spd > 0 else ""
                    mon_status = f"状态: 正在检测 1 个文件 |{tc_part} ({pct:.0f}%){spd_part}"
            else:
                avg_pct = sum(float(it.get('percent', 0.0)) for it in active_items) / len(active_items)
                mon_status = f"状态: 并发检测 {len(active_items)} 个文件 (在扫平均 {avg_pct:.0f}%)"
            self.monitor_status_label.config(text=mon_status, foreground='green')
        else:
            self.monitor_status_label.config(text=self._monitor_base_status, foreground='green')

        self.root.after(500, self._update_monitor_uptime)

    def _update_monitor_result(self, result: Dict[str, Any]):
        self._prepend_monitor_result_row(result)

        with self._monitor_lock:
            scanned_total = len(self.scanned_files_set)
            issue_total = self.monitor_issue_count
            has_results = bool(self.monitor_results)
        self.monitor_scanned_label.config(text=f"已扫描: {scanned_total} 个文件")
        self.monitor_issue_label.config(text=f"发现问题: {issue_total} 个")
        self.export_monitor_button.config(state='normal' if has_results else 'disabled')
        self.export_monitor_log_button.config(state='normal')

    def _clear_monitor_results(self):
        if messagebox.askyesno("确认", "确定要清空当前监控结果并重置已扫描记录吗？"):
            with self._monitor_lock:
                self.monitor_results = []
                self.scanned_files_meta = {}
                self.monitor_pending_files = {}
                self._sync_scanned_file_index()
                self.monitor_count = 0
                self.monitor_issue_count = 0
            self._save_scanned_files()

            for item in self.monitor_result_tree.get_children():
                self.monitor_result_tree.delete(item)
            self._monitor_result_tree_items.clear()

            self.monitor_scanned_label.config(text="已扫描: 0 个文件")
            self.monitor_issue_label.config(text="发现问题: 0 个")
            self.export_monitor_button.config(state='disabled')
            with self._log_lock:
                has_logs = bool(self.monitor_runtime_logs)
            self.export_monitor_log_button.config(state='normal' if has_logs else 'disabled')
            self._log_monitor("已清空监控结果与已扫描记录")

    def _export_monitor_report(self):
        with self._monitor_lock:
            results_snapshot = list(self.monitor_results)
            scanned_total = len(self.scanned_files_set)
        if not results_snapshot:
            messagebox.showwarning("警告", "没有监控结果")
            return

        file_path = filedialog.asksaveasfilename(
            title="保存监控报告",
            defaultextension=".txt",
            filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")]
        )
        if not file_path:
            return

        try:
            monitor_duration = time.time() - self.monitor_start_time if self.monitor_start_time > 0 else 0.0
            extra_lines = [
                f"监控路径: {self.monitor_path.get()}",
                f"监控时长: {self._format_duration(monitor_duration)}",
                f"累计已记录文件: {scanned_total} 个",
            ]
            self._write_text_report(file_path, "媒体素材自动监控报告", results_snapshot, extra_lines)
            self._log_monitor(f"报告已导出: {file_path}")
            messagebox.showinfo("成功", f"监控报告已保存至:\n{file_path}")
        except Exception as e:
            messagebox.showerror("错误", f"导出失败: {e}")

    def _show_monitor_detail(self, event=None):
        result = self._get_tree_result(self.monitor_result_tree, self._monitor_result_tree_items)
        if result:
            self._show_detail_dialog(result)

    # ==================== 音频检测 (WAV) 手动扫描流程 ====================

    def _toggle_audio_scan(self):
        if self.is_audio_scanning:
            self._stop_audio_scan()
        else:
            self._start_audio_scan()

    def _set_audio_scan_button_state(self, scanning: bool, enabled: bool = True):
        self.audio_scan_toggle_button.config(
            text="停止扫描" if scanning else "开始扫描",
            state='normal' if enabled else 'disabled',
        )

    def _clear_audio_log(self):
        with self._log_lock:
            self.audio_runtime_logs.clear()
        if hasattr(self, 'audio_log_text'):
            self.audio_log_text.config(state='normal')
            self.audio_log_text.delete('1.0', tk.END)
            self.audio_log_text.config(state='disabled')

    def _append_audio_log_widget(self, display_entry: str) -> None:
        if self._closing or not hasattr(self, 'audio_log_text'):
            return
        try:
            self.audio_log_text.config(state='normal')
            self.audio_log_text.insert(tk.END, display_entry + '\n')
            line_count = int(self.audio_log_text.index('end-1c').split('.')[0])
            if line_count > MAX_MONITOR_LOG_LINES:
                self.audio_log_text.delete('1.0', f'{line_count - MAX_MONITOR_LOG_LINES}.0')
            self.audio_log_text.see(tk.END)
            self.audio_log_text.config(state='disabled')
        except tk.TclError:
            pass

    def _log_audio(self, message: str, level: str = "INFO"):
        timestamp = datetime.now().strftime('%H:%M:%S')
        log_entry = f"[{timestamp}] [{level}] {message}"
        with self._log_lock:
            self.audio_runtime_logs.append(log_entry)
        display_entry = f"[{timestamp}] {message}" if level == "INFO" else log_entry
        self._enqueue_ui(lambda text=display_entry: self._append_audio_log_widget(text))

    def _start_audio_scan(self):
        path = self.audio_scan_path.get().strip()
        if not path:
            messagebox.showwarning("警告", "请先选择要检测的录音 WAV 文件夹或文件")
            return
        if not Path(path).exists():
            messagebox.showerror("错误", f"路径不存在:\n{path}")
            return
        if not FFmpegInstaller.check_ffmpeg():
            messagebox.showerror("错误", "FFmpeg/FFprobe 未安装或不可用，请先从「工具」菜单安装")
            return

        self._save_config()
        min_dropout_ms = self._get_safe_audio_dropout_ms()
        detect_glitch = bool(self.audio_detect_glitch_var.get())
        worker_mode = self._get_safe_audio_worker_mode()
        recursive = bool(self.audio_recursive_var.get())

        try:
            checker = self._create_checker(max_scan_minutes=None, use_gpu=False)
        except Exception as e:
            messagebox.showerror("错误", f"初始化音频检测器失败:\n{e}")
            return

        self.audio_checker = checker
        self.audio_stop_event.clear()
        self.is_audio_scanning = True

        with self._audio_lock:
            self.audio_results = []
            self.audio_total_files = 0
            self.audio_scanned_files = 0
            self.audio_total_size = 0
            self.audio_scanned_size = 0
            self.audio_file_sizes = {}
            self._audio_active_progress = {}
            self._audio_phase_text = "正在扫描音频目录…"

        for item in self.audio_result_tree.get_children():
            self.audio_result_tree.delete(item)
        self._audio_result_tree_items.clear()

        self.audio_scan_start_time = time.time()
        self._set_audio_scan_button_state(scanning=True, enabled=True)
        self.audio_browse_button.config(state='disabled')
        self.audio_browse_file_button.config(state='disabled')
        self.audio_export_button.config(state='disabled')
        self.audio_export_log_button.config(state='normal')
        self.audio_status_label.config(text="正在扫描音频目录…")
        self.audio_progress_info_label.config(text="0.0%")
        self.audio_progress_bar.configure(mode='indeterminate')
        self.audio_progress_bar.start(12)
        self.audio_file_count_label.config(text="文件: 0/0")
        self.audio_size_label.config(text="大小: 0 MB / 0 MB")
        self.audio_speed_label.config(text="速度: 计算中…")
        self.audio_passed_label.config(text="通过: 0")
        self.audio_failed_label.config(text="问题: 0")
        self.audio_time_label.config(text="已用: 0秒")

        self._log_audio(
            f"开始音频全片扫描: {path} (掉零阈值={min_dropout_ms}ms, 爆音检测={'开' if detect_glitch else '关'}, 并发={worker_mode})"
        )

        self.audio_scan_thread = threading.Thread(
            target=self._audio_scan_worker,
            args=(path, recursive, checker, min_dropout_ms, detect_glitch, worker_mode),
            daemon=True,
        )
        self.audio_scan_thread.start()
        self.root.after(250, self._schedule_audio_progress_tick)

    def _stop_audio_scan(self):
        if self.is_audio_scanning:
            self.audio_stop_event.set()
            if self.audio_checker is not None:
                try:
                    self.audio_checker.stop()
                except Exception:
                    pass
            self.audio_status_label.config(text="正在停止音频扫描…")
            self._log_audio("用户请求停止音频扫描")

    def _schedule_audio_progress_tick(self):
        if not self.is_audio_scanning or self._closing:
            return
        with self._audio_lock:
            scanned_size = self.audio_scanned_size
            total_size = self.audio_total_size
            scanned_files = self.audio_scanned_files
            total_files = self.audio_total_files
            active_items = list(self._audio_active_progress.values())
            phase_text = self._audio_phase_text

        elapsed = max(0.001, time.time() - self.audio_scan_start_time) if self.audio_scan_start_time > 0 else 0.001
        in_flight_size = sum(
            float(item.get('size', 0)) * (float(item.get('percent', 0.0)) / 100.0)
            for item in active_items
        )
        display_size = min(float(total_size), float(scanned_size) + in_flight_size) if total_size > 0 else float(scanned_size)

        if total_size > 0:
            progress_percent = min(99.9, (display_size / total_size) * 100.0)
        elif total_files > 0:
            frac_files = scanned_files + sum(float(item.get('percent', 0.0)) / 100.0 for item in active_items)
            progress_percent = min(99.9, (frac_files / total_files) * 100.0)
        else:
            progress_percent = 0.0

        # 简洁状态栏（不堆砌文件名）
        if active_items:
            if len(active_items) == 1:
                it = active_items[0]
                stage = it.get('stage', 'scan')
                pct = float(it.get('percent', 0.0))
                spd = float(it.get('speed_x', 0.0))
                cur_sec = float(it.get('current_seconds', 0.0))
                tot_sec = float(it.get('total_seconds', 0.0))
                idx_num = min(total_files, scanned_files + 1) if total_files > 0 else 1
                if stage == 'probe':
                    status_line = f"正在扫描 {idx_num}/{total_files} | 读取音频头信息…"
                else:
                    tc_part = f" {self._short_tc(cur_sec)}/{self._short_tc(tot_sec)}" if tot_sec > 0 else ""
                    spd_part = f" | {spd:.1f}x" if spd > 0 else ""
                    status_line = f"正在扫描 {idx_num}/{total_files} |{tc_part} ({pct:.0f}%){spd_part}"
            else:
                avg_pct = sum(float(it.get('percent', 0.0)) for it in active_items) / len(active_items)
                status_line = f"并发扫描 {len(active_items)} 路音频中 | 已完成 {scanned_files}/{total_files} (在扫平均 {avg_pct:.0f}%)"
        else:
            status_line = phase_text

        total_speed_x = sum(float(it.get('speed_x', 0.0)) for it in active_items if float(it.get('speed_x', 0.0)) > 0)
        mb_per_sec = (display_size / (1024.0 * 1024.0)) / elapsed if elapsed >= 0.4 else 0.0
        speed_parts = []
        if total_speed_x > 0:
            speed_parts.append(f"{total_speed_x:.1f}x")
        if mb_per_sec >= 0.1:
            speed_parts.append(f"{mb_per_sec:.1f} MB/s")
        speed_text = f"速度: {' / '.join(speed_parts)}" if speed_parts else "速度: 计算中…"

        elapsed_str = self._format_duration(elapsed)
        if progress_percent >= 1.5 and elapsed >= 1.0:
            eta_seconds = elapsed * (100.0 - progress_percent) / progress_percent
            time_text = f"已用: {elapsed_str}  |  预计剩余: {self._format_duration(eta_seconds)}"
        else:
            time_text = f"已用: {elapsed_str}"

        if total_files > 0:
            if self.audio_progress_bar.cget('mode') != 'determinate':
                self.audio_progress_bar.stop()
                self.audio_progress_bar.configure(mode='determinate')
            self.audio_progress_bar['value'] = progress_percent
        self.audio_status_label.config(text=status_line)
        self.audio_progress_info_label.config(text=f"{progress_percent:.1f}%")
        self.audio_file_count_label.config(text=f"文件: {scanned_files}/{total_files}")
        self.audio_size_label.config(text=f"大小: {self._format_size(int(display_size))} / {self._format_size(total_size)}")
        self.audio_speed_label.config(text=speed_text)
        self.audio_time_label.config(text=time_text)
        self.root.after(250, self._schedule_audio_progress_tick)

    def _check_single_audio_file(
        self,
        checker: MediaChecker,
        file_path: str,
        min_dropout_ms: int,
        detect_glitch: bool,
    ) -> Optional[Dict[str, Any]]:
        if self.audio_stop_event.is_set():
            return None
        file_name = Path(file_path).name
        file_size = self.audio_file_sizes.get(file_path, 0)
        with self._audio_lock:
            self._audio_active_progress[file_path] = {
                'name': file_name,
                'size': file_size,
                'stage': 'probe',
                'percent': 0.0,
                'current_seconds': 0.0,
                'total_seconds': 0.0,
                'speed_x': 0.0,
            }

        def _on_progress(info: Dict[str, Any]) -> None:
            with self._audio_lock:
                entry = self._audio_active_progress.get(file_path)
                if entry is not None:
                    entry.update({
                        'stage': info.get('stage', 'scan'),
                        'percent': float(info.get('percent', 0.0)),
                        'current_seconds': float(info.get('current_seconds', 0.0)),
                        'total_seconds': float(info.get('total_seconds', 0.0)),
                        'speed_x': float(info.get('speed_x', 0.0)),
                    })

        try:
            self._log_audio(f"开始检测: {file_name} ({self._format_size(file_size)})")
            result = checker.check_audio(
                file_path,
                self.audio_stop_event,
                min_dropout_ms=min_dropout_ms,
                detect_glitch=detect_glitch,
                progress_callback=_on_progress,
            )
            if result.get('cancelled') or self.audio_stop_event.is_set():
                return None
            if result.get('passed'):
                self._log_audio(f"✓ 通过: {file_name}")
            else:
                summary = '; '.join(result.get('issues', []))
                self._log_audio(f"✗ 问题: {file_name} | {summary}", "WARN")
            return result
        except Exception as e:
            self._log_audio(f"检测异常: {file_name} - {e}", "ERROR")
            return {
                'file': file_path,
                'type': 'audio',
                'timestamp': datetime.now().isoformat(),
                'issues': [f'音频检测失败: {e}'],
                'details': {'diagnostics': {'file_snapshot': self._collect_file_state(file_path) or {}}},
                'passed': False,
                'cancelled': False,
            }
        finally:
            with self._audio_lock:
                self._audio_active_progress.pop(file_path, None)

    def _audio_scan_worker(
        self,
        path: str,
        recursive: bool,
        checker: MediaChecker,
        min_dropout_ms: int,
        detect_glitch: bool,
        worker_mode: str,
    ):
        try:
            files = collect_audio_files(path, recursive=recursive, stop_event=self.audio_stop_event, wav_only=True)
            if self.audio_stop_event.is_set():
                self._enqueue_ui(self._reset_audio_ui)
                return
            if not files:
                self._log_audio("未找到 WAV/BWF 录音文件", "WARN")
                self._enqueue_ui(lambda: messagebox.showinfo("提示", "未在目标路径中找到 WAV/BWF 音频文件"))
                self._enqueue_ui(self._reset_audio_ui)
                return

            file_sizes: Dict[str, int] = {}
            total_size = 0
            for fp in files:
                try:
                    sz = Path(fp).stat().st_size
                except OSError:
                    sz = 0
                file_sizes[fp] = sz
                total_size += sz

            with self._audio_lock:
                self.audio_total_files = len(files)
                self.audio_total_size = total_size
                self.audio_file_sizes = file_sizes
                self._audio_phase_text = "准备音频扫描…"

            workers_count = self._recommend_worker_count_from_sizes(list(file_sizes.values()), worker_mode=worker_mode)
            checker.ffmpeg_threads = compute_ffmpeg_threads(workers_count)
            self._log_audio(
                f"共发现 {len(files)} 个音频文件，总大小 {self._format_size(total_size)}，并发={workers_count}"
            )

            executor = ThreadPoolExecutor(max_workers=workers_count)
            try:
                future_map = {
                    executor.submit(
                        self._check_single_audio_file, checker, fp, min_dropout_ms, detect_glitch
                    ): fp
                    for fp in files
                }
                for future in as_completed(future_map):
                    fp = future_map[future]
                    if self.audio_stop_event.is_set():
                        break
                    try:
                        result = future.result()
                    except Exception as e:
                        result = {
                            'file': fp,
                            'type': 'audio',
                            'timestamp': datetime.now().isoformat(),
                            'issues': [f'音频检测失败: {e}'],
                            'details': {},
                            'passed': False,
                            'cancelled': False,
                        }
                    if result is None:
                        continue
                    with self._audio_lock:
                        self.audio_results.append(result)
                        self.audio_scanned_files += 1
                        self.audio_scanned_size += file_sizes.get(fp, 0)
                    self._enqueue_ui(lambda r=result: self._update_audio_result(r))
            finally:
                executor.shutdown(wait=not self.audio_stop_event.is_set(), cancel_futures=self.audio_stop_event.is_set())

            if not self.audio_stop_event.is_set():
                self._enqueue_ui(self._audio_scan_complete)
            else:
                self._enqueue_ui(self._reset_audio_ui)
        except Exception as e:
            log_crash(f"_audio_scan_worker 异常: {e}", exc_info=True)
            self._log_audio(f"音频扫描线程异常: {e}", "CRITICAL")
            err_msg = str(e)
            self._enqueue_ui(lambda msg=err_msg: messagebox.showerror("错误", f"音频扫描出错:\n{msg}"))
            self._enqueue_ui(self._reset_audio_ui)

    def _update_audio_result(self, result: Dict[str, Any]):
        self._append_audio_result_row(result)
        with self._audio_lock:
            passed_count = sum(1 for r in self.audio_results if r.get('passed'))
            failed_count = sum(1 for r in self.audio_results if not r.get('passed') and not r.get('cancelled'))
        self.audio_passed_label.config(text=f"通过: {passed_count}")
        self.audio_failed_label.config(text=f"问题: {failed_count}")

    def _audio_scan_complete(self):
        self.is_audio_scanning = False
        self.audio_progress_bar.stop()
        self.audio_progress_bar.configure(mode='determinate')
        self.audio_progress_bar['value'] = 100.0
        self.audio_progress_info_label.config(text="100.0%")
        self._set_audio_scan_button_state(scanning=False, enabled=True)
        self.audio_browse_button.config(state='normal')
        self.audio_browse_file_button.config(state='normal')

        with self._audio_lock:
            total = len(self.audio_results)
            passed = sum(1 for r in self.audio_results if r.get('passed'))
            failed = sum(1 for r in self.audio_results if not r.get('passed') and not r.get('cancelled'))
            total_sz = self.audio_total_size

        elapsed = max(0.001, time.time() - self.audio_scan_start_time) if self.audio_scan_start_time > 0 else 0.001
        time_str = self._format_duration(elapsed)
        avg_mb_s = (total_sz / (1024.0 * 1024.0)) / elapsed if total_sz > 0 else 0.0

        self.audio_status_label.config(text=f"音频扫描完成 | 共 {total} 个，通过 {passed}，问题 {failed}")
        self.audio_file_count_label.config(text=f"文件: {total}/{total}")
        self.audio_size_label.config(text=f"大小: {self._format_size(total_sz)} / {self._format_size(total_sz)}")
        self.audio_speed_label.config(text=f"平均速度: {avg_mb_s:.1f} MB/s")
        self.audio_passed_label.config(text=f"通过: {passed}")
        self.audio_failed_label.config(text=f"问题: {failed}")
        self.audio_time_label.config(text=f"总用时: {time_str}")
        self.audio_export_button.config(state='normal' if total > 0 else 'disabled')
        self._log_audio(f"音频扫描完成: 总计 {total} 个，通过 {passed}，问题 {failed}，总用时 {time_str}")

    def _reset_audio_ui(self):
        self.is_audio_scanning = False
        self.audio_progress_bar.stop()
        self.audio_progress_bar.configure(mode='determinate')
        self._set_audio_scan_button_state(scanning=False, enabled=True)
        self.audio_browse_button.config(state='normal')
        self.audio_browse_file_button.config(state='normal')
        with self._audio_lock:
            result_count = len(self.audio_results)
        self.audio_export_button.config(state='normal' if result_count > 0 else 'disabled')
        if self.audio_stop_event.is_set():
            elapsed = max(0.001, time.time() - self.audio_scan_start_time) if self.audio_scan_start_time > 0 else 0.001
            time_str = self._format_duration(elapsed)
            self.audio_status_label.config(text=f"已停止音频扫描（已完成 {result_count} 个）")
            self.audio_time_label.config(text=f"总用时: {time_str}")
            self._log_audio(f"用户中断音频扫描，已处理 {result_count} 个文件，总用时: {time_str}")

    def _export_audio_report(self):
        with self._audio_lock:
            results_snapshot = list(self.audio_results)
        if not results_snapshot:
            messagebox.showwarning("警告", "没有音频扫描结果")
            return
        file_path = filedialog.asksaveasfilename(
            title="保存音频检测报告",
            defaultextension=".txt",
            filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")],
        )
        if not file_path:
            return
        try:
            extra_lines = [
                f"扫描路径: {self.audio_scan_path.get()}",
                f"数字零中断阈值: {self._get_safe_audio_dropout_ms()} ms",
                f"数字爆音/坏块检测: {'开启' if self.audio_detect_glitch_var.get() else '关闭'}",
            ]
            self._write_text_report(file_path, "录音 WAV 音频质量检测报告", results_snapshot, extra_lines)
            self._log_audio(f"报告已导出: {file_path}")
            messagebox.showinfo("成功", f"音频报告已保存至:\n{file_path}")
        except Exception as e:
            messagebox.showerror("错误", f"导出失败: {e}")

    def _show_audio_detail(self, event=None):
        result = self._get_tree_result(self.audio_result_tree, self._audio_result_tree_items)
        if result:
            self._show_detail_dialog(result)


def main():
    """主函数"""
    enable_fault_handler()

    if platform.system() == 'Darwin' and tk.TkVersion < 8.6:
        sys.stderr.write(
            f"错误: 当前 Python 使用的是 macOS 过时的 Tk {tk.TkVersion}，直接启动会导致崩溃。\n"
            "请使用带 Tk 8.6+ / Tk 9.0 的 Python 3，或运行 ./start.sh 启动。\n"
        )
        sys.exit(1)

    root = tk.Tk()
    MediaCheckerGUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()
