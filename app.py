"""Почерк для H2D — оконная программа.

Запуск из исходников:  python app.py
Сборка .exe:           build_exe.bat (или GitHub Actions)
"""
import base64
import io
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

from PIL import Image, ImageDraw, ImageFont

import extract as EX
import layout as L
import updater as UP
import write as WR
from version import VERSION

try:
    import sv_ttk
except Exception:  # тема необязательна — без неё будет стандартный вид
    sv_ttk = None

APP = "Почерк"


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


def system_dark():
    if not sys.platform.startswith("win"):
        return False
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                           r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
        return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except Exception:
        return False


# ---------------------------------------------------------------- палитры

PALETTES = {
    "light": dict(bg="#fafafa", card="#fafafa", text="#1b1b1b", muted="#6b6b6b", field="#ffffff",
                  border="#e0e0e0", accent="#2f5fd0", stage="#eceef1", ink=(26, 35, 126),
                  sheet_bg=(255, 255, 255), sheet_line=(232, 232, 232), banner="#fff4ce",
                  banner_text="#5c4a00", ok="#1a7f37", warn="#9a6700"),
    "dark": dict(bg="#1c1c1c", card="#1c1c1c", text="#f2f2f2", muted="#a0a0a0", field="#2d2d2d",
                 border="#3a3a3a", accent="#7aa2ff", stage="#141414", ink=(160, 186, 255),
                 sheet_bg=(28, 28, 28), sheet_line=(58, 58, 58), banner="#3d3418",
                 banner_text="#f5d77a", ok="#5bd17a", warn="#e3b341"),
}


def _pil_font(size, bold=False):
    names = (["C:/Windows/Fonts/segoeuib.ttf"] if bold else []) + [
        "C:/Windows/Fonts/segoeui.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
    for p in names:
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            pass
    return ImageFont.load_default()


def glyph_sheet(data, pal, width=900):
    """Картинка со всеми распознанными буквами (по 3 варианта)."""
    parts = []
    for style in ("cursive", "print"):
        g = data["styles"].get(style)
        if not g:
            continue
        head = Image.new("RGB", (width, 52), pal["sheet_bg"])
        ImageDraw.Draw(head).text((16, 14), "Курсив" if style == "cursive" else "Печатные",
                                  fill=tuple(int(pal["muted"][i:i + 2], 16) for i in (1, 3, 5)),
                                  font=_pil_font(22, True))
        chars = [c for c in L.STYLES[style]["chars"] if c in g]
        cols, per = 6, 3
        cell = width / (cols * per)
        S = cell / 11.0
        rows = (len(chars) + cols - 1) // cols
        im = Image.new("RGB", (width, int(rows * cell * 1.25) + 12), pal["sheet_bg"])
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
                        d.ellipse((x - 1.5, y - 1.5, x + 1.5, y + 1.5), fill=pal["ink"])
                    else:
                        d.line(pts, fill=pal["ink"], width=2)
            if c:
                x = c * per * cell
                d.line([(x, r * cell * 1.25 + 6), (x, (r + 1) * cell * 1.25 - 6)], fill=pal["sheet_line"])
        parts += [head, im]
    if not parts:
        return None
    out = Image.new("RGB", (width, sum(p.height for p in parts)), pal["sheet_bg"])
    y = 0
    for p in parts:
        out.paste(p, (0, y))
        y += p.height
    return out


# ---------------------------------------------------------------- окно

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP} {VERSION}")
        try:
            self.iconbitmap(resource("pocherk.ico"))
        except Exception:
            pass
        # масштаб интерфейса под экран (125%, 150%, 200%…): шрифты темы заданы в пикселях
        try:
            k = float(os.environ.get("POCHERK_SCALE") or self.winfo_fpixels("1i") / 96.0)
        except Exception:
            k = 1.0
        self.k = min(3.0, max(1.0, k))
        self._font_base = {}
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        S = self.S
        self.geometry(f"{min(S(1320), sw - 40)}x{min(S(880), sh - 80)}+10+10")
        self.minsize(min(S(1040), sw - 40), min(S(660), sh - 80))

        self.data = None
        self.pages = []
        self.page_i = 0
        self.seed = None
        self.cfg = None
        self.q = queue.Queue()
        self._tkimg = None
        self._sheetimg = None
        self.sheet_src = None
        self.upd_info = None
        self.settings = self._load_settings()
        self.default = WR.load_default()
        self.vars = {}
        self.theme_var = tk.StringVar(value=self.settings.get("theme", "Системная"))
        self.bind("<<ThemeChanged>>", self._style_cfg, add="+")
        self._apply_theme(initial=True)

        self._fix_hotkeys()
        self._build_header()
        self.upd_bar = tk.Frame(self)
        self.upd_lbl = tk.Label(self.upd_bar, text="", anchor="w")
        self.upd_lbl.pack(side="left", padx=16, pady=8)
        self.upd_btn = ttk.Button(self.upd_bar, text="Обновить", style="Accent.TButton", command=self._do_update)
        self.upd_btn.pack(side="left", pady=6)

        self.body = ttk.Frame(self)
        self.body.pack(fill="both", expand=True, padx=16, pady=(4, 16))
        self.pages_frames = {}
        for key in ("blank", "hand", "text"):
            fr = ttk.Frame(self.body)
            self.pages_frames[key] = fr
        self._build_blank(self.pages_frames["blank"])
        self._build_hand(self.pages_frames["hand"])
        self._build_text(self.pages_frames["text"])
        self._recolor()

        self._load_glyphs()
        self.show("text")
        self.after(300, lambda: self._generate(new_seed=False))
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._poll)
        self.after(1500, lambda: self._check_updates(silent=True))
        self.after(50, self._titlebar)

    # ---------- тема
    def _dark(self):
        t = self.theme_var.get()
        return t == "Тёмная" or (t == "Системная" and system_dark())

    @property
    def pal(self):
        return PALETTES["dark" if self._dark() else "light"]

    def S(self, v):
        return int(round(v * self.k))

    def _scale_fonts(self):
        from tkinter import font as tkfont
        for name in tkfont.names(self):
            if not name.startswith("SunValley"):
                continue
            f = tkfont.nametofont(name, root=self)
            if name not in self._font_base:
                self._font_base[name] = int(f.cget("size"))
            base = self._font_base[name]
            if base < 0:  # размер в пикселях — сам не масштабируется
                f.configure(size=-max(1, int(round(-base * self.k))))

    def _apply_theme(self, initial=False):
        mode = "dark" if self._dark() else "light"
        if sv_ttk:
            sv_ttk.set_theme(mode)
        else:
            ttk.Style(self).theme_use("vista" if sys.platform.startswith("win") else "clam")
        self._scale_fonts()
        self._style_cfg()
        self.after_idle(self._style_cfg)
        if not initial:
            self._recolor()
            self._titlebar()
            if self.data:
                self.sheet_src = glyph_sheet(self.data, self.pal, self.S(1100))
                self._show_sheet()
            self._show_page()

    def _style_cfg(self, _=None):
        st = ttk.Style(self)
        p = self.pal
        sv = bool(sv_ttk)
        st.configure("Muted.TLabel", foreground=p["muted"])
        st.configure("Title.TLabel", font="SunValleyTitleFont" if sv else ("Segoe UI", 18, "bold"))
        st.configure("Sub.TLabel", font="SunValleySubtitleFont" if sv else ("Segoe UI", 13, "bold"))
        st.configure("Strong.TLabel", font="SunValleyBodyStrongFont" if sv else ("Segoe UI", 10, "bold"))
        st.configure("Logo.TLabel", font=("Segoe UI", 18, "bold"), foreground=p["accent"])
        st.configure("Num.TLabel", font=("Segoe UI", 13, "bold"), foreground=p["accent"])
        st.configure("Ok.TLabel", foreground=p["ok"])
        st.configure("Warn.TLabel", foreground=p["warn"])
        st.configure("Toggle.TButton", padding=(self.S(16), self.S(6)))

    def _titlebar(self):
        if not sys.platform.startswith("win"):
            return
        try:
            import ctypes
            self.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            val = ctypes.c_int(1 if self._dark() else 0)
            for attr in (20, 19):
                if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val),
                                                              ctypes.sizeof(val)) == 0:
                    break
            w, h = self.winfo_width(), self.winfo_height()
            self.geometry(f"{w + 1}x{h}")
            self.after(10, lambda: self.geometry(f"{w}x{h}"))
        except Exception:
            pass

    def _recolor(self):
        """Цвета для «чистых» tk-виджетов, которые ttk-тема не красит."""
        p = self.pal
        self.configure(background=p["bg"])
        self.upd_bar.configure(background=p["banner"])
        self.upd_lbl.configure(background=p["banner"], foreground=p["banner_text"],
                               font=("Segoe UI", 10, "bold"))
        for t in (getattr(self, "text", None), getattr(self, "log", None)):
            if t is not None:
                t.configure(background=p["field"], foreground=p["text"], insertbackground=p["text"],
                            selectbackground=p["accent"], selectforeground="#ffffff",
                            highlightthickness=1, highlightbackground=p["border"],
                            highlightcolor=p["accent"], relief="flat")
        # цвет текста у ttk.Label задаём напрямую: sv-ttk игнорирует foreground в производных стилях
        colors = {"Muted.TLabel": p["muted"], "Logo.TLabel": p["accent"], "Num.TLabel": p["accent"],
                  "Ok.TLabel": p["ok"], "Warn.TLabel": p["warn"]}
        stack = list(self.winfo_children())
        while stack:
            w = stack.pop()
            stack.extend(w.winfo_children())
            if isinstance(w, ttk.Label):
                w.configure(foreground=colors.get(str(w.cget("style")), ""))
        for c in (getattr(self, "canvas", None), getattr(self, "sheet_canvas", None)):
            if c is not None:
                c.configure(background=p["stage"] if c is getattr(self, "canvas", None) else p["card"],
                            highlightthickness=0)

    # ---------- шапка и навигация
    def _build_header(self):
        h = ttk.Frame(self, padding=(16, 12, 16, 8))
        h.pack(fill="x")
        tbox = ttk.Frame(h)
        tbox.pack(side="left", padx=(0, 32))
        ttk.Label(tbox, text="Почерк", style="Logo.TLabel").pack(anchor="w")
        ttk.Label(tbox, text="рукописный текст для Bambu H2D", style="Muted.TLabel").pack(anchor="w")

        self.nav = tk.StringVar(value="blank")
        nav = ttk.Frame(h)
        nav.pack(side="left")
        for key, label in (("blank", "1   Бланки"), ("hand", "2   Мой почерк"), ("text", "3   Текст")):
            ttk.Radiobutton(nav, text=label, value=key, variable=self.nav, style="Toggle.TButton",
                            command=lambda k=key: self.show(k)).pack(side="left", padx=3)

        right = ttk.Frame(h)
        right.pack(side="right")
        ttk.Label(right, text="Тема", style="Muted.TLabel").pack(side="left", padx=(0, 8))
        cb = ttk.Combobox(right, textvariable=self.theme_var, values=["Системная", "Светлая", "Тёмная"],
                          state="readonly", width=11)
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda e: self._apply_theme())

    def show(self, key):
        self.nav.set(key)
        for k, fr in self.pages_frames.items():
            if k == key:
                fr.pack(fill="both", expand=True)
            else:
                fr.pack_forget()
        self.current = key
        if key == "hand":
            self.after(50, self._show_sheet)
        if key == "text":
            self.after(50, self._show_page)

    def card(self, parent, title=None, padding=16, **pack):
        fr = ttk.Frame(parent, style="Card.TFrame", padding=padding)
        if pack:
            fr.pack(**pack)
        if title:
            ttk.Label(fr, text=title, style="Strong.TLabel").pack(anchor="w", pady=(0, 10))
        return fr

    # ---------- настройки
    # ---------- горячие клавиши в любой раскладке + меню по правой кнопке
    _KEYCODES = ({65: "a", 67: "c", 86: "v", 88: "x", 90: "z", 89: "y"} if sys.platform == "win32"
                 else {38: "a", 54: "c", 55: "v", 53: "x", 52: "z", 29: "y"})
    _EDIT_CLASSES = ("Text", "Entry", "TEntry", "TSpinbox", "TCombobox")

    def _fix_hotkeys(self):
        for cls in self._EDIT_CLASSES:
            self.bind_class(cls, "<Control-KeyPress>", self._ctrl_key, add="+")
            for k in ("a", "A"):
                self.bind_class(cls, f"<Control-Key-{k}>", lambda e: self._edit(e.widget, "a"))
            self.bind_class(cls, "<Button-3>", self._edit_menu, add="+")

    def _ctrl_key(self, e):
        ks = e.keysym
        if len(ks) == 1 and "a" <= ks <= "z":
            return None  # латиница — стандартные привязки Tk уже сработали
        act = self._KEYCODES.get(e.keycode)
        if act:
            return self._edit(e.widget, act)
        return None

    def _edit(self, w, act):
        try:
            if act == "a":
                if isinstance(w, tk.Text):
                    w.tag_add("sel", "1.0", "end-1c")
                    w.mark_set("insert", "end-1c")
                else:
                    w.selection_range(0, "end")
                    w.icursor("end")
            elif act == "v":
                txt = w.clipboard_get()
                if isinstance(w, tk.Text):
                    auto = w.cget("autoseparators")
                    w.configure(autoseparators=False)
                    w.edit_separator()
                    if w.tag_ranges("sel"):
                        w.delete("sel.first", "sel.last")
                    w.insert("insert", txt)
                    w.edit_separator()
                    w.configure(autoseparators=auto)
                    w.see("insert")
                else:
                    if w.selection_present():
                        w.delete("sel.first", "sel.last")
                    w.insert("insert", txt)
            else:
                w.event_generate({"c": "<<Copy>>", "x": "<<Cut>>",
                                  "z": "<<Undo>>", "y": "<<Redo>>"}[act])
        except tk.TclError:
            pass
        return "break"

    def _edit_menu(self, e):
        w = e.widget
        try:
            w.focus_set()
        except tk.TclError:
            pass
        m = tk.Menu(self, tearoff=0)
        for label, act in (("Вырезать", "x"), ("Копировать", "c"), ("Вставить", "v"), (None, None),
                           ("Выделить всё", "a")):
            if label is None:
                m.add_separator()
            else:
                m.add_command(label=label, command=lambda a=act: self._edit(w, a))
        m.tk_popup(e.x_root, e.y_root)
        return "break"

    def _load_settings(self):
        try:
            with open(SETTINGS, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _on_close(self, save_only=False):
        s = {k: v.get() for k, v in self.vars.items()}
        s["text"] = self.text.get("1.0", "end-1c")
        s["theme"] = self.theme_var.get()
        try:
            with open(SETTINGS, "w", encoding="utf-8") as f:
                json.dump(s, f, ensure_ascii=False)
        except Exception:
            pass
        if not save_only:
            self.destroy()

    # ---------- страница 1: бланки
    def _build_blank(self, f):
        ttk.Label(f, text="Бланки для записи почерка", style="Title.TLabel").pack(anchor="w")
        ttk.Label(f, text="Заполните те, которыми пишете, — или оба. Печатайте на A4 в масштабе 100%.",
                  style="Muted.TLabel").pack(anchor="w", pady=(2, 16))

        row = ttk.Frame(f)
        row.pack(fill="x")
        for i, (style, title, desc) in enumerate((
                ("cursive", "Курсив", "4 листа · строчные и заглавные прописью, цифры и знаки.\n"
                                      "Строчные — как в середине слова, с хвостиками."),
                ("print", "Печатные", "3 листа · строчные и заглавные печатными.\n"
                                      "Буквы раздельно, цифры и знаки берутся из курсива."))):
            c = self.card(row, padding=20)
            c.pack(side="left", fill="both", expand=True, padx=(0, 12) if i == 0 else (0, 0))
            ttk.Label(c, text=title, style="Sub.TLabel").pack(anchor="w")
            ttk.Label(c, text=desc, style="Muted.TLabel", justify="left").pack(anchor="w", pady=(6, 16))
            b = ttk.Frame(c)
            b.pack(anchor="w")
            ttk.Button(b, text="Сохранить PDF…", style="Accent.TButton",
                       command=lambda st=style: self._save_blank(st)).pack(side="left")
            ttk.Button(b, text="Открыть", command=lambda st=style: open_path(resource(f"blank_{st}.pdf"))).pack(
                side="left", padx=8)

        how = self.card(f, title="Как заполнять", padding=20)
        how.pack(fill="x", pady=16)
        steps = (
            ("1", "Пишите той ручкой, которой будет писать принтер."),
            ("2", "Каждый символ 6 раз — и каждый раз чуть по-разному: из этого разброса получается «живость»."),
            ("3", "Низ буквы — на сплошной линии, строчные доходят до пунктира. Не выходите за ячейку."),
            ("4", "Сфотографируйте каждый лист целиком, сверху, при ровном свете — "
                  "все 4 чёрных квадрата по углам в кадре."),
            ("5", "Откройте «Мой почерк» и загрузите фото. Листы можно добавлять по очереди."),
        )
        for n, t in steps:
            r = ttk.Frame(how)
            r.pack(fill="x", pady=3)
            ttk.Label(r, text=n, style="Num.TLabel", width=2).pack(side="left")
            ttk.Label(r, text=t, wraplength=self.S(980), justify="left").pack(side="left", anchor="w")

        bottom = ttk.Frame(f)
        bottom.pack(side="bottom", fill="x")
        ttk.Label(bottom, text=f"Версия {VERSION}  ·  почерк и настройки: {data_dir()}",
                  style="Muted.TLabel").pack(side="left")
        ttk.Button(bottom, text="Проверить обновления",
                   command=lambda: self._check_updates(silent=False)).pack(side="right")

    def _save_blank(self, style):
        name = "Бланк почерка - курсив.pdf" if style == "cursive" else "Бланк почерка - печатные.pdf"
        p = filedialog.asksaveasfilename(defaultextension=".pdf", initialfile=name, filetypes=[("PDF", "*.pdf")])
        if p:
            shutil.copyfile(resource(f"blank_{style}.pdf"), p)
            open_path(p)

    # ---------- страница 2: почерк
    def _build_hand(self, f):
        left = ttk.Frame(f, width=self.S(400))
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        right = self.card(f, padding=0)
        right.pack(side="left", fill="both", expand=True, padx=(16, 0))

        ttk.Label(left, text="Мой почерк", style="Title.TLabel").pack(anchor="w")
        ttk.Label(left, text="Загрузите фото заполненных бланков", style="Muted.TLabel").pack(anchor="w",
                                                                                          pady=(2, 16))
        ttk.Button(left, text="Распознать фото листов…", style="Accent.TButton",
                   command=self._pick_photos).pack(fill="x", ipady=6)
        self.prog = ttk.Progressbar(left, mode="indeterminate")

        st = self.card(left, title="Загружено", padding=16)
        st.pack(fill="x", pady=(16, 0))
        self.st_lbl = {}
        for style, name in (("cursive", "Курсив"), ("print", "Печатные")):
            r = ttk.Frame(st)
            r.pack(fill="x", pady=2)
            ttk.Label(r, text=name, width=10).pack(side="left")
            self.st_lbl[style] = ttk.Label(r, text="—", style="Muted.TLabel", wraplength=self.S(250), justify="left")
            self.st_lbl[style].pack(side="left", fill="x")

        tools = ttk.Frame(left)
        tools.pack(fill="x", pady=(12, 0))
        ttk.Button(tools, text="Проверочные картинки", command=lambda: open_path(data_dir())).pack(fill="x")
        r = ttk.Frame(tools)
        r.pack(fill="x", pady=(8, 0))
        ttk.Button(r, text="Импорт…", command=self._import_glyphs).pack(side="left", fill="x", expand=True)
        ttk.Button(r, text="Экспорт…", command=self._export_glyphs).pack(side="left", fill="x", expand=True,
                                                                          padx=(8, 0))

        ttk.Label(left, text="Журнал", style="Muted.TLabel").pack(anchor="w", pady=(16, 4))
        self.log = tk.Text(left, height=8, wrap="word", font=("Consolas", 9), borderwidth=0, padx=8, pady=6)
        self.log.pack(fill="both", expand=True)

        self.sheet_canvas = tk.Canvas(right, highlightthickness=0, borderwidth=0)
        sb = ttk.Scrollbar(right, orient="vertical", command=self.sheet_canvas.yview)
        self.sheet_canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y", padx=(0, 2), pady=2)
        self.sheet_canvas.pack(side="left", fill="both", expand=True, padx=2, pady=2)
        self.sheet_canvas.bind("<Configure>", lambda e: self._show_sheet())
        self.bind_all("<MouseWheel>", self._wheel)
        self.bind_all("<Button-4>", lambda e: self._wheel_n(-1))
        self.bind_all("<Button-5>", lambda e: self._wheel_n(1))

    def _wheel(self, e):
        self._wheel_n(int(-e.delta / 120) or (-1 if e.delta > 0 else 1))

    def _wheel_n(self, n):
        if getattr(self, "current", "") == "hand":
            self.sheet_canvas.yview_scroll(n, "units")

    def _logw(self, msg):
        self.q.put(("log", msg))

    def _pick_photos(self):
        paths = filedialog.askopenfilenames(
            title="Фото заполненных листов бланка",
            filetypes=[("Изображения", "*.jpg *.jpeg *.png *.bmp *.tif *.tiff *.webp"), ("Все файлы", "*.*")])
        if not paths:
            return
        self.log.delete("1.0", "end")
        self.prog.pack(fill="x", pady=(10, 0), after=self.prog.master.winfo_children()[2])
        self.prog.start(12)

        def work():
            try:
                res = EX.extract_files(list(paths), GLYPHS, data_dir(), log=self._logw, merge=True)
                self.q.put(("done", res))
            except Exception as e:
                self.q.put(("err", repr(e)))

        threading.Thread(target=work, daemon=True).start()

    def _load_glyphs(self):
        try:
            with open(GLYPHS, encoding="utf-8") as f:
                self.data = L.normalize(json.load(f))
        except Exception:
            self.data = None
        styles = self.data["styles"] if self.data else {}
        for style in ("cursive", "print"):
            g = styles.get(style)
            if not g:
                self.st_lbl[style].configure(text="не загружен — пишется встроенным почерком",
                                             style="Muted.TLabel")
                continue
            n = sum(len(v) for v in g.values())
            miss = [c for c in L.STYLES[style]["chars"] if c not in g]
            t = f"✓ {len(g)} символов, {n} вариантов"
            if miss:
                t += f"\nнет: {' '.join(miss[:20])}"
            self.st_lbl[style].configure(text=t, style="Warn.TLabel" if miss else "Ok.TLabel")
        if styles:
            self.sheet_src = glyph_sheet(self.data, self.pal, self.S(1100))
            if not self.vars["xh"].get():
                self.vars["xh"].set(f"{self.data['meta']['xheight']:.1f}")
        else:
            self.sheet_src = glyph_sheet(L.normalize(self.default), self.pal, self.S(1100)) if self.default else None
            if not self.vars["xh"].get():
                self.vars["xh"].set("3.3")
        self._recolor()
        self._show_sheet()

    def _show_sheet(self):
        c = self.sheet_canvas
        c.delete("all")
        if not self.sheet_src:
            c.create_text(max(c.winfo_width(), 200) // 2, max(c.winfo_height(), 200) // 2,
                          text="Здесь появятся ваши буквы", fill=self.pal["muted"],
                          font=("Segoe UI", 13))
            return
        w = max(200, c.winfo_width())
        im = self.sheet_src.resize((w, int(self.sheet_src.height * w / self.sheet_src.width)), Image.LANCZOS)
        self._sheetimg = to_photo(im)
        c.create_image(0, 0, image=self._sheetimg, anchor="nw")
        c.configure(scrollregion=(0, 0, im.width, im.height))

    def _import_glyphs(self):
        p = filedialog.askopenfilename(filetypes=[("Почерк", "*.json")])
        if p:
            try:
                with open(p, encoding="utf-8") as f:
                    d = L.normalize(json.load(f))
                assert d["styles"] and "xheight" in d["meta"]
                shutil.copyfile(p, GLYPHS)
                self._load_glyphs()
            except Exception:
                messagebox.showerror(APP, "Это не файл почерка.")

    def _export_glyphs(self):
        if not self.data:
            return
        p = filedialog.asksaveasfilename(defaultextension=".json", initialfile="мой почерк.json",
                                         filetypes=[("Почерк", "*.json")])
        if p:
            shutil.copyfile(GLYPHS, p)

    # ---------- страница 3: текст
    def _build_text(self, f):
        s = self.settings
        left = ttk.Frame(f, width=self.S(430))
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        right = ttk.Frame(f)
        right.pack(side="left", fill="both", expand=True, padx=(16, 0))

        # кнопки внизу
        actions = ttk.Frame(left)
        actions.pack(side="bottom", fill="x", pady=(12, 0))
        ttk.Button(actions, text="Написать", style="Accent.TButton",
                   command=lambda: self._generate(new_seed=False)).pack(side="left", fill="x", expand=True, ipady=4)
        ttk.Button(actions, text="↻  Другой вариант",
                   command=lambda: self._generate(new_seed=True)).pack(side="left", fill="x", expand=True,
                                                                     padx=8, ipady=4)
        ttk.Button(actions, text="Сохранить SVG…", command=self._save_svg).pack(side="left", fill="x",
                                                                                expand=True, ipady=4)

        opts = self.card(left, padding=(16, 12))
        opts.pack(side="bottom", fill="x", pady=(12, 0))
        opts.columnconfigure(1, weight=1)
        opts.columnconfigure(3, weight=1)

        def var(key, default):
            v = tk.StringVar(value=str(s.get(key, default)))
            self.vars[key] = v
            return v

        def lab(r, c, t):
            ttk.Label(opts, text=t, style="Muted.TLabel").grid(row=r, column=c, sticky="w", pady=3,
                                                              padx=(0 if c == 0 else 12, 6))

        def put(r, c, w, span=1):
            w.grid(row=r, column=c, columnspan=span, sticky="ew", pady=3)

        def combo(key, default, values):
            return ttk.Combobox(opts, textvariable=var(key, default), values=values, state="readonly", width=11)

        def spin(key, default, lo, hi, step):
            return ttk.Spinbox(opts, textvariable=var(key, default), from_=lo, to=hi, increment=step, width=6)

        ttk.Label(opts, text="Стиль и тетрадь", style="Strong.TLabel").grid(row=0, column=0, columnspan=4,
                                                                           sticky="w", pady=(0, 6))
        lab(1, 0, "Стиль")
        put(1, 1, combo("style", "Курсив", ["Курсив", "Печатные", "Вперемешку"]))
        lab(1, 2, "Тетрадь")
        rul = combo("ruling", "Клетка", ["Клетка", "Линейка"])
        rul.bind("<<ComboboxSelected>>", self._ruling_changed)
        put(1, 3, rul)
        lab(2, 0, "Поля")
        put(2, 1, combo("side", "Справа", ["Справа", "Слева", "Чередовать"]))
        lab(2, 2, "Лист, мм")
        put(2, 3, ttk.Entry(opts, textvariable=var("page", "170x205"), width=8))
        lab(3, 0, "Поворот SVG")
        put(3, 1, combo("rotate", "0°", ["0°", "90°", "180°", "270°"]))
        lab(3, 2, "Столбцы")
        put(3, 3, combo("columns", "1", ["1", "2", "3"]))

        ttk.Label(opts, text="Размеры, мм", style="Strong.TLabel").grid(row=4, column=0, columnspan=4,
                                                                       sticky="w", pady=(10, 6))
        lab(5, 0, "Буквы")
        put(5, 1, spin("xh", "", 2.0, 7.0, 0.1))
        lab(5, 2, "Строки")
        put(5, 3, spin("pitch", "10", 4, 20, 0.5))
        lab(6, 0, "1-я строка")
        put(6, 1, spin("first", "15", 3, 40, 0.5))
        lab(6, 2, "Поля")
        put(6, 3, spin("outer", "22", 0, 50, 1))
        lab(7, 0, "У корешка")
        put(7, 1, spin("inner", "6", 0, 30, 1))
        lab(7, 2, "Абзац")
        put(7, 3, spin("indent", "8", 0, 30, 1))

        ttk.Label(opts, text="Характер письма", style="Strong.TLabel").grid(row=8, column=0, columnspan=4,
                                                                           sticky="w", pady=(10, 4))

        def scale(r, key, default, lo, hi, title, lt, rt):
            v = tk.DoubleVar(value=float(s.get(key, default)))
            self.vars[key] = v
            lab(r, 0, title)
            fr = ttk.Frame(opts)
            ttk.Label(fr, text=lt, style="Muted.TLabel").pack(side="left")
            ttk.Scale(fr, variable=v, from_=lo, to=hi).pack(side="left", fill="x", expand=True, padx=8)
            ttk.Label(fr, text=rt, style="Muted.TLabel").pack(side="left")
            put(r, 1, fr, span=3)

        scale(9, "connect", 0.9, 0.0, 1.0, "Слитность", "раздельно", "слитно")
        scale(10, "mix", 0.5, 0.0, 1.0, "Печатных*", "меньше", "больше")
        scale(11, "mess", 1.0, 0.4, 2.0, "Небрежность", "аккуратно", "небрежно")
        scale(12, "beauty", 0.7, 0.0, 1.0, "Красота", "как есть", "красивее")
        scale(13, "tight", 0.5, 0.0, 1.0, "Плотность", "свободно", "плотно")
        scale(14, "width", 0.9, 0.7, 1.2, "Ширина букв", "узкие", "широкие")
        ttk.Label(opts, text="* для стиля «Вперемешку»", style="Muted.TLabel").grid(row=15, column=0,
                                                                                   columnspan=4, sticky="w",
                                                                                   pady=(4, 0))

        ttk.Label(left, text="Текст", style="Title.TLabel").pack(anchor="w")
        ttk.Label(left, text="Абзац — с новой строки. Ctrl+Enter — написать.\n"
                             "Дробь: (a+b)/(c-d) — без пробелов у «/». Степень: x^2. Умножить: *\n"
                             "Подчеркнуть: {_подлеж.} {=сказ.} {~опред.} {-доп.} {.обст.}  "
                             "Подпись сверху: {~слово|прил.}",
                  wraplength=self.S(420), justify="left",
                  style="Muted.TLabel").pack(anchor="w", pady=(2, 8))
        self.text = tk.Text(left, wrap="word", font=("Segoe UI", 11), undo=True, height=6,
                            borderwidth=0, padx=10, pady=8)
        self.text.pack(fill="both", expand=True)
        self.text.insert("1.0", s.get("text", "Пример текста. Вставьте сюда свой конспект и нажмите «Написать»."))
        self.text.bind("<Control-Return>", lambda e: (self._generate(new_seed=False), "break")[1])

        # превью
        nav = ttk.Frame(right)
        nav.pack(fill="x")
        ttk.Button(nav, text="‹", width=3, command=lambda: self._page(-1)).pack(side="left")
        self.page_lbl = ttk.Label(nav, text="", width=14, anchor="center", style="Strong.TLabel")
        self.page_lbl.pack(side="left")
        ttk.Button(nav, text="›", width=3, command=lambda: self._page(1)).pack(side="left")
        self.status = ttk.Label(nav, text="", style="Muted.TLabel", justify="left")
        self.status.pack(side="left", padx=16)
        self.canvas = tk.Canvas(right, highlightthickness=0, borderwidth=0)
        self.canvas.pack(fill="both", expand=True, pady=(10, 0))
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
                beauty=float(self.vars["beauty"].get()),
                tight=float(self.vars["tight"].get()), width=float(self.vars["width"].get()),
                style={"Курсив": "cursive", "Печатные": "print", "Вперемешку": "mixed"}[self.vars["style"].get()],
                mix=float(self.vars["mix"].get()),
                rotate=int(self.vars["rotate"].get().rstrip("°") or 0),
                columns=int(self.vars["columns"].get() or 1),
                side=side, seed=self.seed)
            self.pages, _, missing = WR.generate(self.text.get("1.0", "end-1c"), self.data, self.cfg,
                                                 default=self.default)
        except Exception as e:
            messagebox.showerror(APP, f"Не получилось: {e}")
            return
        self.page_i = min(self.page_i, len(self.pages) - 1)
        notes = [f"вариант №{self.seed}"]
        have = self.data["styles"] if self.data else {}
        if not have:
            notes.append("встроенный почерк")
        elif self.cfg.style in ("print", "mixed") and "print" not in have:
            notes.append("печатных букв нет — использован курсив")
        elif self.cfg.style in ("cursive", "mixed") and "cursive" not in have:
            notes.append("курсива нет — использованы печатные")
        if missing:
            notes.append(f"пропущены: {' '.join(missing)}")
        self.status.config(text="  ·  ".join(notes))
        self._show_page()

    def _page(self, d):
        if self.pages:
            self.page_i = max(0, min(len(self.pages) - 1, self.page_i + d))
            self._show_page()

    def _show_page(self):
        c = getattr(self, "canvas", None)
        if c is None:
            return
        c.delete("all")
        W, H = c.winfo_width(), c.winfo_height()
        if not self.pages or not self.cfg:
            c.create_text(W // 2, H // 2, text="Нажмите «Написать»", fill=self.pal["muted"],
                          font=("Segoe UI", 14))
            self.page_lbl.config(text="")
            return
        h = max(200, H - 36)
        S = h / self.cfg.page_h * 2
        im = WR.preview_image(self.pages[self.page_i], self.cfg, self.page_i, S=S)
        self._tkimg = to_photo(im)
        x0, y0 = W // 2 - im.width // 2, 18
        shadow = "#000000" if self._dark() else "#c9ccd2"
        c.create_rectangle(x0 + 4, y0 + 6, x0 + im.width + 4, y0 + im.height + 6, fill=shadow, outline="")
        c.create_image(x0, y0, image=self._tkimg, anchor="nw")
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
        self.status.config(text=self.status.cget("text") + f"  ·  сохранено {len(self.pages)} SVG")
        open_path(d)

    # ---------- очередь событий из фоновых потоков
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
                    if not self.upd_bar.winfo_ismapped():
                        messagebox.showwarning(APP, "Не удалось проверить обновления: " + val)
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
            except Exception:
                if not silent:
                    self.q.put(("upd_err", "нет связи с GitHub"))
        threading.Thread(target=work, daemon=True).start()

    def _show_update(self, info):
        self.upd_info = info
        self.upd_lbl.config(text=f"Доступна новая версия {info['version']}  (у вас {VERSION})")
        self.upd_btn.state(["!disabled"])
        self.upd_bar.pack(fill="x", after=self.winfo_children()[0])

    def _do_update(self):
        info = self.upd_info
        if not info:
            return
        if not UP.frozen() or not info.get("url"):
            import webbrowser
            webbrowser.open(info["page"])
            return
        self.upd_btn.state(["disabled"])
        dest = os.path.join(os.path.dirname(sys.executable), UP.NEW_NAME)

        def prog(got, total):
            t = f"Скачиваю версию {info['version']}: {got / 1048576:.1f}"
            t += f" из {total / 1048576:.1f} МБ ({got * 100 // total}%)" if total else " МБ"
            self.q.put(("upd_prog", t))

        def work():
            try:
                try:
                    UP.download(info["url"], dest, prog, info.get("size"))
                    path = dest
                except PermissionError:
                    path = os.path.join(UP.tempfile.gettempdir(), UP.NEW_NAME)
                    UP.download(info["url"], path, prog, info.get("size"))
                self.q.put(("upd_prog", "Устанавливаю — программа перезапустится…"))
                self.q.put(("upd_ready", path))
            except Exception as e:
                self.q.put(("upd_err", str(e)))
        threading.Thread(target=work, daemon=True).start()


def main():
    if "--finish-update" in sys.argv:  # мы — скачанная новая копия, заканчиваем обновление
        i = sys.argv.index("--finish-update")
        UP.finish_update(sys.argv[i + 1], sys.argv[i + 2] if len(sys.argv) > i + 2 else "")
        return
    UP.cleanup_later()
    if sys.platform.startswith("win"):
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    App().mainloop()


if __name__ == "__main__":
    main()
