#!/usr/bin/env python3
"""
测试 FFmpeg 下载功能
"""

import urllib.request
import platform
import sys
from pathlib import Path

# 下载链接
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

def test_download():
    """测试下载"""
    system = platform.system()
    print(f"系统: {system}")
    
    if system not in STATIC_DOWNLOAD_URLS:
        print(f"错误: 不支持的系统 {system}")
        return
    
    # 获取下载链接
    arch = 'x86_64' if platform.machine().lower() in ['x86_64', 'amd64'] else 'arm'
    arch_key = arch if arch in STATIC_DOWNLOAD_URLS[system] else list(STATIC_DOWNLOAD_URLS[system].keys())[0]
    url = STATIC_DOWNLOAD_URLS[system][arch_key]
    
    print(f"架构: {arch_key}")
    print(f"下载地址: {url}")
    print("\n开始测试下载...")
    
    # 测试下载
    try:
        print("1. 连接服务器...")
        response = urllib.request.urlopen(url, timeout=10)
        
        total_size = int(response.headers.get('content-length', 0))
        print(f"2. 文件大小: {total_size / (1024*1024):.1f} MB")
        
        print("3. 开始下载前 1MB...")
        downloaded = 0
        block_size = 8192
        max_download = 1024 * 1024  # 只下载 1MB 测试
        
        with open('test_download.tmp', 'wb') as f:
            while downloaded < max_download:
                buffer = response.read(block_size)
                if not buffer:
                    break
                downloaded += len(buffer)
                f.write(buffer)
                percent = (downloaded / total_size * 100) if total_size > 0 else 0
                print(f"   已下载: {downloaded / 1024:.1f} KB ({percent:.1f}%)")
        
        print("4. ✓ 下载测试成功!")
        print(f"   测试文件: test_download.tmp")
        
    except urllib.error.URLError as e:
        print(f"✗ 网络错误: {e}")
        print("\n可能的原因:")
        print("  - 网络连接问题")
        print("  - 防火墙阻止")
        print("  - DNS 解析失败")
        print("\n建议:")
        print("  - 检查网络连接")
        print("  - 尝试使用 VPN")
        print("  - 使用手动下载方式")
        
    except Exception as e:
        print(f"✗ 错误: {e}")
        import traceback
        traceback.print_exc()

if __name__ == '__main__':
    test_download()
