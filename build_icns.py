#!/usr/bin/env python3
"""构建 icon.iconset 和 icon.icns"""
from PIL import Image
import subprocess, os

os.makedirs('icon_output/icon.iconset', exist_ok=True)

sizes_iconset = [
    (16, 1), (16, 2),    # 16@1x, 16@2x
    (32, 1), (32, 2),    # 32@1x, 32@2x
    (128, 1), (128, 2),  # 128@1x, 128@2x
    (256, 1), (256, 2),  # 256@1x, 256@2x
    (512, 1), (512, 2),  # 512@1x, 512@2x
]

src_512 = Image.open('icon_output/media_checker_512.png')

for base, dpr in sizes_iconset:
    px = base * dpr
    img = src_512.resize((px, px), Image.LANCZOS)
    name = f'icon_output/icon.iconset/icon_{base}x{base}@{"1" if dpr==1 else str(dpr)}x.png'
    img.save(name)
    print(f'  {name}')

src_512.save('icon_output/icon.iconset/icon_512x512.png')
src_512_2x = src_512.resize((1024, 1024), Image.LANCZOS)
src_512_2x.save('icon_output/icon.iconset/icon_512x512@2x.png')
print('  icon_output/icon.iconset/icon_512x512.png')
print('  icon_output/icon.iconset/icon_512x512@2x.png')

result = subprocess.run(['iconutil', '-c', 'icns', 'icon_output/icon.iconset', '-o', 'icon_output/media_checker.icns'], capture_output=True, text=True)
if result.returncode == 0:
    print(f'\nicns build success: icon_output/media_checker.icns')
    print(f'Size: {os.path.getsize("icon_output/media_checker.icns"):,} bytes')
else:
    print(f'icns build failed: {result.stderr}')
