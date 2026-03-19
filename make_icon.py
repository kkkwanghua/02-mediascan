#!/usr/bin/env python3
from PIL import Image, ImageDraw, ImageFont
import os

os.makedirs('icon.iconset', exist_ok=True)
sizes = [16, 32, 64, 128, 256, 512, 1024]
for s in sizes:
    img = Image.new('RGBA', (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    r = max(2, s // 4)
    draw.rounded_rectangle([0, 0, s-1, s-1], radius=r, fill=(37, 99, 235))
    try:
        fnt = ImageFont.truetype('/System/Library/Fonts/Helvetica.ttc', s*2//3)
    except:
        fnt = ImageFont.load_default()
    text = 'M'
    bbox = draw.textbbox((0, 0), text, font=fnt)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    draw.text(((s - tw) // 2 - bbox[0], (s - th) // 2 - bbox[1]), text, font=fnt, fill=(255, 255, 255))
    img.save(f'icon.iconset/icon_{s}x{s}.png')
    if s <= 512:
        img2x = img.resize((s * 2, s * 2), Image.LANCZOS)
        img2x.save(f'icon.iconset/icon_{s}x{s}@2x.png')
    print(f'created {s}x{s}')
print('done')
