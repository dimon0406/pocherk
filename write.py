"""Пишет текст вашим почерком: SVG для Bambu Suite + PNG-превью.

    python write.py текст.txt                       # тетрадь в клетку, правая страница
    python write.py текст.txt --ruling lineyka      # в линейку
    python write.py текст.txt --connect 0.3         # реже соединять буквы
    python write.py текст.txt --seed 7              # другой «заход» того же текста

Результат: out/page_01.svg, out/page_01_preview.png, ...
"""
import argparse
import json
import math
import os
import random
import re
import sys
from collections import defaultdict, deque

import numpy as np

import layout as L

try:
    import pyphen
    HYPH = pyphen.Pyphen(lang="ru_RU")
except Exception:  # без переносов тоже работает
    HYPH = None

SUPERSCRIPT = {"⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4", "⁵": "5", "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9"}
FALLBACK = {"—": "-", "–": "-", "−": "-", "„": "«", "“": "»", "”": "»", "'": ",",
            "ё": "е", "Ё": "Е", "I": "1", "V": "У"}
# латиница -> похожие кириллические
FALLBACK.update(zip("ABCEHKMOPTXaceopxy", "АВСЕНКМОРТХасеорху"))
LETTERS = set("абвгдеёжзийклмнопрстуфхцчшщъыьэюяАБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ")


# ------------------------------------------------------------------ шум

class Noise:
    """Плавный одномерный шум в диапазоне примерно [-1, 1]."""

    def __init__(self, rng):
        self.v = [rng.uniform(-1, 1) for _ in range(4096)]

    def __call__(self, t):
        t = t % 4000
        i = int(math.floor(t))
        f = t - i
        f = f * f * (3 - 2 * f)
        return self.v[i] * (1 - f) + self.v[i + 1] * f


# ------------------------------------------------------------------ геометрия

def resample(p, step):
    if len(p) < 2:
        return p
    seg = np.hypot(*np.diff(p, axis=0).T)
    L = seg.sum()
    if L < step:
        return p
    t = np.concatenate([[0], np.cumsum(seg)])
    n = max(2, int(L / step) + 1)
    u = np.linspace(0, L, n)
    return np.column_stack([np.interp(u, t, p[:, 0]), np.interp(u, t, p[:, 1])])


def direction(p, at_end, look=0.6):
    """Направление движения пера в начале (наружу назад) или в конце штриха."""
    seq = p[::-1] if at_end else p
    acc = 0.0
    j = 1
    while j < len(seq) - 1 and acc < look:
        acc += np.hypot(*(seq[j] - seq[j - 1]))
        j += 1
    j = min(j, len(seq) - 1)
    d = seq[0] - seq[j] if at_end else seq[j] - seq[0]
    n = np.linalg.norm(d)
    return d / n if n > 1e-9 else np.array([1.0, 0.0])


def tame(d):
    if d[0] < 0.35:
        d = np.array([0.6, d[1] * 0.6])
        d /= np.linalg.norm(d)
    return d


def bezier(p0, p1, p2, p3, n=14):
    t = np.linspace(0, 1, n)[:, None]
    return ((1 - t) ** 3) * p0 + 3 * ((1 - t) ** 2) * t * p1 + 3 * (1 - t) * t * t * p2 + t ** 3 * p3


# ------------------------------------------------------------------ почерк

DESC_LOWER = set("дзруфцщ")
# Соединения в русской прописи: почти все буквы соединяются со следующей снизу,
# «о», «в», «ю», «ь», «ъ» — сверху; «л», «м», «я» начинаются крючком снизу;
# овальные буквы начинаются сверху справа на овале, остальные — палочкой сверху.
UPPER_EXIT = set("овюьъОВЮ")
BOTTOM_ENTRY = set("лмяЛМЯ")
OVAL_ENTRY = set("аодфсеёэАОДФСЕЁЭ")
DESC_UPPER = set("ДЗУЦЩ")
X_LETTERS = set("агежиклмнопстхчшъыьэюя")


def resample_cloud(p, n):
    if len(p) >= n:
        return p[np.linspace(0, len(p) - 1, n).astype(int)]
    return p


def _chaikin(p, n=2):
    for _ in range(n):
        if len(p) < 3:
            return p
        q = 0.75 * p[:-1] + 0.25 * p[1:]
        r = 0.25 * p[:-1] + 0.75 * p[1:]
        mid = np.empty((2 * len(q), 2))
        mid[0::2], mid[1::2] = q, r
        p = np.vstack([p[:1], mid, p[-1:]])
    return p


def _smooth_keep_corners(p, amount, passes=2):
    """Убирает мелкую дрожь линии, но не трогает острые углы (без них буквы теряют форму)."""
    if amount <= 0 or len(p) < 5:
        return p
    q = p.copy()
    for _ in range(passes):
        a, b, c = q[:-2], q[1:-1], q[2:]
        v1, v2 = b - a, c - b
        n1 = np.linalg.norm(v1, axis=1) + 1e-9
        n2 = np.linalg.norm(v2, axis=1) + 1e-9
        cos = (v1 * v2).sum(1) / (n1 * n2)
        w = amount * np.clip((cos - 0.5) / 0.5, 0, 1)[:, None]  # угол больше 60° — не сглаживаем
        q[1:-1] = b + w * ((a + c) / 2 - b)
    return q


def glyph_slant(strokes):
    """Наклон буквы в градусах (вправо — плюс) по почти вертикальным участкам."""
    num = den = 0.0
    for s in strokes:
        d = np.diff(np.asarray(s, float), axis=0)
        for dx, dy in d:
            if dy < 0:
                dx, dy = -dx, -dy
            L = math.hypot(dx, dy)
            if L < 1e-6 or dy < 0.7 * L:  # не круче ~45° от вертикали
                continue
            num += L * math.degrees(math.atan2(dx, dy))
            den += L
    return num / den if den > 0.05 else None


def normalize_glyphs(styles, mess=1.0, beauty=0.0):
    """Выравнивает буквы с бланка: низ — на базовую линию, высоту строчных — ближе к средней,
    сглаживает зазубрины скана. Возвращает новый словарь."""
    out = {}
    for st_name, g in styles.items():
        G = {}
        for ch, vs in g.items():
            G[ch] = [{"strokes": [np.array(s, float) for s in v["strokes"]], **{k: v[k] for k in v if k != "strokes"}}
                     for v in vs]
        # сдвиг по вертикали: буквы без выносных вниз ставим низом на линию
        offs = []
        for ch, vs in G.items():
            if not ch.isalpha() or ch in DESC_LOWER or ch in DESC_UPPER:
                continue
            for v in vs:
                ymin = min(s[:, 1].min() for s in v["strokes"])
                offs.append(ymin)
                for s in v["strokes"]:
                    s[:, 1] -= ymin
        typical = float(np.median(offs)) if offs else 0.0
        for ch, vs in G.items():
            if ch in DESC_LOWER or ch in DESC_UPPER:
                for v in vs:
                    for s in v["strokes"]:
                        s[:, 1] -= typical
        # высота строчных: подтягиваем к медиане наполовину
        hs = [max(s[:, 1].max() for s in v["strokes"]) for ch in X_LETTERS for v in G.get(ch, [])]
        med = float(np.median(hs)) if hs else None
        if med:
            for ch, vs in G.items():
                if not ch.islower():
                    continue
                for v in vs:
                    if ch in X_LETTERS:
                        hh = max(s[:, 1].max() for s in v["strokes"])
                        e = 0.6 + 0.4 * max(0.0, 1.0 - mess)
                        e = e + (1.0 - e) * beauty
                        k = (med / hh) ** e if hh > 0.3 else 1.0
                    else:
                        k = 1.0
                    for s in v["strokes"]:
                        s *= k
        # скобки — на всю высоту строки, знаки действий — по центру строчных букв
        if med:
            for ch, vs in G.items():
                for v in vs:
                    pts = np.vstack(v["strokes"])
                    y0, y1 = pts[:, 1].min(), pts[:, 1].max()
                    if ch in "()[]{}" and y1 - y0 > 0.1:
                        k = 1.55 * med / (y1 - y0)
                        for s in v["strokes"]:
                            s[:, 1] = (s[:, 1] - y0) * k - 0.35 * med
                            s[:, 0] *= min(1.0, max(0.6, k))
                    elif ch in "=+-−×÷·<>≤≥±≈≠":
                        dy = 0.45 * med - (y0 + y1) / 2
                        for s in v["strokes"]:
                            s[:, 1] += dy
        # «красивее»: единый наклон для всех букв
        if beauty > 0:
            sl = [(ch, v, glyph_slant(v["strokes"])) for ch, vs in G.items() if ch.isalpha() for v in vs]
            vals = [a for _, _, a in sl if a is not None]
            if vals:
                target = float(np.median(vals))
                for ch, v, a in sl:
                    if a is None:
                        continue
                    t = math.tan(math.radians((target - a) * beauty))
                    for st in v["strokes"]:
                        st[:, 0] += t * st[:, 1]
        # сглаживание (сильнее при «красивее»: уходит дрожь руки и зубцы скана)
        for ch, vs in G.items():
            for v in vs:
                v["strokes"] = [(_chaikin(_smooth_keep_corners(resample(s, 0.3), 0.7 * beauty))
                                 if len(s) > 2 else s).tolist() for s in v["strokes"]]
        out[st_name] = G
    return out


def merge_with_default(data, default):
    """Добавляет в почерк пользователя символы, которых в нём нет, из встроенного почерка
    (масштабируя к высоте букв пользователя). Без своего почерка — просто встроенный."""
    if not data or not L.normalize(data)["styles"]:
        return default
    data = L.normalize(json.loads(json.dumps(data)))
    if not default:
        return data
    d = L.normalize(default)
    k = data["meta"]["xheight"] / d["meta"]["xheight"]
    for style, g in data["styles"].items():
        src = d["styles"].get(style) or {}
        for ch, vs in src.items():
            alias = FALLBACK.get(ch)
            if alias and alias in g:
                continue  # латинскую «a», «x», «y»… берём из своей кириллицы — так почерк однороднее
            if ch not in g:
                g[ch] = [{"strokes": [[[x * k, y * k] for x, y in st] for st in v["strokes"]]} for v in vs]
    return data


class Hand:
    """style: "cursive" — прописью, "print" — печатными, "mixed" — вперемешку (mix — доля печатных)."""

    def __init__(self, data, xh_target, rng, mess=1.0, style="cursive", mix=0.5, beauty=0.0):
        data = L.normalize(data)
        self.sets = normalize_glyphs(data["styles"], mess, beauty)
        self.allowed = self._typical_variants(mess * (1.0 - 0.6 * beauty))
        self.scale = xh_target / data["meta"]["xheight"]
        self.xh = xh_target
        self.rng = rng
        self.mess = mess
        self.style = style
        self.mix = mix
        self.bias = {}
        self.recent = defaultdict(lambda: deque(maxlen=2))
        self.missing = set()

    def order(self, ch):
        if self.style == "print":
            return ["print", "cursive"]
        if self.style == "mixed":
            # у каждой буквы своя «привычка»: какие-то пишутся чаще печатными, какие-то прописью
            key = ch.lower()
            if key not in self.bias:
                self.bias[key] = min(1.0, max(0.0, self.rng.gauss(self.mix, 0.3)))
            if self.rng.random() < self.bias[key]:
                return ["print", "cursive"]
        return ["cursive", "print"]

    def lookup(self, ch):
        for st in self.order(ch):
            g = self.sets.get(st)
            if not g:
                continue
            if ch in g:
                return st, ch, 1.0
            f = FALLBACK.get(ch)
            if f and len(f) == 1 and f in g:
                return st, f, 1.0
        for st in self.order(ch):
            g = self.sets.get(st) or {}
            if ch.lower() in g and ch != ch.lower():
                return st, ch.lower(), 1.35
        self.missing.add(ch)
        return None, None, 1.0

    def _typical_variants(self, mess):
        """Для каждой буквы — варианты, похожие на «среднюю» форму.
        Явные выбросы (случайно испорченная буква) отбрасываются всегда,
        а чем ниже небрежность, тем меньше вариантов остаётся."""
        out = {}
        for st, g in self.sets.items():
            for ch, vs in g.items():
                n = len(vs)
                if n <= 2:
                    out[(st, ch)] = list(range(n))
                    continue
                clouds = []
                for v in vs:
                    pts = np.vstack([np.asarray(s, float) for s in v["strokes"]])
                    pts = pts - [pts[:, 0].mean(), 0]
                    clouds.append(resample_cloud(pts, 80))
                D = np.zeros((n, n))
                for i in range(n):
                    for j in range(i + 1, n):
                        a, b = clouds[i], clouds[j]
                        d = np.sqrt(((a[:, None, :] - b[None, :, :]) ** 2).sum(-1))
                        D[i, j] = D[j, i] = 0.5 * (d.min(1).mean() + d.min(0).mean())
                score = D.sum(1) / (n - 1)
                order = list(np.argsort(score))
                med = float(np.median(score))
                keep = [i for i in order if score[i] <= 1.8 * med] or order[:2]
                k = n if mess >= 0.8 else max(2, int(round(n * (0.4 + 0.6 * mess / 0.8))))
                out[(st, ch)] = [int(i) for i in keep[:k]]
        return out

    def pick(self, st, ch):
        vs = self.sets[st][ch]
        idx = self.allowed.get((st, ch)) or list(range(len(vs)))
        k = (st, ch)
        free = [i for i in idx if i not in self.recent[k]] or idx
        i = self.rng.choice(free)
        self.recent[k].append(i)
        return vs[i]

    def instance(self, ch, slant_deg, fatigue):
        """Один экземпляр буквы: штрихи в локальных мм (x от 0, y вверх от базовой линии)."""
        sup = ch in SUPERSCRIPT
        st_name, key, extra = self.lookup(SUPERSCRIPT.get(ch, ch))
        if key is None:
            return None
        if sup:
            extra *= 0.6
        g = self.pick(st_name, key)
        r, m = self.rng, self.mess
        s = self.scale * extra * (1 + r.gauss(0, 0.025 * m) + 0.04 * fatigue)
        sx = s * (1 + r.gauss(0, 0.03 * m))
        sh = math.tan(math.radians(slant_deg))
        rot = math.radians(r.gauss(0, 0.6 * m))
        cr, sr = math.cos(rot), math.sin(rot)
        A = (0.035 + 0.03 * fatigue) * m * s
        k1, k2, k3, k4 = (r.uniform(0.9, 1.8) for _ in range(4))
        ph1, ph2 = r.uniform(0, 6.3), r.uniform(0, 6.3)
        out = []
        for st in g["strokes"]:
            p = np.array(st, float)
            dot = len(p) == 1
            if not dot:
                p = resample(p, 0.25)
            x, y = p[:, 0] * sx, p[:, 1] * s
            x = x + A * np.sin(k1 * x + k2 * y + ph1)
            y = y + A * np.sin(k3 * x + k4 * y + ph2)
            x = x + y * sh
            x, y = x * cr - y * sr, x * sr + y * cr
            p = np.column_stack([x, y])
            if not dot and len(p) > 3:
                # тремор пера
                seg = np.concatenate([[0], np.cumsum(np.hypot(*np.diff(p, axis=0).T))])
                ph = r.uniform(0, 100)
                w = 0.012 * m * np.array([math.sin(1.9 * t + ph) + 0.5 * math.sin(4.3 * t + 2 * ph) for t in seg])
                d = np.gradient(p, axis=0)
                n = np.linalg.norm(d, axis=1, keepdims=True)
                n[n == 0] = 1
                nrm = np.column_stack([-d[:, 1], d[:, 0]]) / n
                p = p + nrm * w[:, None]
            out.append(p)
        allp = np.vstack(out)
        out = [p - [allp[:, 0].min(), 0] for p in out]
        if sup:  # степень: маленькая цифра сверху
            out = [p + [0, 1.0 * self.xh] for p in out]
        inst = self._order(out, ch)
        inst["style"] = st_name
        return inst

    def _order(self, strokes, ch):
        """Первый штрих начинается в самой левой точке (вход), последний кончается в самой правой (выход)."""
        lines = [i for i, p in enumerate(strokes) if len(p) > 1]
        inst = {"strokes": strokes, "ch": ch, "entry": None, "exit": None}
        if not lines:
            return inst
        ends = []
        for i in lines:
            ends.append((strokes[i][0], i, 0))
            ends.append((strokes[i][-1], i, 1))
        en = min(ends, key=lambda e: e[0][0])
        ex = max(ends, key=lambda e: e[0][0])
        si, ei = en[1], ex[1]
        if si == ei and en[2] == ex[2]:
            return inst
        S = list(strokes)
        if en[2] == 1:
            S[si] = S[si][::-1]
        if ex[2] == 0 and ei != si:
            S[ei] = S[ei][::-1]
        if si == ei and en[2] == 1:
            pass  # уже развёрнут: начало слева, конец справа
        order = [si] + [i for i in range(len(S)) if i not in (si, ei)] + ([ei] if ei != si else [])
        S = [S[i] for i in order]
        inst["strokes"] = S
        inst["entry"] = S[0][0].copy()
        inst["exit"] = S[-1][-1].copy() if len(S[-1]) > 1 else None
        inst["entry_ok"] = True
        return inst


def band_extent(strokes, xh):
    pts = np.vstack(strokes)
    b = pts[(pts[:, 1] > -0.2 * xh) & (pts[:, 1] < 1.15 * xh)]
    if len(b) == 0:
        b = pts
    return b[:, 0].min(), b[:, 0].max()


class Writer:
    def __init__(self, hand, rng, connect=0.6, tight=0.0, width=1.0):
        self.h = hand
        self.rng = rng
        self.connect = connect
        self.tight = tight    # 0..1 — буквы ближе друг к другу, соединения короче
        self.width = width    # ширина букв (1 — как на бланке)
        self.n_slant = Noise(rng)
        self.n_conn = Noise(rng)
        self.page_slant = rng.gauss(0, 0.8)

    # ---------- слитное письмо
    @staticmethod
    def _arclen(p):
        return float(np.hypot(*np.diff(p, axis=0).T).sum()) if len(p) > 1 else 0.0

    def _analyze(self, strokes):
        """Основные штрихи (не точки/крышечки) и их тип: открытый/замкнутый."""
        xh = self.h.xh
        info = []
        for i, p in enumerate(strokes):
            if len(p) < 2 or self._arclen(p) < 0.45 * xh:
                continue
            closed = np.linalg.norm(p[0] - p[-1]) < 0.3 * xh and self._arclen(p) > 1.2 * xh
            info.append((i, closed))
        return info

    def _entry_candidates(self, strokes, info):
        """(точка, индекс штриха, тип): концы открытых штрихов и точки замкнутых."""
        c = []
        for i, closed in info:
            p = strokes[i]
            if closed:
                for j in range(0, len(p) - 1, max(1, len(p) // 24)):
                    c.append((p[j], i, ("loop", j)))
            else:
                c.append((p[0], i, ("start", 0)))
                c.append((p[-1], i, ("end", 0)))
        return c

    @staticmethod
    def _orient_loop(p, j):
        """Замкнутый штрих: начать с точки j, против часовой (как пишут «о», «а»)."""
        q = np.vstack([p[j:-1], p[:j + 1]]) if j else p.copy()
        area = np.sum(q[:-1, 0] * q[1:, 1] - q[1:, 0] * q[:-1, 1])
        return q if area > 0 else q[::-1]

    def _layout_letter(self, strokes, entry, ch=""):
        """Упорядочить штрихи буквы: входной первым (начинается во входе), выходной последним.
        entry: (точка, индекс, тип) или None. Возвращает (штрихи, точка выхода или None)."""
        xh = self.h.xh
        S = [p.copy() for p in strokes]
        info = self._analyze(S)
        if not info:
            return S, None
        main = {i for i, _ in info}
        closed = {i for i, c in info if c}
        first = None
        if entry is not None:
            _, ei, kind = entry
            if kind[0] == "loop":
                S[ei] = self._orient_loop(S[ei], kind[1])
            elif kind[0] == "end":
                S[ei] = S[ei][::-1]
            first = ei
        # выход: самый правый конец открытого основного штриха (не тот, где вошли)
        best = None
        for i in main:
            p = S[i]
            if i in closed:
                continue
            ends = [(p[-1], i, False)] if i == first else [(p[0], i, True), (p[-1], i, False)]
            for pt, idx, rev in ends:
                score = pt[0] + 0.8 * pt[1] if ch in UPPER_EXIT else pt[0] - 0.8 * pt[1]
                if best is None or score > best[0]:
                    best = (score, idx, rev)
        exit_i = None
        if best is not None:
            _, exit_i, rev = best
            if rev:
                S[exit_i] = S[exit_i][::-1]
        elif first is not None:
            exit_i = first  # одна петля («о»): выходим там же, где вошли — сверху
        else:
            # петля без входа: начнём с верхней правой точки
            i = next(iter(closed))
            p = S[i]
            j = int(np.argmax(p[:-1, 0] + p[:-1, 1]))
            S[i] = self._orient_loop(p, j)
            exit_i = i
        order = ([first] if first is not None else []) + \
                [i for i in range(len(S)) if i not in (first, exit_i)] + \
                ([exit_i] if exit_i is not None and exit_i != first else [])
        if exit_i == first and first is not None and len(order) > 1:
            # единственный основной штрих и вход и выход: метки (точки) рисуем до него
            order = [i for i in range(len(S)) if i != first] + [first]
            entry_first = False
        else:
            entry_first = True
        S2 = [S[i] for i in order]
        ex = S2[-1][-1] if exit_i is not None and len(S2[-1]) > 1 else None
        return S2, ex, entry_first

    def word(self, text, x_world, fatigue):
        """Рисует слово. Возвращает (штрихи, правый край, правый край основной части)."""
        h, r, xh = self.h, self.rng, self.h.xh
        cursive = min(1.0, max(0.0, self.connect + 0.25 * self.n_conn(x_world / 60 + fatigue * 7)))
        strokes = []
        prev = None
        right = 0.0
        for ch in text:
            slant = (self.page_slant + 1.3 * h.mess * self.n_slant((x_world + right) / 45)
                     + r.gauss(0, 0.6 * h.mess) + 1.0 * fatigue)
            inst = h.instance(ch, slant, fatigue)
            if inst is None:
                continue
            st = [np.asarray(p, float) for p in inst["strokes"]]
            if self.width != 1.0:
                x0_ = min(p[:, 0].min() for p in st)
                st = [np.column_stack([x0_ + (p[:, 0] - x0_) * self.width, p[:, 1]]) for p in st]
            lo, hi = band_extent(st, xh)
            is_c = inst["style"] == "cursive" and ch in LETTERS
            both = prev is not None and is_c and prev["cursive"] and prev["exit"] is not None
            base = (0.24 - 0.30 * self.tight) if both else (0.3 - 0.15 * self.tight)
            gap = max(-0.1 * xh if both else 0.05, xh * (base + r.gauss(0, 0.05 * h.mess)))
            if ch in ".,:;!?»)":
                gap *= 0.5
            off_nat = 0.0 if prev is None else prev["band_hi"] + gap - lo
            entry = None
            connect = both and r.random() < cursive
            if connect:
                ex = prev["exit"]
                info = self._analyze(st)
                cands = self._entry_candidates(st, info)
                target = xh * r.uniform(0.4, 0.65) * (1.0 - 0.55 * self.tight)
                best = None
                for pt, i, kind in cands:
                    if kind[0] == "loop" and ch not in OVAL_ENTRY:
                        continue
                    dx = pt[0] + off_nat - ex[0]
                    dy = pt[1] - ex[1]
                    w = pt[0] - lo
                    if ch in BOTTOM_ENTRY:        # крючок снизу
                        bias = 0.9 * max(0.0, pt[1]) + 0.3 * w
                    elif ch in OVAL_ENTRY:        # начало овала — сверху справа
                        bias = 0.9 * max(0.0, 0.9 * xh - pt[1])
                    else:                         # палочка с верхней строки
                        bias = 0.9 * max(0.0, 0.9 * xh - pt[1]) + 0.35 * w
                    cost = abs(dx - target) + 0.25 * abs(dy) + bias
                    if best is None or cost < best[0]:
                        best = (cost, pt, i, kind, dx, dy)
                if best is None or abs(best[5]) > 1.1 * xh or best[4] > 1.6 * xh:
                    connect = False
                else:
                    _, pt, i, kind, dx, dy = best
                    shift = np.clip(target - dx, -0.08 * xh, 0.35 * xh)
                    off_nat = off_nat + shift
                    entry = (pt, i, kind)
            if is_c:
                st, ex_pt, entry_first = self._layout_letter(st, entry if connect else None, ch)
            else:
                ex_pt, entry_first = None, True
            off = off_nat
            st = [p + [off, 0] for p in st]
            if connect and entry_first:
                a = strokes.pop()
                b = st[0]
                p0, p3 = a[-1], b[0]
                L_ = np.linalg.norm(p3 - p0)
                d0 = tame(direction(a, True))
                d1 = direction(b, False)
                conn = bezier(p0, p0 + d0 * L_ * 0.4, p3 - d1 * L_ * 0.3, p3, n=12)
                st = [np.vstack([a, conn[1:-1], b])] + st[1:]
            elif connect and not entry_first:
                # сначала метки, потом основной штрих с подводкой — переставим подводку на основной
                a = strokes.pop()
                b = st[-1]
                p0, p3 = a[-1], b[0]
                L_ = np.linalg.norm(p3 - p0)
                conn = bezier(p0, p0 + tame(direction(a, True)) * L_ * 0.4,
                              p3 - direction(b, False) * L_ * 0.3, p3, n=12)
                strokes.append(np.vstack([a, conn[1:-1], b]))
                strokes.extend(st[:-1])
                # выход остаётся в конце основного штриха, но он уже не последний — переносим
                last = strokes.pop(len(strokes) - len(st[:-1]) - 1)
                strokes.append(last)
                st = []
            strokes.extend(st)
            pts = np.vstack([p for p in strokes[-max(1, len(inst["strokes"])):]]) if st == [] else np.vstack(st)
            prev = {"ch": ch, "cursive": is_c,
                    "exit": (ex_pt + [off, 0]) if ex_pt is not None else None,
                    "band_hi": hi + off, "x0": off, "w": pts[:, 0].max() - off}
            right = max(right, pts[:, 0].max())
        return strokes, right, (prev["band_hi"] if prev else 0.0)


    def phrase(self, text, x_world, fatigue):
        """Несколько слов подряд (для числителя/знаменателя)."""
        xh = self.h.xh
        out, x = [], 0.0
        for n, w in enumerate(text.split()):
            if n:
                x += xh * max(0.5, 0.8 + self.rng.gauss(0, 0.12 * self.h.mess))
            st, wd, wb = self.word(w, x_world + x, fatigue)
            out += [p + [x, 0] for p in st]
            x += wb
        return out, x

    def fraction(self, num, den, x_world, fatigue, pitch):
        """Дробь: числитель на линейке сверху, знаменатель на следующей, черта между ними.
        Координаты — от «средней» линии строки с дробями (на ней пишутся =, ·, буквы пунктов)."""
        xh, r, m = self.h.xh, self.rng, self.h.mess
        sn, wn = self.phrase(num, x_world, fatigue)
        sd, wd = self.phrase(den, x_world, fatigue)
        pad = 0.25 * xh
        W = max(wn, wd) + 2 * pad
        bar = 0.35 * xh
        y_num = (pitch - xh) / 2 + 0.35 * xh
        y_den = y_num - pitch
        out = [p + [pad + (W - 2 * pad - wn) / 2, y_num] for p in sn]
        out += [p + [pad + (W - 2 * pad - wd) / 2, y_den] for p in sd]
        xs = np.linspace(r.uniform(0, 0.15) * xh, W - r.uniform(0, 0.15) * xh, 12)
        ph = r.uniform(0, 6.3)
        ys = bar + r.gauss(0, 0.03 * m) * xh + 0.02 * m * xh * np.sin(xs / (0.9 * xh) + ph) \
            + (xs - xs[0]) * r.gauss(0, 0.008 * m)
        out.append(np.column_stack([xs, ys]))
        return out, W


# ------------------------------------------------------------------ раскладка

MATH_OPS = set("+-=·×÷:<>≤≥≈≠±*−")


def _strip_parens(t):
    t = t.strip()
    if len(t) >= 2 and t[0] == "(" and t[-1] == ")":
        depth = 0
        for i, c in enumerate(t):
            depth += c == "("
            depth -= c == ")"
            if depth == 0 and i < len(t) - 1:
                return t
        return t[1:-1].strip()
    return t


def parse_fractions(line):
    """Строка -> список слов и дробей ("frac", числитель, знаменатель).
    Дробь — это «/» без пробелов вокруг; числитель и знаменатель — ближайшие слагаемые
    или выражения в скобках (внешние скобки снимаются, как при записи дробной чертой)."""
    items = []
    i, start, n = 0, 0, len(line)
    while i < n:
        if line[i] == "/" and 0 < i < n - 1 and line[i - 1] != " " and line[i + 1] != " ":
            j, depth = i - 1, 0
            while j >= start:
                c = line[j]
                if c == ")":
                    depth += 1
                elif c == "(":
                    if depth == 0:
                        break
                    depth -= 1
                elif depth == 0 and (c == " " or c in MATH_OPS or c in ",;"):
                    break
                j -= 1
            a = j + 1
            k, depth = i + 1, 0
            while k < n:
                c = line[k]
                if c == "(":
                    depth += 1
                elif c == ")":
                    if depth == 0:
                        break
                    depth -= 1
                elif depth == 0 and (c == " " or c in MATH_OPS or c in ",;"):
                    break
                k += 1
            num, den = line[a:i], line[i + 1:k]
            if num.strip() and den.strip():
                items += line[start:a].split()
                items.append(("frac", _strip_parens(num), _strip_parens(den)))
                start = i = k
                continue
        i += 1
    items += line[start:].split()
    return items


UL_TYPES = {"_": "single", "=": "double", "~": "wave", "-": "dash", ".": "dashdot"}
_gid = [0]


def parse_marks(line):
    """{~слово|прил.}: первый символ — тип подчёркивания (_ одна черта, = две, ~ волна, - пунктир,
    . точка-тире), после | — подпись над словом. Без символа типа — только подпись."""
    items = []
    pos = 0
    for m in re.finditer(r"\{([^{}]*)\}", line):
        items += parse_fractions(line[pos:m.start()])
        body = m.group(1)
        label = None
        if "|" in body:
            body, label = body.rsplit("|", 1)
            label = label.strip() or None
        ut = None
        if body[:1] in UL_TYPES:
            ut, body = UL_TYPES[body[0]], body[1:]
        words = body.split()
        _gid[0] += 1
        if not words and label:
            words = [""]
        for i, w in enumerate(words):
            items.append(("w", w, ut, label if i == 0 else None, _gid[0], len(words)))
        pos = m.end()
    items += parse_fractions(line[pos:])
    return items


def tokens(text):
    paras = re.split(r"\n\s*\n|\n", text.strip())
    return [parse_marks(p) for p in paras if p.strip()]


def hyphen_splits(word):
    if HYPH is None or len(word) < 5:
        return []
    m = re.match(r"^([«(\"]*)(.*?)([.,:;!?»)\"]*)$", word)
    pre, core, post = m.groups()
    if len(core) < 5:
        return []
    pos = [p for p in HYPH.positions(core) if 2 <= p <= len(core) - 2]
    return [(pre + core[:p], core[p:] + post) for p in reversed(pos)]


def layout(paras, writer, cfg):
    rng = writer.rng
    xh = writer.h.xh
    pages = []
    lines_per_page = int((cfg.page_h - cfg.first_baseline - cfg.bottom) // cfg.pitch) + 1
    page_no = 0

    ncols = max(1, int(getattr(cfg, "columns", 1) or 1))
    col_gap = 6.0

    def bounds(pn, col=0):
        right_page = cfg.side == "right" or (cfg.side == "alternate" and pn % 2 == 0)
        if right_page:
            a, b = cfg.inner, cfg.page_w - cfg.outer
        else:
            a, b = cfg.outer, cfg.page_w - cfg.inner
        w = (b - a - col_gap * (ncols - 1)) / ncols
        a += col * (w + col_gap)
        return a, a + w

    cur = []
    line = 0
    col = 0
    left, right = bounds(page_no)
    total_lines = lines_per_page
    noise_base = Noise(rng)
    lstate = {}

    def new_line(indent=0.0, tall=False):
        nonlocal line, cur, page_no, left, right, col
        if lstate:
            line += 2 if lstate.get("tall") else 1
        if line >= lines_per_page or (tall and line + 1 >= lines_per_page):
            line = 0
            if col + 1 < ncols:
                col += 1
            else:
                pages.append(cur)
                cur = []
                col = 0
                page_no += 1
            left, right = bounds(page_no, col)
        lstate["id"] = lstate.get("id", 0) + 1
        lstate.update(
            tall=tall,
            y=cfg.first_baseline + line * cfg.pitch + ((cfg.pitch / 2 - 0.15 * xh) if tall else 0.0),
            x=left + abs(rng.gauss(0, 0.5)) + indent,
            slope=rng.gauss(0, 0.004) * writer.h.mess,
            x0=left,
            limit=right - rng.uniform(0, 2.5),
            phase=rng.uniform(0, 1000),
        )

    def place(strokes, x):
        f = (line + 0.5) / total_lines
        out = []
        for p in strokes:
            X = p[:, 0] + x
            Y = (lstate["y"] + lstate["slope"] * (X - lstate["x0"])
                 + 0.28 * xh * writer.h.mess * np.array([noise_base(lstate["phase"] + t / 14) for t in X]) * 0.35
                 - p[:, 1])
            out.append(np.column_stack([X, Y]))
        cur.extend(out)

    seg = {}  # открытое подчёркивание/подпись: gid, ut, label, x0, x1, line_id

    def underline(ut, x0, x1):
        L = x1 - x0
        if L <= 0.3:
            return []
        m = writer.h.mess
        y0 = -0.62 * xh + rng.gauss(0, 0.05 * xh)
        tilt = rng.gauss(0, 0.012)

        def line_pts(a, b, dy=0.0, wave=False):
            n = max(4, int((b - a) / 0.5))
            xs = np.linspace(a, b, n)
            ys = y0 + dy + tilt * (xs - x0) + 0.04 * xh * m * np.sin(xs / (2.3 * xh) + rng.uniform(0, 6))
            if wave:
                ys = ys + 0.16 * xh * np.sin((xs - a) / (0.32 * xh))
            return np.column_stack([xs - x0, ys])

        if ut == "single":
            return [line_pts(x0, x1)]
        if ut == "double":
            return [line_pts(x0, x1), line_pts(x0 + rng.uniform(-0.2, 0.3), x1 + rng.uniform(-0.3, 0.2), -0.34 * xh)]
        if ut == "wave":
            return [line_pts(x0, x1, wave=True)]
        out, x = [], x0
        dash, gap = 1.1 * xh, 0.45 * xh
        while x < x1 - 0.2:
            b = min(x1, x + dash * rng.uniform(0.85, 1.15))
            out.append(line_pts(x, b))
            x = b + gap
            if ut == "dashdot" and x < x1 - 0.3:
                yy = y0 + tilt * (x - x0)
                out.append(np.array([[x - x0, yy], [x - x0 + 0.18, yy + 0.02]]))
                x += 0.18 + gap
        return out

    def flush():
        if not seg:
            return
        if seg["line_id"] == lstate.get("id"):
            st = underline(seg["ut"], seg["x0"], seg["x1"]) if seg["ut"] else []
            if st:
                place(st, seg["x0"])
            if seg["label"]:
                k = 0.5
                ls, lw = writer.phrase(seg["label"], seg["x0"], 0.0)
                cx = (seg["x0"] + seg["x1"]) / 2 - lw * k / 2
                place([p * k + [0, 1.55 * xh] for p in ls], cx)
        seg.clear()

    def mark(w, x0, x1):
        _, _, ut, label, gid, _n = w
        if seg and seg["gid"] == gid and seg["line_id"] == lstate.get("id"):
            seg["x1"] = x1
            return
        flush()
        seg.update(gid=gid, ut=ut, label=label, x0=x0, x1=x1, line_id=lstate.get("id"))

    for pi, words in enumerate(paras):
        flush()
        tall = any(isinstance(w, tuple) and w[0] == "frac" for w in words)
        label = (len(words) == 1 and isinstance(words[0], str)
                 and re.fullmatch(r"[\w№]{1,3}[).]", words[0]) is not None)  # «а)», «2.» — без абзаца
        new_line(indent=cfg.indent + rng.uniform(-1, 1) if cfg.indent > 0 and not tall and not label else 0.0,
                 tall=tall)
        queue = list(words)
        first = True
        while queue:
            w = queue.pop(0)
            fat = (line / max(1, total_lines - 1)) * cfg.fatigue
            gap = 0.0 if first else xh * (1.0 - 0.3 * writer.tight) * max(0.6, min(1.9, 1.2 + rng.gauss(0, 0.25 * writer.h.mess)))
            if isinstance(w, tuple) and w[0] == "w":
                st, wd, wb = writer.word(w[1], lstate["x"] + gap, fat) if w[1] else ([], 0.0, 0.0)
                if w[1] and lstate["x"] + gap + wd > lstate["limit"] and not first:
                    flush()
                    new_line(tall=tall)
                    gap = 0.0
                    st, wd, wb = writer.word(w[1], lstate["x"], fat)
                x0 = lstate["x"] + gap
                place(st, x0)
                pad = 0.12 * xh
                mark(w, x0 - pad, x0 + max(wd, 1.2 * xh) + pad)
                lstate["x"] += gap + wb
                first = False
                continue
            if isinstance(w, tuple):
                flush()
                st, wd = writer.fraction(w[1], w[2], lstate["x"] + gap, fat, cfg.pitch)
                if lstate["x"] + gap + wd > lstate["limit"] and not first:
                    new_line(tall=True)
                    gap = 0.0
                place(st, lstate["x"] + gap)
                lstate["x"] += gap + wd
                first = False
                continue
            flush()
            st, wd, wb = writer.word(w, lstate["x"] + gap, fat)
            if lstate["x"] + gap + wd <= lstate["limit"]:
                place(st, lstate["x"] + gap)
                lstate["x"] += gap + wb
                first = False
                continue
            # перенос
            done = False
            for a, b in hyphen_splits(w):
                st2, wd2, _ = writer.word(a + "-", lstate["x"] + gap, fat)
                if lstate["x"] + gap + wd2 <= lstate["limit"] + 1.0:
                    place(st2, lstate["x"] + gap)
                    queue.insert(0, b)
                    done = True
                    break
            if not done and first:
                place(st, lstate["x"] + gap)  # слово длиннее строки — пишем как есть
                lstate["x"] += gap + wb
                first = False
                continue
            new_line(tall=tall)
            first = True
            if not done:
                queue.insert(0, w)
    flush()
    pages.append(cur)
    return pages


# ------------------------------------------------------------------ вывод

def dot_path(c, r=0.22):
    a = np.linspace(0, 2 * math.pi, 9)
    return np.column_stack([c[0] + r * np.cos(a), c[1] + r * np.sin(a)])


def rotate_points(p, cfg, deg):
    """Поворот страницы по часовой стрелке на deg (0/90/180/270)."""
    W, H = cfg.page_w, cfg.page_h
    x, y = p[:, 0], p[:, 1]
    if deg == 90:
        return np.column_stack([H - y, x])
    if deg == 180:
        return np.column_stack([W - x, H - y])
    if deg == 270:
        return np.column_stack([y, W - x])
    return p


def write_svg(strokes, cfg, path):
    deg = int(getattr(cfg, "rotate", 0) or 0) % 360
    W, H = (cfg.page_h, cfg.page_w) if deg in (90, 270) else (cfg.page_w, cfg.page_h)
    parts = []
    for p in strokes:
        if len(p) == 1:
            p = dot_path(p[0])
        p = rotate_points(np.asarray(p, float), cfg, deg)
        d = "M" + " L".join(f"{x:.2f} {y:.2f}" for x, y in p)
        parts.append(f'<path d="{d}"/>')
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}mm" height="{H}mm" '
           f'viewBox="0 0 {W} {H}">\n'
           f'<g fill="none" stroke="#1a237e" stroke-width="0.4" stroke-linecap="round" stroke-linejoin="round">\n'
           + "\n".join(parts) + "\n</g>\n</svg>\n")
    with open(path, "w", encoding="utf-8") as f:
        f.write(svg)


def preview_image(strokes, cfg, pn, S=16, half=True):
    from PIL import Image, ImageDraw
    W, H = int(cfg.page_w * S), int(cfg.page_h * S)
    im = Image.new("RGB", (W, H), (252, 252, 248))
    d = ImageDraw.Draw(im)
    if cfg.ruling == "kletka":
        for k in range(0, int(cfg.page_w / 5) + 1):
            d.line([(k * 5 * S, 0), (k * 5 * S, H)], fill=(170, 200, 225), width=2)
        for k in range(0, int(cfg.page_h / 5) + 1):
            yy = (cfg.first_baseline % 5 + k * 5) * S
            d.line([(0, yy), (W, yy)], fill=(170, 200, 225), width=2)
    else:
        for k in range(0, int(cfg.page_h / cfg.pitch) + 2):
            yy = (cfg.first_baseline % cfg.pitch + k * cfg.pitch) * S
            d.line([(0, yy), (W, yy)], fill=(170, 200, 225), width=2)
    right_page = cfg.side == "right" or (cfg.side == "alternate" and pn % 2 == 0)
    mx = (cfg.page_w - cfg.outer + 2) if right_page else (cfg.outer - 2)
    d.line([(mx * S, 0), (mx * S, H)], fill=(230, 120, 120), width=3)
    ink = (26, 35, 126)
    lw = max(2, int(0.45 * S))
    for p in strokes:
        if len(p) == 1:
            x, y = p[0] * S
            d.ellipse((x - lw / 2, y - lw / 2, x + lw / 2, y + lw / 2), fill=ink)
            continue
        pts = [tuple(q) for q in (p * S)]
        d.line(pts, fill=ink, width=lw, joint="curve")
        for q in (pts[0], pts[-1]):
            d.ellipse((q[0] - lw / 2, q[1] - lw / 2, q[0] + lw / 2, q[1] + lw / 2), fill=ink)
    if half:
        im = im.resize((W // 2, H // 2), Image.LANCZOS)
    return im


def write_preview(strokes, cfg, path, pn):
    preview_image(strokes, cfg, pn).save(path)


DEFAULTS = dict(ruling="kletka", page="170x205", pitch=None, xh=None, side="right", outer=22.0,
                inner=6.0, first=None, bottom=7.0, indent=8.0, connect=0.9, mess=1.0, fatigue=1.0, seed=None,
                style="cursive", mix=0.5, rotate=0, columns=1, beauty=0.0, tight=0.0, width=1.0)


def make_cfg(**kw):
    o = dict(DEFAULTS)
    o.update({k: v for k, v in kw.items() if v is not None or k in ("pitch", "xh", "first", "seed")})
    cfg = argparse.Namespace(**o)
    cfg.page_w, cfg.page_h = (float(v) for v in str(cfg.page).lower().split("x"))
    if cfg.pitch is None:
        cfg.pitch = 10.0 if cfg.ruling == "kletka" else 8.0
    if cfg.first is None:
        cfg.first_baseline = 15.0 if cfg.ruling == "kletka" else 16.0
    else:
        cfg.first_baseline = cfg.first
    return cfg


SUP_DIGITS = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")


def prepare_text(text):
    """Удобный ввод: x^2 -> x², a*b -> a·b, … -> ..."""
    text = text.replace("…", "...").replace("\u00a0", " ")
    text = re.sub(r"\^(?:\((\d+)\)|(\d+))", lambda m: (m.group(1) or m.group(2)).translate(SUP_DIGITS), text)
    text = re.sub(r"(?<=\S)\s*\*\s*(?=\S)", " · ", text)
    return text


def load_default():
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    try:
        with open(os.path.join(base, "default_glyphs.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def generate(text, data, cfg, default=None):
    """Возвращает (страницы, seed, отсутствующие символы)."""
    data = merge_with_default(data, default if default is not None else load_default())
    seed = cfg.seed if cfg.seed is not None else random.randrange(10 ** 6)
    rng = random.Random(seed)
    xh = cfg.xh or data["meta"]["xheight"]
    beauty = float(getattr(cfg, "beauty", 0.0) or 0.0)
    hand = Hand(data, xh, rng, cfg.mess * (1.0 - 0.4 * beauty), cfg.style, cfg.mix, beauty)
    writer = Writer(hand, rng, cfg.connect, float(getattr(cfg, "tight", 0.0) or 0.0),
                    float(getattr(cfg, "width", 1.0) or 1.0))
    text = prepare_text(text)
    pages = layout(tokens(text), writer, cfg) if text.strip() else [[]]
    return pages, seed, sorted(hand.missing)


def main():
    ap = argparse.ArgumentParser(description="Текст -> SVG вашим почерком")
    ap.add_argument("text", help="файл с текстом (UTF-8) или '-' для stdin")
    ap.add_argument("-g", "--glyphs", default="glyphs.json")
    ap.add_argument("-o", "--out", default="out")
    ap.add_argument("--ruling", choices=["kletka", "lineyka"], default="kletka")
    ap.add_argument("--page", default="170x205", help="размер листа тетради, мм")
    ap.add_argument("--pitch", type=float, help="расстояние между строками, мм (клетка: 10, линейка: 8)")
    ap.add_argument("--xh", type=float, help="высота строчных букв, мм (по умолчанию — как на бланке)")
    ap.add_argument("--side", choices=["right", "left", "alternate"], default="right",
                    help="где поля: right — справа (правая страница), alternate — чередовать")
    ap.add_argument("--outer", type=float, default=22.0, help="ширина полей, мм")
    ap.add_argument("--inner", type=float, default=6.0, help="отступ у корешка, мм")
    ap.add_argument("--first", type=float, default=None, help="первая базовая линия от верха, мм")
    ap.add_argument("--bottom", type=float, default=7.0)
    ap.add_argument("--indent", type=float, default=8.0, help="красная строка, мм (0 — без)")
    ap.add_argument("--style", choices=["cursive", "print", "mixed"], default="cursive",
                    help="cursive — прописью, print — печатными, mixed — вперемешку")
    ap.add_argument("--mix", type=float, default=0.5, help="для mixed: доля печатных букв (0..1)")
    ap.add_argument("--connect", type=float, default=0.6, help="курсив: 0 — раздельно, 1 — всегда слитно")
    ap.add_argument("--mess", type=float, default=1.0, help="сила разброса (1 — норм, 1.5 — небрежно)")
    ap.add_argument("--fatigue", type=float, default=1.0, help="«усталость» к концу страницы")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--beauty", type=float, default=0.0, help="0..1 — сделать почерк аккуратнее и красивее")
    ap.add_argument("--tight", type=float, default=0.0, help="0..1 — плотнее, буквы ближе")
    ap.add_argument("--width", type=float, default=1.0, help="ширина букв (0.7..1.2)")
    ap.add_argument("--columns", type=int, choices=[1, 2, 3], default=1, help="число столбцов на странице")
    ap.add_argument("--rotate", type=int, choices=[0, 90, 180, 270], default=0,
                    help="повернуть SVG по часовой (если тетрадь лежит на коврике боком)")
    a = vars(ap.parse_args())
    text_path, glyphs_path, out = a.pop("text"), a.pop("glyphs"), a.pop("out")
    cfg = make_cfg(**a)
    text = sys.stdin.read() if text_path == "-" else open(text_path, encoding="utf-8").read()
    data = None
    if os.path.exists(glyphs_path):
        with open(glyphs_path, encoding="utf-8") as f:
            data = json.load(f)
    else:
        print("Своего почерка нет — пишу встроенным.")
    pages, seed, missing = generate(text, data, cfg)
    os.makedirs(out, exist_ok=True)
    for i, st in enumerate(pages):
        base = os.path.join(out, f"page_{i + 1:02d}")
        write_svg(st, cfg, base + ".svg")
        write_preview(st, cfg, base + "_preview.png", i)
    print(f"Готово: {len(pages)} стр. в папке {out} (seed={seed})")
    if missing:
        print("Нет в почерке, пропущены:", " ".join(missing))


if __name__ == "__main__":
    main()
