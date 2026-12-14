"""Собирает встроенный почерк по умолчанию (default_glyphs.json) из рукописных шрифтов.

    python tools/build_default.py КУРСИВ.ttf ПЕЧАТНЫЙ.ttf [ЗАПАСНОЙ.ttf]

Каждый символ рисуется шрифтом, слегка искажается (6 вариантов), утончается до одной линии
тем же кодом, что и распознавание бланка, и сохраняется в формате glyphs.json.
"""
import json
import os
import random
import sys

import numpy as np
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import extract as EX  # noqa: E402
import layout as L  # noqa: E402

S = 14.0          # пикселей на мм
XH = 4.0          # высота строчных, мм
VARIANTS = 6
LATIN = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
MATH = "·×÷±≤≥<>≠≈√°^*[]{}|'"
CHARS = L.LOWER + L.UPPER + L.DIGITS + L.PUNCT + LATIN + MATH


def has(font_path, ch):
    return ord(ch) in TTFont(font_path).getBestCmap()


def font_for(path, size_px):
    return ImageFont.truetype(path, size_px)


def xh_ratio(path):
    f = ImageFont.truetype(path, 200)
    bb = f.getbbox("x", anchor="ls")
    return -bb[1] / 200


def glyph_variants(ch, path, rng):
    size = int(XH * S / xh_ratio(path))
    out = []
    for v in range(VARIANTS):
        f = font_for(path, int(size * rng.uniform(0.95, 1.05)))
        W, H = int(size * 3), int(size * 3)
        im = Image.new("L", (W, H), 0)
        d = ImageDraw.Draw(im)
        ox, oy = W // 3, int(H * 0.62)
        d.text((ox, oy), ch, font=f, fill=255, anchor="ls")
        # лёгкое искажение: поворот вокруг точки на базовой линии и наклон
        ang = rng.uniform(-3, 3)
        sh = rng.uniform(-0.06, 0.06)
        im = im.transform(im.size, Image.AFFINE, (1, sh, -sh * oy, 0, 1, 0), resample=Image.BICUBIC)
        im = im.rotate(ang, resample=Image.BICUBIC, center=(ox, oy))
        mask = np.array(im) > 110
        if mask.sum() < 3:
            continue
        sk = EX.skeletonize(mask)
        strokes = []
        for s in EX.trace_skeleton(sk):
            s = EX.smooth(s.astype(float))
            s = EX.rdp(s, 0.35)
            mm = np.column_stack([(s[:, 0] - ox) / S, (oy - s[:, 1]) / S])
            if len(mm) == 1 or np.sum(np.hypot(*np.diff(mm, axis=0).T)) < 0.45:
                mm = mm.mean(axis=0, keepdims=True)
            strokes.append(mm)
        if not strokes:
            continue
        allp = np.vstack(strokes)
        xmin = float(allp[:, 0].min())
        out.append({
            "strokes": [[[round(float(x - xmin), 3), round(float(y), 3)] for x, y in st] for st in strokes],
            "width": round(float(allp[:, 0].max() - xmin), 3),
            "ymin": round(float(allp[:, 1].min()), 3),
            "ymax": round(float(allp[:, 1].max()), 3),
        })
    return out


def main():
    cursive, printed = sys.argv[1], sys.argv[2]
    spare = sys.argv[3] if len(sys.argv) > 3 else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    rng = random.Random(7)
    styles = {}
    for name, path in (("cursive", cursive), ("print", printed)):
        g = {}
        for ch in CHARS:
            src = path if has(path, ch) else (spare if has(spare, ch) else None)
            if src is None:
                continue
            vs = glyph_variants(ch, src, rng)
            if vs:
                g[ch] = vs
        styles[name] = g
        print(name, len(g), "символов")
    data = {"meta": {"xheight": XH, "version": 2, "builtin": True}, "styles": styles}
    out = os.path.join(os.path.dirname(__file__), "..", "default_glyphs.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    print("->", os.path.abspath(out), os.path.getsize(out) // 1024, "КБ")


if __name__ == "__main__":
    main()
