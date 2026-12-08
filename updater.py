"""Проверка и установка обновлений из GitHub Releases.

Схема без bat-файлов:
  1) старая копия качает Pocherk.new.exe рядом с собой и проверяет его;
  2) запускает его с аргументом --finish-update <путь к старому exe> <pid,pid> и закрывается;
  3) новая копия ждёт, пока старые процессы завершатся, копирует себя на место старого exe
     и запускает его; при следующем старте Pocherk.new.exe удаляется.
Каждый шаг пишется в %APPDATA%\\Pocherk\\update.log.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

from version import REPO, VERSION

ASSET = "Pocherk.exe"
NEW_NAME = "Pocherk.new.exe"
UA = {"User-Agent": "Pocherk-updater"}


def _log_path():
    root = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    d = os.path.join(root, "Pocherk")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "update.log")


def log(msg):
    try:
        with open(_log_path(), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + f"[{VERSION} pid {os.getpid()}] " + msg + "\n")
    except Exception:
        pass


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
    log(f"скачано {dest} ({size} байт)")
    return dest


def clean_env():
    """Окружение для запуска другой onefile-копии: без служебных переменных текущей."""
    env = {k: v for k, v in os.environ.items()
           if not (k.upper().startswith("_PYI") or k.upper().startswith("_MEI")
                   or k.upper() in ("TCL_LIBRARY", "TK_LIBRARY"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def _spawn(args, cwd):
    DETACHED_PROCESS, NEW_GROUP, NO_WINDOW = 0x00000008, 0x00000200, 0x08000000
    return subprocess.Popen(args, cwd=cwd, env=clean_env(), close_fds=True,
                            creationflags=DETACHED_PROCESS | NEW_GROUP | NO_WINDOW)


def install_and_restart(new_exe):
    """Шаг 2: запустить скачанную копию, она закончит обновление после нашего выхода."""
    pids = f"{os.getpid()},{os.getppid()}"
    log(f"запускаю {new_exe} --finish-update {sys.executable} {pids}")
    _spawn([new_exe, "--finish-update", sys.executable, pids], os.path.dirname(sys.executable))


def _wait_pid(pid, timeout_s):
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x00100000, False, int(pid))  # SYNCHRONIZE
        if not h:
            return
        k.WaitForSingleObject(h, int(timeout_s * 1000))
        k.CloseHandle(h)
    except Exception as e:
        log(f"ожидание pid {pid}: {e}")


def finish_update(target, pids):
    """Шаг 3 (выполняется новой копией): дождаться выхода старой, встать на её место, запустить."""
    log(f"finish-update: {sys.executable} -> {target}, жду {pids}")
    for p in str(pids).split(","):
        if p.strip().isdigit():
            _wait_pid(p.strip(), 30)
    time.sleep(0.5)
    ok = False
    for i in range(60):
        try:
            shutil.copyfile(sys.executable, target)
            ok = True
            break
        except OSError as e:
            if i in (0, 10, 30, 59):
                log(f"копирование, попытка {i + 1}: {e}")
            time.sleep(0.5)
    log("копирование: " + ("ок" if ok else "НЕ УДАЛОСЬ"))
    run = target if ok else sys.executable
    try:
        _spawn([run], os.path.dirname(target))
        log(f"запущен {run}")
    except Exception as e:
        log(f"не удалось запустить {run}: {e}")


def cleanup_later():
    """После перезапуска удаляем Pocherk.new.exe и остатки прошлых схем обновления."""
    if not frozen() or os.path.basename(sys.executable).lower() == NEW_NAME.lower():
        return
    d = os.path.dirname(sys.executable)

    def work():
        for name in (NEW_NAME, NEW_NAME + ".part", os.path.basename(sys.executable) + ".old"):
            p = os.path.join(d, name)
            for _ in range(40):
                if not os.path.exists(p):
                    break
                try:
                    os.remove(p)
                    log(f"удалён {p}")
                    break
                except OSError:
                    time.sleep(0.5)
    threading.Thread(target=work, daemon=True).start()
