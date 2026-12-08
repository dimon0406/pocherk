"""Тест: заполняет бланк рукописным шрифтом и имитирует фото с телефона."""
import os
import random
import subprocess
import sys

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import layout as L

DPI = 300
PX = DPI / 25.4
FONT = sys.argv[1] if len(sys.argv) > 1 else "/home/claude/testfonts/MarckScript.ttf"
OUT = sys.argv[2] if len(sys.argv) > 2 else "scans"
STYLE = sys.argv[3] if len(sys.argv) > 3 else "cursive"
PDF = f"blank_{STYLE}.pdf"
os.makedirs(OUT, exist_ok=True)
random.seed(1)

# подбираем размер шрифта, чтобы x-высота была ~4 мм
probe = ImageFont.truetype(FONT, 200)
bb = probe.getbbox("х", anchor="ls")
xh_ratio = -bb[1] / 200
size = int(L.XHEIGHT * PX / xh_ratio)
font = ImageFont.truetype(FONT, size)

subprocess.run(["pdftoppm", "-r", str(DPI), "-png", PDF, f"{OUT}/blank"], check=True)
pages = sorted(f for f in os.listdir(OUT) if f.startswith("blank"))

for pi, fn in enumerate(pages):
    page = Image.open(os.path.join(OUT, fn)).convert("RGB")
    ink = Image.new("L", page.size, 0)
    for (pg, row, group, ch) in L.slots(STYLE):
        if pg != pi:
            continue
        for v in range(L.VARIANTS):
            x, yy, w, h = L.cell_rect(row, group, v)
            s = random.uniform(0.9, 1.1)
            f = ImageFont.truetype(FONT, int(size * s))
            tile = Image.new("L", (int(w * PX * 2), int(h * PX * 2)), 0)
            d = ImageDraw.Draw(tile)
            ox, oy = tile.size[0] // 4, int(tile.size[1] * 0.6)
            d.text((ox, oy), ch, font=f, fill=255, anchor="ls")
            ang = random.uniform(-5, 5)
            tile = tile.rotate(ang, resample=Image.BICUBIC, center=(ox, oy))
            px = int((x + 1.5 + random.uniform(0, 1.5)) * PX) - ox
            py = int((yy + L.BASELINE_IN_ROW + random.uniform(-0.3, 0.3)) * PX) - oy
            ink.paste(255, (px, py), tile)
    arr = np.array(page).astype(np.float32)
    a = np.array(ink).astype(np.float32)[..., None] / 255.0
    color = np.array([25, 40, 150], np.float32)
    arr = arr * (1 - a) + color * a

    # освещение + перспектива + шум
    h, w = arr.shape[:2]
    gx = np.linspace(0.75, 1.0, w)[None, :, None]
    gy = np.linspace(1.0, 0.85, h)[:, None, None]
    arr = arr * gx * gy
    big = np.full((int(h * 1.15), int(w * 1.15), 3), 60, np.float32)
    src = np.float32([[0, 0], [w, 0], [0, h], [w, h]])
    j = lambda: random.uniform(-0.03, 0.03)
    H, W = big.shape[:2]
    dst = np.float32([[W * (0.06 + j()), H * (0.05 + j())], [W * (0.94 + j()), H * (0.06 + j())],
                      [W * (0.05 + j()), H * (0.95 + j())], [W * (0.95 + j()), H * (0.94 + j())]])
    M = cv2.getPerspectiveTransform(src, dst)
    warped = cv2.warpPerspective(arr, M, (W, H), borderValue=(60, 60, 60))
    warped += np.random.normal(0, 6, warped.shape)
    warped = np.clip(warped, 0, 255).astype(np.uint8)
    out = cv2.cvtColor(warped, cv2.COLOR_RGB2BGR)
    out = cv2.resize(out, (int(W * 0.8), int(H * 0.8)))
    cv2.imwrite(os.path.join(OUT, f"photo_{STYLE}_{pi + 1}.jpg"), out, [cv2.IMWRITE_JPEG_QUALITY, 85])
    os.remove(os.path.join(OUT, fn))
    print("ok", pi + 1)
