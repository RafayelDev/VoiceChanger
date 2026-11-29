"""Где лежат файлы программы — при запуске из исходников и из собранного VoiceChanger.exe."""
import os
import sys

FROZEN = getattr(sys, "frozen", False)          # True — запущен VoiceChanger.exe
SOURCE_DIR = os.path.dirname(os.path.abspath(__file__))
# файлы, вшитые в .exe (нейросеть шумоподавления, иконка)
BUNDLE_DIR = getattr(sys, "_MEIPASS", SOURCE_DIR)

if FROZEN:
    # .exe распаковывается во временную папку, поэтому настройки, отпечаток голоса
    # и скачанная нейросеть хранятся в папке пользователя
    DATA_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "VoiceChanger")
else:
    DATA_DIR = SOURCE_DIR
os.makedirs(DATA_DIR, exist_ok=True)


def bundled(*parts):
    return os.path.join(BUNDLE_DIR, *parts)


def data(*parts):
    return os.path.join(DATA_DIR, *parts)
