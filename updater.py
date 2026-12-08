"""
Проверка и установка обновлений с GitHub.

При запуске программа спрашивает у GitHub, какая версия последняя. Никаких личных
данных не отправляется — только обычный запрос к странице выпусков.
Если есть новее: VoiceChanger.exe скачивает новый .exe рядом с собой, закрывается,
маленький .bat-файл подменяет старый файл новым и запускает программу снова.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request

from version import __version__

REPO = "RafayelDev/VoiceChanger"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"
ASSET_NAME = "VoiceChanger.exe"
UA = {"User-Agent": "VoiceChanger-updater", "Accept": "application/vnd.github+json"}
FROZEN = getattr(sys, "frozen", False)


def parse(v):
    """'v1.10.2' -> (1, 10, 2)."""
    nums = re.findall(r"\d+", v or "")
    return tuple(int(n) for n in nums[:3]) + (0,) * (3 - len(nums[:3]))


def current_version():
    # для проверки обновления можно притвориться старой версией: --pretend-version 1.0.0
    if "--pretend-version" in sys.argv:
        i = sys.argv.index("--pretend-version")
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return __version__


def check(timeout=8):
    """
    Возвращает None, если обновления нет (или GitHub недоступен), иначе словарь:
    {"version", "notes", "url" (страница), "asset_url", "asset_size"}.
    """
    req = urllib.request.Request(API, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.load(r)
    latest = data.get("tag_name", "")
    if parse(latest) <= parse(current_version()):
        return None
    asset = next((a for a in data.get("assets", []) if a.get("name") == ASSET_NAME), None)
    return {
        "version": latest.lstrip("v"),
        "notes": (data.get("body") or "").strip(),
        "url": data.get("html_url") or RELEASES_PAGE,
        "asset_url": asset["browser_download_url"] if asset else None,
        "asset_size": int(asset["size"]) if asset else 0,
    }


def exe_path():
    return os.path.abspath(sys.executable)


def can_self_update(info):
    """Сам обновиться может только VoiceChanger.exe, лежащий в папке, куда можно писать."""
    if not FROZEN or not info or not info.get("asset_url"):
        return False
    folder = os.path.dirname(exe_path())
    try:
        test = os.path.join(folder, ".vc_write_test")
        with open(test, "w") as f:
            f.write("1")
        os.remove(test)
        return True
    except OSError:
        return False


def download(info, progress=None, dest=None):
    """Скачивает новый .exe рядом со старым (VoiceChanger.exe.new). Возвращает путь."""
    dest = dest or exe_path() + ".new"
    tmp = dest + ".part"
    req = urllib.request.Request(info["asset_url"], headers={"User-Agent": UA["User-Agent"]})
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or info.get("asset_size") or 0)
        done = 0
        while True:
            chunk = r.read(1 << 16)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if progress and total:
                progress(done / total)
    size = os.path.getsize(tmp)
    if info.get("asset_size") and size != info["asset_size"]:
        os.remove(tmp)
        raise IOError(f"файл скачался не полностью ({size} из {info['asset_size']} байт)")
    os.replace(tmp, dest)
    return dest


def install_and_restart(new_path, args=""):
    """
    Запускает .bat, который ждёт закрытия программы, подменяет .exe и запускает новую версию.
    После вызова программа должна сразу закрыться.
    """
    old = exe_path()
    pid = os.getpid()
    bat = os.path.join(tempfile.gettempdir(), "voicechanger_update.bat")
    with open(bat, "w", encoding="cp866", errors="replace") as f:
        f.write(f"""@echo off
rem Обновление VoiceChanger: ждём закрытия программы и подменяем файл
:wait
tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul
if not errorlevel 1 (
    timeout /t 1 /nobreak >nul
    goto wait
)
set n=0
:retry
move /Y "{new_path}" "{old}" >nul 2>&1
if errorlevel 1 (
    set /a n+=1
    if %n% lss 20 (
        timeout /t 1 /nobreak >nul
        goto retry
    )
)
start "" "{old}" {args}
del "%~f0"
""")
    subprocess.Popen(["cmd", "/c", bat], creationflags=0x08000000 | 0x00000008,
                     close_fds=True)
