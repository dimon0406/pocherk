"""Проверка и установка обновлений из GitHub Releases."""
import json
import os
import subprocess
import sys
import tempfile
import urllib.request

from version import REPO, VERSION

ASSET = "Pocherk.exe"
UA = {"User-Agent": "Pocherk-updater"}


def _ver(s):
    s = s.strip().lstrip("vV")
    out = []
    for p in s.split("."):
        n = "".join(ch for ch in p if ch.isdigit())
        out.append(int(n) if n else 0)
    return tuple(out + [0] * (3 - len(out)))


def frozen():
    return getattr(sys, "frozen", False)


def check(timeout=6):
    """Возвращает dict(version, url, size, page) если есть версия новее, иначе None."""
    if "OWNER/" in REPO:
        return None
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases/latest", headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        rel = json.load(r)
    tag = rel.get("tag_name", "")
    if _ver(tag) <= _ver(VERSION):
        return None
    asset = next((a for a in rel.get("assets", []) if a["name"] == ASSET), None)
    return {"version": tag.lstrip("vV"), "url": asset and asset["browser_download_url"],
            "size": asset and asset.get("size"), "notes": rel.get("body") or "", "page": rel.get("html_url")}


def download(url, dest, progress=None, expected=None):
    """Качает во временный файл и проверяет его целиком; только потом переименовывает в dest."""
    part = dest + ".part"
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r, open(part, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0) or (expected or 0)
        got = 0
        while True:
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if progress:
                progress(got, total)
    size = os.path.getsize(part)
    need = expected or total
    if need and size != need:
        os.remove(part)
        raise IOError(f"файл скачался не полностью ({size // 1048576} из {need // 1048576} МБ), попробуйте ещё раз")
    with open(part, "rb") as f:
        if f.read(2) != b"MZ":
            os.remove(part)
            raise IOError("скачан не exe-файл")
    if os.path.exists(dest):
        os.remove(dest)
    os.replace(part, dest)
    return dest


def install_and_restart(new_exe):
    """После выхода программы: старый exe -> .old, новый на его место, запуск.
    Если что-то пошло не так — возвращает старый exe обратно."""
    cur = sys.executable
    old = cur + ".old"
    bat = os.path.join(tempfile.gettempdir(), "pocherk_update.bat")
    with open(bat, "w", encoding="cp866", errors="replace") as f:
        f.write(f"""@echo off
set n=0
:wait
timeout /t 1 /nobreak >nul
del "{old}" >nul 2>nul
move /y "{cur}" "{old}" >nul 2>nul
if errorlevel 1 (
  set /a n+=1
  if %n% lss 30 goto wait
  exit /b 1
)
move /y "{new_exe}" "{cur}" >nul 2>nul
if errorlevel 1 (
  move /y "{old}" "{cur}" >nul 2>nul
)
start "" "{cur}"
del "%~f0"
""")
    # Новая копия не должна наследовать служебные переменные текущего onefile-процесса,
    # иначе она ищет свои файлы в уже удалённой временной папке _MEI…
    env = {k: v for k, v in os.environ.items()
           if not (k.startswith("_PYI") or k.startswith("_MEI") or k in ("TCL_LIBRARY", "TK_LIBRARY"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    flags = 0x08000000 | 0x00000008  # CREATE_NO_WINDOW | DETACHED_PROCESS
    subprocess.Popen(["cmd", "/c", bat], creationflags=flags, close_fds=True, env=env)
