"""Извлекает буквы из фото/сканов заполненных бланков (курсив и печатные) в glyphs.json.

    python extract.py фото1.jpg фото2.jpg ... -o glyphs.json

Можно подать листы обоих бланков сразу или по очереди: новые листы добавляются к файлу.

Порядок файлов не важен: номер листа читается с бланка.
Рядом сохраняются debug_list_N.jpg — проверьте, что красные линии легли на буквы.
"""
import argparse
import json
import math
import os
import sys

import cv2
import numpy as np

import layout as L

S = 14.0  # пикселей на мм после выравнивания

ORTH = [(-1, 0), (1, 0), (0, -1), (0, 1)]
DIAG = [(-1, -1), (-1, 1), (1, -1), (1, 1)]


# ---------------------------------------------------------------- выравнивание

def find_fiducials(img):
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    k = max(31, (min(h, w) // 20) | 1)
    bw = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, k, 25)
    cnts, _ = cv2.findContours(bw, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    W = max(h, w)
    cands = []
    for c in cnts:
        a = cv2.contourArea(c)
        if not (0.00015 * W * W < a < 0.006 * W * W):
            continue
        (cx, cy), (rw, rh), _ = cv2.minAreaRect(c)
        if rw == 0 or rh == 0 or not (0.7 < rw / rh < 1.4):
            continue
        if a / (rw * rh) < 0.85:
            continue
        # квадрат должен быть залит
        mask = np.zeros_like(gray)
        cv2.drawContours(mask, [c], -1, 255, -1)
        if cv2.mean(gray, mask=mask)[0] > 110:
            continue
        cands.append((cx, cy, a))
    if len(cands) < 4:
        return None
    # берём самые крупные (угловые метки крупнее квадратиков кода)
    cands.sort(key=lambda t: -t[2])
    big = cands[0][2]
    cands = [c for c in cands if c[2] > big * 0.45]
    if len(cands) < 4:
        return None
    corners = [(0, 0), (w, 0), (0, h), (w, h)]
    pick = []
    for cx0, cy0 in corners:
        best = min(cands, key=lambda t: (t[0] - cx0) ** 2 + (t[1] - cy0) ** 2)
        pick.append((best[0], best[1]))
    if len(set(pick)) < 4:
        return None
    return np.float32(pick)


def warp_page(img):
    pts = find_fiducials(img)
    if pts is None:
        return None
    dst = np.float32([(x * S, y * S) for x, y in L.FID_CENTERS])
    M = cv2.getPerspectiveTransform(pts, dst)
    return cv2.warpPerspective(img, M, (int(L.PAGE_W * S), int(L.PAGE_H * S)),
                               flags=cv2.INTER_CUBIC, borderValue=(255, 255, 255))


def read_page_code(page):
    gray = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)
    n = 0
    for b in range(L.CODE_N):
        x = L.CODE_X0 + b * (L.CODE_SIZE + 2.0)
        r = gray[int((L.CODE_Y + 1) * S):int((L.CODE_Y + L.CODE_SIZE - 1) * S),
                 int((x + 1) * S):int((x + L.CODE_SIZE - 1) * S)]
        if r.mean() < 120:
            n |= 1 << b
    return n


def ink_mask(page, scale=None):
    """Маска чернил. Убирает розовые направляющие и тени (в т.ч. резкие) по цвету.

    1) кандидаты — всё заметно темнее локального фона в красном канале;
    2) если чернила синие — «ядро» берём только синеватые пиксели, затем
       добираем края штрихов рядом с ядром; серые тени и розовые линии отпадают.
    """
    S_ = scale or S
    r = page[:, :, 2].astype(np.float32)
    k = int(3 * S_) | 1
    bg = cv2.dilate(r, np.ones((k, k), np.uint8))
    bg = cv2.GaussianBlur(bg, (k, k), 0)
    cand = (r / np.maximum(bg, 1)) < 0.72
    diff = page[:, :, 2].astype(np.int16) - page[:, :, 0].astype(np.int16)  # R - B
    if not cand.any():
        return cand
    med = float(np.median(diff[cand]))
    if med < -6:  # синяя ручка
        core = cand & (diff < -3)
        g = max(1, int(round(0.3 * S_)))
        near = cv2.dilate(core.astype(np.uint8), np.ones((2 * g + 1, 2 * g + 1), np.uint8)) > 0
        # компоненты, в которых заметная доля синего, берём целиком (кроме явно розового)
        n, lab, st, _ = cv2.connectedComponentsWithStats(cand.astype(np.uint8), 8)
        core_cnt = np.bincount(lab[core], minlength=n)
        frac = core_cnt / np.maximum(st[:, 4], 1)
        good = frac > 0.12
        good[0] = False
        return core | (cand & near & (diff < 12)) | (good[lab] & (diff < 12))
    return cand & (diff < 8)  # чёрная/другая ручка: убираем только розовое


# ---------------------------------------------------------------- скелет -> штрихи

def skeletonize(img):
    """Утончение Чжана — Суэня (без scikit-image)."""
    I = np.pad(img.astype(np.uint8), 1)
    changed = True
    while changed:
        changed = False
        for step in (0, 1):
            P2, P3, P4 = I[:-2, 1:-1], I[:-2, 2:], I[1:-1, 2:]
            P5, P6, P7 = I[2:, 2:], I[2:, 1:-1], I[2:, :-2]
            P8, P9 = I[1:-1, :-2], I[:-2, :-2]
            C = I[1:-1, 1:-1]
            B = P2 + P3 + P4 + P5 + P6 + P7 + P8 + P9
            seq = [P2, P3, P4, P5, P6, P7, P8, P9, P2]
            A = sum(((seq[k] == 0) & (seq[k + 1] == 1)).astype(np.uint8) for k in range(8))
            if step == 0:
                m = ((P2 * P4 * P6) == 0) & ((P4 * P6 * P8) == 0)
            else:
                m = ((P2 * P4 * P8) == 0) & ((P2 * P6 * P8) == 0)
            D = (C == 1) & (B >= 2) & (B <= 6) & (A == 1) & m
            if D.any():
                C[D] = 0
                changed = True
    return I[1:-1, 1:-1].astype(bool)


def trace_skeleton(skel):
    P = set(zip(*np.nonzero(skel)))

    def nb(p):
        y, x = p
        out = [(y + dy, x + dx) for dy, dx in ORTH if (y + dy, x + dx) in P]
        for dy, dx in DIAG:
            q = (y + dy, x + dx)
            if q in P and (y + dy, x) not in P and (y, x + dx) not in P:
                out.append(q)
        return out

    N = {p: nb(p) for p in P}
    deg = {p: len(v) for p, v in N.items()}
    nodes = {p for p in P if deg[p] != 2}

    # кластеры развилок
    cluster = {}
    cid = 0
    for p in nodes:
        if deg[p] < 3 or p in cluster:
            continue
        stack = [p]
        cluster[p] = cid
        while stack:
            q = stack.pop()
            y, x = q
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    r = (y + dy, x + dx)
                    if r in nodes and deg[r] >= 3 and r not in cluster:
                        cluster[r] = cid
                        stack.append(r)
        cid += 1
    centroid = {}
    for p, c in cluster.items():
        centroid.setdefault(c, []).append(p)
    centroid = {c: np.mean(v, axis=0) for c, v in centroid.items()}

    def label(p):
        if p in cluster:
            return ("c", cluster[p])
        return ("e", p)

    seen = set()
    edges = []  # (points[list of (y,x)], label_a, label_b)
    for n in nodes:
        for q in N[n]:
            key = (min(n, q), max(n, q))
            if key in seen:
                continue
            seen.add(key)
            path = [n, q]
            prev, cur = n, q
            while cur not in nodes:
                nxt = None
                for r in N[cur]:
                    k2 = (min(cur, r), max(cur, r))
                    if r != prev and k2 not in seen:
                        nxt = r
                        break
                if nxt is None:
                    break
                seen.add((min(cur, nxt), max(cur, nxt)))
                path.append(nxt)
                prev, cur = cur, nxt
            edges.append([path, label(path[0]), label(path[-1])])
        if not N[n]:
            edges.append([[n], ("e", n), ("e", n)])

    # замкнутые контуры без узлов (буква «о»)
    visited = {p for e in edges for p in e[0]}
    for p in P:
        if p in visited or deg[p] != 2:
            continue
        path = [p]
        visited.add(p)
        prev, cur = None, p
        while True:
            nxt = [r for r in N[cur] if r != prev and r not in visited]
            if not nxt:
                break
            prev, cur = cur, nxt[0]
            visited.add(cur)
            path.append(cur)
        path.append(p)
        edges.append([path, ("loop", None), ("loop", None)])

    # убираем шум внутри кластеров
    edges = [e for e in edges if not (e[1] == e[2] and e[1][0] == "c" and len(e[0]) <= 4)]

    def arclen(pts):
        a = np.asarray(pts, float)
        return float(np.sum(np.hypot(*np.diff(a, axis=0).T))) if len(a) > 1 else 0.0

    # обрезка коротких «шпор»
    spur = 0.6 * S
    for _ in range(2):
        cnt = {}
        for e in edges:
            for lab in (e[1], e[2]):
                if lab[0] == "c":
                    cnt[lab] = cnt.get(lab, 0) + 1
        keep = []
        for e in edges:
            a, b = e[1], e[2]
            is_spur = ((a[0] == "e" and b[0] == "c" and cnt.get(b, 0) >= 3) or
                       (b[0] == "e" and a[0] == "c" and cnt.get(a, 0) >= 3))
            if is_spur and arclen(e[0]) < spur:
                continue
            keep.append(e)
        edges = keep

    # точки в виде float (x, y), концы у развилок тянем к центру кластера
    E = []
    for path, a, b in edges:
        pts = [(float(x), float(y)) for y, x in path]
        if a[0] == "c":
            cy, cx = centroid[a[1]]
            pts.insert(0, (cx, cy))
        if b[0] == "c":
            cy, cx = centroid[b[1]]
            pts.append((cx, cy))
        E.append((np.array(pts), a, b))

    # склейка штрихов на развилках по принципу «наименьший поворот»
    def out_dir(pts, at_start):
        seq = pts if at_start else pts[::-1]
        k = min(len(seq) - 1, int(1.2 * S))
        if k < 1:
            return np.zeros(2)
        d = seq[k] - seq[0]
        n = np.linalg.norm(d)
        return d / n if n > 0 else d

    ends = {}
    for i, (pts, a, b) in enumerate(E):
        if a[0] == "c":
            ends.setdefault(a, []).append((i, 0))
        if b[0] == "c":
            ends.setdefault(b, []).append((i, 1))
    partner = {}
    for lab, lst in ends.items():
        lst = list(lst)
        while len(lst) >= 2:
            best = None
            for ii in range(len(lst)):
                for jj in range(ii + 1, len(lst)):
                    (e1, s1), (e2, s2) = lst[ii], lst[jj]
                    if e1 == e2:
                        continue
                    d1 = out_dir(E[e1][0], s1 == 0)
                    d2 = out_dir(E[e2][0], s2 == 0)
                    c = float(d1 @ d2)
                    if best is None or c < best[0]:
                        best = (c, ii, jj)
            if best is None or best[0] > -0.35:
                break
            _, ii, jj = best
            partner[lst[ii]] = lst[jj]
            partner[lst[jj]] = lst[ii]
            lst = [x for k, x in enumerate(lst) if k not in (ii, jj)]

    used = set()
    strokes = []

    def walk(start_edge, start_side):
        pts_all = []
        e, side = start_edge, start_side
        while e not in used:
            used.add(e)
            pts = E[e][0] if side == 0 else E[e][0][::-1]
            pts_all.extend(pts.tolist() if not pts_all else pts[1:].tolist())
            other = (e, 1 - side)
            if other not in partner:
                break
            e, side = partner[other]
        return np.array(pts_all)

    for i in range(len(E)):
        for side in (0, 1):
            if i not in used and (i, side) not in partner:
                strokes.append(walk(i, side))
    for i in range(len(E)):
        if i not in used:
            strokes.append(walk(i, 0))
    return [s for s in strokes if len(s)]


def smooth(pts, win=5):
    if len(pts) < win + 2:
        return pts
    closed = np.linalg.norm(pts[0] - pts[-1]) < 1.5
    k = np.ones(win) / win
    if closed:
        ext = np.vstack([pts[-win:], pts, pts[:win]])
        out = np.column_stack([np.convolve(ext[:, i], k, "same") for i in range(2)])[win:-win]
        out[-1] = out[0]
        return out
    ext = np.vstack([np.repeat(pts[:1], win, 0), pts, np.repeat(pts[-1:], win, 0)])
    out = np.column_stack([np.convolve(ext[:, i], k, "same") for i in range(2)])[win:-win]
    out[0], out[-1] = pts[0], pts[-1]
    return out


def rdp(pts, eps):
    if len(pts) < 3:
        return pts
    a, b = pts[0], pts[-1]
    ab = b - a
    n = np.linalg.norm(ab)
    if n == 0:
        d = np.linalg.norm(pts - a, axis=1)
    else:
        d = np.abs(ab[0] * (pts[:, 1] - a[1]) - ab[1] * (pts[:, 0] - a[0])) / n
    i = int(np.argmax(d))
    if d[i] > eps:
        return np.vstack([rdp(pts[:i + 1], eps)[:-1], rdp(pts[i:], eps)])
    return np.vstack([a, b])


# ---------------------------------------------------------------- ячейки

def fill_holes(m, max_area):
    inv = (~m).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(inv, 4)
    h, w = m.shape
    m = m.copy()
    for i in range(1, n):
        x, y, bw, bh, a = st[i]
        if a <= max_area and x > 0 and y > 0 and x + bw < w and y + bh < h:
            m[lab == i] = True
    return m


def extract_page(page, mask, style, page_idx, out, debug):
    dbg = page.copy()
    for (pg, row, group, ch) in L.slots(style):
        if pg != page_idx:
            continue
        for v in range(L.VARIANTS):
            x, y, w, h = L.cell_rect(row, group, v)
            X0, X1 = int((x - 3) * S), int((x + w + 3) * S)
            Y0, Y1 = int((y + 0.6) * S), int((y + h - 0.3) * S)
            sub = mask[Y0:Y1, X0:X1].copy()
            sub = fill_holes(sub, int(0.12 * S * S))
            n, lab, stats, cents = cv2.connectedComponentsWithStats(sub.astype(np.uint8), 8)
            keep = np.zeros_like(sub)
            for i in range(1, n):
                if stats[i][4] < 0.06 * S * S:
                    continue
                cx = cents[i][0] / S + X0 / S
                if x <= cx < x + w:
                    keep |= lab == i
            if keep.sum() < 0.3 * S * S:
                continue
            sk = skeletonize(keep)
            strokes = []
            for s in trace_skeleton(sk):
                s = smooth(s.astype(float))
                s = rdp(s, 0.35)
                mm = np.column_stack([(s[:, 0] + X0) / S, L.BASELINE_IN_ROW + y - (s[:, 1] + Y0) / S])
                if len(mm) == 1 or np.sum(np.hypot(*np.diff(mm, axis=0).T)) < 0.45:
                    mm = mm.mean(axis=0, keepdims=True)  # точка
                strokes.append(mm)
                pix = np.column_stack([s[:, 0] + X0, s[:, 1] + Y0]).astype(np.int32)
                cv2.polylines(dbg, [pix], False, (0, 0, 255), 2)
            if not strokes:
                continue
            allp = np.vstack(strokes)
            xmin = float(allp[:, 0].min())
            g = {
                "strokes": [[[round(float(px - xmin), 3), round(float(py), 3)] for px, py in st]
                            for st in strokes],
                "width": round(float(allp[:, 0].max() - xmin), 3),
                "ymin": round(float(allp[:, 1].min()), 3),
                "ymax": round(float(allp[:, 1].max()), 3),
            }
            out.setdefault(ch, []).append(g)
    if debug:
        ok, buf = cv2.imencode(".jpg", cv2.resize(dbg, None, fx=0.5, fy=0.5), [cv2.IMWRITE_JPEG_QUALITY, 80])
        buf.tofile(debug)  # работает и с кириллицей в пути на Windows


def extract_files(paths, out_path, debug_dir=None, log=print, merge=True):
    """Распознаёт листы бланков (курсив и/или печатные) и сохраняет почерк.

    merge=True — символы с новых листов заменяют старые, остальное в файле сохраняется.
    """
    found = {}  # style -> {char: [variants]}
    done = set()
    for path in paths:
        name = os.path.basename(path)
        img = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            log(f"! {name}: не открылся")
            continue
        page = warp_page(img)
        if page is None:
            log(f"! {name}: не нашёл 4 чёрных квадрата по углам — переснимите весь лист целиком")
            continue
        dec = L.decode_code(read_page_code(page))
        if dec is None:
            log(f"! {name}: не прочитался номер листа (квадратики сверху по центру)")
            continue
        style, idx = dec
        title = "курсив" if style == "cursive" else "печатные"
        if (style, idx) in done:
            log(f"  {name}: {title}, лист {idx + 1} уже был — добавляю варианты")
        done.add((style, idx))
        mask = ink_mask(page)
        dbg = os.path.join(debug_dir, f"debug_{style}_{idx + 1}.jpg") if debug_dir else None
        extract_page(page, mask, style, idx, found.setdefault(style, {}), dbg)
        log(f"  {name}: {title}, лист {idx + 1} — ок")

    if not any(found.values()):
        log("Ничего не распознано.")
        return {"total": 0, "styles": {}}

    data = None
    if merge and os.path.exists(out_path):
        try:
            with open(out_path, encoding="utf-8") as f:
                data = L.normalize(json.load(f))
        except Exception:
            data = None
    if data is None:
        data = {"meta": {}, "styles": {}}
    for style, g in found.items():
        data["styles"].setdefault(style, {}).update(g)

    ref = data["styles"].get("cursive") or data["styles"].get("print")
    xs = [g["ymax"] for ch in "аосевхнмшкзи" for g in ref.get(ch, [])]
    data["meta"] = {"xheight": round(float(np.median(xs)) if xs else L.XHEIGHT, 3), "version": 2}
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)

    stats = {}
    for style, g in data["styles"].items():
        chars = L.STYLES[style]["chars"]
        title = "Курсив" if style == "cursive" else "Печатные"
        total = sum(len(v) for v in g.values())
        missing = [c for c in chars if c not in g]
        few = [c for c in chars if c in g and len(g[c]) < 3]
        stats[style] = {"total": total, "chars": len(g), "missing": missing}
        log(f"{title}: {len(g)} символов, {total} вариантов")
        if missing:
            log("   нет: " + " ".join(missing))
        if few:
            log("   мало вариантов (<3): " + " ".join(few))
    log(f"Высота строчных ≈ {data['meta']['xheight']:.2f} мм")
    return {"total": sum(s["total"] for s in stats.values()), "styles": stats}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("images", nargs="+")
    ap.add_argument("-o", "--out", default="glyphs.json")
    ap.add_argument("--no-debug", action="store_true")
    ap.add_argument("--fresh", action="store_true", help="не объединять с существующим файлом почерка")
    a = ap.parse_args()
    dbg = None if a.no_debug else (os.path.dirname(a.out) or ".")
    extract_files(a.images, a.out, dbg, merge=not a.fresh)


if __name__ == "__main__":
    sys.exit(main())
