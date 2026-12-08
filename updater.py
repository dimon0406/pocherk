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
    """Возвращает dict(version, url, notes, page) если есть версия новее, иначе None."""
    if "OWNER/" in REPO:
        return None
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases/latest", headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        rel = json.load(r)
    tag = rel.get("tag_name", "")
    if _ver(tag) <= _ver(VERSION):
        return None
    url = next((a["browser_download_url"] for a in rel.get("assets", []) if a["name"] == ASSET), None)
    return {"version": tag.lstrip("vV"), "url": url, "notes": rel.get("body") or "", "page": rel.get("html_url")}


def download(url, dest, progress=None):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while True:
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if progress:
                progress(got, total)
    return dest


def install_and_restart(new_exe):
    """Подменяет текущий exe новым после выхода программы и перезапускает её (Windows)."""
    cur = sys.executable
    bat = os.path.join(tempfile.gettempdir(), "pocherk_update.bat")
    with open(bat, "w", encoding="cp866", errors="replace") as f:
        f.write(f"""@echo off
set n=0
:wait
timeout /t 1 /nobreak >nul
move /y "{new_exe}" "{cur}" >nul 2>nul
if errorlevel 1 (
  set /a n+=1
  if %n% lss 30 goto wait
  exit /b 1
)
start "" "{cur}"
del "%~f0"
""")
    flags = 0x08000000 | 0x00000008  # CREATE_NO_WINDOW | DETACHED_PROCESS
    subprocess.Popen(["cmd", "/c", bat], creationflags=flags, close_fds=True)
