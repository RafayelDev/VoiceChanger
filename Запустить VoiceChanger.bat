@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -c "import numpy, scipy, sounddevice" 2>nul || (
    echo Устанавливаю библиотеки...
    python -m pip install -r requirements.txt
)
start "" pythonw app.py
