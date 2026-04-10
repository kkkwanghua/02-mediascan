#!/usr/bin/env python3
"""
媒体素材质量检测工具
支持检测:
- 视频文件: 坏帧、花帧、撕裂帧

使用 FFmpeg 进行高效处理,速度极快
"""

import os
import sys
import json
import subprocess
import argparse
from pathlib import Path
from typing import List, Dict, Any, Tuple, Optional
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import re
import threading
import time
import signal
import platform
import selectors
import traceback
import gc
import shlex

# 崩溃日志文件路径
CRASH_LOG_FILE = Path(__file__).parent / "crash_log.txt"

def log_crash(message: str, exc_info=None):
    """记录崩溃信息到文件"""
    try:
        timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]
        with open(CRASH_LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(f"\n{'='*80}\n")
            f.write(f"[{timestamp}] CRASH: {message}\n")
            if exc_info:
                f.write(traceback.format_exc())
            f.write(f"{'='*80}\n")
    except Exception:
        pass


class MediaChecker:
    """媒体文件质量检测器"""
    
    def __init__(self, 
                 error_threshold: float = 0.1,
                 workers: int = 4,
                 use_gpu: bool = False,
                 scan_profile: str = 'fast',
                 issue_abort_threshold: int = 10):
        """
        初始化检测器
        
        Args:
            error_threshold: 错误帧阈值比例 (0-1), 超过此比例则判定有问题
            workers: 并发工作线程数
            use_gpu: 是否启用GPU硬件加速
        """
        self.error_threshold = error_threshold
        self.workers = workers
        self.use_gpu = use_gpu
        self.scan_profile = self._normalize_scan_profile(scan_profile)
        self.issue_abort_threshold = max(1, int(issue_abort_threshold))
        
        # 查找 FFmpeg 路径
        self.ffmpeg_path = self._find_ffmpeg()
        self.ffprobe_path = self._find_ffprobe()
        
        # 保存当前运行的进程，用于停止
        self._current_process = None
        self._stop_event = threading.Event()
        self._process_lock = threading.Lock()
        
        # GPU加速支持
        self._hwaccel_method = None
        self._available_decoders = set()
        
        # 检查 FFmpeg 是否可用
        self._check_ffmpeg()
        
        # 检测GPU加速支持
        if self.use_gpu:
            self._detect_gpu_support()

    def _normalize_scan_profile(self, scan_profile: str) -> str:
        if not scan_profile:
            return 'fast'
        profile = str(scan_profile).lower()
        if profile in {'fast', 'balanced', 'full'}:
            return profile
        return 'fast'
    
    def _find_ffmpeg(self) -> str:
        """寻找 FFmpeg 可执行文件路径"""
        # 优先使用项目内的 .ffmpeg/ffmpeg
        bundled_path = Path(__file__).parent / ".ffmpeg" / "ffmpeg"
        if bundled_path.exists():
            # 确保有执行权限
            if os.name != 'nt' and not os.access(bundled_path, os.X_OK):
                try:
                    os.chmod(bundled_path, 0o755)
                except Exception:
                    pass
            return str(bundled_path)
        
        # 其次尝试系统路径
        return "ffmpeg"

    def _find_ffprobe(self) -> str:
        """寻找 FFprobe 可执行文件路径"""
        # 优先使用项目内的 .ffmpeg/ffprobe
        bundled_path = Path(__file__).parent / ".ffmpeg" / "ffprobe"
        if bundled_path.exists():
            # 确保有执行权限
            if os.name != 'nt' and not os.access(bundled_path, os.X_OK):
                try:
                    os.chmod(bundled_path, 0o755)
                except Exception:
                    pass
            return str(bundled_path)
        
        # 其次尝试系统路径
        return "ffprobe"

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
            # 获取所有支持的加速方法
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
            self._available_decoders = set(re.findall(r'^\s*[VASFT\.]+\s+([a-zA-Z0-9_]+)\s+', decoder_result.stdout, re.MULTILINE))
            
            # macOS - Video Toolbox (最快)
            if system == 'Darwin':
                if 'videotoolbox' in hwaccels:
                    self._hwaccel_method = 'videotoolbox'
                    print("检测到 Video Toolbox 硬件加速能力")
                else:
                    print("Video Toolbox 不可用，使用CPU解码")
            
            # Linux/Windows - CUDA (NVIDIA), QSV (Intel), VAAPI, D3D11VA
            else:
                # 优先级排序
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
        """获取硬件加速参数"""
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
        if self.scan_profile == 'fast':
            return 3
        if self.scan_profile == 'balanced':
            return 5
        return None

    def _get_filter_chain(self) -> str:
        if self.scan_profile == 'full':
            return 'blackdetect=d=0.08:pix_th=0.10,signalstats=stat=tout+vrep+brng,idet,metadata=print:file=-'
        if self.scan_profile == 'balanced':
            return 'fps=5,scale=1280:-2:flags=fast_bilinear,blackdetect=d=0.08:pix_th=0.10,signalstats=stat=tout+vrep+brng,idet,metadata=print:file=-'
        return 'fps=3,scale=960:-2:flags=fast_bilinear,blackdetect=d=0.10:pix_th=0.10,idet,metadata=print:file=-'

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
            return min(7200, max(1200, int(duration * 1.2) + 60) + size_bonus)
        if self.scan_profile == 'balanced':
            return min(5400, max(300, int(duration * 0.5) + 30) + size_bonus)
        # fast 模式：最小300秒，给并发处理更多时间
        return min(3600, max(300, int(duration * 0.25) + 60) + size_bonus)

    def _format_timecode(self, seconds: float) -> str:
        seconds = max(0.0, float(seconds))
        h = int(seconds // 3600)
        m = int((seconds % 3600) // 60)
        s = seconds % 60
        return f"{h:02d}:{m:02d}:{s:06.3f}"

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
        snapshot = {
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
    
    def stop(self):
        """停止当前检测"""
        self._stop_event.set()
        with self._process_lock:
            process = self._current_process
        if process:
            self._terminate_process(process)

    def _terminate_process(self, process: subprocess.Popen):
        """彻底终止进程及其子进程"""
        try:
            if os.name != 'nt':
                try:
                    pgid = os.getpgid(process.pid)
                    # 直接使用 SIGKILL 强制终止，不等待
                    os.killpg(pgid, signal.SIGKILL)
                except OSError:
                    pass
            else:
                process.kill()
        except Exception:
            try:
                process.kill()
            except Exception:
                pass
    
    def _run_ffmpeg_interruptible(
        self,
        cmd: List[str],
        stop_event,
        timeout: int = 300,
        issue_stop_patterns: Optional[List[re.Pattern]] = None,
        issue_stop_threshold: Optional[int] = None
    ) -> Tuple[bool, str, str, bool]:
        """
        执行 FFmpeg 命令，支持中断
        
        Args:
            cmd: FFmpeg 命令列表
            stop_event: 停止事件
            timeout: 超时时间(秒)
        
        Returns:
            (success, stdout, stderr, threshold_reached)
        """
        try:
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                start_new_session=(os.name != 'nt')
            )
            with self._process_lock:
                self._current_process = process
            start_ts = time.time()
            threshold_reached = False

            if issue_stop_patterns and issue_stop_threshold and issue_stop_threshold > 0:
                stdout_chunks = []
                stderr_chunks = []
                issue_count = 0
                
                # 内存保护：限制缓存的行数
                MAX_CHUNKS = 10000
                
                sel = selectors.DefaultSelector()
                if process.stdout:
                    sel.register(process.stdout, selectors.EVENT_READ, data='stdout')
                if process.stderr:
                    sel.register(process.stderr, selectors.EVENT_READ, data='stderr')

                while True:
                    if stop_event and stop_event.is_set():
                        self._terminate_process(process)
                        break

                    if time.time() - start_ts > timeout:
                        self._terminate_process(process)
                        break

                    events = sel.select(timeout=0.2)
                    if not events and process.poll() is not None:
                        break

                    for key, _ in events:
                        try:
                            line = key.fileobj.readline()
                        except Exception:
                            line = ''
                        if line == '':
                            try:
                                sel.unregister(key.fileobj)
                            except Exception:
                                pass
                            continue

                        if key.data == 'stdout':
                            # 内存保护：限制缓存大小
                            if len(stdout_chunks) < MAX_CHUNKS:
                                stdout_chunks.append(line)
                            for pattern in issue_stop_patterns:
                                if pattern.search(line):
                                    issue_count += 1
                                    break
                        else:
                            if len(stderr_chunks) < MAX_CHUNKS:
                                stderr_chunks.append(line)
                            for pattern in issue_stop_patterns:
                                if pattern.search(line):
                                    issue_count += 1
                                    break
                            if issue_count >= issue_stop_threshold:
                                threshold_reached = True
                                self._terminate_process(process)
                                break

                    if threshold_reached:
                        break

                try:
                    rest_stdout, rest_stderr = process.communicate(timeout=1)
                except Exception as e:
                    log_crash(f"process.communicate failed: {e}")
                    rest_stdout, rest_stderr = "", ""

                # 限制追加的内容大小
                if len(rest_stdout) < 100000:
                    stdout_chunks.append(rest_stdout)
                if len(rest_stderr) < 100000:
                    stderr_chunks.append(rest_stderr)
                if threshold_reached:
                    stderr_chunks.append(f"\n扫描因问题数超过阈值({issue_stop_threshold})被提前中断\n")

                with self._process_lock:
                    if self._current_process == process:
                        self._current_process = None

                # 尝试清理内存
                gc.collect()

                if stop_event and stop_event.is_set():
                    return False, "".join(stdout_chunks), "检测被中断", threshold_reached
                if time.time() - start_ts > timeout:
                    return False, "".join(stdout_chunks), "命令执行超时", threshold_reached
                return process.returncode == 0 and not threshold_reached, "".join(stdout_chunks), "".join(stderr_chunks), threshold_reached
            
            while True:
                if stop_event and stop_event.is_set():
                    self._terminate_process(process)
                    try:
                        stdout, stderr = process.communicate(timeout=1)
                    except Exception:
                        stdout, stderr = "", ""
                    with self._process_lock:
                        if self._current_process == process:
                            self._current_process = None
                    return False, stdout, "检测被中断", False

                if time.time() - start_ts > timeout:
                    self._terminate_process(process)
                    try:
                        stdout, stderr = process.communicate(timeout=1)
                    except Exception:
                        stdout, stderr = "", ""
                    with self._process_lock:
                        if self._current_process == process:
                            self._current_process = None
                    return False, stdout, "命令执行超时", False

                try:
                    stdout, stderr = process.communicate(timeout=0.2)
                    with self._process_lock:
                        if self._current_process == process:
                            self._current_process = None
                    return process.returncode == 0, stdout, stderr, False
                except subprocess.TimeoutExpired:
                    continue
                
        except Exception as e:
            log_crash(f"_run_ffmpeg_interruptible 异常: {e}", exc_info=True)
            with self._process_lock:
                self._current_process = None
            return False, "", str(e), False
    
    def get_media_info(self, media_path: str, stop_event=None) -> Dict[str, Any]:
        """
        获取媒体文件信息
        
        Args:
            media_path: 媒体文件路径
        
        Returns:
            {
                'duration': float,
                'video_codec': str,
                'audio_codec': str,
                'width': int,
                'height': int,
                'fps': float,
                'bit_rate': int,
                'error': str or None
            }
        """
        try:
            file_size_bytes = Path(media_path).stat().st_size
        except Exception:
            file_size_bytes = 0
        probe_timeout = self._get_probe_timeout(file_size_bytes)

        cmd = [
            self.ffprobe_path,
            '-v', 'error',
            '-show_entries', 'format=duration,bit_rate:stream=codec_name,codec_type,width,height,r_frame_rate',
            '-of', 'json',
            media_path
        ]
        
        try:
            evt = stop_event if stop_event else self._stop_event
            success, stdout, stderr, _ = self._run_ffmpeg_interruptible(cmd, evt, timeout=probe_timeout)
            if not success:
                return {
                    'duration': None,
                    'video_codec': None,
                    'audio_codec': None,
                    'width': None,
                    'height': None,
                    'fps': None,
                    'bit_rate': None,
                    'error': stderr,
                    'probe_success': False,
                    'probe_timeout_seconds': probe_timeout,
                    'probe_command': cmd,
                    'probe_command_display': self._command_display(cmd),
                    'probe_stdout_excerpt': self._truncate_text(stdout),
                    'probe_stderr_excerpt': self._truncate_text(stderr),
                }
            
            data = json.loads(stdout)
            info = {
                'duration': float(data['format'].get('duration', 0)),
                'bit_rate': int(data['format'].get('bit_rate', 0)),
                'video_codec': None,
                'audio_codec': None,
                'width': None,
                'height': None,
                'fps': None,
                'error': None,
                'probe_success': True,
                'probe_timeout_seconds': probe_timeout,
                'probe_command': cmd,
                'probe_command_display': self._command_display(cmd),
            }
            
            for stream in data.get('streams', []):
                if stream.get('codec_type') == 'video':
                    info['video_codec'] = stream.get('codec_name')
                    info['width'] = stream.get('width')
                    info['height'] = stream.get('height')
                    
                    fps_str = stream.get('r_frame_rate', '0/1')
                    if '/' in fps_str:
                        num, den = fps_str.split('/')
                        info['fps'] = float(num) / float(den) if float(den) != 0 else 0
                    
                elif stream.get('codec_type') == 'audio':
                    info['audio_codec'] = stream.get('codec_name')
            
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
                'error': str(e),
                'probe_success': False,
                'probe_timeout_seconds': probe_timeout,
                'probe_command': cmd,
                'probe_command_display': self._command_display(cmd),
            }
    
    def check_video(self, video_path: str, stop_event=None) -> Dict[str, Any]:
        result = {
            'file': video_path,
            'type': 'video',
            'timestamp': datetime.now().isoformat(),
            'issues': [],
            'details': {},
            'passed': True
        }
        file_start_ts = time.time()
        
        try:  # 添加顶层异常捕获
            evt = stop_event if stop_event else self._stop_event
            result['details']['diagnostics'] = {
                'file_snapshot': self._get_file_snapshot(video_path),
                'checker': {
                    'ffmpeg_path': self.ffmpeg_path,
                    'ffprobe_path': self.ffprobe_path,
                    'use_gpu': self.use_gpu,
                    'scan_profile': self.scan_profile,
                    'issue_abort_threshold': self.issue_abort_threshold,
                    'workers': self.workers,
                }
            }
            
            # 检查是否被中断
            if evt.is_set():
                result['issues'].append('检测被中断')
                result['passed'] = False
                return result
            
            # 获取文件信息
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
            
            if info['error']:
                result['details']['diagnostics']['failure_stage'] = 'probe'
                result['issues'].append(f"无法读取文件信息: {info['error']}")
                result['passed'] = False
                result['details']['scan_seconds'] = round(time.time() - file_start_ts, 3)
                return result
            
            hwdecode_args = self._get_hwdecode_args(info)
            filter_chain = self._get_filter_chain()
            duration = float(info.get('duration') or 0)
            max_scan_seconds = 300.0
            analysis_duration = min(duration, max_scan_seconds) if duration > 0 else max_scan_seconds
            scan_timeout = self._get_scan_timeout(analysis_duration, file_size_bytes)
            result['details']['scan_window_seconds'] = int(max_scan_seconds)
            result['details']['analysis_duration_seconds'] = round(analysis_duration, 3)
            result['details']['truncated_to_scan_window'] = duration > max_scan_seconds
            
            cmd = [
                self.ffmpeg_path,
                *hwdecode_args,
                '-err_detect', 'crccheck+bitstream+buffer+careful',
                '-i', video_path,
                '-t', str(int(max_scan_seconds)),
                '-vf', filter_chain,
                '-an',
                '-f', 'null',
                '-'
            ]
            scan_diagnostics = {
                'command': cmd,
                'command_display': self._command_display(cmd),
                'timeout_seconds': scan_timeout,
                'scan_window_seconds': int(max_scan_seconds),
                'analysis_duration_seconds': round(analysis_duration, 3),
                'filter_chain': filter_chain,
                'hwdecode_args': hwdecode_args,
                'truncated_to_scan_window': duration > max_scan_seconds,
            }
            result['details']['diagnostics']['scan'] = scan_diagnostics
            
            issue_stop_patterns = [
                re.compile(r'error decoding|Invalid data|corrupt|missing frame|concealing errors|frame corrupt', re.IGNORECASE),
                re.compile(r'black_start:', re.IGNORECASE),
                re.compile(r'lavfi\.signalstats\.(tout|vrep)=(\d*[1-9]\d*)', re.IGNORECASE),
            ]
            success, stdout, stderr, threshold_reached = self._run_ffmpeg_interruptible(
                cmd,
                evt,
                timeout=scan_timeout,
                issue_stop_patterns=issue_stop_patterns,
                issue_stop_threshold=self.issue_abort_threshold
            )
            scan_diagnostics['primary_run'] = {
                'success': success,
                'threshold_reached': threshold_reached,
                'stdout_excerpt': self._truncate_text(stdout),
                'stderr_excerpt': self._truncate_text(stderr),
            }
            output = stdout + stderr
            hw_failed = bool(re.search(r'failed setup for format|hwaccel.*(error|fail)|videotoolbox.*(error|fail)', output, re.IGNORECASE))
            used_gpu = bool(hwdecode_args) and success and not hw_failed
            fallback_to_cpu = False
            if hwdecode_args and hw_failed and not evt.is_set():
                fallback_to_cpu = True
                cpu_cmd = [
                    self.ffmpeg_path,
                    '-err_detect', 'crccheck+bitstream+buffer+careful',
                    '-i', video_path,
                    '-t', str(int(max_scan_seconds)),
                    '-vf', filter_chain,
                    '-an',
                    '-f', 'null',
                    '-'
                ]
                success, stdout, stderr, threshold_reached = self._run_ffmpeg_interruptible(
                    cpu_cmd,
                    evt,
                    timeout=scan_timeout,
                    issue_stop_patterns=issue_stop_patterns,
                    issue_stop_threshold=self.issue_abort_threshold
                )
                scan_diagnostics['cpu_fallback_run'] = {
                    'command': cpu_cmd,
                    'command_display': self._command_display(cpu_cmd),
                    'success': success,
                    'threshold_reached': threshold_reached,
                    'stdout_excerpt': self._truncate_text(stdout),
                    'stderr_excerpt': self._truncate_text(stderr),
                }
                output = stdout + stderr
            scan_diagnostics['final_status'] = {
                'success': success,
                'threshold_reached': threshold_reached,
                'hw_failed': hw_failed,
                'used_gpu': used_gpu,
                'fallback_to_cpu': fallback_to_cpu,
                'stderr_excerpt': self._truncate_text(stderr),
                'output_excerpt': self._truncate_text(output),
            }
            
            decoding_error_types = set()
            corrupted_timecodes = []
            error_patterns = [
                (r'error decoding', '解码错误'),
                (r'Invalid data', '无效数据'),
                (r'corrupt', '损坏'),
                (r'missing frame', '丢帧'),
                (r'concealing errors', '错误隐藏'),
                (r'Error at', '位置错误'),
                (r'frame corrupt', '帧损坏'),
            ]
            for pattern, label in error_patterns:
                if re.search(pattern, output, re.IGNORECASE):
                    decoding_error_types.add(label)
            for line in output.splitlines():
                if re.search(r'error decoding|Invalid data|corrupt|missing frame|concealing errors|Error at|frame corrupt', line, re.IGNORECASE):
                    m = re.search(r'time=(\d{2}:\d{2}:\d{2}\.\d+)', line)
                    if m:
                        corrupted_timecodes.append(m.group(1))
            corrupted_timecodes = sorted(set(corrupted_timecodes))

            black_segments = []
            for m in re.finditer(r'black_start:([\d.]+)\s+black_end:([\d.]+)\s+black_duration:([\d.]+)', output):
                start, end, dur = map(float, m.groups())
                black_segments.append({
                    'start': start,
                    'end': end,
                    'duration': dur,
                    'start_tc': self._format_timecode(start),
                    'end_tc': self._format_timecode(end)
                })
            sampling_fps = self._get_profile_sampling_fps() or max(1, int(round(float(info.get('fps') or 25))))
            black_frame_estimate = sum(max(1, int(round(seg['duration'] * sampling_fps))) for seg in black_segments)

            visual_thresholds = self._get_visual_issue_thresholds()
            freeze_segments = []

            tout_count = len(re.findall(r'lavfi\.signalstats\.tout=(\d*[1-9]\d*)', output))
            vrep_count = len(re.findall(r'lavfi\.signalstats\.vrep=(\d*[1-9]\d*)', output))
            brng_count = len(re.findall(r'lavfi\.signalstats\.brng=(\d*[1-9]\d*)', output))
            
            yavg_values = re.findall(r'lavfi\.signalstats\.YAVG=([\d.]+)', output)
            satavg_values = re.findall(r'lavfi\.signalstats\.SATAVG=([\d.]+)', output)
            
            glitch_details = {
                'black_frame_estimate': black_frame_estimate,
                'freeze_segment_count': 0,
                'significant_freeze_segment_count': 0,
            }
            if yavg_values:
                yavg_floats = [float(v) for v in yavg_values]
                glitch_details['yavg_min'] = round(min(yavg_floats), 3)
                glitch_details['yavg_max'] = round(max(yavg_floats), 3)
                glitch_details['yavg_span'] = round(max(yavg_floats) - min(yavg_floats), 3)
                    
            if satavg_values:
                satavg_floats = [float(v) for v in satavg_values]
                glitch_details['satavg_min'] = round(min(satavg_floats), 3)
                glitch_details['satavg_max'] = round(max(satavg_floats), 3)
                glitch_details['satavg_span'] = round(max(satavg_floats) - min(satavg_floats), 3)

            progressive = re.findall(r'lavfi\.idet\.single\.progressive=(\d+)', output)
            tff = re.findall(r'lavfi\.idet\.single\.tff=(\d+)', output)
            bff = re.findall(r'lavfi\.idet\.single\.bff=(\d+)', output)
            
            progressive_count = int(progressive[-1]) if progressive else 0
            interlaced_count = (int(tff[-1]) + int(bff[-1])) if (tff and bff) else 0
            tearing_keywords = re.findall(r'tearing|combing|field order mismatch|interlace artifact', output, re.IGNORECASE)
            tear_count = len(tearing_keywords)
            tearing_timecodes = []
            for m in re.finditer(r'time=(\d{2}:\d{2}:\d{2}\.\d+).*(tearing|combing|field order mismatch|interlace artifact)', output, re.IGNORECASE):
                tearing_timecodes.append(m.group(1))
            total_frames = progressive_count + interlaced_count + tear_count
            if total_frames <= 0:
                total_frames = max(len(yavg_values), 1)
            tout_ratio = tout_count / total_frames
            vrep_ratio = vrep_count / total_frames
            brng_ratio = brng_count / total_frames
            
            min_issue_count = 30 if self.scan_profile == 'full' else (10 if self.scan_profile == 'balanced' else 5)
            severe_tout = tout_count >= min_issue_count and tout_ratio > 0.3
            severe_vrep = vrep_count >= (min_issue_count * 2) and vrep_ratio > 0.5
            severe_brng = brng_count >= (min_issue_count * 4) and brng_ratio > 0.95

            fragmented_black_segments = [
                seg for seg in black_segments
                if visual_thresholds['black_fragment_min_duration'] <= seg['duration'] <= visual_thresholds['black_fragment_max_duration']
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
                'error_count': len(decoding_error_types) + (tout_count if severe_tout else 0) + (vrep_count if severe_vrep else 0),
                'error_types': list(decoding_error_types),
                'timecodes': corrupted_timecodes,
                'tout_count': tout_count,
                'vrep_count': vrep_count,
                'brng_count': brng_count,
                'tout_ratio': round(tout_ratio, 4),
                'vrep_ratio': round(vrep_ratio, 4),
                'brng_ratio': round(brng_ratio, 4),
                'error': None if success else stderr[:500]
            }
            
            tearing_result = {
                'has_tearing': (
                    tear_count >= self.issue_abort_threshold or
                    (
                        interlaced_count >= (180 if self.scan_profile == 'full' else (80 if self.scan_profile == 'balanced' else 60))
                        and interlaced_count > progressive_count * 2
                    )
                ),
                'tear_count': tear_count,
                'interlaced_frames': interlaced_count,
                'progressive_frames': progressive_count,
                'timecodes': sorted(set(tearing_timecodes)),
                'error': None if success else stderr[:500]
            }

            glitch_timecodes = []
            if black_burst_detected:
                for seg in fragmented_black_segments:
                    glitch_timecodes.append(seg['start_tc'])
            glitch_timecodes = sorted(set(glitch_timecodes))

            glitch_count = len(fragmented_black_segments) if black_burst_detected else 0
            
            glitch_result = {
                'has_glitch': bool(black_burst_detected),
                'glitch_count': glitch_count,
                'glitch_details': glitch_details,
                'black_segments': black_segments,
                'freeze_segments': freeze_segments,
                'timecodes': glitch_timecodes,
                'error': None if success else stderr[:500]
            }
            
            result['details']['corrupted_frames'] = corrupted_result
            result['details']['tearing_frames'] = tearing_result
            result['details']['glitch_frames'] = glitch_result
            result['details']['gpu_decode'] = {
                'enabled': self.use_gpu,
                'method': self._hwaccel_method,
                'attempted': bool(hwdecode_args),
                'used': used_gpu,
                'fallback_to_cpu': fallback_to_cpu
            }
            result['details']['scan_profile'] = self.scan_profile
            result['details']['sample_fps'] = self._get_profile_sampling_fps()
            result['details']['timecodes_summary'] = {
                'bad_frames': self._build_timecode_summary(corrupted_result.get('timecodes', [])),
                'glitch_frames': self._build_timecode_summary(glitch_result.get('timecodes', [])),
                'tearing_frames': self._build_timecode_summary(tearing_result.get('timecodes', []))
            }
            total_issue_count = (
                max(corrupted_result.get('error_count', 0), len(corrupted_result.get('timecodes', []))) +
                max(glitch_result.get('glitch_count', 0), len(glitch_result.get('timecodes', []))) +
                tearing_result.get('tear_count', 0)
            )
            auto_abort = threshold_reached or total_issue_count >= self.issue_abort_threshold
            result['details']['issue_count'] = total_issue_count
            result['details']['auto_abort'] = auto_abort
            result['details']['scan_seconds'] = round(time.time() - file_start_ts, 3)
            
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
                result['issues'].append(f"检测到撕裂帧或过度交错: 异常帧 {tearing_result['tear_count']} 个" + (f" @ {tc}" if tc else ""))
                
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
                
            if not success and not evt.is_set() and not auto_abort:
                result['details']['diagnostics']['failure_stage'] = 'scan'
                result['issues'].append(f"检测过程出现错误: {stderr[:200]}")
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
    
    def check_file(self, file_path: str, stop_event=None) -> Dict[str, Any]:
        """
        自动检测文件类型并检查（仅支持视频文件）
        
        Args:
            file_path: 文件路径
            stop_event: 停止事件，用于中断检测
        
        Returns:
            检查结果
        """
        path = Path(file_path)
        
        if not path.exists():
            return {
                'file': file_path,
                'type': 'unknown',
                'timestamp': datetime.now().isoformat(),
                'issues': ['文件不存在'],
                'details': {},
                'passed': False
            }
        
        # 根据扩展名判断文件类型（仅支持视频）
        video_exts = {'.mp4', '.mov', '.avi', '.mkv', '.mxf', '.wmv', '.flv', '.webm', '.m4v'}
        
        ext = path.suffix.lower()

        if path.name.startswith('.'):
            return {
                'file': file_path,
                'type': 'unknown',
                'timestamp': datetime.now().isoformat(),
                'issues': [f'已忽略隐藏文件: {path.name}'],
                'details': {},
                'passed': True
            }
        
        if ext in video_exts:
            return self.check_video(file_path, stop_event)
        else:
            # 尝试通过 ffprobe 检测
            info = self.get_media_info(file_path, stop_event)
            if info.get('video_codec'):
                return self.check_video(file_path, stop_event)
            else:
                return {
                    'file': file_path,
                    'type': 'unknown',
                    'timestamp': datetime.now().isoformat(),
                    'issues': [f'不支持的非视频文件格式: {ext}'],
                    'details': {},
                    'passed': False
                }
    
    def scan_directory(self, directory: str, recursive: bool = True, stop_event=None) -> List[Dict[str, Any]]:
        """
        扫描目录中的所有媒体文件
        
        Args:
            directory: 目录路径
            recursive: 是否递归扫描子目录
            stop_event: 停止事件
        
        Returns:
            检查结果列表
        """
        path = Path(directory)
        
        if not path.exists():
            print(f"错误: 目录不存在 - {directory}")
            return []
        
        # 查找所有视频文件
        video_exts = {'.mp4', '.mov', '.avi', '.mkv', '.mxf', '.wmv', '.flv', '.webm', '.m4v'}
        
        def is_valid_video(f: Path) -> bool:
            if not f.is_file():
                return False
            if f.suffix.lower() not in video_exts:
                return False
            if f.name.startswith('.'):
                return False
            return True

        if recursive:
            files = [str(f) for f in path.rglob('*') if is_valid_video(f)]
        else:
            files = [str(f) for f in path.glob('*') if is_valid_video(f)]
        
        if not files:
            print(f"未找到视频文件: {directory}")
            return []
        
        print(f"\n找到 {len(files)} 个视频文件,开始检查...\n")
        
        results = []
        evt = stop_event if stop_event else self._stop_event
        
        # 逐个处理
        for i, file_path in enumerate(files):
            if evt.is_set():
                print("\n扫描已停止")
                break
            
            try:
                result = self.check_file(file_path, evt)
                results.append(result)
                
                # 显示进度
                status = "✓" if result['passed'] else "✗"
                print(f"[{i+1}/{len(files)}] {status} {Path(file_path).name}")
                
                if not result['passed']:
                    for issue in result['issues']:
                        print(f"    ⚠ {issue}")
            except Exception as e:
                print(f"[{i+1}/{len(files)}] ✗ {Path(file_path).name} - 检查失败: {e}")
                results.append({
                    'file': file_path,
                    'type': 'unknown',
                    'timestamp': datetime.now().isoformat(),
                    'issues': [f'检查失败: {e}'],
                    'details': {},
                    'passed': False
                })
        
        return results


def generate_report(results: List[Dict[str, Any]], output_file: str = None):
    """
    生成检查报告
    
    Args:
        results: 检查结果列表
        output_file: 输出文件路径(可选)
    """
    total = len(results)
    passed = sum(1 for r in results if r['passed'])
    failed = total - passed
    
    report_lines = [
        "=" * 80,
        "媒体素材质量检测报告",
        f"生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "=" * 80,
        "",
        f"总计: {total} 个文件",
        f"通过: {passed} 个",
        f"问题: {failed} 个",
        "",
    ]
    
    if failed > 0:
        report_lines.extend([
            "-" * 80,
            "问题文件详情:",
            "-" * 80,
        ])
        
        for result in results:
            if not result['passed']:
                report_lines.append(f"\n文件: {result['file']}")
                report_lines.append(f"类型: {result['type']}")
                
                if result['issues']:
                    report_lines.append("问题:")
                    for issue in result['issues']:
                        report_lines.append(f"  - {issue}")
                timecodes = result.get('details', {}).get('timecodes_summary', {})
                if any(timecodes.values()):
                    report_lines.append("时间码:")
                    if timecodes.get('bad_frames'):
                        report_lines.append(f"  - 坏帧: {timecodes['bad_frames']}")
                    if timecodes.get('glitch_frames'):
                        report_lines.append(f"  - 花帧: {timecodes['glitch_frames']}")
                    if timecodes.get('tearing_frames'):
                        report_lines.append(f"  - 撕裂帧: {timecodes['tearing_frames']}")
    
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
  # 检查单个文件
  python media_checker.py video.mp4

  # 扫描目录
  python media_checker.py /path/to/media

  # 递归扫描并生成报告
  python media_checker.py /path/to/media -r -o report.txt
        """
    )
    
    parser.add_argument('path', help='媒体文件或目录路径')
    parser.add_argument('-r', '--recursive', action='store_true', help='递归扫描子目录')
    parser.add_argument('-o', '--output', help='报告输出文件路径')
    parser.add_argument('-w', '--workers', type=int, default=4,
                        help='并发工作线程数(默认4)')
    parser.add_argument('--scan-profile', choices=['fast', 'balanced', 'full'], default='fast',
                        help='扫描速度档位: fast(最快), balanced(均衡), full(最全面)')
    parser.add_argument('--issue-abort-threshold', type=int, default=10,
                        help='问题数达到阈值后提前中断当前视频扫描并直接报告(默认10)')
    parser.add_argument('--use-gpu', action='store_true',
                        help='启用GPU硬件加速(默认关闭)')
    parser.add_argument('-j', '--json', action='store_true',
                        help='输出JSON格式结果')
    
    args = parser.parse_args()
    
    try:
        checker = MediaChecker(
            workers=args.workers,
            use_gpu=args.use_gpu,
            scan_profile=args.scan_profile,
            issue_abort_threshold=args.issue_abort_threshold
        )
        
        path = Path(args.path)
        
        if path.is_file():
            # 检查单个文件
            result = checker.check_file(str(path))
            results = [result]
            
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                generate_report(results, args.output)
        
        elif path.is_dir():
            # 扫描目录
            results = checker.scan_directory(str(path), args.recursive)
            
            if args.json:
                print(json.dumps(results, indent=2, ensure_ascii=False))
            else:
                generate_report(results, args.output)
        else:
            print(f"错误: 路径不存在 - {args.path}")
            sys.exit(1)
        
        # 返回退出码
        if any(not r['passed'] for r in results):
            sys.exit(1)
        else:
            sys.exit(0)
    
    except Exception as e:
        print(f"错误: {e}")
        sys.exit(1)


if __name__ == '__main__':
    main()
