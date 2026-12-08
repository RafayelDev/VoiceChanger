"""Глобальные горячие клавиши Windows (работают, даже когда окно свёрнуто)."""
import ctypes
import queue
import threading
from ctypes import wintypes

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

HOTKEYS = {
    1: (MOD_CONTROL | MOD_ALT, 0x56, "toggle"),   # Ctrl+Alt+V — эффект вкл/выкл
    2: (MOD_CONTROL | MOD_ALT, 0x4D, "mute"),     # Ctrl+Alt+M — заглушить
    3: (MOD_CONTROL | MOD_ALT, 0x27, "next"),     # Ctrl+Alt+→ — следующий голос
    4: (MOD_CONTROL | MOD_ALT, 0x25, "prev"),     # Ctrl+Alt+← — предыдущий голос
    10: (MOD_CONTROL | MOD_ALT, 0x30, "meme_stop"),  # Ctrl+Alt+0 — остановить мемы
}
# Ctrl+Alt+1 … Ctrl+Alt+9 — мемы 1–9
for _i in range(1, 10):
    HOTKEYS[10 + _i] = (MOD_CONTROL | MOD_ALT, 0x30 + _i, f"meme{_i}")


class GlobalHotkeys:
    def __init__(self):
        self.events = queue.Queue()
        self.thread_id = None
        self.failed = []
        self._t = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._t.start()

    def _run(self):
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self.thread_id = kernel32.GetCurrentThreadId()
        for hid, (mods, vk, name) in HOTKEYS.items():
            if not user32.RegisterHotKey(None, hid, mods | MOD_NOREPEAT, vk):
                self.failed.append(name)
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY and msg.wParam in HOTKEYS:
                self.events.put(HOTKEYS[msg.wParam][2])
        for hid in HOTKEYS:
            user32.UnregisterHotKey(None, hid)

    def stop(self):
        if self.thread_id:
            ctypes.windll.user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)
