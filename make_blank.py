"""Генерирует PDF-бланки для записи своего почерка.

    python make_blank.py     -> blank_cursive.pdf (прописью) и blank_print.pdf (печатными)
"""
import os
import sys

from reportlab.lib.colors import Color
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

import layout as L

MM = 72.0 / 25.4
GUIDE = Color(1.0, 0.62, 0.62)      # светло-красный: исчезает при обработке
LABEL = Color(0.55, 0.55, 0.55)

FONT_CANDIDATES = [
    "C:/Windows/Fonts/arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
]


def register_font():
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            pdfmetrics.registerFont(TTFont("UI", p))
            return "UI"
    sys.exit("Не найден шрифт с кириллицей. Укажите путь в FONT_CANDIDATES.")


def y(v):  # мм сверху -> pt снизу
    return (L.PAGE_H - v) * MM


def draw_page(c, page, font, style):
    c.setFillColorRGB(0, 0, 0)
    for fx, fy in L.FID_POS:
        c.rect(fx * MM, y(fy + L.FID), L.FID * MM, L.FID * MM, stroke=0, fill=1)
    # код страницы
    for b in range(L.CODE_N):
        x = L.CODE_X0 + b * (L.CODE_SIZE + 2.0)
        filled = (L.page_code(style, page) >> b) & 1
        c.setLineWidth(0.6)
        c.rect(x * MM, y(L.CODE_Y + L.CODE_SIZE), L.CODE_SIZE * MM, L.CODE_SIZE * MM,
               stroke=1, fill=filled)

    c.setFillColorRGB(0, 0, 0)
    c.setFont(font, 10)
    c.drawString(22 * MM, y(17.0), L.STYLES[style]["title"])
    c.setFillColor(LABEL)
    c.setFont(font, 7)
    c.drawRightString(188 * MM, y(17.0), f"Лист {page + 1}/{L.n_pages(style)}")
    tail = ("строчные — с хвостиками-соединениями, как в середине слова."
            if style == "cursive" else "буквы отдельно, без соединений — как пишете печатными.")
    c.drawString(22 * MM, y(23.0),
                 "Пишите ручкой, которой будет писать принтер, не выходя за ячейку. "
                 "Каждый из 6 вариантов — чуть по-разному.")
    c.drawString(22 * MM, y(26.3), "Буква стоит на сплошной линии, строчные — до пунктира; " + tail)

    for (pg, row, group, ch) in L.slots(style):
        if pg != page:
            continue
        gx, gy = L.label_pos(row, group)
        c.setFillColor(LABEL)
        c.setFont(font, 11)
        c.drawCentredString((gx + L.LABEL_W / 2) * MM, y(gy + L.BASELINE_IN_ROW), ch)
        c.setStrokeColor(GUIDE)
        x0 = gx + L.LABEL_W
        x1 = x0 + L.VARIANTS * L.CELL_W
        base = gy + L.BASELINE_IN_ROW
        c.setLineWidth(0.5)
        c.setDash()
        c.line(x0 * MM, y(base), x1 * MM, y(base))
        c.setLineWidth(0.35)
        c.setDash(1.2, 1.8)
        c.line(x0 * MM, y(base - L.XHEIGHT), x1 * MM, y(base - L.XHEIGHT))
        c.setDash()
        c.setLineWidth(0.25)
        for v in range(L.VARIANTS + 1):
            xx = x0 + v * L.CELL_W
            c.line(xx * MM, y(gy + 1.0), xx * MM, y(gy + L.ROW_H - 1.0))


def build(style, out):
    font = register_font()
    c = canvas.Canvas(out, pagesize=(L.PAGE_W * MM, L.PAGE_H * MM))
    c.setTitle("Бланк почерка — " + L.STYLES[style]["title"])
    for p in range(L.n_pages(style)):
        draw_page(c, p, font, style)
        c.showPage()
    c.save()
    print(f"Готово: {out} ({L.n_pages(style)} стр.)")


def main():
    build("cursive", "blank_cursive.pdf")
    build("print", "blank_print.pdf")


if __name__ == "__main__":
    main()
