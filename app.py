"""Почерк для H2D — оконная программа.

Запуск из исходников:  python app.py
Сборка .exe:           build_exe.bat
"""
import json
import os
import queue
import random
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import base64
import io

from PIL import Image, ImageDraw

import extract as EX
import layout as L
import updater as UP
import write as WR
from version import VERSION

APP = "Почерк для H2D"


# ---------------------------------------------------------------- пути

def resource(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


def data_dir():
    root = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    d = os.path.join(root, "Pocherk")
    os.makedirs(d, exist_ok=True)
    return d


GLYPHS = os.path.join(data_dir(), "glyphs.json")
SETTINGS = os.path.join(data_dir(), "settings.json")


def open_path(p):
    try:
        if sys.platform.startswith("win"):
            os.startfile(p)  # noqa
        elif sys.platform == "darwin":
            subprocess.Popen(["open", p])
        else:
            subprocess.Popen(["xdg-open", p])
    except Exception as e:
        messagebox.showerror(APP, str(e))


def to_photo(im):
    """PIL -> tk.PhotoImage через PNG (без ImageTk — так надёжнее в собранном .exe)."""
    buf = io.BytesIO()
    im.convert("RGB").save(buf, "PNG", compress_level=1)
    return tk.PhotoImage(data=base64.b64encode(buf.getvalue()))


# ---------------------------------------------------------------- превью почерка

def _style_sheet(g, chars, width):
    chars = [c for c in chars if c in g]
    cols, per = 6, 3
    cell = width / (cols * per)
    S = cell / 11.0
    rows = (len(chars) + cols - 1) // cols
    im = Image.new("RGB", (width, int(rows * cell * 1.25) + 10), "white")
    d = ImageDraw.Draw(im)
    for i, ch in enumerate(chars):
        r, c = divmod(i, cols)
        for v, gl in enumerate(g[ch][:per]):
            ox = (c * per + v) * cell + cell * 0.15
            oy = r * cell * 1.25 + cell * 0.85
            for st in gl["strokes"]:
                pts = [(ox + x * S, oy - y * S) for x, y in st]
                if len(pts) == 1:
                    x, y = pts[0]
                    d.ellipse((x - 1.5, y - 1.5, x + 1.5, y + 1.5), fill=(26, 35, 126))
                else:
                    d.line(pts, fill=(26, 35, 126), width=2)
        if c:
            x = c * per * cell
            d.line([(x, r * cell * 1.25 + 4), (x, (r + 1) * cell * 1.25 - 4)], fill=(225, 225, 225))
    return im


def glyph_sheet(data, width=900):
    parts = []
    for style in ("cursive", "print"):
        g = data["styles"].get(style)
        if not g:
            continue
        head = Image.new("RGB", (width, 44), "white")
        ImageDraw.Draw(head).text((10, 10), "Курсив" if style == "cursive" else "Печатные",
                                  fill=(90, 90, 90), font=_font(22))
        parts += [head, _style_sheet(g, L.STYLES[style]["chars"], width)]
    if not parts:
        return None
    im = Image.new("RGB", (width, sum(p.height for p in parts)), "white")
    y = 0
    for p in parts:
        im.paste(p, (0, y))
        y += p.height
    return im


def _font(size):
    from PIL import ImageFont
    for p in ("C:/Windows/Fonts/segoeui.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            pass
    return ImageFont.load_default()


# ---------------------------------------------------------------- окно

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP} {VERSION}")
        try:
            self.iconbitmap(resource("pocherk.ico"))
        except Exception:
            pass
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{min(1280, sw - 40)}x{min(860, sh - 80)}+10+10")
        self.minsize(min(1000, sw - 40), min(640, sh - 80))
        self.data = None
        self.pages = []
        self.page_i = 0
        self.seed = None
        self.cfg = None
        self.q = queue.Queue()
        self._tkimg = None
        self._sheetimg = None
        self.settings = self._load_settings()

        style = ttk.Style(self)
        try:
            style.theme_use("vista" if sys.platform.startswith("win") else "clam")
        except tk.TclError:
            pass
        style.configure("Big.TButton", padding=(14, 8))
        style.configure("H.TLabel", font=("Segoe UI", 13, "bold"))

        self.upd_bar = tk.Frame(self, background="#fff4c2")
        self.upd_lbl = tk.Label(self.upd_bar, text="", background="#fff4c2", font=("Segoe UI", 10))
        self.upd_lbl.pack(side="left", padx=10, pady=6)
        self.upd_btn = ttk.Button(self.upd_bar, text="Обновить", command=self._do_update)
        self.upd_btn.pack(side="left")
        self.upd_info = None

        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=8, pady=8)
        self.tab_blank = ttk.Frame(nb, padding=16)
        self.tab_hand = ttk.Frame(nb, padding=16)
        self.tab_text = ttk.Frame(nb, padding=10)
        nb.add(self.tab_blank, text="  1. Бланк  ")
        nb.add(self.tab_hand, text="  2. Мой почерк  ")
        nb.add(self.tab_text, text="  3. Текст → SVG  ")
        self.nb = nb

        self._build_blank()
        self._build_hand()
        self._build_text()
        self._load_glyphs()
        if self.data and self.data["styles"]:
            nb.select(self.tab_text)
            self.after(300, lambda: self._generate(new_seed=False))
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._poll)
        self.after(1500, lambda: self._check_updates(silent=True))

    # ---------- настройки
    def _load_settings(self):
        try:
            with open(SETTINGS, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _on_close(self, save_only=False):
        s = {k: v.get() for k, v in self.vars.items()}
        s["text"] = self.text.get("1.0", "end-1c")
        try:
            with open(SETTINGS, "w", encoding="utf-8") as f:
                json.dump(s, f, ensure_ascii=False)
        except Exception:
            pass
        if not save_only:
            self.destroy()

    # ---------- вкладка 1
    def _build_blank(self):
        f = self.tab_blank
        ttk.Label(f, text="Бланки для записи почерка", style="H.TLabel").pack(anchor="w")
        txt = (
            "Бланков два — заполните те, которыми пишете (или оба):\n"
            "     • КУРСИВ — 4 листа: строчные и заглавные прописью, цифры и знаки;\n"
            "     • ПЕЧАТНЫЕ — 3 листа: строчные и заглавные печатными буквами.\n\n"
            "1. Сохраните бланк и распечатайте в масштабе 100% (без «вписать в страницу»).\n\n"
            "2. Заполните той ручкой, которой будет писать принтер:\n"
            "     • каждый символ 6 раз и каждый раз чуть по-разному — из этого разброса и получается «живость»;\n"
            "     • низ буквы стоит на сплошной линии, строчные доходят до пунктира;\n"
            "     • в курсиве строчные пишите как в середине слова — с хвостиками-соединениями;\n"
            "     • не выходите за ячейку; розовые линии при распознавании исчезают.\n\n"
            "3. Сфотографируйте каждый лист целиком, сверху, при ровном свете — "
            "все 4 чёрных квадрата по углам должны быть в кадре.\n\n"
            "Дальше — вкладка «2. Мой почерк». Листы обоих бланков можно распознавать вместе или по очереди."
        )
        ttk.Label(f, text=txt, justify="left", wraplength=950).pack(anchor="w", pady=(12, 18))
        for style, title in (("cursive", "Бланк КУРСИВ (4 листа)"), ("print", "Бланк ПЕЧАТНЫЕ (3 листа)")):
            row = ttk.Frame(f)
            row.pack(anchor="w", pady=4)
            ttk.Button(row, text=f"Сохранить: {title}…", style="Big.TButton", width=36,
                       command=lambda st=style: self._save_blank(st)).pack(side="left")
            ttk.Button(row, text="Открыть", command=lambda st=style: open_path(resource(f"blank_{st}.pdf"))).pack(
                side="left", padx=10)
        self._about_row(f)

    def _about_row(self, f):
        bottom = ttk.Frame(f)
        bottom.pack(side="bottom", fill="x")
        ttk.Label(bottom, text=f"Версия {VERSION}  ·  почерк и настройки: {data_dir()}",
                  foreground="#777").pack(side="left")
        ttk.Button(bottom, text="Проверить обновления",
                   command=lambda: self._check_updates(silent=False)).pack(side="right")

    def _save_blank(self, style):
        name = "Бланк почерка - курсив.pdf" if style == "cursive" else "Бланк почерка - печатные.pdf"
        p = filedialog.asksaveasfilename(defaultextension=".pdf", initialfile=name, filetypes=[("PDF", "*.pdf")])
        if p:
            shutil.copyfile(resource(f"blank_{style}.pdf"), p)
            open_path(p)

    # ---------- вкладка 2
    def _build_hand(self):
        f = self.tab_hand
        top = ttk.Frame(f)
        top.pack(fill="x")
        ttk.Button(top, text="Распознать фото листов…", style="Big.TButton",
                   command=self._pick_photos).pack(side="left")
        ttk.Button(top, text="Проверочные картинки", command=lambda: open_path(data_dir())).pack(
            side="left", padx=8)
        ttk.Button(top, text="Загрузить почерк из файла…", command=self._import_glyphs).pack(side="left")
        ttk.Button(top, text="Сохранить почерк в файл…", command=self._export_glyphs).pack(side="left", padx=8)
        self.hand_status = ttk.Label(f, text="", style="H.TLabel")
        self.hand_status.pack(anchor="w", pady=(12, 6))
        self.prog = ttk.Progressbar(f, mode="indeterminate")
        body = ttk.Frame(f)
        body.pack(fill="both", expand=True)
        self.log = tk.Text(body, height=8, width=50, wrap="word", font=("Consolas", 10), relief="flat",
                           background="#f6f6f6")
        self.log.pack(side="left", fill="y")
        sheet_frame = ttk.Frame(body)
        sheet_frame.pack(side="left", fill="both", expand=True, padx=(10, 0))
        self.sheet_canvas = tk.Canvas(sheet_frame, background="white", highlightthickness=0)
        sb = ttk.Scrollbar(sheet_frame, orient="vertical", command=self.sheet_canvas.yview)
        self.sheet_canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.sheet_canvas.pack(side="left", fill="both", expand=True)
        self.sheet_canvas.bind("<Configure>", lambda e: self._show_sheet())
        self.sheet_canvas.bind_all("<MouseWheel>", self._wheel)

    def _wheel(self, e):
        if str(self.nb.select()) == str(self.tab_hand):
            self.sheet_canvas.yview_scroll(int(-e.delta / 120), "units")

    def _logw(self, msg):
        self.q.put(("log", msg))

    def _pick_photos(self):
        paths = filedialog.askopenfilenames(
            title="Фото заполненных листов бланка",
            filetypes=[("Изображения", "*.jpg *.jpeg *.png *.bmp *.tif *.tiff *.webp"), ("Все файлы", "*.*")])
        if not paths:
            return
        self.log.delete("1.0", "end")
        self.prog.pack(fill="x", pady=(0, 8), before=self.log.master)
        self.prog.start(12)

        def work():
            try:
                res = EX.extract_files(list(paths), GLYPHS, data_dir(), log=self._logw, merge=True)
                self.q.put(("done", res))
            except Exception as e:
                self.q.put(("err", repr(e)))

        threading.Thread(target=work, daemon=True).start()

    def _poll(self):
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "log":
                    self.log.insert("end", val + "\n")
                    self.log.see("end")
                elif kind == "update":
                    self._show_update(val)
                elif kind == "upd_none":
                    messagebox.showinfo(APP, f"У вас последняя версия ({VERSION}).")
                elif kind == "upd_prog":
                    self.upd_lbl.config(text=val)
                elif kind == "upd_ready":
                    self._on_close(save_only=True)
                    UP.install_and_restart(val)
                    self.destroy()
                    return
                elif kind == "upd_err":
                    self.upd_btn.state(["!disabled"])
                    self.upd_lbl.config(text="Не удалось обновить: " + val)
                else:
                    self.prog.stop()
                    self.prog.pack_forget()
                    if kind == "err":
                        messagebox.showerror(APP, val)
                    else:
                        self._load_glyphs()
                        if val["total"]:
                            self._generate(new_seed=False)
        except queue.Empty:
            pass
        self.after(100, self._poll)

    # ---------- обновления
    def _check_updates(self, silent):
        def work():
            try:
                info = UP.check()
                if info:
                    self.q.put(("update", info))
                elif not silent:
                    self.q.put(("upd_none", None))
            except Exception as e:
                if not silent:
                    self.q.put(("log", f"Проверка обновлений: {e}"))
                    self.q.put(("upd_err", "нет связи с GitHub"))
        threading.Thread(target=work, daemon=True).start()

    def _show_update(self, info):
        self.upd_info = info
        self.upd_lbl.config(text=f"Доступна новая версия {info['version']} (у вас {VERSION}).")
        self.upd_btn.state(["!disabled"])
        self.upd_bar.pack(fill="x", before=self.nb)

    def _do_update(self):
        info = self.upd_info
        if not info:
            return
        if not UP.frozen() or not info.get("url"):
            import webbrowser
            webbrowser.open(info["page"])
            return
        self.upd_btn.state(["disabled"])
        dest = os.path.join(os.path.dirname(sys.executable), "Pocherk.new.exe")

        def prog(got, total):
            mb = got / 1048576
            t = f"Скачиваю версию {info['version']}: {mb:.1f}"
            if total:
                t += f" из {total / 1048576:.1f} МБ ({got * 100 // total}%)"
            else:
                t += " МБ"
            self.q.put(("upd_prog", t))

        def work():
            try:
                try:
                    UP.download(info["url"], dest, prog)
                    path = dest
                except PermissionError:
                    path = os.path.join(UP.tempfile.gettempdir(), "Pocherk.new.exe")
                    UP.download(info["url"], path, prog)
                self.q.put(("upd_prog", "Устанавливаю, программа перезапустится…"))
                self.q.put(("upd_ready", path))
            except Exception as e:
                self.q.put(("upd_err", str(e)))
        threading.Thread(target=work, daemon=True).start()

    def _load_glyphs(self):
        try:
            with open(GLYPHS, encoding="utf-8") as f:
                self.data = json.load(f)
        except Exception:
            self.data = None
        if self.data:
            self.data = L.normalize(self.data)
        if self.data and self.data["styles"]:
            parts = []
            for style, name in (("cursive", "курсив"), ("print", "печатные")):
                g = self.data["styles"].get(style)
                if not g:
                    parts.append(f"{name} — не загружен")
                    continue
                n = sum(len(v) for v in g.values())
                miss = [c for c in L.STYLES[style]["chars"] if c not in g]
                t = f"{name}: {len(g)} симв., {n} вариантов"
                if miss:
                    t += f" (нет: {' '.join(miss[:20])})"
                parts.append(t)
            self.hand_status.config(text="Почерк — " + ";  ".join(parts))
            self.sheet_src = glyph_sheet(self.data, 1100)
            if not self.vars["xh"].get():
                self.vars["xh"].set(f"{self.data['meta']['xheight']:.1f}")
        else:
            self.hand_status.config(text="Почерк ещё не загружен — распознайте фото заполненного бланка.")
            self.sheet_src = None
        self._show_sheet()

    def _show_sheet(self):
        c = self.sheet_canvas
        c.delete("all")
        if not getattr(self, "sheet_src", None):
            return
        w = max(200, c.winfo_width())
        im = self.sheet_src
        im = im.resize((w, int(im.height * w / im.width)), Image.LANCZOS)
        self._sheetimg = to_photo(im)
        c.create_image(0, 0, image=self._sheetimg, anchor="nw")
        c.configure(scrollregion=(0, 0, im.width, im.height))

    def _import_glyphs(self):
        p = filedialog.askopenfilename(filetypes=[("Почерк", "*.json")])
        if p:
            try:
                with open(p, encoding="utf-8") as f:
                    d = json.load(f)
                d = L.normalize(d)
                assert d["styles"] and "xheight" in d["meta"]
                shutil.copyfile(p, GLYPHS)
                self._load_glyphs()
            except Exception:
                messagebox.showerror(APP, "Это не файл почерка.")

    def _export_glyphs(self):
        if not self.data:
            return
        p = filedialog.asksaveasfilename(defaultextension=".json", initialfile="мой_почерк.json",
                                         filetypes=[("Почерк", "*.json")])
        if p:
            shutil.copyfile(GLYPHS, p)

    # ---------- вкладка 3
    def _build_text(self):
        f = self.tab_text
        s = self.settings
        left = ttk.Frame(f, width=460)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        right = ttk.Frame(f)
        right.pack(side="left", fill="both", expand=True, padx=(10, 0))

        textlbl = ttk.Label(left, text="Текст (абзац — с новой строки):")
        tf = ttk.Frame(left)
        self.text = tk.Text(tf, wrap="word", height=8, font=("Segoe UI", 11), undo=True, relief="solid", borderwidth=1)
        tsb = ttk.Scrollbar(tf, command=self.text.yview)
        self.text.configure(yscrollcommand=tsb.set)
        tsb.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        self.text.insert("1.0", s.get("text", "Пример текста. Вставьте сюда свой конспект и нажмите «Написать»."))
        self.text.bind("<Control-Return>", lambda e: (self._generate(new_seed=False), "break")[1])

        self.vars = {}
        opts = ttk.Frame(left)
        opts.pack(side="bottom", fill="x")

        def var(key, default):
            v = tk.StringVar(value=str(s.get(key, default)))
            self.vars[key] = v
            return v

        def row(r, label, widget):
            ttk.Label(opts, text=label).grid(row=r, column=0, sticky="w", pady=2)
            widget.grid(row=r, column=1, sticky="ew", pady=2, padx=(8, 0))

        opts.columnconfigure(1, weight=1)
        rul = ttk.Combobox(opts, textvariable=var("ruling", "Клетка"), values=["Клетка", "Линейка"],
                           state="readonly", width=12)
        rul.bind("<<ComboboxSelected>>", self._ruling_changed)
        row(1, "Тетрадь", rul)
        row(0, "Стиль", ttk.Combobox(opts, textvariable=var("style", "Курсив"),
                                      values=["Курсив", "Печатные", "Вперемешку"], state="readonly", width=12))
        row(2, "Поля", ttk.Combobox(opts, textvariable=var("side", "Справа"),
                                    values=["Справа", "Слева", "Чередовать"], state="readonly", width=12))

        def spin(key, default, lo, hi, step):
            return ttk.Spinbox(opts, textvariable=var(key, default), from_=lo, to=hi, increment=step, width=8)

        row(3, "Высота строчных, мм", spin("xh", "", 2.0, 7.0, 0.1))
        row(4, "Между строками, мм", spin("pitch", "10", 4, 20, 0.5))
        row(5, "Первая строка от верха, мм", spin("first", "15", 3, 40, 0.5))
        row(6, "Ширина полей, мм", spin("outer", "22", 0, 50, 1))
        row(7, "Отступ у корешка, мм", spin("inner", "6", 0, 30, 1))
        row(8, "Красная строка, мм", spin("indent", "8", 0, 30, 1))
        row(9, "Размер листа, мм", ttk.Entry(opts, textvariable=var("page", "170x205"), width=10))

        def scale(r, key, default, lo, hi, left_t, right_t):
            v = tk.DoubleVar(value=float(s.get(key, default)))
            self.vars[key] = v
            fr = ttk.Frame(opts)
            ttk.Label(fr, text=left_t, foreground="#777").pack(side="left")
            ttk.Scale(fr, variable=v, from_=lo, to=hi).pack(side="left", fill="x", expand=True, padx=4)
            ttk.Label(fr, text=right_t, foreground="#777").pack(side="left")
            row(r, {"connect": "Слитность (курсив)", "mess": "Небрежность",
                    "mix": "Вперемешку: печатных"}[key], fr)

        scale(10, "connect", 0.6, 0.0, 1.0, "раздельно", "слитно")
        scale(12, "mess", 1.0, 0.4, 2.0, "аккуратно", "небрежно")
        scale(11, "mix", 0.5, 0.0, 1.0, "меньше", "больше")

        btns = ttk.Frame(left)
        ttk.Button(btns, text="Написать", style="Big.TButton",
                   command=lambda: self._generate(new_seed=False)).pack(side="left")
        ttk.Button(btns, text="Другой вариант", style="Big.TButton",
                   command=lambda: self._generate(new_seed=True)).pack(side="left", padx=6)
        ttk.Button(btns, text="Сохранить SVG…", style="Big.TButton",
                   command=self._save_svg).pack(side="left")
        self.status = ttk.Label(left, text="", foreground="#555", wraplength=440)
        opts.pack_forget()
        self.status.pack(side="bottom", anchor="w", pady=(6, 0))
        btns.pack(side="bottom", fill="x", pady=(10, 0))
        opts.pack(side="bottom", fill="x")
        textlbl.pack(anchor="w")
        tf.pack(fill="both", expand=True, pady=(4, 8))

        nav = ttk.Frame(right)
        nav.pack(fill="x")
        ttk.Button(nav, text="◀", width=3, command=lambda: self._page(-1)).pack(side="left")
        self.page_lbl = ttk.Label(nav, text="", width=14, anchor="center")
        self.page_lbl.pack(side="left")
        ttk.Button(nav, text="▶", width=3, command=lambda: self._page(1)).pack(side="left")
        self.canvas = tk.Canvas(right, background="#d9d9d9", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True, pady=(6, 0))
        self.canvas.bind("<Configure>", lambda e: self._show_page())

    def _ruling_changed(self, _=None):
        k = self.vars["ruling"].get() == "Клетка"
        self.vars["pitch"].set("10" if k else "8")
        self.vars["first"].set("15" if k else "16")

    def _num(self, key):
        try:
            return float(str(self.vars[key].get()).replace(",", "."))
        except ValueError:
            return None

    def _generate(self, new_seed):
        if not self.data or not self.data["styles"]:
            messagebox.showinfo(APP, "Сначала загрузите почерк на вкладке «2. Мой почерк».")
            self.nb.select(self.tab_hand)
            return
        if new_seed or self.seed is None:
            self.seed = random.randrange(10 ** 6)
        side = {"Справа": "right", "Слева": "left", "Чередовать": "alternate"}[self.vars["side"].get()]
        try:
            self.cfg = WR.make_cfg(
                ruling="kletka" if self.vars["ruling"].get() == "Клетка" else "lineyka",
                page=self.vars["page"].get().replace("х", "x").replace("×", "x"),
                pitch=self._num("pitch"), xh=self._num("xh"), first=self._num("first"),
                outer=self._num("outer") or 0.0, inner=self._num("inner") or 0.0,
                indent=self._num("indent") or 0.0,
                connect=float(self.vars["connect"].get()), mess=float(self.vars["mess"].get()),
                style={"Курсив": "cursive", "Печатные": "print", "Вперемешку": "mixed"}[self.vars["style"].get()],
                mix=float(self.vars["mix"].get()),
                side=side, seed=self.seed)
            self.pages, _, missing = WR.generate(self.text.get("1.0", "end-1c"), self.data, self.cfg)
        except Exception as e:
            messagebox.showerror(APP, f"Не получилось: {e}")
            return
        self.page_i = min(self.page_i, len(self.pages) - 1)
        t = f"Страниц: {len(self.pages)} · вариант №{self.seed}"
        want = self.cfg.style
        have = self.data["styles"]
        if want in ("print", "mixed") and "print" not in have:
            t += "\nПечатных букв нет — использован курсив. Заполните бланк ПЕЧАТНЫЕ."
        if want in ("cursive", "mixed") and "cursive" not in have:
            t += "\nКурсива нет — использованы печатные. Заполните бланк КУРСИВ."
        if missing:
            t += f"\nНет в почерке (пропущены): {' '.join(missing)}"
        self.status.config(text=t)
        self._show_page()

    def _page(self, d):
        if self.pages:
            self.page_i = max(0, min(len(self.pages) - 1, self.page_i + d))
            self._show_page()

    def _show_page(self):
        c = self.canvas
        c.delete("all")
        if not self.pages or not self.cfg:
            c.create_text(c.winfo_width() // 2, c.winfo_height() // 2,
                          text="Нажмите «Написать»", fill="#777", font=("Segoe UI", 14))
            return
        h = max(200, c.winfo_height() - 20)
        S = h / self.cfg.page_h * 2
        im = WR.preview_image(self.pages[self.page_i], self.cfg, self.page_i, S=S)
        self._tkimg = to_photo(im)
        c.create_image(c.winfo_width() // 2, 10, image=self._tkimg, anchor="n")
        self.page_lbl.config(text=f"стр. {self.page_i + 1} из {len(self.pages)}")

    def _save_svg(self):
        if not self.pages:
            self._generate(new_seed=False)
            if not self.pages:
                return
        d = filedialog.askdirectory(title="Куда сохранить SVG")
        if not d:
            return
        for i, st in enumerate(self.pages):
            WR.write_svg(st, self.cfg, os.path.join(d, f"page_{i + 1:02d}.svg"))
        self.status.config(text=self.status.cget("text") + f"\nСохранено {len(self.pages)} SVG в {d}")
        open_path(d)


def main():
    if sys.platform.startswith("win"):
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    App().mainloop()


if __name__ == "__main__":
    main()
