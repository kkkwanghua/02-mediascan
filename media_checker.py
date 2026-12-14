#!/usr/bin/env python3
"""
媒体素材质量检测工具
支持检测:
- 视频文件: 坏帧、花帧、撕裂帧/过度交错

使用 FFmpeg 进行高效处理，支持可配置单条扫描时长（1-90 分钟或全片）
"""

from __future__ import annotations

import array
import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import faulthandler
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import threading
import time
import traceback
from typing import Any, Dict, List, Optional, Set, Tuple

APP_NAME = "MediaScan"
VIDEO_EXTENSIONS = frozenset({
    '.mp4', '.mov', '.avi', '.mkv', '.mxf', '.wmv', '.flv', '.webm', '.m4v'
})
WAV_AUDIO_EXTENSIONS = frozenset({'.wav', '.bwf'})
AUDIO_EXTENSIONS = frozenset({
    '.wav', '.bwf', '.aif', '.aiff', '.flac', '.mp3', '.m4a', '.aac'
})
IGNORED_DIR_NAMES = frozenset({
    '@eaDir', '#recycle', '$RECYCLE.BIN', 'System Volume Information', '__MACOSX'
})

MIN_SCAN_MINUTES = 1
MAX_SCAN_MINUTES = 90
DEFAULT_SCAN_MINUTES = 5
DEFAULT_AUDIO_DROPOUT_MS = 20

_UNSET = object()
_FAULT_FH = None
_CRASH_LOG_LOCK = threading.Lock()
_CRASH_LOG_MAX_BYTES = 5 * 1024 * 1024  # 5 MB


def _ensure_writable_dir(path: Path, fallback_name: str) -> Path:
    try:
        path.mkdir(parents=True, exist_ok=True)
        return path
    except Exception:
        fallback = Path("/tmp") / "mediascan_runtime" / fallback_name
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def get_app_data_dir() -> Path:
    """获取可写的应用数据目录（配置、历史记录、复核记录）"""
    system = platform.system()
    if system == 'Darwin':
        base = Path.home() / "Library" / "Application Support" / APP_NAME
    elif system == 'Windows':
        local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home())
        base = Path(local_app_data) / APP_NAME
    else:
        xdg_data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        base = Path(xdg_data) / "mediascan"
    return _ensure_writable_dir(base, "data")


def get_cache_dir() -> Path:
    """获取可写的缓存目录"""
    system = platform.system()
    if system == 'Darwin':
        base = Path.home() / "Library" / "Caches" / APP_NAME
    elif system == 'Windows':
        base = get_app_data_dir() / "Cache"
    else:
        xdg_cache = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
        base = Path(xdg_cache) / "mediascan"
    return _ensure_writable_dir(base, "cache")


def get_ffmpeg_cache_dir() -> Path:
    """获取可写的离线 FFmpeg 解压缓存目录"""
    return _ensure_writable_dir(get_cache_dir() / "ffmpeg", "ffmpeg")


def get_player_cache_dir() -> Path:
    """获取可写的离线播放器（IINA）解压缓存目录"""
    return _ensure_writable_dir(get_cache_dir() / "player", "player")


def get_log_dir() -> Path:
    """获取可写的日志目录"""
    system = platform.system()
    if system == 'Darwin':
        base = Path.home() / "Library" / "Logs" / APP_NAME
    else:
        base = get_app_data_dir() / "logs"
    return _ensure_writable_dir(base, "logs")


def get_crash_log_file() -> Path:
    return get_log_dir() / "crash_log.txt"


# 保留模块级常量名以兼容旧引用
CRASH_LOG_FILE = get_crash_log_file()


def enable_fault_handler() -> Optional[Path]:
    """启用 faulthandler 并全局持有文件句柄，防止被 GC 关闭"""
    global _FAULT_FH
    try:
        log_path = get_crash_log_file()
        if _FAULT_FH is None or _FAULT_FH.closed:
            _FAULT_FH = open(log_path, 'a', encoding='utf-8')
        faulthandler.enable(file=_FAULT_FH, all_threads=True)
        return log_path
    except Exception:
        return None


def log_crash(message: str, exc_info=None):
    """记录崩溃信息到可写日志目录，并自动轮转超过 5MB 的日志"""
    try:
        log_path = get_crash_log_file()
        timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]
        with _CRASH_LOG_LOCK:
            if log_path.exists() and log_path.stat().st_size >= _CRASH_LOG_MAX_BYTES:
                rotated = log_path.with_suffix(".txt.1")
                try:
                    if rotated.exists():
                        rotated.unlink()
                    log_path.replace(rotated)
                except Exception:
                    pass
            with open(log_path, 'a', encoding='utf-8') as f:
                f.write(f"\n{'='*80}\n")
                f.write(f"[{timestamp}] CRASH: {message}\n")
                if exc_info:
                    f.write(traceback.format_exc())
                f.write(f"{'='*80}\n")
    except Exception:
        pass


def normalize_max_scan_minutes(value: Optional[int]) -> Optional[int]:
    """
    规范化单条视频最大扫描时长（分钟）：
    - None 或 <= 0 表示全片扫描（不截断）
    - 其余值钳位在 [MIN_SCAN_MINUTES, MAX_SCAN_MINUTES] (1-90 分钟)
    """
    if value is None:
        return None
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        return DEFAULT_SCAN_MINUTES
    if minutes <= 0:
        return None
    return max(MIN_SCAN_MINUTES, min(MAX_SCAN_MINUTES, minutes))


def format_scan_window_label(max_scan_minutes: Optional[int]) -> str:
    minutes = normalize_max_scan_minutes(max_scan_minutes)
    if minutes is None:
        return "全片扫描（不限时长）"
    return f"前 {minutes} 分钟 ({minutes * 60} 秒)"


def _ensure_executable(path: Path) -> None:
    if os.name != 'nt' and path.exists() and not os.access(path, os.X_OK):
        try:
            os.chmod(path, 0o755)
        except Exception:
            pass


def find_media_binary(name: str) -> str:
    """
    统一查找 ffmpeg / ffprobe 可执行文件：
    1. 打包资源目录 (.ffmpeg/)
    2. 脚本所在目录 (.ffmpeg/)
    3. 用户缓存目录 (~/Library/Caches/MediaScan/ffmpeg/)
    4. 系统 PATH (shutil.which)
    5. macOS 常见 Homebrew/系统路径
    """
    exe_names = [f"{name}.exe", name] if os.name == 'nt' else [name]
    search_dirs: List[Path] = []

    if getattr(sys, 'frozen', False):
        meipass = getattr(sys, '_MEIPASS', None)
        if meipass:
            search_dirs.append(Path(meipass) / ".ffmpeg")
        search_dirs.append(Path(sys.executable).resolve().parent / ".ffmpeg")

    search_dirs.append(Path(__file__).resolve().parent / ".ffmpeg")
    search_dirs.append(get_ffmpeg_cache_dir())

    for directory in search_dirs:
        for exe_name in exe_names:
            candidate = directory / exe_name
            if candidate.is_file():
                _ensure_executable(candidate)
                return str(candidate)

    for exe_name in exe_names:
        found = shutil.which(exe_name)
        if found:
            return found

    if platform.system() == 'Darwin':
        for extra_dir in (Path("/opt/homebrew/bin"), Path("/usr/local/bin"), Path("/usr/bin")):
            candidate = extra_dir / name
            if candidate.is_file():
                return str(candidate)

    return name


def find_ffmpeg() -> str:
    return find_media_binary("ffmpeg")


def find_ffprobe() -> str:
    return find_media_binary("ffprobe")


def _safe_float(value: Any, default: float = 0.0) -> float:
    if value is None:
        return default
    text = str(value).strip()
    if not text or text.upper() == 'N/A':
        return default
    try:
        return float(text)
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    if value is None:
        return default
    text = str(value).strip()
    if not text or text.upper() == 'N/A':
        return default
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return default


def _safe_fps(value: Any, default: float = 0.0) -> float:
    if value is None:
        return default
    text = str(value).strip()
    if not text or text.upper() == 'N/A':
        return default
    try:
        if '/' in text:
            num_s, den_s = text.split('/', 1)
            den = float(den_s)
            return float(num_s) / den if den != 0 else default
        return float(text)
    except (TypeError, ValueError):
        return default


def format_timecode(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}"


def parse_timecode_to_seconds(tc: str) -> Optional[float]:
    """将 HH:MM:SS.xxx 或 MM:SS.xxx 解析为秒数"""
    if not tc:
        return None
    text = str(tc).strip()
    parts = text.split(':')
    try:
        if len(parts) == 3:
            return int(parts[0]) * 3600.0 + int(parts[1]) * 60.0 + float(parts[2])
        if len(parts) == 2:
            return int(parts[0]) * 60.0 + float(parts[1])
        return float(text)
    except (TypeError, ValueError):
        return None


def extract_result_timecodes(result: Dict[str, Any]) -> List[Tuple[str, float, str]]:
    """
    从检测结果中提取按时间排序的异常时间点列表：[(label, seconds, timecode_str), ...]。
    用于播放器按异常时间点前 2 秒精准跳转与详情弹窗逐点定位。
    """
    details = result.get('details') or {}
    raw: List[Tuple[float, str, str]] = []
    seen: Set[Tuple[int, str]] = set()

    def _add(label: str, sec_val: Optional[float], tc_str: str) -> None:
        sec = sec_val if sec_val is not None else parse_timecode_to_seconds(tc_str)
        if sec is None:
            return
        sec = max(0.0, float(sec))
        key = (int(round(sec * 10)), label)
        if key in seen:
            return
        seen.add(key)
        raw.append((sec, label, tc_str or format_timecode(sec)))

    # 音频中断与爆音
    audio_info = details.get('audio_analysis') or {}
    for d in audio_info.get('dropouts') or []:
        ch_label = MediaChecker._format_channel_list(d.get('channels') or [])
        prefix = "多轨同步中断" if d.get('multi_track_sync') else "数字零中断"
        _add(f"{prefix}({ch_label}, {d.get('duration', 0):.3f}s)", d.get('start'), d.get('start_tc', ''))
    for g in audio_info.get('glitches') or []:
        _add(f"数字爆音/坏块(第{g.get('channel', '?')}轨)", g.get('start'), g.get('start_tc', ''))

    # 视频坏帧 / 花帧 / 撕裂帧
    for tc in (details.get('corrupted_frames') or {}).get('timecodes') or []:
        _add("坏帧/解码错误", None, tc)
    for tc in (details.get('glitch_frames') or {}).get('timecodes') or []:
        _add("短促黑场异常", None, tc)
    for tc in (details.get('tearing_frames') or {}).get('timecodes') or []:
        _add("撕裂帧", None, tc)

    # 截断/提前中断
    trunc = details.get('truncation_check') or {}
    if trunc.get('early_eof'):
        dec_sec = float(trunc.get('decoded_seconds') or 0.0)
        _add("疑似截断/中断位置", dec_sec, format_timecode(dec_sec))

    raw.sort(key=lambda item: item[0])
    return [(label, sec, tc_str) for sec, label, tc_str in raw]


def recommend_worker_count(size_values: List[int], cpu_count: Optional[int] = None) -> int:
    """根据最大单文件体积与 CPU 核心数智能推荐并发数（避免大文件 I/O 争用，同时充分释放多核性能）"""
    cores = max(1, int(cpu_count or os.cpu_count() or 4))
    max_size = max(size_values) if size_values else 0
    gb = max_size / (1024 ** 3) if max_size else 0.0
    if gb >= 300:
        return 1
    if gb >= 100:
        return 2
    if gb >= 40:
        return min(4, max(2, cores // 4))
    return min(8, max(4, cores // 2))


def compute_ffmpeg_threads(active_workers: int, cpu_count: Optional[int] = None) -> int:
    """计算单个 FFmpeg 子进程的 -threads 预算，避免多并发时线程过度竞争导致掉速"""
    cores = max(1, int(cpu_count or os.cpu_count() or 4))
    usable = max(2, cores - 2) if cores >= 6 else cores
    workers = max(1, int(active_workers))
    if workers <= 1:
        return min(8, usable)
    return max(2, min(8, usable // workers))


def collect_video_files(
    target_path: str,
    recursive: bool = True,
    stop_event: Optional[threading.Event] = None
) -> List[str]:
    """
    收集目标路径中的视频文件（支持单文件或目录）：
    - 剪枝隐藏目录 (.*) 与 NAS 系统目录 (@eaDir, #recycle, $RECYCLE.BIN 等)
    - 忽略隐藏文件与 AppleDouble 文件 (._*)
    - 支持在遍历过程中响应 stop_event 中断
    """
    path = Path(target_path)
    if not path.exists():
        return []

    if path.is_file():
        if path.name.startswith('.'):
            return []
        if path.suffix.lower() in VIDEO_EXTENSIONS:
            return [str(path)]
        return []

    files: List[str] = []
    for root, dirnames, filenames in os.walk(str(path)):
        if stop_event and stop_event.is_set():
            break

        if recursive:
            dirnames[:] = sorted(
                d for d in dirnames
                if not d.startswith('.') and d not in IGNORED_DIR_NAMES
            )
        else:
            dirnames[:] = []

        for filename in sorted(filenames):
            if stop_event and stop_event.is_set():
                break
            if filename.startswith('.'):
                continue
            ext = os.path.splitext(filename)[1].lower()
            if ext in VIDEO_EXTENSIONS:
                files.append(os.path.join(root, filename))

    return files


def collect_audio_files(
    target_path: str,
    recursive: bool = True,
    stop_event: Optional[threading.Event] = None,
    wav_only: bool = True,
) -> List[str]:
    """
    收集目标路径中的音频文件（默认扫描录音系统 .wav / .bwf，单文件模式兼容常见音频格式）：
    - 剪枝隐藏目录 (.*) 与 NAS 系统目录
    - 忽略隐藏文件与 AppleDouble 文件 (._*)
    - 支持在遍历过程中响应 stop_event 中断
    """
    path = Path(target_path)
    if not path.exists():
        return []

    exts = WAV_AUDIO_EXTENSIONS if wav_only else AUDIO_EXTENSIONS

    if path.is_file():
        if path.name.startswith('.'):
            return []
        if path.suffix.lower() in AUDIO_EXTENSIONS:
            return [str(path)]
        return []

    files: List[str] = []
    for root, dirnames, filenames in os.walk(str(path)):
        if stop_event and stop_event.is_set():
            break

        if recursive:
            dirnames[:] = sorted(
                d for d in dirnames
                if not d.startswith('.') and d not in IGNORED_DIR_NAMES
            )
        else:
            dirnames[:] = []

        for filename in sorted(filenames):
            if stop_event and stop_event.is_set():
                break
            if filename.startswith('.'):
                continue
            ext = os.path.splitext(filename)[1].lower()
            if ext in exts:
                files.append(os.path.join(root, filename))

    return files


def inspect_wav_header(file_path: str) -> Dict[str, Any]:
    """
    纯标准库解析 RIFF / RF64 / BW64 WAV 容器结构，检测尾部截断、未正常封包与头部损坏。
    支持 4GB 以上的多轨 Poly WAV（Sound Devices / Zoom 等专业录音机）。
    """
    info: Dict[str, Any] = {
        'is_wav': False,
        'valid': True,
        'container': None,
        'file_size': 0,
        'audio_format': None,
        'channels': None,
        'sample_rate': None,
        'bits_per_sample': None,
        'block_align': None,
        'data_offset': None,
        'declared_data_bytes': None,
        'actual_data_bytes': None,
        'missing_bytes': 0,
        'missing_seconds': 0.0,
        'issues': [],
    }
    try:
        path = Path(file_path)
        file_size = path.stat().st_size
        info['file_size'] = file_size
        if file_size < 44:
            info['is_wav'] = True
            info['valid'] = False
            info['issues'].append(f"WAV 文件过小或为空 ({file_size} 字节)")
            return info

        with open(path, 'rb') as f:
            head = f.read(12)
            if len(head) < 12:
                info['is_wav'] = True
                info['valid'] = False
                info['issues'].append("WAV 文件头不完整")
                return info

            riff_id, riff_size, wave_id = struct.unpack('<4sI4s', head)
            if riff_id not in (b'RIFF', b'RF64', b'BW64') or wave_id != b'WAVE':
                if path.suffix.lower() in WAV_AUDIO_EXTENSIONS:
                    info['is_wav'] = True
                    info['valid'] = False
                    info['issues'].append("非有效 WAV/RF64 文件头（疑似损坏或非音频文件）")
                return info

            info['is_wav'] = True
            info['container'] = riff_id.decode('ascii', errors='replace')
            ds64_data_size: Optional[int] = None
            ds64_riff_size: Optional[int] = None

            pos = 12
            max_chunks = 256
            chunks_seen = 0
            while pos + 8 <= file_size and chunks_seen < max_chunks:
                chunks_seen += 1
                f.seek(pos)
                ch_hdr = f.read(8)
                if len(ch_hdr) < 8:
                    break
                chunk_id, chunk_size = struct.unpack('<4sI', ch_hdr)
                payload_start = pos + 8

                if chunk_id == b'ds64' and chunk_size >= 28:
                    ds64_raw = f.read(28)
                    if len(ds64_raw) >= 28:
                        ds64_riff_size, ds64_data_size, _sample_count, _table_len = struct.unpack('<QQQI', ds64_raw)
                elif chunk_id == b'fmt ' and chunk_size >= 16:
                    fmt_raw = f.read(16)
                    if len(fmt_raw) >= 16:
                        audio_fmt, channels, sample_rate, _byte_rate, block_align, bits = struct.unpack('<HHIIHH', fmt_raw)
                        info['audio_format'] = audio_fmt
                        info['channels'] = channels
                        info['sample_rate'] = sample_rate
                        info['block_align'] = block_align
                        info['bits_per_sample'] = bits
                elif chunk_id == b'data':
                    declared_data = ds64_data_size if (chunk_size == 0xFFFFFFFF and ds64_data_size is not None) else chunk_size
                    info['data_offset'] = payload_start
                    info['declared_data_bytes'] = int(declared_data)
                    actual_available = max(0, file_size - payload_start)
                    info['actual_data_bytes'] = actual_available

                    if declared_data == 0:
                        info['valid'] = False
                        info['issues'].append("WAV 数据区块大小为 0（疑似录音机异常断电未正常封包）")
                    else:
                        block_align = int(info['block_align'] or 1)
                        missing = int(declared_data) - actual_available
                        # 忽略 <= 1KB 或 <= 1 帧对齐填充误差，仅对真实尾部截断报错
                        if missing > max(1024, block_align * 4):
                            info['valid'] = False
                            info['missing_bytes'] = missing
                            byte_rate = (info['sample_rate'] or 0) * block_align
                            missing_sec = (missing / byte_rate) if byte_rate > 0 else 0.0
                            info['missing_seconds'] = round(missing_sec, 3)
                            if missing_sec >= 0.01:
                                info['issues'].append(
                                    f"WAV 文件尾部截断: 缺失约 {missing_sec:.2f} 秒数据 ({missing:,} 字节)"
                                )
                            else:
                                info['issues'].append(
                                    f"WAV 文件尾部截断: 缺失 {missing:,} 字节音频数据"
                                )
                    break

                # 计算下一个 chunk 位置（含 2 字节偶对齐）
                effective_size = chunk_size
                if chunk_id == b'data' and chunk_size == 0xFFFFFFFF and ds64_data_size is not None:
                    effective_size = ds64_data_size
                next_pos = payload_start + effective_size + (effective_size & 1)
                if next_pos <= pos:
                    break
                pos = next_pos

            if info['data_offset'] is None:
                info['valid'] = False
                info['issues'].append("WAV 缺少 data 音频数据区块（文件头损坏或未完成写入）")
            elif info['channels'] is None or info['sample_rate'] is None:
                info['valid'] = False
                info['issues'].append("WAV 缺少 fmt 格式描述区块")
            elif riff_id == b'RIFF' and riff_size != 0xFFFFFFFF:
                expected_riff_total = riff_size + 8
                # 仅在未已报 data 截断时补充检查 RIFF 总体截断
                if info['valid'] and expected_riff_total - file_size > 4096:
                    # 排除 data 完整但文件超过 4GB 导致 32-bit RIFF size 回绕的情况
                    if file_size < (1 << 32):
                        missing = expected_riff_total - file_size
                        info['valid'] = False
                        info['missing_bytes'] = missing
                        info['issues'].append(f"RIFF 容器声明长度大于实际文件，疑似尾部缺失 {missing:,} 字节")

    except OSError as e:
        info['valid'] = False
        info['issues'].append(f"无法读取 WAV 文件: {e}")
    except Exception as e:
        info['valid'] = False
        info['issues'].append(f"WAV 文件头解析异常: {e}")

    return info


class AudioPCMAnalyzer:
    """
    面向专业多轨录音 WAV/BWF 的纯标准库流式 PCM 分析器：
    - 输入为 FFmpeg 解码输出的 s32le 无损 PCM 字节流（完整保留 16/24/32-bit 精度，不丢失极低底噪）
    - 自动识别并排除全程全零的“未启用空轨”（防误报）
    - 精准捕获：
      1) 全轨全零空文件（所有音轨从头到尾全为 0）
      2) 中途绝对数字零中断（有信号/底噪的音轨中途突然掉成连续绝对 0，支持多轨同步汇总）
      3) 尾部突然掉死为持续绝对 0（>= 500ms）
      4) 可选：极端满幅阶跃数字坏块/爆音（仅抓物理麦克风不可能产生的连续满幅跳变）
    """

    _GLITCH_PEAK_THRESHOLD = 1_500_000_000   # ~70% full-scale in s32le
    _GLITCH_JUMP_THRESHOLD = 3_000_000_000   # ~140% full-scale adjacent sample jump
    _GLITCH_MIN_JUMPS_PER_WIN = 8

    def __init__(
        self,
        sample_rate: int,
        channels: int,
        min_dropout_ms: int = DEFAULT_AUDIO_DROPOUT_MS,
        detect_glitch: bool = True,
        max_events: int = 200,
    ):
        self.sample_rate = max(1, int(sample_rate))
        self.channels = max(1, int(channels))
        self.min_dropout_ms = max(5, int(min_dropout_ms))
        self.detect_glitch = bool(detect_glitch)
        self.max_events = max(10, int(max_events))

        win_sec = 0.002 if self.min_dropout_ms < 10 else 0.005
        self.win_frames = max(32, int(round(self.sample_rate * win_sec)))
        self.win_bytes_per_ch = self.win_frames * 4
        self._zero_win_bytes = b'\x00' * self.win_bytes_per_ch
        self.min_dropout_frames = max(self.win_frames, int(round(self.sample_rate * (self.min_dropout_ms / 1000.0))))
        self.tail_zero_frames = max(self.min_dropout_frames, int(round(self.sample_rate * 0.5)))

        self.total_frames: int = 0
        self.channel_has_signal: List[bool] = [False] * self.channels
        self.channel_first_signal: List[Optional[int]] = [None] * self.channels
        self.channel_last_signal: List[Optional[int]] = [None] * self.channels

        self._zero_run_start: List[Optional[int]] = [None] * self.channels
        self._raw_zero_runs: List[List[Tuple[int, int]]] = [[] for _ in range(self.channels)]
        self._glitch_events: List[Dict[str, Any]] = []
        self._last_glitch_frame: List[int] = [-self.sample_rate] * self.channels

        self._frame_bytes = self.channels * 4
        self._pending = bytearray()

    def _close_zero_run(self, ch: int, end_frame: int) -> None:
        start = self._zero_run_start[ch]
        if start is not None:
            if (end_frame - start) >= self.min_dropout_frames and len(self._raw_zero_runs[ch]) < self.max_events:
                self._raw_zero_runs[ch].append((start, end_frame))
            self._zero_run_start[ch] = None

    def _scan_channel_glitches(self, ch: int, ch_arr: array.array, base_frame: int) -> None:
        if len(self._glitch_events) >= self.max_events:
            return
        if not ch_arr:
            return
        # 1 秒级快速峰值预过滤：正常非削波素材零开销直接跳过
        if max(ch_arr) <= self._GLITCH_PEAK_THRESHOLD or min(ch_arr) >= -self._GLITCH_PEAK_THRESHOLD:
            return

        win = self.win_frames
        jump_th = self._GLITCH_JUMP_THRESHOLD
        min_jumps = self._GLITCH_MIN_JUMPS_PER_WIN
        n = len(ch_arr)
        pos = 0
        while pos < n and len(self._glitch_events) < self.max_events:
            end = min(n, pos + win)
            # 窗口级过滤
            seg = ch_arr[pos:end]
            if len(seg) >= min_jumps + 1:
                if max(seg) > self._GLITCH_PEAK_THRESHOLD and min(seg) < -self._GLITCH_PEAK_THRESHOLD:
                    jumps = 0
                    prev = seg[0]
                    for val in seg[1:]:
                        if abs(val - prev) >= jump_th:
                            jumps += 1
                            if jumps >= min_jumps:
                                break
                        prev = val
                    if jumps >= min_jumps:
                        ev_frame = base_frame + pos
                        # 同轨 0.5 秒内合并为一次爆音坏块事件，防止刷屏
                        if (ev_frame - self._last_glitch_frame[ch]) >= (self.sample_rate // 2):
                            self._last_glitch_frame[ch] = ev_frame
                            sec = ev_frame / self.sample_rate
                            self._glitch_events.append({
                                'channel': ch + 1,
                                'start': round(sec, 3),
                                'start_tc': format_timecode(sec),
                                'jumps': jumps,
                            })
            pos = end

    def feed_bytes(self, data: bytes) -> None:
        if not data:
            return
        if self._pending:
            self._pending.extend(data)
            usable_bytes = (len(self._pending) // self._frame_bytes) * self._frame_bytes
            if usable_bytes == 0:
                return
            buf = bytes(self._pending[:usable_bytes])
            del self._pending[:usable_bytes]
        else:
            rem = len(data) % self._frame_bytes
            if rem:
                self._pending.extend(data[-rem:])
                buf = data[:-rem]
            else:
                buf = data
        if not buf:
            return

        n_frames = len(buf) // self._frame_bytes
        if n_frames <= 0:
            return

        base_frame = self.total_frames
        self.total_frames += n_frames

        if self.channels == 1:
            ch_arr = array.array('i')
            ch_arr.frombytes(buf)
            self._analyze_channel_block(0, buf, ch_arr, base_frame, n_frames)
        else:
            arr = array.array('i')
            arr.frombytes(buf)
            for ch in range(self.channels):
                ch_arr = arr[ch::self.channels]
                ch_bytes = ch_arr.tobytes()
                self._analyze_channel_block(ch, ch_bytes, ch_arr, base_frame, n_frames)

    def _analyze_channel_block(
        self,
        ch: int,
        ch_bytes: bytes,
        ch_arr: array.array,
        base_frame: int,
        n_frames: int,
    ) -> None:
        win_f = self.win_frames
        win_b = self.win_bytes_per_ch
        zero_win = self._zero_win_bytes
        total_b = len(ch_bytes)
        offset_b = 0
        frame_cursor = base_frame

        while offset_b < total_b:
            next_b = min(total_b, offset_b + win_b)
            sub_b = ch_bytes[offset_b:next_b]
            sub_frames = (next_b - offset_b) // 4

            if sub_frames == win_f:
                is_zero = (sub_b == zero_win)
            else:
                is_zero = (sub_b == (b'\x00' * len(sub_b)))

            if is_zero:
                if self._zero_run_start[ch] is None:
                    self._zero_run_start[ch] = frame_cursor
            else:
                if not self.channel_has_signal[ch]:
                    self.channel_has_signal[ch] = True
                    self.channel_first_signal[ch] = frame_cursor
                self.channel_last_signal[ch] = frame_cursor + sub_frames
                if self._zero_run_start[ch] is not None:
                    self._close_zero_run(ch, frame_cursor)

            offset_b = next_b
            frame_cursor += sub_frames

        if self.detect_glitch and self.channel_has_signal[ch]:
            self._scan_channel_glitches(ch, ch_arr, base_frame)

    def finalize(self) -> Dict[str, Any]:
        for ch in range(self.channels):
            self._close_zero_run(ch, self.total_frames)

        active_channels = [ch + 1 for ch in range(self.channels) if self.channel_has_signal[ch]]
        empty_channels = [ch + 1 for ch in range(self.channels) if not self.channel_has_signal[ch]]
        all_channels_zero = (self.total_frames > 0 and len(active_channels) == 0)

        # 仅保留“有信号音轨的中途数字零中断”或“尾部突发持续数字零 >= 500ms”
        per_channel_dropouts: List[Dict[str, Any]] = []
        for ch in range(self.channels):
            if not self.channel_has_signal[ch]:
                continue
            first_sig = self.channel_first_signal[ch] or 0
            last_sig = self.channel_last_signal[ch] or 0
            for start_f, end_f in self._raw_zero_runs[ch]:
                dur_f = end_f - start_f
                is_mid = (start_f >= first_sig and end_f <= last_sig)
                is_severe_tail = (start_f >= last_sig and end_f >= self.total_frames - self.win_frames and dur_f >= self.tail_zero_frames)
                if not (is_mid or is_severe_tail):
                    continue
                start_sec = start_f / self.sample_rate
                end_sec = end_f / self.sample_rate
                dur_sec = dur_f / self.sample_rate
                per_channel_dropouts.append({
                    'channel': ch + 1,
                    'start': round(start_sec, 3),
                    'end': round(end_sec, 3),
                    'duration': round(dur_sec, 3),
                    'start_tc': format_timecode(start_sec),
                    'end_tc': format_timecode(end_sec),
                    'kind': 'tail_dropout' if (is_severe_tail and not is_mid) else 'mid_dropout',
                })

        # 合并重叠时间段，区分“多轨同步中断”和“单轨中断”
        per_channel_dropouts.sort(key=lambda item: (item['start'], item['channel']))
        grouped_dropouts: List[Dict[str, Any]] = []
        overlap_tol = 0.015
        for ev in per_channel_dropouts:
            merged = False
            for grp in grouped_dropouts:
                if ev['start'] <= grp['end'] + overlap_tol and ev['end'] >= grp['start'] - overlap_tol:
                    grp['start'] = min(grp['start'], ev['start'])
                    grp['end'] = max(grp['end'], ev['end'])
                    grp['duration'] = round(grp['end'] - grp['start'], 3)
                    grp['start_tc'] = format_timecode(grp['start'])
                    grp['end_tc'] = format_timecode(grp['end'])
                    if ev['channel'] not in grp['channels']:
                        grp['channels'].append(ev['channel'])
                        grp['channels'].sort()
                    if ev['kind'] == 'tail_dropout':
                        grp['kind'] = 'tail_dropout'
                    merged = True
                    break
            if not merged:
                grouped_dropouts.append({
                    'channels': [ev['channel']],
                    'start': ev['start'],
                    'end': ev['end'],
                    'duration': ev['duration'],
                    'start_tc': ev['start_tc'],
                    'end_tc': ev['end_tc'],
                    'kind': ev['kind'],
                })

        for grp in grouped_dropouts:
            grp['all_active_sync'] = (
                len(active_channels) > 1 and len(grp['channels']) >= len(active_channels)
            )
            grp['multi_track_sync'] = len(grp['channels']) > 1

        decoded_seconds = (self.total_frames / self.sample_rate) if self.sample_rate > 0 else 0.0
        return {
            'total_frames': self.total_frames,
            'decoded_seconds': round(decoded_seconds, 3),
            'sample_rate': self.sample_rate,
            'channels': self.channels,
            'active_channels': active_channels,
            'empty_channels': empty_channels,
            'all_channels_zero': all_channels_zero,
            'dropouts': grouped_dropouts,
            'glitches': list(self._glitch_events),
        }


class FFmpegStreamAnalyzer:
    """
    FFmpeg 输出流式增量解析器：
    - 零缓冲截断（无需将全部 stdout/stderr 保存在内存中）
    - 过滤 Input/Output/Metadata 头行，避免文件名中的关键字（如 corrupt）误报
    - 实时跟踪进度行 time=HH:MM:SS.xx，为解码错误补齐最近时间码
    - 仅对真实解码错误、短促黑场闪烁和撕裂告警累计提前中断计数（正常长黑场和单帧 tout 不误中断）
    """

    _HEADER_LINE_RE = re.compile(
        r'^\s*(Input\s+#\d+|Output\s+#\d+|Metadata:|Duration:|Stream\s+#\d+|'
        r'Press\s+\[q\]|ffmpeg version|built with|configuration:|lib[a-z0-9]+\s+\d)',
        re.IGNORECASE
    )
    _TIME_RE = re.compile(r'time=(\d{2}:\d{2}:\d{2}\.\d+)')
    _SPEED_RE = re.compile(r'speed=\s*([\d.]+)x', re.IGNORECASE)
    _FPS_RE = re.compile(r'fps=\s*([\d.]+)', re.IGNORECASE)
    _HW_FAIL_RE = re.compile(
        r'failed setup for format|hwaccel.*(error|fail)|videotoolbox.*(error|fail)',
        re.IGNORECASE
    )
    _DECODE_ERROR_PATTERNS = (
        (re.compile(r'error decoding|error while decoding', re.IGNORECASE), '解码错误'),
        (re.compile(r'Invalid data', re.IGNORECASE), '无效数据'),
        (re.compile(r'corrupt', re.IGNORECASE), '损坏'),
        (re.compile(r'missing frame', re.IGNORECASE), '丢帧'),
        (re.compile(r'concealing errors', re.IGNORECASE), '错误隐藏'),
        (re.compile(r'Error at', re.IGNORECASE), '位置错误'),
        (re.compile(r'frame corrupt', re.IGNORECASE), '帧损坏'),
        (re.compile(r'unexpected\s+eof|partial file|\btruncated\b', re.IGNORECASE), '文件截断'),
        (re.compile(r'moov atom not found', re.IGNORECASE), '封装头缺失'),
        (re.compile(r'invalid nal unit', re.IGNORECASE), '码流损坏'),
    )
    _TEARING_RE = re.compile(
        r'tearing|combing|field order mismatch|interlace artifact',
        re.IGNORECASE
    )
    _BLACK_SEGMENT_RE = re.compile(
        r'black_start:([\d.]+)\s+black_end:([\d.]+)\s+black_duration:([\d.]+)'
    )
    _TOUT_RE = re.compile(r'lavfi\.signalstats\.tout=(\d*[1-9]\d*)')
    _VREP_RE = re.compile(r'lavfi\.signalstats\.vrep=(\d*[1-9]\d*)')
    _BRNG_RE = re.compile(r'lavfi\.signalstats\.brng=(\d*[1-9]\d*)')
    _YAVG_RE = re.compile(r'lavfi\.signalstats\.YAVG=([\d.]+)')
    _SATAVG_RE = re.compile(r'lavfi\.signalstats\.SATAVG=([\d.]+)')
    _IDET_PROG_RE = re.compile(r'lavfi\.idet\.single\.progressive=(\d+)')
    _IDET_TFF_RE = re.compile(r'lavfi\.idet\.single\.tff=(\d+)')
    _IDET_BFF_RE = re.compile(r'lavfi\.idet\.single\.bff=(\d+)')
    _IDET_SUMMARY_RE = re.compile(
        r'Single frame detection:\s*TFF:\s*(\d+)\s+BFF:\s*(\d+)\s+Progressive:\s*(\d+)',
        re.IGNORECASE,
    )

    def __init__(
        self,
        issue_stop_threshold: int = 10,
        black_fragment_min_duration: float = 0.08,
        black_fragment_max_duration: float = 0.90,
        input_path: Optional[str] = None,
        abort_signal: Optional[threading.Event] = None,
        total_duration_seconds: float = 0.0,
        progress_callback=None,
    ):
        self.issue_stop_threshold = max(0, int(issue_stop_threshold))
        self.black_fragment_min_duration = float(black_fragment_min_duration)
        self.black_fragment_max_duration = float(black_fragment_max_duration)
        self._input_path_str = str(input_path) if input_path else ""
        self._input_basename = Path(input_path).name if input_path else ""
        self._abort_signal = abort_signal
        self._total_duration_seconds = max(0.0, float(total_duration_seconds or 0.0))
        self._progress_callback = progress_callback
        self._last_progress_emit: Optional[float] = None

        self._lock = threading.Lock()
        self.latest_timecode: Optional[str] = None
        self.latest_seconds: float = 0.0
        self.latest_speed_x: float = 0.0
        self.latest_fps: float = 0.0
        self.hw_failed: bool = False
        self.abort_issue_count: int = 0
        self.threshold_reached: bool = False

        self.decoding_error_types: Set[str] = set()
        self.decoding_error_lines: int = 0
        self.corrupted_timecodes: Set[str] = set()

        self.black_segments: List[Dict[str, Any]] = []
        self.tout_count: int = 0
        self.vrep_count: int = 0
        self.brng_count: int = 0

        self.yavg_count: int = 0
        self.yavg_min: Optional[float] = None
        self.yavg_max: Optional[float] = None

        self.satavg_count: int = 0
        self.satavg_min: Optional[float] = None
        self.satavg_max: Optional[float] = None

        self.progressive_count: int = 0
        self.tff_count: int = 0
        self.bff_count: int = 0
        self.has_tff: bool = False
        self.has_bff: bool = False

        self.tear_count: int = 0
        self.tearing_timecodes: Set[str] = set()

        self._stdout_head: List[str] = []
        self._stdout_tail: deque = deque(maxlen=80)
        self._stderr_head: List[str] = []
        self._stderr_tail: deque = deque(maxlen=80)

    def _sanitize_for_keyword_match(self, line: str) -> str:
        """移除输入文件路径/文件名，防止文件名包含 corrupt/tearing 等词造成误报"""
        cleaned = line
        if self._input_path_str and self._input_path_str in cleaned:
            cleaned = cleaned.replace(self._input_path_str, "<input>")
        if self._input_basename and self._input_basename in cleaned:
            cleaned = cleaned.replace(self._input_basename, "<input>")
        return cleaned

    def _record_excerpt(self, stream_name: str, line: str) -> None:
        compact = line.strip()
        if not compact:
            return
        if len(compact) > 400:
            compact = compact[:400] + "..."
        if stream_name == 'stdout':
            if len(self._stdout_head) < 30:
                self._stdout_head.append(compact)
            else:
                self._stdout_tail.append(compact)
        else:
            if len(self._stderr_head) < 40:
                self._stderr_head.append(compact)
            else:
                self._stderr_tail.append(compact)

    def _bump_abort_count(self, delta: int = 1) -> None:
        if delta <= 0:
            return
        self.abort_issue_count += delta
        if self.issue_stop_threshold > 0 and self.abort_issue_count >= self.issue_stop_threshold:
            self.threshold_reached = True
            if self._abort_signal is not None:
                self._abort_signal.set()

    @staticmethod
    def _parse_timecode_seconds(tc: str) -> float:
        try:
            h_s, m_s, s_s = tc.split(':')
            return int(h_s) * 3600.0 + int(m_s) * 60.0 + float(s_s)
        except Exception:
            return 0.0

    def feed_line(self, stream_name: str, line: str) -> None:
        if not line:
            return
        progress_payload = None
        with self._lock:
            self._record_excerpt(stream_name, line)

            # 更新进度时间码与实时倍速（FFmpeg 进度行在 stderr 上以 \r 分隔）
            time_match = self._TIME_RE.search(line)
            if time_match:
                tc_str = time_match.group(1)
                self.latest_timecode = tc_str
                self.latest_seconds = self._parse_timecode_seconds(tc_str)
            speed_match = self._SPEED_RE.search(line)
            if speed_match:
                try:
                    self.latest_speed_x = float(speed_match.group(1))
                except ValueError:
                    pass
            fps_match = self._FPS_RE.search(line)
            if fps_match:
                try:
                    self.latest_fps = float(fps_match.group(1))
                except ValueError:
                    pass

            if (time_match or speed_match) and self._progress_callback is not None:
                now_mono = time.monotonic()
                if self._last_progress_emit is None or (now_mono - self._last_progress_emit) >= 0.25:
                    self._last_progress_emit = now_mono
                    total_sec = self._total_duration_seconds
                    pct = min(99.5, (self.latest_seconds / total_sec) * 100.0) if total_sec > 0 else 0.0
                    progress_payload = {
                        'stage': 'scan',
                        'current_seconds': self.latest_seconds,
                        'total_seconds': total_sec,
                        'percent': pct,
                        'timecode': self.latest_timecode or '',
                        'speed_x': self.latest_speed_x,
                        'fps': self.latest_fps,
                    }

            if self._HW_FAIL_RE.search(line):
                self.hw_failed = True

            # 解析 metadata=print 输出（stdout）及过滤器统计
            if 'lavfi.' in line:
                if self._TOUT_RE.search(line):
                    self.tout_count += 1
                if self._VREP_RE.search(line):
                    self.vrep_count += 1
                if self._BRNG_RE.search(line):
                    self.brng_count += 1

                m_yavg = self._YAVG_RE.search(line)
                if m_yavg:
                    val = float(m_yavg.group(1))
                    self.yavg_count += 1
                    self.yavg_min = val if self.yavg_min is None else min(self.yavg_min, val)
                    self.yavg_max = val if self.yavg_max is None else max(self.yavg_max, val)

                m_sat = self._SATAVG_RE.search(line)
                if m_sat:
                    val = float(m_sat.group(1))
                    self.satavg_count += 1
                    self.satavg_min = val if self.satavg_min is None else min(self.satavg_min, val)
                    self.satavg_max = val if self.satavg_max is None else max(self.satavg_max, val)

                m_prog = self._IDET_PROG_RE.search(line)
                if m_prog:
                    self.progressive_count = int(m_prog.group(1))
                m_tff = self._IDET_TFF_RE.search(line)
                if m_tff:
                    self.tff_count = int(m_tff.group(1))
                    self.has_tff = True
                m_bff = self._IDET_BFF_RE.search(line)
                if m_bff:
                    self.bff_count = int(m_bff.group(1))
                    self.has_bff = True
                return

            # 解析 idet 结束时输出到 stderr 的汇总行（使 fast 模式无需 metadata=print 管道开销）
            if 'Single frame detection:' in line:
                m_sum = self._IDET_SUMMARY_RE.search(line)
                if m_sum:
                    self.tff_count = int(m_sum.group(1))
                    self.bff_count = int(m_sum.group(2))
                    self.progressive_count = int(m_sum.group(3))
                    self.has_tff = True
                    self.has_bff = True
                return

            # 解析 blackdetect 输出（stderr）
            if 'black_start:' in line:
                for m_blk in self._BLACK_SEGMENT_RE.finditer(line):
                    start, end, dur = map(float, m_blk.groups())
                    self.black_segments.append({
                        'start': start,
                        'end': end,
                        'duration': dur,
                        'start_tc': format_timecode(start),
                        'end_tc': format_timecode(end),
                    })
                    if self.black_fragment_min_duration <= dur <= self.black_fragment_max_duration:
                        self._bump_abort_count(1)
                return

            # 忽略 FFmpeg 头部与输入输出声明行，避免文件名/封装元数据误报
            if self._HEADER_LINE_RE.match(line):
                return

            sanitized = self._sanitize_for_keyword_match(line)

            # 检测解码错误关键字
            matched_labels = []
            for pattern, label in self._DECODE_ERROR_PATTERNS:
                if pattern.search(sanitized):
                    matched_labels.append(label)
            if matched_labels:
                self.decoding_error_types.update(matched_labels)
                self.decoding_error_lines += 1
                tc = time_match.group(1) if time_match else self.latest_timecode
                if tc:
                    self.corrupted_timecodes.add(tc)
                self._bump_abort_count(1)

            # 检测撕裂关键字
            tearing_hits = self._TEARING_RE.findall(sanitized)
            if tearing_hits:
                self.tear_count += len(tearing_hits)
                tc = time_match.group(1) if time_match else self.latest_timecode
                if tc:
                    self.tearing_timecodes.add(tc)
                self._bump_abort_count(len(tearing_hits))

        if progress_payload is not None and self._progress_callback is not None:
            try:
                self._progress_callback(progress_payload)
            except Exception:
                pass

    def should_abort(self) -> bool:
        with self._lock:
            return self.threshold_reached

    def get_excerpt(self, stream_name: str, limit: int = 4000) -> str:
        with self._lock:
            head = list(self._stdout_head if stream_name == 'stdout' else self._stderr_head)
            tail = list(self._stdout_tail if stream_name == 'stdout' else self._stderr_tail)
        lines = head
        if tail:
            if head:
                lines.append("... [middle lines omitted] ...")
            lines.extend(tail)
        text = "\n".join(lines)
        if len(text) > limit:
            keep = max(0, limit - 64)
            return text[:keep] + f"\n... [truncated {len(text) - keep} chars] ..."
        return text


class MediaChecker:
    """媒体文件质量检测器（线程安全，支持并发复用）"""

    def __init__(
        self,
        error_threshold: float = 0.1,
        workers: int = 4,
        use_gpu: bool = False,
        scan_profile: str = 'fast',
        issue_abort_threshold: int = 10,
        max_scan_minutes: Optional[int] = DEFAULT_SCAN_MINUTES,
        ffmpeg_threads: Optional[int] = None,
    ):
        """
        初始化检测器

        Args:
            error_threshold: 错误帧阈值比例 (0-1), 超过此比例则判定有问题
            workers: 并发工作线程数
            use_gpu: 是否启用GPU硬件加速
            scan_profile: 扫描速度档位 ('turbo', 'fast', 'balanced', 'full')
            issue_abort_threshold: 问题数达到阈值后提前中断
            max_scan_minutes: 单条视频扫描时长上限（1-90分钟；None 或 0 表示全片扫描）
            ffmpeg_threads: 单个 FFmpeg 子进程使用的线程数（None 时按并发数自动计算）
        """
        self.error_threshold = error_threshold
        self.workers = max(1, int(workers))
        self.use_gpu = bool(use_gpu)
        self.scan_profile = self._normalize_scan_profile(scan_profile)
        self.issue_abort_threshold = max(1, int(issue_abort_threshold))
        self.max_scan_minutes = normalize_max_scan_minutes(max_scan_minutes)
        self.ffmpeg_threads = (
            max(1, int(ffmpeg_threads))
            if ffmpeg_threads is not None
            else compute_ffmpeg_threads(self.workers)
        )

        # 统一查找 FFmpeg / FFprobe 路径
        self.ffmpeg_path = self._find_ffmpeg()
        self.ffprobe_path = self._find_ffprobe()

        # 跟踪当前实例启动的所有活跃子进程，支持多线程并发与隔离停止
        self._active_processes: Set[subprocess.Popen] = set()
        self._stop_event = threading.Event()
        self._process_lock = threading.Lock()

        # GPU加速支持
        self._hwaccel_method: Optional[str] = None
        self._available_decoders: Set[str] = set()

        # 检查 FFmpeg 是否可用
        self._check_ffmpeg()

        # 检测GPU加速支持
        if self.use_gpu:
            self._detect_gpu_support()

    def _normalize_scan_profile(self, scan_profile: str) -> str:
        if not scan_profile:
            return 'fast'
        profile = str(scan_profile).lower()
        if profile in {'turbo', 'fast', 'balanced', 'full'}:
            return profile
        return 'fast'

    def _find_ffmpeg(self) -> str:
        return find_ffmpeg()

    def _find_ffprobe(self) -> str:
        return find_ffprobe()

    def _check_ffmpeg(self):
        """检查 FFmpeg 是否安装"""
        try:
            result = subprocess.run(
                [self.ffmpeg_path, '-version'],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=5
            )
            if result.returncode != 0:
                raise RuntimeError(f"FFmpeg ({self.ffmpeg_path}) 未正确安装")
        except FileNotFoundError:
            raise RuntimeError(
                f"未找到 FFmpeg ({self.ffmpeg_path}), 请先安装:\n"
                "  macOS: brew install ffmpeg\n"
                "  Ubuntu: sudo apt install ffmpeg\n"
                "  Windows: 从 https://ffmpeg.org/download.html 下载"
            )

    def _detect_gpu_support(self):
        """检测系统支持的GPU硬件加速方法"""
        system = platform.system()

        try:
            result = subprocess.run(
                [self.ffmpeg_path, '-hwaccels'],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=5,
                text=True
            )
            hwaccels = result.stdout.lower()
            decoder_result = subprocess.run(
                [self.ffmpeg_path, '-decoders'],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=5,
                text=True
            )
            self._available_decoders = set(
                re.findall(r'^\s*[VASFT\.]+\s+([a-zA-Z0-9_]+)\s+', decoder_result.stdout, re.MULTILINE)
            )

            if system == 'Darwin':
                if 'videotoolbox' in hwaccels:
                    self._hwaccel_method = 'videotoolbox'
                    print("检测到 Video Toolbox 硬件加速能力")
                else:
                    print("Video Toolbox 不可用，使用CPU解码")
            else:
                priorities = []
                if system == 'Linux':
                    priorities = ['cuda', 'vaapi', 'qsv', 'vdpau']
                elif system == 'Windows':
                    priorities = ['cuda', 'd3d11va', 'qsv', 'dxva2']

                for method in priorities:
                    if method in hwaccels:
                        self._hwaccel_method = method
                        print(f"检测到 {method.upper()} 硬件加速能力")
                        break

                if not self._hwaccel_method:
                    print("未检测到支持的GPU加速，使用CPU解码")
        except Exception as e:
            print(f"无法检测GPU加速支持 ({e})，使用CPU解码")

    def _get_hwaccel_args(self) -> List[str]:
        if self._hwaccel_method:
            return ['-hwaccel', self._hwaccel_method]
        return []

    def _get_hwdecode_args(self, media_info: Dict[str, Any]) -> List[str]:
        if not self.use_gpu or not self._hwaccel_method:
            return []
        if platform.system() == 'Darwin' and self._hwaccel_method == 'videotoolbox':
            codec = media_info.get('video_codec')
            decoder_map = {
                'h264': 'h264_videotoolbox',
                'hevc': 'hevc_videotoolbox',
                'mpeg2video': 'mpeg2_videotoolbox',
                'vp9': 'vp9_videotoolbox',
                'av1': 'av1_videotoolbox',
            }
            decoder = decoder_map.get(codec)
            if decoder and decoder in self._available_decoders:
                return ['-c:v', decoder]
            return self._get_hwaccel_args()
        return self._get_hwaccel_args()

    def _get_profile_sampling_fps(self) -> Optional[int]:
        if self.scan_profile == 'turbo':
            return 1
        if self.scan_profile == 'fast':
            return 3
        if self.scan_profile == 'balanced':
            return 5
        return None

    def _get_decoder_speed_args(self) -> List[str]:
        """
        按扫描档位设置解码加速参数：
        - turbo: 仅解码关键帧 (-skip_frame nokey)，Long-GOP 素材可提速 5-15 倍
        - fast: 跳过非参考 B 帧 (-skip_frame noref)，保留全部 I/P 参考帧，提速 30-50%
        - balanced / full: 全帧完整解码，不跳帧
        """
        if self.scan_profile == 'turbo':
            return ['-skip_frame', 'nokey']
        if self.scan_profile == 'fast':
            return ['-skip_frame', 'noref']
        return []

    def _get_filter_chain(self) -> str:
        # 将 idet 放在 scale 之前，避免缩放破坏隔行场行结构
        if self.scan_profile == 'full':
            return 'blackdetect=d=0.08:pix_th=0.10,signalstats=stat=tout+vrep+brng,idet,metadata=print:file=-'
        if self.scan_profile == 'balanced':
            return 'fps=5,idet,scale=1280:-2:flags=fast_bilinear,blackdetect=d=0.08:pix_th=0.10,signalstats=stat=tout+vrep+brng,metadata=print:file=-'
        if self.scan_profile == 'turbo':
            return 'scale=640:-2:flags=fast_bilinear,blackdetect=d=0.10:pix_th=0.10'
        # fast 档位移除 metadata=print:file=-（改为解析 idet stderr 汇总行），消除大量管道 IPC 与 GIL 争用
        return 'fps=3,idet,scale=640:-2:flags=fast_bilinear,blackdetect=d=0.10:pix_th=0.10'

    def _get_visual_issue_thresholds(self) -> Dict[str, float]:
        if self.scan_profile == 'full':
            return {
                'black_fragment_min_duration': 0.08,
                'black_fragment_max_duration': 0.60,
                'black_fragment_count': 2,
            }
        if self.scan_profile == 'balanced':
            return {
                'black_fragment_min_duration': 0.08,
                'black_fragment_max_duration': 0.75,
                'black_fragment_count': 3,
            }
        return {
            'black_fragment_min_duration': 0.10,
            'black_fragment_max_duration': 0.90,
            'black_fragment_count': 3,
        }

    def _get_file_size_gb(self, file_size_bytes: int) -> float:
        if not file_size_bytes or file_size_bytes <= 0:
            return 0.0
        return float(file_size_bytes) / (1024 ** 3)

    def _get_probe_timeout(self, file_size_bytes: int = 0) -> int:
        size_gb = self._get_file_size_gb(file_size_bytes)
        if size_gb >= 400:
            return 900
        if size_gb >= 250:
            return 600
        if size_gb >= 100:
            return 300
        if size_gb >= 40:
            return 180
        return 120

    def _get_scan_timeout(self, duration: float, file_size_bytes: int = 0) -> int:
        size_gb = self._get_file_size_gb(file_size_bytes)
        size_bonus = 0
        if size_gb >= 400:
            size_bonus = 2400
        elif size_gb >= 250:
            size_bonus = 1200
        elif size_gb >= 100:
            size_bonus = 600
        elif size_gb >= 40:
            size_bonus = 180

        if self.scan_profile == 'full':
            return min(14400, max(1200, int(duration * 1.5) + 120) + size_bonus)
        if self.scan_profile == 'balanced':
            return min(10800, max(360, int(duration * 0.7) + 60) + size_bonus)
        return min(7200, max(300, int(duration * 0.4) + 60) + size_bonus)

    def _format_timecode(self, seconds: float) -> str:
        return format_timecode(seconds)

    def _build_timecode_summary(self, timecodes: List[str], limit: int = 6) -> str:
        if not timecodes:
            return ""
        if len(timecodes) <= limit:
            return ", ".join(timecodes)
        return ", ".join(timecodes[:limit]) + f" ... 共{len(timecodes)}处"

    def _truncate_text(self, text: Optional[str], limit: int = 4000) -> str:
        if not text:
            return ""
        text = str(text)
        if len(text) <= limit:
            return text
        keep = max(0, limit - 64)
        return text[:keep] + f"\n... [truncated {len(text) - keep} chars] ..."

    def _command_display(self, cmd: List[str]) -> str:
        return " ".join(shlex.quote(str(part)) for part in cmd)

    def _get_file_snapshot(self, media_path: str) -> Dict[str, Any]:
        path = Path(media_path)
        snapshot: Dict[str, Any] = {
            'path': str(path),
            'exists': path.exists(),
        }
        try:
            stat = path.stat()
            snapshot.update({
                'size_bytes': stat.st_size,
                'modified_at': datetime.fromtimestamp(stat.st_mtime).isoformat(),
            })
        except Exception as e:
            snapshot['stat_error'] = str(e)
        return snapshot

    def reset_stop(self) -> None:
        """清除停止标志以便复用实例"""
        self._stop_event.clear()

    def stop(self) -> None:
        """停止当前检测器实例启动的所有活跃子进程（绝不影响其他实例或系统其他 ffmpeg）"""
        self._stop_event.set()
        with self._process_lock:
            processes = list(self._active_processes)
        for process in processes:
            self._terminate_process(process)

    def _terminate_process(self, process: subprocess.Popen) -> None:
        """彻底终止单个子进程及其进程组"""
        if process.poll() is not None:
            return
        try:
            if os.name != 'nt':
                try:
                    pgid = os.getpgid(process.pid)
                    os.killpg(pgid, signal.SIGKILL)
                except OSError:
                    try:
                        process.kill()
                    except OSError:
                        pass
            else:
                process.kill()
        except Exception:
            try:
                process.kill()
            except Exception:
                pass

    def _drain_stream_to_analyzer(
        self,
        pipe,
        stream_name: str,
        analyzer: FFmpegStreamAnalyzer,
    ) -> None:
        """
        增量读取子进程字节流，按 \\r 与 \\n 切分行并交给 analyzer 处理。
        不会因为 FFmpeg 进度行使用 \\r 而不含 \\n 导致阻塞。
        """
        if pipe is None:
            return
        buf = bytearray()
        try:
            while True:
                chunk = pipe.read(8192)
                if not chunk:
                    break
                buf.extend(chunk)
                start = 0
                for idx, byte in enumerate(buf):
                    if byte == 10 or byte == 13:  # \n or \r
                        if idx > start:
                            line = bytes(buf[start:idx]).decode('utf-8', errors='replace')
                            analyzer.feed_line(stream_name, line)
                        start = idx + 1
                if start > 0:
                    del buf[:start]
                # 防止极端超长无换行行占满内存
                if len(buf) > 65536:
                    line = bytes(buf).decode('utf-8', errors='replace')
                    analyzer.feed_line(stream_name, line)
                    buf.clear()
            if buf:
                line = bytes(buf).decode('utf-8', errors='replace')
                analyzer.feed_line(stream_name, line)
        except Exception:
            pass
        finally:
            try:
                pipe.close()
            except Exception:
                pass

    def _run_streaming_ffmpeg(
        self,
        cmd: List[str],
        stop_event: Optional[threading.Event],
        timeout: int,
        analyzer: FFmpegStreamAnalyzer,
        abort_signal: threading.Event,
    ) -> Tuple[bool, str, bool, bool]:
        """
        流式执行 FFmpeg 检测命令，返回 (success, error_message, threshold_reached, cancelled)。
        """
        evt = stop_event if stop_event is not None else self._stop_event
        if evt.is_set() or self._stop_event.is_set():
            return False, "检测被中断", False, True

        process: Optional[subprocess.Popen] = None
        threads: List[threading.Thread] = []
        cancelled = False
        timed_out = False

        try:
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=(os.name != 'nt')
            )
            with self._process_lock:
                if evt.is_set() or self._stop_event.is_set():
                    cancelled = True
                else:
                    self._active_processes.add(process)

            if cancelled:
                self._terminate_process(process)
                try:
                    process.wait(timeout=2)
                except Exception:
                    pass
                return False, "检测被中断", False, True

            for pipe, name in ((process.stdout, 'stdout'), (process.stderr, 'stderr')):
                t = threading.Thread(
                    target=self._drain_stream_to_analyzer,
                    args=(pipe, name, analyzer),
                    daemon=True,
                )
                t.start()
                threads.append(t)

            start_ts = time.monotonic()
            while True:
                if evt.is_set() or self._stop_event.is_set():
                    cancelled = True
                    self._terminate_process(process)
                    break

                if abort_signal.is_set() or analyzer.should_abort():
                    self._terminate_process(process)
                    break

                if time.monotonic() - start_ts > timeout:
                    timed_out = True
                    self._terminate_process(process)
                    break

                if process.poll() is not None:
                    break

                abort_signal.wait(timeout=0.1)

            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._terminate_process(process)
                try:
                    process.wait(timeout=2)
                except Exception:
                    pass

            for t in threads:
                t.join(timeout=1.5)

            threshold_reached = analyzer.should_abort()
            if cancelled:
                return False, "检测被中断", threshold_reached, True
            if timed_out:
                return False, "命令执行超时", threshold_reached, False
            if threshold_reached:
                return False, f"扫描因问题数超过阈值({analyzer.issue_stop_threshold})被提前中断", True, False

            ok = process.returncode == 0
            err_msg = "" if ok else (analyzer.get_excerpt('stderr', limit=600) or f"FFmpeg 返回非零退出码: {process.returncode}")
            return ok, err_msg, False, False

        except Exception as e:
            log_crash(f"_run_streaming_ffmpeg 异常: {e}", exc_info=True)
            return False, str(e), False, False
        finally:
            if process is not None:
                with self._process_lock:
                    self._active_processes.discard(process)
                if process.poll() is None:
                    self._terminate_process(process)
                    try:
                        process.wait(timeout=2)
                    except Exception:
                        pass
                for pipe in (process.stdout, process.stderr):
                    if pipe is not None:
                        try:
                            pipe.close()
                        except Exception:
                            pass

    def _run_ffmpeg_interruptible(
        self,
        cmd: List[str],
        stop_event: Optional[threading.Event],
        timeout: int = 300,
    ) -> Tuple[bool, str, str, bool]:
        """
        执行可中断的短命令（例如 ffprobe），返回 (success, stdout, stderr, cancelled)。
        """
        evt = stop_event if stop_event is not None else self._stop_event
        if evt.is_set() or self._stop_event.is_set():
            return False, "", "检测被中断", True

        process: Optional[subprocess.Popen] = None
        try:
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding='utf-8',
                errors='replace',
                start_new_session=(os.name != 'nt')
            )
            with self._process_lock:
                if evt.is_set() or self._stop_event.is_set():
                    self._terminate_process(process)
                    try:
                        process.wait(timeout=2)
                    except Exception:
                        pass
                    return False, "", "检测被中断", True
                self._active_processes.add(process)

            start_ts = time.monotonic()
            while True:
                if evt.is_set() or self._stop_event.is_set():
                    self._terminate_process(process)
                    try:
                        stdout, _ = process.communicate(timeout=1.5)
                    except Exception:
                        stdout = ""
                    return False, stdout, "检测被中断", True

                if time.monotonic() - start_ts > timeout:
                    self._terminate_process(process)
                    try:
                        stdout, _ = process.communicate(timeout=1.5)
                    except Exception:
                        stdout = ""
                    return False, stdout, "命令执行超时", False

                try:
                    stdout, stderr = process.communicate(timeout=0.15)
                    return process.returncode == 0, stdout, stderr, False
                except subprocess.TimeoutExpired:
                    continue

        except Exception as e:
            log_crash(f"_run_ffmpeg_interruptible 异常: {e}", exc_info=True)
            return False, "", str(e), False
        finally:
            if process is not None:
                with self._process_lock:
                    self._active_processes.discard(process)
                if process.poll() is None:
                    self._terminate_process(process)
                    try:
                        process.wait(timeout=2)
                    except Exception:
                        pass

    def get_media_info(self, media_path: str, stop_event=None) -> Dict[str, Any]:
        """获取媒体文件信息（安全处理 N/A 与封面 attached_pic 流）"""
        try:
            file_size_bytes = Path(media_path).stat().st_size
        except Exception:
            file_size_bytes = 0
        probe_timeout = self._get_probe_timeout(file_size_bytes)

        cmd = [
            self.ffprobe_path,
            '-v', 'error',
            '-show_entries',
            'format=duration,bit_rate:stream=codec_name,codec_type,width,height,r_frame_rate,sample_rate,channels,channel_layout,bits_per_sample,bits_per_raw_sample,duration:stream_disposition=attached_pic',
            '-of', 'json',
            media_path
        ]

        try:
            evt = stop_event if stop_event is not None else self._stop_event
            success, stdout, stderr, cancelled = self._run_ffmpeg_interruptible(cmd, evt, timeout=probe_timeout)
            if not success:
                return {
                    'duration': None,
                    'video_codec': None,
                    'audio_codec': None,
                    'width': None,
                    'height': None,
                    'fps': None,
                    'bit_rate': None,
                    'sample_rate': None,
                    'channels': None,
                    'channel_layout': None,
                    'bits_per_sample': None,
                    'audio_duration': None,
                    'error': stderr,
                    'cancelled': cancelled,
                    'probe_success': False,
                    'probe_timeout_seconds': probe_timeout,
                    'probe_command': cmd,
                    'probe_command_display': self._command_display(cmd),
                    'probe_stdout_excerpt': self._truncate_text(stdout),
                    'probe_stderr_excerpt': self._truncate_text(stderr),
                }

            data = json.loads(stdout)
            fmt = data.get('format') or {}
            info: Dict[str, Any] = {
                'duration': _safe_float(fmt.get('duration'), 0.0),
                'bit_rate': _safe_int(fmt.get('bit_rate'), 0),
                'video_codec': None,
                'audio_codec': None,
                'width': None,
                'height': None,
                'fps': None,
                'sample_rate': None,
                'channels': None,
                'channel_layout': None,
                'bits_per_sample': None,
                'audio_duration': None,
                'error': None,
                'cancelled': False,
                'probe_success': True,
                'probe_timeout_seconds': probe_timeout,
                'probe_command': cmd,
                'probe_command_display': self._command_display(cmd),
            }

            fallback_video_stream = None
            for stream in data.get('streams', []):
                codec_type = stream.get('codec_type')
                if codec_type == 'video':
                    disposition = stream.get('disposition') or {}
                    is_attached_pic = bool(disposition.get('attached_pic'))
                    if is_attached_pic:
                        if fallback_video_stream is None:
                            fallback_video_stream = stream
                        continue
                    if info['video_codec'] is None:
                        info['video_codec'] = stream.get('codec_name')
                        info['width'] = stream.get('width')
                        info['height'] = stream.get('height')
                        info['fps'] = _safe_fps(stream.get('r_frame_rate'), 0.0)
                elif codec_type == 'audio' and info['audio_codec'] is None:
                    info['audio_codec'] = stream.get('codec_name')
                    info['sample_rate'] = _safe_int(stream.get('sample_rate'), 0) or None
                    info['channels'] = _safe_int(stream.get('channels'), 0) or None
                    info['channel_layout'] = stream.get('channel_layout')
                    bits = _safe_int(stream.get('bits_per_raw_sample'), 0) or _safe_int(stream.get('bits_per_sample'), 0)
                    info['bits_per_sample'] = bits or None
                    audio_dur = _safe_float(stream.get('duration'), 0.0)
                    info['audio_duration'] = audio_dur if audio_dur > 0 else None

            if info['video_codec'] is None and fallback_video_stream is not None:
                info['video_codec'] = fallback_video_stream.get('codec_name')
                info['width'] = fallback_video_stream.get('width')
                info['height'] = fallback_video_stream.get('height')
                info['fps'] = _safe_fps(fallback_video_stream.get('r_frame_rate'), 0.0)

            return info
        except Exception as e:
            return {
                'duration': None,
                'video_codec': None,
                'audio_codec': None,
                'width': None,
                'height': None,
                'fps': None,
                'bit_rate': None,
                'sample_rate': None,
                'channels': None,
                'channel_layout': None,
                'bits_per_sample': None,
                'audio_duration': None,
                'error': str(e),
                'cancelled': False,
                'probe_success': False,
                'probe_timeout_seconds': probe_timeout,
                'probe_command': cmd,
                'probe_command_display': self._command_display(cmd),
            }

    def _build_ffmpeg_scan_cmd(
        self,
        video_path: str,
        filter_chain: str,
        hwdecode_args: List[str],
        max_scan_seconds: Optional[int],
    ) -> List[str]:
        speed_args = self._get_decoder_speed_args()
        cmd = [
            self.ffmpeg_path,
            '-nostdin',
            '-stats_period', '0.3',
            '-threads', str(self.ffmpeg_threads),
            *hwdecode_args,
            *speed_args,
            '-err_detect', 'crccheck+bitstream+buffer+careful',
            '-i', video_path,
        ]
        if max_scan_seconds is not None and max_scan_seconds > 0:
            cmd.extend(['-t', str(int(max_scan_seconds))])
        cmd.extend([
            '-vf', filter_chain,
            '-an', '-sn', '-dn',
            '-f', 'null',
            '-'
        ])
        return cmd

    def check_video(
        self,
        video_path: str,
        stop_event=None,
        max_scan_minutes: Any = _UNSET,
        progress_callback=None,
    ) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            'file': video_path,
            'type': 'video',
            'timestamp': datetime.now().isoformat(),
            'issues': [],
            'details': {},
            'passed': True,
            'cancelled': False,
        }
        file_start_ts = time.time()

        try:
            evt = stop_event if stop_event is not None else self._stop_event
            effective_scan_minutes = (
                self.max_scan_minutes
                if max_scan_minutes is _UNSET
                else normalize_max_scan_minutes(max_scan_minutes)
            )
            max_scan_seconds = effective_scan_minutes * 60 if effective_scan_minutes is not None else None

            result['details']['diagnostics'] = {
                'file_snapshot': self._get_file_snapshot(video_path),
                'checker': {
                    'ffmpeg_path': self.ffmpeg_path,
                    'ffprobe_path': self.ffprobe_path,
                    'use_gpu': self.use_gpu,
                    'scan_profile': self.scan_profile,
                    'issue_abort_threshold': self.issue_abort_threshold,
                    'max_scan_minutes': effective_scan_minutes,
                    'workers': self.workers,
                }
            }

            if evt.is_set() or self._stop_event.is_set():
                result['cancelled'] = True
                result['passed'] = False
                result['issues'].append('检测被中断')
                result['details']['scan_seconds'] = round(time.time() - file_start_ts, 3)
                return result

            # 1. 获取文件信息
            if progress_callback is not None:
                try:
                    progress_callback({
                        'stage': 'probe',
                        'current_seconds': 0.0,
                        'total_seconds': 0.0,
                        'percent': 0.0,
                        'timecode': '',
                        'speed_x': 0.0,
                        'fps': 0.0,
                    })
                except Exception:
                    pass
            info = self.get_media_info(video_path, evt)
            result['details']['media_info'] = info
            file_snapshot = result['details']['diagnostics']['file_snapshot']
            file_size_bytes = int(file_snapshot.get('size_bytes') or 0)
            result['details']['diagnostics']['probe'] = {
                'success': info.get('probe_success'),
                'timeout_seconds': info.get('probe_timeout_seconds'),
                'command': info.get('probe_command'),
                'command_display': info.get('probe_command_display'),
                'stdout_excerpt': info.get('probe_stdout_excerpt', ''),
                'stderr_excerpt': info.get('probe_stderr_excerpt', ''),
                'error': info.get('error'),
            }

            if info.get('cancelled') or evt.is_set() or self._stop_event.is_set():
                result['cancelled'] = True
                result['passed'] = False
                result['issues'].append('检测被中断')
                result['details']['scan_seconds'] = round(time.time() - file_start_ts, 3)
                return result

            if info['error']:
                result['details']['diagnostics']['failure_stage'] = 'probe'
                result['issues'].append(f"无法读取文件信息: {info['error']}")
                result['passed'] = False
                result['details']['scan_seconds'] = round(time.time() - file_start_ts, 3)
                return result

            # 2. 构建扫描参数与流式解析器
            hwdecode_args = self._get_hwdecode_args(info)
            filter_chain = self._get_filter_chain()
            visual_thresholds = self._get_visual_issue_thresholds()
            duration = float(info.get('duration') or 0.0)

            if max_scan_seconds is not None:
                analysis_duration = min(duration, float(max_scan_seconds)) if duration > 0 else float(max_scan_seconds)
                truncated = duration > float(max_scan_seconds)
            else:
                analysis_duration = duration if duration > 0 else 600.0
                truncated = False

            scan_timeout = self._get_scan_timeout(analysis_duration, file_size_bytes)
            result['details']['scan_window_minutes'] = effective_scan_minutes
            result['details']['scan_window_seconds'] = max_scan_seconds
            result['details']['scan_window_label'] = format_scan_window_label(effective_scan_minutes)
            result['details']['analysis_duration_seconds'] = round(analysis_duration, 3)
            result['details']['truncated_to_scan_window'] = truncated

            cmd = self._build_ffmpeg_scan_cmd(video_path, filter_chain, hwdecode_args, max_scan_seconds)
            scan_diagnostics: Dict[str, Any] = {
                'command': cmd,
                'command_display': self._command_display(cmd),
                'timeout_seconds': scan_timeout,
                'scan_window_minutes': effective_scan_minutes,
                'scan_window_seconds': max_scan_seconds,
                'analysis_duration_seconds': round(analysis_duration, 3),
                'filter_chain': filter_chain,
                'hwdecode_args': hwdecode_args,
                'truncated_to_scan_window': truncated,
            }
            result['details']['diagnostics']['scan'] = scan_diagnostics

            abort_signal = threading.Event()
            analyzer = FFmpegStreamAnalyzer(
                issue_stop_threshold=self.issue_abort_threshold,
                black_fragment_min_duration=visual_thresholds['black_fragment_min_duration'],
                black_fragment_max_duration=visual_thresholds['black_fragment_max_duration'],
                input_path=video_path,
                abort_signal=abort_signal,
                total_duration_seconds=analysis_duration,
                progress_callback=progress_callback,
            )

            success, error_msg, threshold_reached, cancelled = self._run_streaming_ffmpeg(
                cmd, evt, timeout=scan_timeout, analyzer=analyzer, abort_signal=abort_signal
            )
            scan_diagnostics['primary_run'] = {
                'success': success,
                'threshold_reached': threshold_reached,
                'cancelled': cancelled,
                'stdout_excerpt': analyzer.get_excerpt('stdout'),
                'stderr_excerpt': analyzer.get_excerpt('stderr'),
            }

            hw_failed = analyzer.hw_failed
            used_gpu = bool(hwdecode_args) and success and not hw_failed
            fallback_to_cpu = False

            if hwdecode_args and hw_failed and not cancelled and not evt.is_set() and not self._stop_event.is_set():
                fallback_to_cpu = True
                cpu_cmd = self._build_ffmpeg_scan_cmd(video_path, filter_chain, [], max_scan_seconds)
                abort_signal = threading.Event()
                analyzer = FFmpegStreamAnalyzer(
                    issue_stop_threshold=self.issue_abort_threshold,
                    black_fragment_min_duration=visual_thresholds['black_fragment_min_duration'],
                    black_fragment_max_duration=visual_thresholds['black_fragment_max_duration'],
                    input_path=video_path,
                    abort_signal=abort_signal,
                    total_duration_seconds=analysis_duration,
                    progress_callback=progress_callback,
                )
                success, error_msg, threshold_reached, cancelled = self._run_streaming_ffmpeg(
                    cpu_cmd, evt, timeout=scan_timeout, analyzer=analyzer, abort_signal=abort_signal
                )
                scan_diagnostics['cpu_fallback_run'] = {
                    'command': cpu_cmd,
                    'command_display': self._command_display(cpu_cmd),
                    'success': success,
                    'threshold_reached': threshold_reached,
                    'cancelled': cancelled,
                    'stdout_excerpt': analyzer.get_excerpt('stdout'),
                    'stderr_excerpt': analyzer.get_excerpt('stderr'),
                }

            stderr_excerpt = analyzer.get_excerpt('stderr')
            scan_diagnostics['final_status'] = {
                'success': success,
                'threshold_reached': threshold_reached,
                'cancelled': cancelled,
                'hw_failed': hw_failed,
                'used_gpu': used_gpu,
                'fallback_to_cpu': fallback_to_cpu,
                'stderr_excerpt': stderr_excerpt,
            }

            # 如果扫描被外部主动取消，必须明确标记为已取消，绝不能判为通过
            if cancelled or evt.is_set() or self._stop_event.is_set():
                result['cancelled'] = True
                result['passed'] = False
                result['issues'] = ['检测被中断']
                result['details']['scan_seconds'] = round(time.time() - file_start_ts, 3)
                return result

            # 3. 汇总指标
            decoding_error_types = sorted(analyzer.decoding_error_types)
            corrupted_timecodes = sorted(analyzer.corrupted_timecodes)
            black_segments = list(analyzer.black_segments)

            sampling_fps = self._get_profile_sampling_fps() or max(1, int(round(float(info.get('fps') or 25))))
            black_frame_estimate = sum(max(1, int(round(seg['duration'] * sampling_fps))) for seg in black_segments)

            tout_count = analyzer.tout_count
            vrep_count = analyzer.vrep_count
            brng_count = analyzer.brng_count

            glitch_details: Dict[str, Any] = {
                'black_frame_estimate': black_frame_estimate,
                'freeze_segment_count': 0,
                'significant_freeze_segment_count': 0,
            }
            if analyzer.yavg_count > 0 and analyzer.yavg_min is not None and analyzer.yavg_max is not None:
                glitch_details['yavg_min'] = round(analyzer.yavg_min, 3)
                glitch_details['yavg_max'] = round(analyzer.yavg_max, 3)
                glitch_details['yavg_span'] = round(analyzer.yavg_max - analyzer.yavg_min, 3)

            if analyzer.satavg_count > 0 and analyzer.satavg_min is not None and analyzer.satavg_max is not None:
                glitch_details['satavg_min'] = round(analyzer.satavg_min, 3)
                glitch_details['satavg_max'] = round(analyzer.satavg_max, 3)
                glitch_details['satavg_span'] = round(analyzer.satavg_max - analyzer.satavg_min, 3)

            progressive_count = analyzer.progressive_count
            interlaced_count = (analyzer.tff_count + analyzer.bff_count) if (analyzer.has_tff or analyzer.has_bff) else 0
            tear_count = analyzer.tear_count
            tearing_timecodes = sorted(analyzer.tearing_timecodes)

            total_frames = progressive_count + interlaced_count + tear_count
            if total_frames <= 0:
                total_frames = max(analyzer.yavg_count, 1)

            tout_ratio = tout_count / total_frames
            vrep_ratio = vrep_count / total_frames
            brng_ratio = brng_count / total_frames

            min_issue_count = 30 if self.scan_profile == 'full' else (10 if self.scan_profile == 'balanced' else 5)
            severe_tout = tout_count >= min_issue_count and tout_ratio > 0.3
            severe_vrep = vrep_count >= (min_issue_count * 2) and vrep_ratio > 0.5
            severe_brng = brng_count >= (min_issue_count * 4) and brng_ratio > 0.95

            fragmented_black_segments = [
                seg for seg in black_segments
                if visual_thresholds['black_fragment_min_duration']
                <= seg['duration']
                <= visual_thresholds['black_fragment_max_duration']
            ]
            black_burst_detected = len(fragmented_black_segments) >= int(visual_thresholds['black_fragment_count'])
            if black_burst_detected:
                glitch_details['black_fragment_count'] = len(fragmented_black_segments)
                glitch_details['black_fragment_durations'] = [
                    round(seg['duration'], 3) for seg in fragmented_black_segments[:10]
                ]

            if severe_tout:
                glitch_details['tout_count'] = tout_count
                glitch_details['tout_ratio'] = round(tout_ratio, 4)
            if severe_vrep:
                glitch_details['vrep_count'] = vrep_count
                glitch_details['vrep_ratio'] = round(vrep_ratio, 4)
            if severe_brng:
                glitch_details['brng_warning_count'] = brng_count
                glitch_details['brng_warning_ratio'] = round(brng_ratio, 4)

            corrupted_result = {
                'has_corrupted': len(decoding_error_types) > 0 or severe_tout or severe_vrep,
                'error_count': analyzer.decoding_error_lines + (tout_count if severe_tout else 0) + (vrep_count if severe_vrep else 0),
                'error_types': decoding_error_types,
                'timecodes': corrupted_timecodes,
                'tout_count': tout_count,
                'vrep_count': vrep_count,
                'brng_count': brng_count,
                'tout_ratio': round(tout_ratio, 4),
                'vrep_ratio': round(vrep_ratio, 4),
                'brng_ratio': round(brng_ratio, 4),
                'error': None if success else error_msg[:500],
            }

            interlace_threshold = 180 if self.scan_profile == 'full' else (80 if self.scan_profile == 'balanced' else 60)
            excessive_interlace = interlaced_count >= interlace_threshold and interlaced_count > progressive_count * 2
            tearing_result = {
                'has_tearing': (tear_count >= self.issue_abort_threshold or excessive_interlace),
                'tear_count': tear_count,
                'interlaced_frames': interlaced_count,
                'progressive_frames': progressive_count,
                'excessive_interlace': excessive_interlace,
                'timecodes': tearing_timecodes,
                'error': None if success else error_msg[:500],
            }

            glitch_timecodes = sorted({seg['start_tc'] for seg in fragmented_black_segments}) if black_burst_detected else []
            glitch_count = len(fragmented_black_segments) if black_burst_detected else 0
            glitch_result = {
                'has_glitch': bool(black_burst_detected),
                'glitch_count': glitch_count,
                'glitch_details': glitch_details,
                'black_segments': black_segments,
                'freeze_segments': [],
                'timecodes': glitch_timecodes,
                'error': None if success else error_msg[:500],
            }

            result['details']['corrupted_frames'] = corrupted_result
            result['details']['tearing_frames'] = tearing_result
            result['details']['glitch_frames'] = glitch_result
            result['details']['gpu_decode'] = {
                'enabled': self.use_gpu,
                'method': self._hwaccel_method,
                'attempted': bool(hwdecode_args),
                'used': used_gpu,
                'fallback_to_cpu': fallback_to_cpu,
            }
            result['details']['scan_profile'] = self.scan_profile
            result['details']['sample_fps'] = self._get_profile_sampling_fps()

            # 静默截断 / 提前 EOF 中断校验（保守容差，零误报）
            early_eof = False
            truncation_timecodes: List[str] = []
            truncation_info: Dict[str, Any] = {
                'expected_seconds': round(analysis_duration, 3),
                'decoded_seconds': round(analyzer.latest_seconds, 3),
                'early_eof': False,
            }
            if success and not threshold_reached and duration >= 5.0 and analysis_duration >= 5.0:
                if analyzer.latest_seconds > 0.0:
                    tol = (
                        max(12.0, analysis_duration * 0.08)
                        if self.scan_profile == 'turbo'
                        else max(3.5, analysis_duration * 0.03)
                    )
                    if analyzer.latest_seconds < (analysis_duration - tol):
                        early_eof = True
                        truncation_info['early_eof'] = True
                        truncation_info['missing_seconds'] = round(analysis_duration - analyzer.latest_seconds, 3)
                        truncation_timecodes = [format_timecode(analyzer.latest_seconds)]
                elif (
                    analysis_duration >= 10.0
                    and not analyzer.has_tff
                    and not analyzer.has_bff
                    and analyzer.yavg_count == 0
                    and analyzer.progressive_count == 0
                    and len(black_segments) == 0
                ):
                    early_eof = True
                    truncation_info['early_eof'] = True
                    truncation_info['missing_seconds'] = round(analysis_duration, 3)
                    truncation_timecodes = [format_timecode(0.0)]
            result['details']['truncation_check'] = truncation_info

            result['details']['timecodes_summary'] = {
                'bad_frames': self._build_timecode_summary(corrupted_result.get('timecodes', [])),
                'glitch_frames': self._build_timecode_summary(glitch_result.get('timecodes', [])),
                'tearing_frames': self._build_timecode_summary(tearing_result.get('timecodes', [])),
                'truncation': self._build_timecode_summary(truncation_timecodes),
            }

            total_issue_count = (
                max(corrupted_result.get('error_count', 0), len(corrupted_result.get('timecodes', [])))
                + max(glitch_result.get('glitch_count', 0), len(glitch_result.get('timecodes', [])))
                + tearing_result.get('tear_count', 0)
                + (1 if early_eof else 0)
            )
            auto_abort = threshold_reached or total_issue_count >= self.issue_abort_threshold
            result['details']['issue_count'] = total_issue_count
            result['details']['auto_abort'] = auto_abort
            result['details']['scan_seconds'] = round(time.time() - file_start_ts, 3)

            if early_eof:
                result['passed'] = False
                result['issues'].append(
                    f"疑似文件截断/提前中断: 预期检测 {format_timecode(analysis_duration)}，"
                    f"实际仅解码至 {format_timecode(analyzer.latest_seconds)}"
                )

            if corrupted_result['has_corrupted']:
                result['passed'] = False
                issues = []
                if decoding_error_types:
                    tc = self._build_timecode_summary(corrupted_result.get('timecodes', []))
                    issues.append(f"检测到坏帧: {', '.join(decoding_error_types)}" + (f" @ {tc}" if tc else ""))
                if severe_tout:
                    issues.append(f"时间轴异常帧过多: {tout_count} 帧 (占比 {tout_ratio:.1%})")
                if severe_vrep:
                    issues.append(f"重复帧异常过多: {vrep_count} 帧 (占比 {vrep_ratio:.1%})")
                if severe_brng:
                    issues.append(f"亮度范围告警: {brng_count} 帧 (占比 {brng_ratio:.1%})")
                result['issues'].extend(issues)

            if tearing_result['has_tearing']:
                result['passed'] = False
                tc = self._build_timecode_summary(tearing_result.get('timecodes', []))
                if tear_count > 0 and excessive_interlace:
                    msg = f"检测到撕裂帧与过度交错: 撕裂 {tear_count} 个，交错帧 {interlaced_count} / 逐行帧 {progressive_count}"
                elif excessive_interlace:
                    msg = f"检测到过度交错画面: 交错帧 {interlaced_count} / 逐行帧 {progressive_count}"
                else:
                    msg = f"检测到撕裂帧: 异常帧 {tear_count} 个"
                if tc:
                    msg += f" @ {tc}"
                result['issues'].append(msg)

            if glitch_result['has_glitch']:
                result['passed'] = False
                glitch_issue_parts = []
                if black_burst_detected:
                    glitch_issue_parts.append(f"短促黑场异常 {len(fragmented_black_segments)} 处")
                tc = self._build_timecode_summary(glitch_result.get('timecodes', []))
                issue_text = "检测到疑似画面异常"
                if glitch_issue_parts:
                    issue_text += f": {'；'.join(glitch_issue_parts)}"
                if tc:
                    issue_text += f" @ {tc}"
                result['issues'].append(issue_text)

            if auto_abort:
                result['passed'] = False
                if threshold_reached:
                    result['issues'].append(f"实时扫描检测到问题次数达到阈值，已提前中断(阈值={self.issue_abort_threshold})")
                else:
                    result['issues'].append(f"问题数量达到 {total_issue_count} 处，已触发阈值中断(阈值={self.issue_abort_threshold})")

            if not success and not auto_abort:
                result['details']['diagnostics']['failure_stage'] = 'scan'
                result['issues'].append(f"检测过程出现错误: {error_msg[:200]}")
                result['passed'] = False

            return result

        except Exception as e:
            log_crash(f"check_video 异常: {video_path} - {e}", exc_info=True)
            result['passed'] = False
            result['issues'].append(f"检测过程发生异常: {str(e)[:200]}")
            result['details']['exception'] = str(e)
            diagnostics = result['details'].setdefault('diagnostics', {})
            diagnostics['failure_stage'] = 'exception'
            diagnostics['exception'] = str(e)
            result['details']['scan_seconds'] = round(time.time() - file_start_ts, 3)
            return result

    @staticmethod
    def _format_channel_list(channels: List[int]) -> str:
        if not channels:
            return ""
        uniq = sorted(set(int(c) for c in channels))
        if len(uniq) == 1:
            return f"第{uniq[0]}轨"
        # 压缩连续区间如 [1,2,3,4] -> 1-4
        ranges: List[str] = []
        start = prev = uniq[0]
        for ch in uniq[1:]:
            if ch == prev + 1:
                prev = ch
            else:
                ranges.append(f"{start}-{prev}" if start != prev else str(start))
                start = prev = ch
        ranges.append(f"{start}-{prev}" if start != prev else str(start))
        return f"第{','.join(ranges)}轨"

    def _run_streaming_audio_ffmpeg(
        self,
        cmd: List[str],
        stop_event: Optional[threading.Event],
        timeout: int,
        err_analyzer: FFmpegStreamAnalyzer,
        pcm_analyzer: AudioPCMAnalyzer,
        total_duration_seconds: float = 0.0,
        progress_callback=None,
    ) -> Tuple[bool, str, bool]:
        """
        流式执行音频解码：stdout 喂给 AudioPCMAnalyzer，stderr 喂给 FFmpegStreamAnalyzer。
        返回 (success, error_message, cancelled)。
        """
        evt = stop_event if stop_event is not None else self._stop_event
        if evt.is_set() or self._stop_event.is_set():
            return False, "检测被中断", True

        process: Optional[subprocess.Popen] = None
        stderr_thread: Optional[threading.Thread] = None
        cancelled = False
        timed_out = False

        try:
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=(os.name != 'nt'),
            )
            with self._process_lock:
                if evt.is_set() or self._stop_event.is_set():
                    cancelled = True
                else:
                    self._active_processes.add(process)

            if cancelled:
                self._terminate_process(process)
                try:
                    process.wait(timeout=2)
                except Exception:
                    pass
                return False, "检测被中断", True

            stderr_thread = threading.Thread(
                target=self._drain_stream_to_analyzer,
                args=(process.stderr, 'stderr', err_analyzer),
                daemon=True,
            )
            stderr_thread.start()

            # 每次读取约 0.5 秒 PCM 数据，兼顾吞吐与停止响应速度
            bytes_per_sec = max(4, pcm_analyzer.sample_rate * pcm_analyzer.channels * 4)
            read_size = max(65536, min(bytes_per_sec // 2, 4 * 1024 * 1024))
            # 对齐到整帧字节数
            frame_b = pcm_analyzer.channels * 4
            read_size = max(frame_b, (read_size // frame_b) * frame_b)

            start_ts = time.monotonic()
            last_emit = start_ts

            assert process.stdout is not None
            while True:
                if evt.is_set() or self._stop_event.is_set():
                    cancelled = True
                    self._terminate_process(process)
                    break

                if time.monotonic() - start_ts > timeout:
                    timed_out = True
                    self._terminate_process(process)
                    break

                chunk = process.stdout.read(read_size)
                if not chunk:
                    break
                pcm_analyzer.feed_bytes(chunk)

                if progress_callback is not None:
                    now_mono = time.monotonic()
                    if (now_mono - last_emit) >= 0.25:
                        last_emit = now_mono
                        cur_sec = pcm_analyzer.total_frames / pcm_analyzer.sample_rate
                        elapsed_s = max(0.001, now_mono - start_ts)
                        pct = (
                            min(99.5, (cur_sec / total_duration_seconds) * 100.0)
                            if total_duration_seconds > 0
                            else 0.0
                        )
                        try:
                            progress_callback({
                                'stage': 'scan',
                                'current_seconds': cur_sec,
                                'total_seconds': total_duration_seconds,
                                'percent': pct,
                                'timecode': format_timecode(cur_sec),
                                'speed_x': cur_sec / elapsed_s,
                                'fps': 0.0,
                            })
                        except Exception:
                            pass

            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._terminate_process(process)
                try:
                    process.wait(timeout=2)
                except Exception:
                    pass

            if stderr_thread is not None:
                stderr_thread.join(timeout=1.5)

            if cancelled:
                return False, "检测被中断", True
            if timed_out:
                return False, "音频检测执行超时", False

            ok = process.returncode == 0
            err_msg = "" if ok else (
                err_analyzer.get_excerpt('stderr', limit=600)
                or f"FFmpeg 返回非零退出码: {process.returncode}"
            )
            return ok, err_msg, False

        except Exception as e:
            log_crash(f"_run_streaming_audio_ffmpeg 异常: {e}", exc_info=True)
            return False, str(e), False
        finally:
            if process is not None:
                with self._process_lock:
                    self._active_processes.discard(process)
                if process.poll() is None:
                    self._terminate_process(process)
                    try:
                        process.wait(timeout=2)
                    except Exception:
                        pass
                for pipe in (process.stdout, process.stderr):
                    if pipe is not None:
                        try:
                            pipe.close()
                        except Exception:
                            pass

    def check_audio(
        self,
        audio_path: str,
        stop_event=None,
        min_dropout_ms: int = DEFAULT_AUDIO_DROPOUT_MS,
        detect_glitch: bool = True,
        progress_callback=None,
    ) -> Dict[str, Any]:
        """
        专业录音 WAV/BWF 音频文件全片检测：
        1. WAV/RF64 容器结构与物理截断校验
        2. FFprobe 媒体信息读取
        3. FFmpeg 全片无损 s32le PCM 流式解码 + 解码错误校验 + 解码时长一致性校验
        4. 智能中途绝对数字零中断检测（自动排除全程空轨，高亮多轨同步中断）
        5. 可选极端满幅跳变数字坏块/爆音检测
        """
        result: Dict[str, Any] = {
            'file': audio_path,
            'type': 'audio',
            'timestamp': datetime.now().isoformat(),
            'issues': [],
            'details': {},
            'passed': True,
            'cancelled': False,
        }
        file_start_ts = time.time()

        try:
            evt = stop_event if stop_event is not None else self._stop_event
            min_dropout_ms = max(5, int(min_dropout_ms))
            detect_glitch = bool(detect_glitch)

            file_snapshot = self._get_file_snapshot(audio_path)
            file_size_bytes = int(file_snapshot.get('size_bytes') or 0)
            result['details']['diagnostics'] = {
                'file_snapshot': file_snapshot,
                'checker': {
                    'ffmpeg_path': self.ffmpeg_path,
                    'ffprobe_path': self.ffprobe_path,
                    'mode': 'audio',
                    'min_dropout_ms': min_dropout_ms,
                    'detect_glitch': detect_glitch,
                    'workers': self.workers,
                },
            }
            result['details']['scan_window_label'] = "全片扫描（音频）"
            result['details']['truncated_to_scan_window'] = False

            if evt.is_set() or self._stop_event.is_set():
                result['cancelled'] = True
                result['passed'] = False
                result['issues'].append('检测被中断')
                result['details']['scan_seconds'] = round(time.time() - file_start_ts, 3)
                return result

            if progress_callback is not None:
                try:
                    progress_callback({
                        'stage': 'probe',
                        'current_seconds': 0.0,
                        'total_seconds': 0.0,
                        'percent': 0.0,
                        'timecode': '',
                        'speed_x': 0.0,
                        'fps': 0.0,
                    })
                except Exception:
                    pass

            # 1. WAV / RF64 容器头物理完整性校验
            wav_hdr = inspect_wav_header(audio_path)
            result['details']['wav_header'] = wav_hdr
            if wav_hdr.get('is_wav') and not wav_hdr.get('valid'):
                result['passed'] = False
                result['issues'].extend(wav_hdr.get('issues') or ['WAV 文件头结构异常'])

            # 2. FFprobe 探测音频流信息
            info = self.get_media_info(audio_path, evt)
            result['details']['media_info'] = info
            result['details']['diagnostics']['probe'] = {
                'success': info.get('probe_success'),
                'timeout_seconds': info.get('probe_timeout_seconds'),
                'command': info.get('probe_command'),
                'command_display': info.get('probe_command_display'),
                'stdout_excerpt': info.get('probe_stdout_excerpt', ''),
                'stderr_excerpt': info.get('probe_stderr_excerpt', ''),
                'error': info.get('error'),
            }

            if info.get('cancelled') or evt.is_set() or self._stop_event.is_set():
                result['cancelled'] = True
                result['passed'] = False
                result['issues'] = ['检测被中断']
                result['details']['scan_seconds'] = round(time.time() - file_start_ts, 3)
                return result

            if info.get('error') or not info.get('audio_codec'):
                result['details']['diagnostics']['failure_stage'] = 'probe'
                err_detail = info.get('error') or '未检测到有效音频流'
                msg = f"无法读取音频文件信息: {err_detail}"
                if msg not in result['issues']:
                    result['issues'].append(msg)
                result['passed'] = False
                result['details']['scan_seconds'] = round(time.time() - file_start_ts, 3)
                return result

            sample_rate = int(info.get('sample_rate') or wav_hdr.get('sample_rate') or 48000)
            channels = int(info.get('channels') or wav_hdr.get('channels') or 1)
            duration = float(info.get('duration') or info.get('audio_duration') or 0.0)
            result['details']['analysis_duration_seconds'] = round(duration, 3)

            # 3. 全片无损 s32le PCM 流式解码与中断/坏块分析
            cmd = [
                self.ffmpeg_path,
                '-nostdin',
                '-v', 'warning',
                '-threads', str(max(1, min(4, self.ffmpeg_threads))),
                '-err_detect', 'crccheck+bitstream+buffer+careful',
                '-i', audio_path,
                '-vn', '-sn', '-dn',
                '-f', 's32le',
                '-acodec', 'pcm_s32le',
                'pipe:1',
            ]
            audio_timeout = max(300, int(duration * 0.5) + 180 + int(self._get_file_size_gb(file_size_bytes) * 60))
            audio_timeout = min(7200, audio_timeout)

            err_analyzer = FFmpegStreamAnalyzer(
                issue_stop_threshold=0,
                input_path=audio_path,
                total_duration_seconds=duration,
            )
            pcm_analyzer = AudioPCMAnalyzer(
                sample_rate=sample_rate,
                channels=channels,
                min_dropout_ms=min_dropout_ms,
                detect_glitch=detect_glitch,
            )

            success, error_msg, cancelled = self._run_streaming_audio_ffmpeg(
                cmd=cmd,
                stop_event=evt,
                timeout=audio_timeout,
                err_analyzer=err_analyzer,
                pcm_analyzer=pcm_analyzer,
                total_duration_seconds=duration,
                progress_callback=progress_callback,
            )

            result['details']['diagnostics']['scan'] = {
                'command': cmd,
                'command_display': self._command_display(cmd),
                'timeout_seconds': audio_timeout,
                'success': success,
                'cancelled': cancelled,
                'stderr_excerpt': err_analyzer.get_excerpt('stderr'),
            }

            if cancelled or evt.is_set() or self._stop_event.is_set():
                result['cancelled'] = True
                result['passed'] = False
                result['issues'] = ['检测被中断']
                result['details']['scan_seconds'] = round(time.time() - file_start_ts, 3)
                return result

            pcm_summary = pcm_analyzer.finalize()
            decoded_seconds = float(pcm_summary['decoded_seconds'])
            decoding_error_types = sorted(err_analyzer.decoding_error_types)
            corrupted_timecodes = sorted(err_analyzer.corrupted_timecodes)

            # 校验实际解码时长 vs 声明时长（抓静默截断/播放提前中断）
            early_eof = False
            truncation_timecodes: List[str] = []
            if duration >= 2.0:
                tol = max(1.5, duration * 0.02)
                if decoded_seconds < (duration - tol):
                    early_eof = True
                    truncation_timecodes = [format_timecode(decoded_seconds)]

            dropouts = pcm_summary['dropouts']
            glitches = pcm_summary['glitches']
            all_zero = bool(pcm_summary['all_channels_zero'])

            dropout_timecodes = sorted({d['start_tc'] for d in dropouts})
            glitch_timecodes = sorted({g['start_tc'] for g in glitches})

            result['details']['audio_analysis'] = {
                **pcm_summary,
                'min_dropout_ms': min_dropout_ms,
                'detect_glitch': detect_glitch,
                'decoding_error_types': decoding_error_types,
                'decoding_error_lines': err_analyzer.decoding_error_lines,
                'early_eof': early_eof,
                'expected_seconds': round(duration, 3),
            }
            result['details']['truncation_check'] = {
                'expected_seconds': round(duration, 3),
                'decoded_seconds': round(decoded_seconds, 3),
                'early_eof': early_eof,
            }
            result['details']['timecodes_summary'] = {
                'audio_dropouts': self._build_timecode_summary(dropout_timecodes),
                'audio_glitches': self._build_timecode_summary(glitch_timecodes),
                'bad_frames': self._build_timecode_summary(corrupted_timecodes),
                'truncation': self._build_timecode_summary(truncation_timecodes),
            }

            if decoding_error_types:
                result['passed'] = False
                tc = self._build_timecode_summary(corrupted_timecodes)
                result['issues'].append(
                    f"音频解码错误: {', '.join(decoding_error_types)}" + (f" @ {tc}" if tc else "")
                )

            if early_eof:
                result['passed'] = False
                result['issues'].append(
                    f"音频疑似截断/提前中断: 声明时长 {format_timecode(duration)}，"
                    f"实际仅解码至 {format_timecode(decoded_seconds)}"
                )

            if all_zero:
                result['passed'] = False
                result['issues'].append(
                    f"全轨全零无信号 ({channels} 轨全程为绝对 0，疑似全零填充损坏或未录入声音)"
                )

            if dropouts:
                result['passed'] = False
                sync_dropouts = [d for d in dropouts if d.get('multi_track_sync')]
                single_dropouts = [d for d in dropouts if not d.get('multi_track_sync')]
                if sync_dropouts:
                    sample_parts = [
                        f"{self._format_channel_list(d['channels'])}@{d['start_tc']}({d['duration']:.3f}s)"
                        for d in sync_dropouts[:3]
                    ]
                    more = f" 等共{len(sync_dropouts)}处" if len(sync_dropouts) > 3 else ""
                    result['issues'].append(
                        f"检测到多轨同步数字零中断 {len(sync_dropouts)} 处: {', '.join(sample_parts)}{more}"
                    )
                if single_dropouts:
                    sample_parts = [
                        f"{self._format_channel_list(d['channels'])}@{d['start_tc']}({d['duration']:.3f}s)"
                        for d in single_dropouts[:3]
                    ]
                    more = f" 等共{len(single_dropouts)}处" if len(single_dropouts) > 3 else ""
                    result['issues'].append(
                        f"检测到单轨数字零中断 {len(single_dropouts)} 处: {', '.join(sample_parts)}{more}"
                    )

            if glitches:
                result['passed'] = False
                sample_parts = [f"第{g['channel']}轨@{g['start_tc']}" for g in glitches[:4]]
                more = f" 等共{len(glitches)}处" if len(glitches) > 4 else ""
                result['issues'].append(
                    f"检测到疑似数字爆音/坏块白噪 {len(glitches)} 处: {', '.join(sample_parts)}{more}"
                )

            if not success:
                result['passed'] = False
                result['details']['diagnostics']['failure_stage'] = 'scan'
                result['issues'].append(f"音频解码过程报错: {error_msg[:200]}")

            result['details']['issue_count'] = (
                len(dropouts)
                + len(glitches)
                + err_analyzer.decoding_error_lines
                + (1 if early_eof else 0)
                + (1 if all_zero else 0)
                + (len(wav_hdr.get('issues') or []) if wav_hdr.get('is_wav') and not wav_hdr.get('valid') else 0)
            )
            result['details']['scan_seconds'] = round(time.time() - file_start_ts, 3)
            return result

        except Exception as e:
            log_crash(f"check_audio 异常: {audio_path} - {e}", exc_info=True)
            result['passed'] = False
            result['issues'].append(f"音频检测发生异常: {str(e)[:200]}")
            result['details']['exception'] = str(e)
            diagnostics = result['details'].setdefault('diagnostics', {})
            diagnostics['failure_stage'] = 'exception'
            diagnostics['exception'] = str(e)
            result['details']['scan_seconds'] = round(time.time() - file_start_ts, 3)
            return result

    def check_file(
        self,
        file_path: str,
        stop_event=None,
        max_scan_minutes: Any = _UNSET,
        progress_callback=None,
    ) -> Dict[str, Any]:
        """自动检测文件类型并检查（支持视频与音频文件）"""
        path = Path(file_path)

        if not path.exists():
            return {
                'file': file_path,
                'type': 'unknown',
                'timestamp': datetime.now().isoformat(),
                'issues': ['文件不存在'],
                'details': {},
                'passed': False,
                'cancelled': False,
            }

        ext = path.suffix.lower()
        if path.name.startswith('.'):
            return {
                'file': file_path,
                'type': 'unknown',
                'timestamp': datetime.now().isoformat(),
                'issues': [f'已忽略隐藏文件: {path.name}'],
                'details': {},
                'passed': True,
                'cancelled': False,
            }

        if ext in VIDEO_EXTENSIONS:
            return self.check_video(
                file_path,
                stop_event,
                max_scan_minutes=max_scan_minutes,
                progress_callback=progress_callback,
            )

        if ext in AUDIO_EXTENSIONS:
            return self.check_audio(
                file_path,
                stop_event,
                progress_callback=progress_callback,
            )

        info = self.get_media_info(file_path, stop_event)
        if info.get('cancelled'):
            return {
                'file': file_path,
                'type': 'unknown',
                'timestamp': datetime.now().isoformat(),
                'issues': ['检测被中断'],
                'details': {},
                'passed': False,
                'cancelled': True,
            }
        if info.get('video_codec'):
            return self.check_video(
                file_path,
                stop_event,
                max_scan_minutes=max_scan_minutes,
                progress_callback=progress_callback,
            )
        if info.get('audio_codec'):
            return self.check_audio(
                file_path,
                stop_event,
                progress_callback=progress_callback,
            )
        return {
            'file': file_path,
            'type': 'unknown',
            'timestamp': datetime.now().isoformat(),
            'issues': [f'不支持的文件格式: {ext}'],
            'details': {},
            'passed': False,
            'cancelled': False,
        }

    def scan_audio_directory(
        self,
        directory: str,
        recursive: bool = True,
        stop_event=None,
        min_dropout_ms: int = DEFAULT_AUDIO_DROPOUT_MS,
        detect_glitch: bool = True,
    ) -> List[Dict[str, Any]]:
        """扫描目录中的 WAV/BWF 录音文件（支持多线程并发）"""
        path = Path(directory)
        if not path.exists():
            print(f"错误: 目录不存在 - {directory}")
            return []

        evt = stop_event if stop_event is not None else self._stop_event
        files = collect_audio_files(directory, recursive=recursive, stop_event=evt, wav_only=True)
        if not files:
            print(f"未找到 WAV 音频文件: {directory}")
            return []

        print(
            f"\n找到 {len(files)} 个 WAV 音频文件,开始全片检查 "
            f"(并发={self.workers}, 掉零阈值={min_dropout_ms}ms, 爆音检测={'开' if detect_glitch else '关'})...\n"
        )

        results: List[Dict[str, Any]] = []
        print_lock = threading.Lock()
        completed = 0

        def _process_one(file_path: str) -> Dict[str, Any]:
            try:
                return self.check_audio(
                    file_path,
                    evt,
                    min_dropout_ms=min_dropout_ms,
                    detect_glitch=detect_glitch,
                )
            except Exception as e:
                return {
                    'file': file_path,
                    'type': 'audio',
                    'timestamp': datetime.now().isoformat(),
                    'issues': [f'检查失败: {e}'],
                    'details': {},
                    'passed': False,
                    'cancelled': False,
                }

        if self.workers <= 1 or len(files) <= 1:
            for file_path in files:
                if evt.is_set():
                    print("\n扫描已停止")
                    break
                result = _process_one(file_path)
                results.append(result)
                completed += 1
                status = "✓" if result['passed'] else ("⊘" if result.get('cancelled') else "✗")
                print(f"[{completed}/{len(files)}] {status} {Path(file_path).name}")
                if not result['passed']:
                    for issue in result['issues']:
                        print(f"    ⚠ {issue}")
        else:
            executor = ThreadPoolExecutor(max_workers=self.workers)
            try:
                futures = {executor.submit(_process_one, fp): fp for fp in files}
                for future in as_completed(futures):
                    file_path = futures[future]
                    if evt.is_set():
                        break
                    try:
                        result = future.result()
                    except Exception as e:
                        result = {
                            'file': file_path,
                            'type': 'audio',
                            'timestamp': datetime.now().isoformat(),
                            'issues': [f'检查失败: {e}'],
                            'details': {},
                            'passed': False,
                            'cancelled': False,
                        }
                    results.append(result)
                    with print_lock:
                        completed += 1
                        status = "✓" if result['passed'] else ("⊘" if result.get('cancelled') else "✗")
                        print(f"[{completed}/{len(files)}] {status} {Path(file_path).name}")
                        if not result['passed']:
                            for issue in result['issues']:
                                print(f"    ⚠ {issue}")
            finally:
                executor.shutdown(wait=not evt.is_set(), cancel_futures=evt.is_set())

        return results

    def scan_directory(self, directory: str, recursive: bool = True, stop_event=None) -> List[Dict[str, Any]]:
        """扫描目录中的所有媒体文件（支持多线程并发）"""
        path = Path(directory)
        if not path.exists():
            print(f"错误: 目录不存在 - {directory}")
            return []

        evt = stop_event if stop_event is not None else self._stop_event
        files = collect_video_files(directory, recursive=recursive, stop_event=evt)
        if not files:
            print(f"未找到视频文件: {directory}")
            return []

        print(
            f"\n找到 {len(files)} 个视频文件,开始检查 "
            f"(并发={self.workers}, 档位={self.scan_profile}, 时长={format_scan_window_label(self.max_scan_minutes)})...\n"
        )

        results: List[Dict[str, Any]] = []
        print_lock = threading.Lock()
        completed = 0

        def _process_one(file_path: str) -> Dict[str, Any]:
            try:
                return self.check_file(file_path, evt)
            except Exception as e:
                return {
                    'file': file_path,
                    'type': 'unknown',
                    'timestamp': datetime.now().isoformat(),
                    'issues': [f'检查失败: {e}'],
                    'details': {},
                    'passed': False,
                    'cancelled': False,
                }

        if self.workers <= 1 or len(files) <= 1:
            for file_path in files:
                if evt.is_set():
                    print("\n扫描已停止")
                    break
                result = _process_one(file_path)
                results.append(result)
                completed += 1
                status = "✓" if result['passed'] else ("⊘" if result.get('cancelled') else "✗")
                print(f"[{completed}/{len(files)}] {status} {Path(file_path).name}")
                if not result['passed']:
                    for issue in result['issues']:
                        print(f"    ⚠ {issue}")
        else:
            executor = ThreadPoolExecutor(max_workers=self.workers)
            try:
                futures = {executor.submit(_process_one, fp): fp for fp in files}
                for future in as_completed(futures):
                    file_path = futures[future]
                    if evt.is_set():
                        break
                    try:
                        result = future.result()
                    except Exception as e:
                        result = {
                            'file': file_path,
                            'type': 'unknown',
                            'timestamp': datetime.now().isoformat(),
                            'issues': [f'检查失败: {e}'],
                            'details': {},
                            'passed': False,
                            'cancelled': False,
                        }
                    results.append(result)
                    with print_lock:
                        completed += 1
                        status = "✓" if result['passed'] else ("⊘" if result.get('cancelled') else "✗")
                        print(f"[{completed}/{len(files)}] {status} {Path(file_path).name}")
                        if not result['passed']:
                            for issue in result['issues']:
                                print(f"    ⚠ {issue}")
            finally:
                executor.shutdown(wait=not evt.is_set(), cancel_futures=evt.is_set())

        return results


def generate_report(results: List[Dict[str, Any]], output_file: Optional[str] = None) -> str:
    """生成检查报告"""
    total = len(results)
    passed = sum(1 for r in results if r.get('passed'))
    cancelled = sum(1 for r in results if r.get('cancelled'))
    failed = total - passed - cancelled
    truncated_count = sum(1 for r in results if r.get('details', {}).get('truncated_to_scan_window'))

    window_labels = sorted({
        r.get('details', {}).get('scan_window_label')
        for r in results
        if r.get('details', {}).get('scan_window_label')
    })

    report_lines = [
        "=" * 80,
        "媒体素材质量检测报告",
        f"生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "=" * 80,
        "",
        f"总计: {total} 个文件",
        f"通过: {passed} 个",
        f"问题: {failed} 个",
    ]
    if cancelled > 0:
        report_lines.append(f"已中断: {cancelled} 个")
    if window_labels:
        report_lines.append(f"单条扫描时长策略: {', '.join(window_labels)}")
    if truncated_count > 0:
        report_lines.append(f"按时长上限截断扫描的文件: {truncated_count} 个（仅检测了片头指定时长，非全片）")
    report_lines.append("")

    if failed > 0:
        report_lines.extend([
            "-" * 80,
            "问题文件详情:",
            "-" * 80,
        ])

        for result in results:
            if not result.get('passed') and not result.get('cancelled'):
                report_lines.append(f"\n文件: {result['file']}")
                report_lines.append(f"类型: {result.get('type', 'unknown')}")
                details = result.get('details', {})
                if details.get('scan_window_label'):
                    trunc_note = "（已截断）" if details.get('truncated_to_scan_window') else "（已覆盖全片）"
                    report_lines.append(f"扫描范围: {details['scan_window_label']} {trunc_note}")

                if result.get('issues'):
                    report_lines.append("问题:")
                    for issue in result['issues']:
                        report_lines.append(f"  - {issue}")
                timecodes = details.get('timecodes_summary', {})
                if any(timecodes.values()):
                    report_lines.append("时间码:")
                    if timecodes.get('audio_dropouts'):
                        report_lines.append(f"  - 音频数字零中断: {timecodes['audio_dropouts']}")
                    if timecodes.get('audio_glitches'):
                        report_lines.append(f"  - 音频爆音/坏块: {timecodes['audio_glitches']}")
                    if timecodes.get('bad_frames'):
                        report_lines.append(f"  - 坏帧/解码错误: {timecodes['bad_frames']}")
                    if timecodes.get('glitch_frames'):
                        report_lines.append(f"  - 花帧: {timecodes['glitch_frames']}")
                    if timecodes.get('tearing_frames'):
                        report_lines.append(f"  - 撕裂帧: {timecodes['tearing_frames']}")
                    if timecodes.get('truncation'):
                        report_lines.append(f"  - 截断/提前中断: {timecodes['truncation']}")

    report_lines.extend([
        "",
        "=" * 80,
        "检测完成",
        "=" * 80,
    ])

    report = "\n".join(report_lines)

    if output_file:
        with open(output_file, 'w', encoding='utf-8') as f:
            f.write(report)
        print(f"\n报告已保存至: {output_file}")
    else:
        print("\n" + report)

    return report


def main():
    """主函数"""
    parser = argparse.ArgumentParser(
        description='媒体素材质量检测工具 - 快速检测视频坏帧、花帧、撕裂帧等问题',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  # 检查单个文件（默认扫描前 5 分钟）
  python3 media_checker.py video.mp4

  # 扫描目录，每条最多扫描 15 分钟
  python3 media_checker.py /path/to/media -r --max-scan-minutes 15

  # 全片扫描并生成报告
  python3 media_checker.py /path/to/media -r --max-scan-minutes 0 -o report.txt
        """
    )

    parser.add_argument('path', help='媒体文件或目录路径')
    parser.add_argument('-r', '--recursive', action='store_true', help='递归扫描子目录')
    parser.add_argument('-o', '--output', help='报告输出文件路径')
    parser.add_argument('-w', '--workers', type=int, default=4,
                        help='并发工作线程数(默认4)')
    parser.add_argument('--scan-profile', choices=['turbo', 'fast', 'balanced', 'full'], default='fast',
                        help='扫描速度档位: turbo(极速仅关键帧), fast(快速跳B帧), balanced(均衡全帧), full(深度全分辨率)')
    parser.add_argument('--ffmpeg-threads', type=int, default=None,
                        help='单个 FFmpeg 进程线程数（默认按 CPU 核心数与并发数自动分配）')
    parser.add_argument('--max-scan-minutes', type=int, default=DEFAULT_SCAN_MINUTES,
                        help='单条视频扫描时长上限(1-90分钟，0表示全片不限时长，默认5分钟)')
    parser.add_argument('--issue-abort-threshold', type=int, default=10,
                        help='问题数达到阈值后提前中断当前视频扫描并直接报告(默认10)')
    parser.add_argument('--use-gpu', action='store_true',
                        help='启用GPU硬件加速(默认关闭)')
    parser.add_argument('--media-type', choices=['video', 'audio'], default='video',
                        help='目录扫描时的素材类型: video(视频，默认) 或 audio(WAV/BWF 录音文件)')
    parser.add_argument('--min-dropout-ms', type=int, default=DEFAULT_AUDIO_DROPOUT_MS,
                        help='音频数字零中断最短判定时长(毫秒，默认20)')
    parser.add_argument('--no-audio-glitch', action='store_true',
                        help='关闭音频数字爆音/坏块白噪检测')
    parser.add_argument('-j', '--json', action='store_true',
                        help='输出JSON格式结果')

    args = parser.parse_args()

    try:
        checker = MediaChecker(
            workers=args.workers,
            use_gpu=args.use_gpu,
            scan_profile=args.scan_profile,
            issue_abort_threshold=args.issue_abort_threshold,
            max_scan_minutes=args.max_scan_minutes,
            ffmpeg_threads=args.ffmpeg_threads,
        )

        path = Path(args.path)

        if path.is_file():
            if path.suffix.lower() in AUDIO_EXTENSIONS or args.media_type == 'audio':
                result = checker.check_audio(
                    str(path),
                    min_dropout_ms=args.min_dropout_ms,
                    detect_glitch=not args.no_audio_glitch,
                )
            else:
                result = checker.check_file(str(path))
            results = [result]

            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                generate_report(results, args.output)
        elif path.is_dir():
            if args.media_type == 'audio':
                results = checker.scan_audio_directory(
                    str(path),
                    args.recursive,
                    min_dropout_ms=args.min_dropout_ms,
                    detect_glitch=not args.no_audio_glitch,
                )
            else:
                results = checker.scan_directory(str(path), args.recursive)

            if args.json:
                print(json.dumps(results, indent=2, ensure_ascii=False))
            else:
                generate_report(results, args.output)
        else:
            print(f"错误: 路径不存在 - {args.path}")
            sys.exit(1)

        if any(not r['passed'] for r in results):
            sys.exit(1)
        sys.exit(0)

    except Exception as e:
        print(f"错误: {e}")
        sys.exit(1)


if __name__ == '__main__':
    main()
