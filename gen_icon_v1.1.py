#!/usr/bin/env python3
"""图标生成脚本 v1.1 - 媒体素材检测工具
深蓝色背景 + 放大镜 + 扫描框 + 对勾（无汉字）
"""
from PIL import Image, ImageDraw, ImageFont
import os
import math

# ========== 基础配置 ==========
BG_COLOR = (30, 60, 114)       # 深蓝色 #1E3C72
ACCENT_COLOR = (100, 180, 255) # 亮蓝色点缀
WHITE = (255, 255, 255)
GREEN = (76, 175, 80)          # 对勾绿色

SIZES = [16, 24, 32, 48, 64, 96, 128, 256, 512, 1024]
OUTPUT_DIR = 'icon_output'
SSAA = 8   # 超级采样抗锯齿倍数
CORNER_RADIUS_RATIO = 0.12  # 圆角占尺寸比例

os.makedirs(OUTPUT_DIR, exist_ok=True)

def draw_icon(size, ssaa_size=None):
    """绘制单个图标（支持 SSAA）"""
    if ssaa_size is None:
        ssaa_size = size * SSAA

    img = Image.new('RGBA', (ssaa_size, ssaa_size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 圆角矩形背景
    r = max(2, round(ssaa_size * CORNER_RADIUS_RATIO))
    draw.rounded_rectangle([0, 0, ssaa_size - 1, ssaa_size - 1], radius=r, fill=BG_COLOR + (255,))

    cx = ssaa_size / 2
    cy = ssaa_size / 2
    scale = ssaa_size / 512  # 基于 512px 设计

    # ========== 绘制放大镜 ==========
    # 放大镜圆环（左上区域）
    lens_cx = cx - ssaa_size * 0.08
    lens_cy = cy - ssaa_size * 0.08
    lens_r = ssaa_size * 0.22
    lens_thickness = max(2, round(ssaa_size * 0.035))

    # 外圆（放大镜边框）
    draw.ellipse(
        [lens_cx - lens_r, lens_cy - lens_r, lens_cx + lens_r, lens_cy + lens_r],
        outline=WHITE + (255,),
        width=lens_thickness
    )

    # 放大镜手柄（右下倾斜）
    handle_len = ssaa_size * 0.18
    handle_angle = math.radians(45)  # 45度角
    handle_start_x = lens_cx + lens_r * 0.7 * math.cos(handle_angle)
    handle_start_y = lens_cy + lens_r * 0.7 * math.sin(handle_angle)
    handle_end_x = handle_start_x + handle_len * math.cos(handle_angle)
    handle_end_y = handle_start_y + handle_len * math.sin(handle_angle)

    draw.line(
        [(handle_start_x, handle_start_y), (handle_end_x, handle_end_y)],
        fill=WHITE + (255,),
        width=lens_thickness
    )

    # ========== 绘制扫描框（右下区域） ==========
    scan_x = cx + ssaa_size * 0.12
    scan_y = cy + ssaa_size * 0.12
    scan_size = ssaa_size * 0.12
    scan_thickness = max(1, round(ssaa_size * 0.015))

    # 四角扫描框
    corners = [
        # 左上角
        [(scan_x - scan_size, scan_y - scan_size), (scan_x - scan_size * 0.5, scan_y - scan_size)],
        [(scan_x - scan_size, scan_y - scan_size), (scan_x - scan_size, scan_y - scan_size * 0.5)],
        # 右上角
        [(scan_x + scan_size * 0.5, scan_y - scan_size), (scan_x + scan_size, scan_y - scan_size)],
        [(scan_x + scan_size, scan_y - scan_size), (scan_x + scan_size, scan_y - scan_size * 0.5)],
        # 左下角
        [(scan_x - scan_size, scan_y + scan_size * 0.5), (scan_x - scan_size, scan_y + scan_size)],
        [(scan_x - scan_size, scan_y + scan_size), (scan_x - scan_size * 0.5, scan_y + scan_size)],
        # 右下角
        [(scan_x + scan_size * 0.5, scan_y + scan_size), (scan_x + scan_size, scan_y + scan_size)],
        [(scan_x + scan_size, scan_y + scan_size * 0.5), (scan_x + scan_size, scan_y + scan_size)],
    ]

    for line in corners:
        draw.line(line, fill=ACCENT_COLOR + (180,), width=scan_thickness)

    # ========== 绘制对勾（放大镜内部） ==========
    check_size = lens_r * 0.5
    check_cx = lens_cx
    check_cy = lens_cy
    check_thickness = max(2, round(ssaa_size * 0.03))

    # 对勾路径
    check_points = [
        (check_cx - check_size * 0.5, check_cy),
        (check_cx - check_size * 0.1, check_cy + check_size * 0.4),
        (check_cx + check_size * 0.5, check_cy - check_size * 0.3),
    ]

    draw.line(check_points, fill=GREEN + (255,), width=check_thickness)

    # 抗锯齿缩放
    if ssaa_size != size:
        img = img.resize((size, size), Image.LANCZOS)

    return img


# ========== 生成图标 ==========
print('=== 生成 PNG 图标集 v1.1 ===')
for size in SIZES:
    img = draw_icon(size)
    filename = f'{OUTPUT_DIR}/media_checker_v1.1_{size}.png'
    img.save(filename)
    print(f'  [PNG] {size}px -> {filename}')

# 生成主图标（覆盖原文件）
img_512 = draw_icon(512)
img_512.save(f'{OUTPUT_DIR}/media_checker.png')
print(f'  [PNG] 512px (主图标) -> {OUTPUT_DIR}/media_checker.png')

# 生成 iconset 所需的尺寸
iconset_sizes = [
    (16, 'icon_16x16.png'),
    (32, 'icon_16x16@2x.png'),
    (32, 'icon_32x32.png'),
    (64, 'icon_32x32@2x.png'),
    (128, 'icon_128x128.png'),
    (256, 'icon_128x128@2x.png'),
    (256, 'icon_256x256.png'),
    (512, 'icon_256x256@2x.png'),
    (512, 'icon_512x512.png'),
    (1024, 'icon_512x512@2x.png'),
]

print('\n=== 生成 iconset 尺寸 ===')
for size, filename in iconset_sizes:
    img = draw_icon(size)
    filepath = f'{OUTPUT_DIR}/{filename}'
    img.save(filepath)
    print(f'  [ICONSET] {filename}')

print('\n=== 完成 ===')
print(f'输出目录: {OUTPUT_DIR}/')
