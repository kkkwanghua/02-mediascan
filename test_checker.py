#!/usr/bin/env python3
"""
测试脚本 - 创建测试素材并验证检测功能
"""

import os
import sys
import subprocess
from pathlib import Path


def find_ffmpeg():
    """寻找 FFmpeg 可执行文件路径"""
    # 优先使用项目内的 .ffmpeg/ffmpeg
    bundled_path = Path(__file__).parent / ".ffmpeg" / "ffmpeg"
    if bundled_path.exists():
        return str(bundled_path)
    # 其次尝试系统路径
    return "ffmpeg"

FFMPEG_PATH = find_ffmpeg()

def create_test_video_black_frames():
    """创建包含黑帧的测试视频"""
    output = "test_black_frames.mp4"
    
    # 创建5段视频: 正常 -> 黑帧 -> 正常 -> 黑帧 -> 正常
    # 使用 testsrc 滤镜生成测试图案
    cmd = [
        FFMPEG_PATH, '-y',
        # 段1: 正常画面 5秒
        '-f', 'lavfi', '-i', 'testsrc=duration=5:size=1280x720:rate=30',
        # 段2: 黑帧 3秒
        '-f', 'lavfi', '-i', 'color=c=black:s=1280x720:r=30:d=3',
        # 段3: 正常画面 5秒
        '-f', 'lavfi', '-i', 'testsrc=duration=5:size=1280x720:rate=30',
        # 段4: 黑帧 2秒
        '-f', 'lavfi', '-i', 'color=c=black:s=1280x720:r=30:d=2',
        # 段5: 正常画面 5秒
        '-f', 'lavfi', '-i', 'testsrc=duration=5:size=1280x720:rate=30',
        # 拼接
        '-filter_complex', '[0:v][1:v][2:v][3:v][4:v]concat=n=5:v=1:a=0[outv]',
        '-map', '[outv]',
        '-c:v', 'libx264', '-preset', 'fast',
        output
    ]
    
    print(f"创建测试视频(含黑帧): {output}")
    subprocess.run(cmd, check=True)
    return output


def create_test_video_freeze():
    """创建包含冻结帧的测试视频"""
    output = "test_freeze.mp4"
    
    # 创建包含冻结帧的视频
    cmd = [
        FFMPEG_PATH, '-y',
        # 正常画面 5秒
        '-f', 'lavfi', '-i', 'testsrc=duration=5:size=1280x720:rate=30',
        # 冻结帧(重复同一帧) 3秒
        '-f', 'lavfi', '-i', 'testsrc=duration=3:size=1280x720:rate=1',
        # 正常画面 5秒
        '-f', 'lavfi', '-i', 'testsrc=duration=5:size=1280x720:rate=30',
        # 拼接
        '-filter_complex', '[0:v][1:v][2:v]concat=n=3:v=1:a=0[outv]',
        '-map', '[outv]',
        '-c:v', 'libx264', '-preset', 'fast',
        output
    ]
    
    print(f"创建测试视频(含冻结帧): {output}")
    subprocess.run(cmd, check=True)
    return output


def create_test_audio_peak():
    """创建包含爆音的测试音频"""
    output = "test_peak.wav"
    
    # 创建正弦波,故意提高音量导致削波
    cmd = [
        FFMPEG_PATH, '-y',
        '-f', 'lavfi', '-i', f'sine=frequency=1000:duration=5',
        '-af', 'volume=3.0',  # 放大3倍导致削波
        '-c:a', 'pcm_s16le',
        output
    ]
    
    print(f"创建测试音频(含爆音): {output}")
    subprocess.run(cmd, check=True)
    return output


def create_test_audio_silence():
    """创建包含静音段的测试音频"""
    output = "test_silence.wav"
    
    # 创建包含静音段的音频
    cmd = [
        FFMPEG_PATH, '-y',
        # 正常音频 3秒
        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=3',
        # 静音 2秒
        '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo:d=2',
        # 正常音频 3秒
        '-f', 'lavfi', '-i', 'sine=frequency=880:duration=3',
        # 拼接
        '-filter_complex', '[0:a][1:a][2:a]concat=n=3:v=0:a=1[outa]',
        '-map', '[outa]',
        '-c:a', 'pcm_s16le',
        output
    ]
    
    print(f"创建测试音频(含静音段): {output}")
    subprocess.run(cmd, check=True)
    return output


def create_normal_video():
    """创建正常的测试视频"""
    output = "test_normal.mp4"
    
    cmd = [
        FFMPEG_PATH, '-y',
        '-f', 'lavfi', '-i', 'testsrc=duration=10:size=1280x720:rate=30',
        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=10',
        '-c:v', 'libx264', '-preset', 'fast',
        '-c:a', 'aac',
        output
    ]
    
    print(f"创建正常测试视频: {output}")
    subprocess.run(cmd, check=True)
    return output


def main():
    """运行测试"""
    print("=" * 80)
    print("创建测试素材...")
    print("=" * 80)
    
    test_files = []
    
    try:
        # 创建测试文件
        test_files.append(create_normal_video())
        test_files.append(create_test_video_black_frames())
        test_files.append(create_test_video_freeze())
        test_files.append(create_test_audio_peak())
        test_files.append(create_test_audio_silence())
        
        print("\n" + "=" * 80)
        print("运行检测...")
        print("=" * 80)
        
        # 运行检测
        for test_file in test_files:
            print(f"\n检测: {test_file}")
            print("-" * 80)
            # 获取 media_checker.py 的正确路径
            checker_py = Path(__file__).parent / 'media_checker.py'
            result = subprocess.run(
                [sys.executable, str(checker_py), test_file],
                capture_output=True,
                text=True
            )
            print(result.stdout)
            if result.stderr:
                print("错误:", result.stderr)
        
        print("\n" + "=" * 80)
        print("测试完成!")
        print("=" * 80)
        print("\n测试文件:")
        for f in test_files:
            print(f"  - {f}")
        print("\n可以手动删除测试文件:")
        print("  rm test_*.mp4 test_*.wav")
        
    except subprocess.CalledProcessError as e:
        print(f"\n错误: {e}")
        print("请确保已安装 FFmpeg")
    except Exception as e:
        print(f"\n未知错误: {e}")


if __name__ == '__main__':
    main()
