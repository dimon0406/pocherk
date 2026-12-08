"""Общая геометрия бланка (все размеры в мм, начало координат — левый верхний угол A4)."""

PAGE_W, PAGE_H = 210.0, 297.0

# Метки по углам: квадраты FID x FID, левые верхние углы
FID = 8.0
FID_POS = [(10.0, 10.0), (192.0, 10.0), (10.0, 279.0), (192.0, 279.0)]  # TL, TR, BL, BR
FID_CENTERS = [(x + FID / 2, y + FID / 2) for x, y in FID_POS]

# Код номера страницы: 4 квадрата сверху по центру (двоичный номер)
CODE_N = 4
CODE_SIZE = 4.0
CODE_Y = 12.0
CODE_X0 = PAGE_W / 2 - (CODE_N * CODE_SIZE + (CODE_N - 1) * 2.0) / 2

# Сетка ячеек
GRID_X0 = 16.0
GRID_Y0 = 28.0
ROW_H = 16.0           # высота строки
BASELINE_IN_ROW = 11.0 # где проходит базовая линия от верха строки
XHEIGHT = 4.0          # высота строчных (пунктир)
LABEL_W = 7.0          # колонка с подсказкой
CELL_W = 13.5
VARIANTS = 6           # вариантов на символ
GROUP_GAP = 2.0
GROUPS_PER_ROW = 2
ROWS_PER_PAGE = 15

LOWER = "абвгдеёжзийклмнопрстуфхцчшщъыьэюя"
UPPER = "АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ"
DIGITS = "0123456789"
PUNCT = ".,:;!?-()«»\"№%+=/"

CHARSET = LOWER + UPPER + DIGITS + PUNCT


def group_width():
    return LABEL_W + VARIANTS * CELL_W


# Два бланка: прописью (курсив) и печатными. Код листа = смещение стиля + номер листа.
STYLES = {
    "cursive": {"offset": 0, "chars": CHARSET, "title": "КУРСИВ (прописью)"},
    "print": {"offset": 8, "chars": LOWER + UPPER, "title": "ПЕЧАТНЫЕ буквы"},
}


def slots(style="cursive"):
    """Возвращает список (page, row, group, char) для каждого символа бланка."""
    out = []
    per_page = ROWS_PER_PAGE * GROUPS_PER_ROW
    for i, ch in enumerate(STYLES[style]["chars"]):
        page = i // per_page
        k = i % per_page
        row = k // GROUPS_PER_ROW
        group = k % GROUPS_PER_ROW
        out.append((page, row, group, ch))
    return out


def n_pages(style="cursive"):
    return max(p for p, *_ in slots(style)) + 1


def page_code(style, page):
    return STYLES[style]["offset"] + page


def decode_code(code):
    """Код листа -> (style, page) или None."""
    for st, v in STYLES.items():
        p = code - v["offset"]
        if 0 <= p < n_pages(st):
            return st, p
    return None


def cell_rect(row, group, variant):
    """Прямоугольник ячейки (x, y, w, h) в мм."""
    gx = GRID_X0 + group * (group_width() + GROUP_GAP)
    x = gx + LABEL_W + variant * CELL_W
    y = GRID_Y0 + row * ROW_H
    return x, y, CELL_W, ROW_H


def label_pos(row, group):
    gx = GRID_X0 + group * (group_width() + GROUP_GAP)
    y = GRID_Y0 + row * ROW_H
    return gx, y


def normalize(data):
    """Приводит файл почерка к виду {"meta":..., "styles": {"cursive": {...}, "print": {...}}}."""
    if data is None:
        return None
    if "styles" not in data:
        data = {"meta": data.get("meta", {}), "styles": {"cursive": data.get("glyphs", {})}}
    data["styles"] = {k: v for k, v in data["styles"].items() if v}
    return data
