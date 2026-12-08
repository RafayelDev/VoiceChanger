"""
Сборка VoiceChanger.exe (один файл, Python не нужен).
Запуск:  python build_exe.py   ->  dist\\VoiceChanger.exe
Нужно:   python -m pip install -r requirements.txt pyinstaller
"""
import importlib.util
import os
import sys

import PyInstaller.__main__

HERE = os.path.dirname(os.path.abspath(__file__))
# временные файлы сборки — вне OneDrive, иначе синхронизация сильно тормозит сборку
WORK = os.path.join(os.environ.get("TEMP", HERE), "voicechanger_build")

# Большие библиотеки, которые scipy и другие пакеты подтягивают «на всякий случай»
# через необязательные импорты. Программе они не нужны, а весят сотни мегабайт.
EXCLUDE = [
    "pyrnnoise", "matplotlib", "audiolab", "PIL", "IPython", "pytest",
    "torch", "torchvision", "torchaudio", "transformers", "tokenizers", "safetensors",
    "onnxruntime", "huggingface_hub", "hf_xet", "pydantic", "pydantic_core",
    "sympy", "pandas", "cupy", "jax", "jaxlib", "dask", "numba", "tensorflow", "sparse",
    "grpc", "grpc_tools", "google.protobuf", "notebook", "jupyter", "jedi", "zmq",
]


def rnnoise_dll():
    spec = importlib.util.find_spec("pyrnnoise")
    if spec is None:
        sys.exit("Не установлен pyrnnoise: python -m pip install pyrnnoise")
    return os.path.join(list(spec.submodule_search_locations)[0], "rnnoise.dll")


PyInstaller.__main__.run([
    os.path.join(HERE, "app.py"),
    "--name", "VoiceChanger",
    "--onefile",
    "--windowed",                                   # без чёрного окна консоли
    "--noconfirm",
    "--clean",
    "--icon", os.path.join(HERE, "assets", "icon.ico"),
    "--add-data", f"{os.path.join(HERE, 'assets', 'icon.ico')};assets",
    "--add-binary", f"{rnnoise_dll()};.",           # нейросеть шумоподавления
    "--collect-all", "sherpa_onnx",                 # нейросеть распознавания голоса
    "--hidden-import", "sherpa_onnx",
    "--hidden-import", "av",                         # m4a/aac из Telegram для мемов
    *[arg for m in EXCLUDE for arg in ("--exclude-module", m)],
    "--distpath", os.path.join(HERE, "dist"),
    "--workpath", WORK,
    "--specpath", WORK,
])
