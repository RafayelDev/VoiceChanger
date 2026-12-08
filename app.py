"""Войсченджер в реальном времени — окно программы."""
import json
import os
import queue
import re
import sys
import threading
import tkinter as tk
import webbrowser
from tkinter import ttk, messagebox, simpledialog

from audio_router import (AudioRouter, host_apis, list_devices, default_device,
                          find_virtual_output)
from hotkeys import GlobalHotkeys
from noise_suppressor import rnnoise_available
import paths
import memes
import speaker_id
from presets import BUILTIN_PRESETS
from voice_engine import DEFAULT_PARAMS
import updater
from version import __version__

CONFIG_PATH = paths.data("config.json")

BG = "#16171d"
PANEL = "#1f2129"
PANEL2 = "#2a2d38"
FG = "#e8e9ee"
MUTED = "#8b8fa3"
ACCENT = "#7c5cff"
GOOD = "#3ecf8e"
WARN = "#ffb547"
BAD = "#ff5c7a"
FONT = ("Segoe UI", 10)
FONT_B = ("Segoe UI Semibold", 10)
FONT_H = ("Segoe UI Semibold", 13)

# (ключ, подпись, мин, макс, шаг, вкладка)
SLIDERS = [
    ("pitch", "Высота голоса (полутоны)", -12, 12, 0.5, "Голос"),
    ("formant", "Тембр / форманты (полутоны)", -12, 12, 0.5, "Голос"),
    ("robot_f0", "Нота робота (Гц)", 40, 400, 1, "Голос"),
    ("vibrato_depth", "Вибрато: глубина", 0, 3, 0.05, "Голос"),
    ("vibrato_rate", "Вибрато: скорость (Гц)", 0.5, 12, 0.1, "Голос"),
    ("ring_mix", "Металл (кольцевая модуляция)", 0, 1, 0.01, "Эффекты"),
    ("ring_freq", "Металл: частота (Гц)", 10, 1000, 1, "Эффекты"),
    ("distortion", "Искажение (дисторшн)", 0, 1, 0.01, "Эффекты"),
    ("bits", "Биткрашер: биты (16 = выкл)", 2, 16, 1, "Эффекты"),
    ("downsample", "Биткрашер: понижение частоты", 1, 16, 1, "Эффекты"),
    ("lowcut", "Срез низов (Гц, 0 = выкл)", 0, 1500, 10, "Эффекты"),
    ("highcut", "Срез верхов (Гц, 16000 = выкл)", 1000, 16000, 100, "Эффекты"),
    ("tremolo_depth", "Тремоло: глубина", 0, 1, 0.01, "Эффекты"),
    ("tremolo_rate", "Тремоло: скорость (Гц)", 0.5, 15, 0.1, "Эффекты"),
    ("noise", "Шум эфира", 0, 1, 0.01, "Эффекты"),
    ("echo_mix", "Эхо: громкость", 0, 1, 0.01, "Пространство"),
    ("echo_delay", "Эхо: задержка (мс)", 10, 1500, 5, "Пространство"),
    ("echo_feedback", "Эхо: повторы", 0, 0.9, 0.01, "Пространство"),
    ("reverb_mix", "Реверберация: громкость", 0, 1, 0.01, "Пространство"),
    ("reverb_size", "Реверберация: размер помещения", 0, 1, 0.01, "Пространство"),
    ("reverb_damp", "Реверберация: глухость", 0, 1, 0.01, "Пространство"),
    ("input_gain", "Усиление микрофона (дБ)", -12, 24, 0.5, "Громкость"),
    ("output_gain", "Громкость выхода (дБ)", -24, 12, 0.5, "Громкость"),
    ("gate", "Простой гейт (если шумоподавление выкл.)", -80, -20, 1, "Громкость"),
]

MODES = [("Обычный", "normal"), ("Робот", "robot"), ("Шёпот", "whisper")]
QUALITIES = [("Сбалансированно (лучше звук)", "balanced"),
             ("Низкая задержка", "low_latency")]


def load_config():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return {}


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.router = AudioRouter()
        self.params = dict(DEFAULT_PARAMS)
        self.params.update(self.cfg.get("params", {}))
        self.custom = self.cfg.get("custom_presets", {})
        self.denoise = {"enabled": True, "strength": 1.0, "focus": True, "strictness": 0.65,
                        "my_level": -35.0, "level_floor": -60.0, "speaker": True}
        self.denoise.update(self.cfg.get("denoise", {}))
        self.denoise.setdefault("speaker", True)
        self.profile = speaker_id.load_profile()   # «отпечаток» вашего голоса
        self.recognizer = None                     # нейросеть грузится при первом запуске
        self.current_preset = self.cfg.get("preset", "Без эффекта")
        self.vars = {}
        self._loading = False
        self.preset_buttons = {}
        self.bypass = False
        self.mute = False

        root.title(f"VoiceChanger {__version__} — смена голоса в реальном времени")
        root.configure(bg=BG)
        icon = paths.bundled("assets", "icon.ico")
        if os.path.exists(icon):
            try:
                root.iconbitmap(default=icon)
            except tk.TclError:
                pass
        self._style()
        self._build()
        root.update_idletasks()
        h = min(root.winfo_reqheight(), root.winfo_screenheight() - 90)
        root.minsize(root.winfo_reqwidth(), min(h, 600))
        root.geometry(f"{root.winfo_reqwidth()}x{h}+20+10")
        self._refresh_hostapis()
        self._apply_params_to_ui()
        self._highlight_preset()

        self.hotkeys = GlobalHotkeys()
        self.hotkeys.start()
        root.after(60, self._tick)
        # проверка обновлений на GitHub — в фоне, через 2 с после запуска
        self.update_info = None
        if "--no-update-check" not in sys.argv:
            root.after(2000, self._check_updates)
        root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------ UI
    def _style(self):
        st = ttk.Style(self.root)
        st.theme_use("clam")
        st.configure(".", background=BG, foreground=FG, font=FONT)
        st.configure("TFrame", background=BG)
        st.configure("Panel.TFrame", background=PANEL)
        st.configure("TLabel", background=BG, foreground=FG)
        st.configure("Panel.TLabel", background=PANEL, foreground=FG)
        st.configure("Muted.TLabel", background=PANEL, foreground=MUTED)
        st.configure("H.TLabel", background=PANEL, foreground=FG, font=FONT_H)
        st.configure("TCombobox", fieldbackground=PANEL2, background=PANEL2, foreground=FG,
                     arrowcolor=FG, bordercolor=PANEL2, lightcolor=PANEL2, darkcolor=PANEL2)
        st.map("TCombobox", fieldbackground=[("readonly", PANEL2)],
               foreground=[("readonly", FG)], selectbackground=[("readonly", PANEL2)],
               selectforeground=[("readonly", FG)])
        st.configure("TCheckbutton", background=PANEL, foreground=FG)
        st.map("TCheckbutton", background=[("active", PANEL)])
        st.configure("TRadiobutton", background=PANEL, foreground=FG)
        st.map("TRadiobutton", background=[("active", PANEL)])
        st.configure("TNotebook", background=PANEL, borderwidth=0)
        st.configure("TNotebook.Tab", background=PANEL2, foreground=MUTED, padding=(14, 6))
        st.map("TNotebook.Tab", background=[("selected", ACCENT)],
               foreground=[("selected", "#ffffff")])
        st.configure("Horizontal.TScale", background=ACCENT, troughcolor=PANEL2,
                     bordercolor=PANEL, lightcolor=ACCENT, darkcolor=ACCENT, sliderthickness=16)
        st.map("Horizontal.TScale", background=[("active", "#9b82ff")])
        st.configure("Vertical.TScrollbar", background=PANEL2, troughcolor=PANEL,
                     bordercolor=PANEL, arrowcolor=FG)
        self.root.option_add("*TCombobox*Listbox.background", PANEL2)
        self.root.option_add("*TCombobox*Listbox.foreground", FG)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        self.root.option_add("*TCombobox*Listbox.font", FONT)

    def _btn(self, parent, text, cmd, color=PANEL2, fg=FG, **kw):
        b = tk.Button(parent, text=text, command=cmd, bg=color, fg=fg, activebackground=ACCENT,
                      activeforeground="#fff", relief="flat", bd=0, font=FONT_B,
                      cursor="hand2", padx=12, pady=6, **kw)
        return b

    # ------------------------------------------------------------ обновления
    def _check_updates(self):
        res = {}

        def run():
            try:
                res["info"] = updater.check()
            except Exception:  # noqa: BLE001
                res["info"] = None             # нет интернета или GitHub недоступен — молчим
            res["done"] = True

        def poll():
            if not res.get("done"):
                self.root.after(500, poll)
                return
            if res["info"]:
                self.update_info = res["info"]
                self._show_update_bar()
        threading.Thread(target=run, daemon=True).start()
        poll()

    def _show_update_bar(self):
        info = self.update_info
        bar = tk.Frame(self.root, bg="#173b2a", padx=12, pady=8)
        bar.pack(fill="x", padx=12, pady=(10, 0), before=self.root.winfo_children()[0])
        self.upd_bar = bar
        self.l_upd = tk.Label(bar, text=f"🎉 Вышла новая версия {info['version']} "
                                        f"(у вас {updater.current_version()}).",
                              bg="#173b2a", fg=GOOD, font=FONT_B)
        self.l_upd.pack(side="left")
        tk.Button(bar, text="✕", command=bar.destroy, bg="#173b2a", fg=MUTED, relief="flat",
                  bd=0, cursor="hand2", font=FONT_B).pack(side="right")
        self._btn(bar, "Что нового", self._show_update_notes).pack(side="right", padx=6)
        if updater.can_self_update(info):
            self.b_upd = self._btn(bar, "⬇ Обновить", self._do_update, color=GOOD, fg="#0b1a12")
        else:
            self.b_upd = self._btn(bar, "Открыть страницу загрузки",
                                   lambda: webbrowser.open(info["url"]), color=GOOD,
                                   fg="#0b1a12")
        self.b_upd.pack(side="right")

    def _show_update_notes(self):
        notes = self.update_info.get("notes") or "Описание на странице выпуска."
        notes = re.sub(r"[#*`>]", "", notes)
        if len(notes) > 1500:
            notes = notes[:1500] + "…"
        messagebox.showinfo(f"Что нового в {self.update_info['version']}", notes)

    def _do_update(self):
        info = self.update_info
        self.b_upd.configure(state="disabled")
        job = {"p": 0.0, "done": False, "err": None, "path": None}

        def run():
            try:
                job["path"] = updater.download(info, lambda f: job.__setitem__("p", f))
            except Exception as ex:  # noqa: BLE001
                job["err"] = str(ex)
            job["done"] = True

        def poll():
            if not job["done"]:
                self.l_upd.configure(text=f"⬇ Скачиваю версию {info['version']}… "
                                          f"{job['p'] * 100:.0f}%")
                self.root.after(200, poll)
                return
            if job["err"]:
                self.l_upd.configure(text=f"Не получилось скачать: {job['err']}", fg=BAD)
                self.b_upd.configure(state="normal")
                return
            self.l_upd.configure(text="✓ Скачано. Перезапускаю программу…")
            self.root.update()
            updater.install_and_restart(job["path"])
            self._on_close()
        threading.Thread(target=run, daemon=True).start()
        poll()

    def _build(self):
        # --- устройства ---
        top = ttk.Frame(self.root, style="Panel.TFrame", padding=12)
        top.pack(fill="x", padx=12, pady=(12, 6))
        ttk.Label(top, text="Устройства", style="H.TLabel").grid(row=0, column=0, sticky="w")

        self.v_api = tk.StringVar()
        self.v_in = tk.StringVar()
        self.v_out = tk.StringVar()
        self.v_mon = tk.StringVar()
        self.v_mon_on = tk.BooleanVar(value=self.cfg.get("monitor_on", False))
        self.v_quality = tk.StringVar()

        def row(r, label, var, width=46):
            ttk.Label(top, text=label, style="Muted.TLabel").grid(row=r, column=0, sticky="w",
                                                                   pady=3, padx=(0, 8))
            cb = ttk.Combobox(top, textvariable=var, state="readonly", width=width)
            cb.grid(row=r, column=1, sticky="we", pady=3)
            return cb

        self.cb_api = row(1, "Аудиодрайвер", self.v_api)
        self.cb_in = row(2, "Микрофон", self.v_in)
        self.cb_out = row(3, "Выход (виртуальный кабель)", self.v_out)
        self.cb_mon = row(4, "Слышать себя через", self.v_mon)
        self.cb_api.bind("<<ComboboxSelected>>", lambda e: self._refresh_devices())
        for cb in (self.cb_in, self.cb_out, self.cb_mon):
            cb.bind("<<ComboboxSelected>>", lambda e: self._devices_changed())

        ttk.Checkbutton(top, text="Включить прослушку (в наушники)", variable=self.v_mon_on,
                        command=self._monitor_toggled).grid(row=5, column=1, sticky="w", pady=3)

        ttk.Label(top, text="Режим обработки", style="Muted.TLabel").grid(row=1, column=2,
                                                                          sticky="w", padx=(24, 8))
        self.cb_q = ttk.Combobox(top, textvariable=self.v_quality, state="readonly", width=30,
                                 values=[q[0] for q in QUALITIES])
        self.cb_q.grid(row=1, column=3, sticky="we")
        qkey = self.cfg.get("quality", "balanced")
        self.v_quality.set(next(q[0] for q in QUALITIES if q[1] == qkey))
        self.cb_q.bind("<<ComboboxSelected>>", lambda e: self._devices_changed())

        ctl = ttk.Frame(top, style="Panel.TFrame")
        ctl.grid(row=2, column=2, columnspan=2, rowspan=2, sticky="we", padx=(24, 0))
        self.b_start = self._btn(ctl, "▶  Запустить", self._toggle_start, color=GOOD, fg="#0b1a12")
        self.b_start.pack(side="left")
        self.b_bypass = self._btn(ctl, "Эффект: ВКЛ", self._toggle_bypass)
        self.b_bypass.pack(side="left", padx=6)
        self.b_mute = self._btn(ctl, "Микрофон: ВКЛ", self._toggle_mute)
        self.b_mute.pack(side="left")

        meters = ttk.Frame(top, style="Panel.TFrame")
        meters.grid(row=4, column=2, columnspan=2, rowspan=2, sticky="we", padx=(24, 0))
        ttk.Label(meters, text="Вход", style="Muted.TLabel", width=6).grid(row=0, column=0)
        ttk.Label(meters, text="Выход", style="Muted.TLabel", width=6).grid(row=1, column=0)
        self.m_in = tk.Canvas(meters, height=12, width=330, bg=PANEL2, highlightthickness=0)
        self.m_out = tk.Canvas(meters, height=12, width=330, bg=PANEL2, highlightthickness=0)
        self.m_in.grid(row=0, column=1, pady=3)
        self.m_out.grid(row=1, column=1, pady=3)
        top.columnconfigure(1, weight=1)
        top.columnconfigure(3, weight=1)

        self.v_status = tk.StringVar(value="Остановлено")
        self.lbl_status = tk.Label(top, textvariable=self.v_status, bg=PANEL, fg=MUTED,
                                   font=FONT, anchor="w", justify="left", wraplength=1050)
        self.lbl_status.grid(row=6, column=0, columnspan=4, sticky="we", pady=(8, 0))

        # --- шумоподавление ---
        self._build_noise_panel()

        # --- нижняя часть ---
        bottom = ttk.Frame(self.root)
        bottom.pack(fill="both", expand=True, padx=12, pady=(6, 12))

        # пресеты и мемы — две вкладки слева
        left = ttk.Frame(bottom, style="Panel.TFrame", padding=12)
        left.pack(side="left", fill="both", padx=(0, 6))
        lnb = ttk.Notebook(left)
        lnb.pack(fill="both", expand=True)
        vt = tk.Frame(lnb, bg=PANEL, padx=4, pady=8)
        mt = tk.Frame(lnb, bg=PANEL, padx=4, pady=8)
        lnb.add(vt, text="🎭 Голоса")
        lnb.add(mt, text="😂 Мемы")
        wrap = ttk.Frame(vt, style="Panel.TFrame")
        wrap.pack(fill="both", expand=True, pady=(0, 8))
        self.p_canvas = tk.Canvas(wrap, bg=PANEL, highlightthickness=0, width=430)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.p_canvas.yview)
        self.p_inner = tk.Frame(self.p_canvas, bg=PANEL)
        self.p_inner.bind("<Configure>", lambda e: self.p_canvas.configure(
            scrollregion=self.p_canvas.bbox("all")))
        self.p_canvas.create_window((0, 0), window=self.p_inner, anchor="nw")
        self.p_canvas.configure(yscrollcommand=sb.set)
        self.p_canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.p_canvas.bind_all("<MouseWheel>", self._on_wheel)
        pb = ttk.Frame(vt, style="Panel.TFrame")
        pb.pack(fill="x")
        self._btn(pb, "💾 Сохранить как свой голос", self._save_preset).pack(side="left")
        self._btn(pb, "🗑 Удалить свой", self._delete_preset).pack(side="left", padx=6)
        self._build_preset_buttons()
        self._build_memes_tab(mt)

        # параметры
        right = ttk.Frame(bottom, style="Panel.TFrame", padding=12)
        right.pack(side="left", fill="both", expand=True, padx=(6, 0))
        hdr = ttk.Frame(right, style="Panel.TFrame")
        hdr.pack(fill="x")
        ttk.Label(hdr, text="Настройка голоса", style="H.TLabel").pack(side="left")
        self._btn(hdr, "Сбросить", self._reset_params).pack(side="right")
        nb = ttk.Notebook(right)
        nb.pack(fill="both", expand=True, pady=(8, 0))
        tabs = {}
        for name in ("Голос", "Эффекты", "Пространство", "Громкость"):
            f = tk.Frame(nb, bg=PANEL, padx=8, pady=8)
            nb.add(f, text=name)
            tabs[name] = f

        mf = tk.Frame(tabs["Голос"], bg=PANEL)
        mf.pack(fill="x", pady=(0, 6))
        tk.Label(mf, text="Тип синтеза:", bg=PANEL, fg=MUTED, font=FONT).pack(side="left")
        self.v_mode = tk.StringVar(value=self.params["mode"])
        for label, val in MODES:
            ttk.Radiobutton(mf, text=label, value=val, variable=self.v_mode,
                            command=self._mode_changed).pack(side="left", padx=8)

        self.val_labels = {}
        self.res = {}
        grids = {}
        for name, tab in tabs.items():
            g = tk.Frame(tab, bg=PANEL)
            g.pack(fill="both", expand=True)
            g.columnconfigure(1, weight=1)
            grids[name] = g
        rows = {}
        for key, label, lo, hi, res, tab in SLIDERS:
            g = grids[tab]
            r = rows.get(tab, 0)
            rows[tab] = r + 1
            tk.Label(g, text=label, bg=PANEL, fg=FG, font=FONT, anchor="w").grid(
                row=r, column=0, sticky="w", pady=5, padx=(0, 10))
            var = tk.DoubleVar(value=self.params[key])
            s = ttk.Scale(g, from_=lo, to=hi, orient="horizontal", variable=var,
                          command=lambda v, k=key: self._slider_changed(k))
            s.grid(row=r, column=1, sticky="we", pady=5)
            vl = tk.Label(g, text="", bg=PANEL, fg=ACCENT, font=FONT_B, width=7, anchor="e")
            vl.grid(row=r, column=2, sticky="e")
            self.vars[key] = var
            self.val_labels[key] = vl
            self.res[key] = res

        hint = ("Горячие клавиши (работают в любой программе):  Ctrl+Alt+V — эффект вкл/выкл,  "
                "Ctrl+Alt+M — заглушить микрофон,  Ctrl+Alt+← / → — сменить голос,  "
                "Ctrl+Alt+1…9 — мемы,  Ctrl+Alt+0 — стоп")
        tk.Label(right, text=hint, bg=PANEL, fg=MUTED, font=("Segoe UI", 9), wraplength=600,
                 justify="left").pack(fill="x", pady=(8, 0))

    def _build_noise_panel(self):
        dn = self.denoise
        box = ttk.Frame(self.root, style="Panel.TFrame", padding=(12, 8))
        box.pack(fill="x", padx=12, pady=6)
        self.v_dn_on = tk.BooleanVar(value=dn["enabled"])
        self.v_focus_on = tk.BooleanVar(value=dn["focus"])
        self.v_dn_strength = tk.DoubleVar(value=dn["strength"])
        self.v_focus_strict = tk.DoubleVar(value=dn["strictness"])

        ttk.Checkbutton(box, text="Убрать шум (нейросеть RNNoise)", variable=self.v_dn_on,
                        command=self._denoise_changed).grid(row=0, column=0, sticky="w")
        ttk.Label(box, text="Сила", style="Muted.TLabel").grid(row=0, column=1, padx=(16, 8))
        ttk.Scale(box, from_=0, to=1, variable=self.v_dn_strength,
                  command=lambda v: self._denoise_changed()).grid(row=0, column=2, sticky="we")
        self.lbl_dn_strength = tk.Label(box, bg=PANEL, fg=ACCENT, font=FONT_B, width=5, anchor="e")
        self.lbl_dn_strength.grid(row=0, column=3)

        ttk.Checkbutton(box, text="Только мой голос (глушить чужие голоса)",
                        variable=self.v_focus_on,
                        command=self._denoise_changed).grid(row=1, column=0, sticky="w", pady=(4, 0))
        ttk.Label(box, text="Строгость", style="Muted.TLabel").grid(row=1, column=1, padx=(16, 8),
                                                                    pady=(4, 0))
        ttk.Scale(box, from_=0, to=1, variable=self.v_focus_strict,
                  command=lambda v: self._denoise_changed()).grid(row=1, column=2, sticky="we",
                                                                  pady=(4, 0))
        self.lbl_focus_strict = tk.Label(box, bg=PANEL, fg=ACCENT, font=FONT_B, width=5, anchor="e")
        self.lbl_focus_strict.grid(row=1, column=3, pady=(4, 0))

        self.b_calib = self._btn(box, "🎙 Настроить под мой голос", self._calibrate)
        self.b_calib.grid(row=0, column=4, padx=(24, 0), sticky="we")
        self.lbl_voice = tk.Label(box, text="● Остановлено", bg=PANEL, fg=MUTED, font=FONT_B,
                                  anchor="w")
        self.lbl_voice.grid(row=1, column=4, padx=(24, 0), sticky="w", pady=(4, 0))

        if rnnoise_available():
            hint = ("Нейросеть убирает фон: вентилятор, клавиатуру, улицу, музыку. «Только мой голос» "
                    "глушит людей подальше от микрофона. «Записать мой голос» — нейросеть запомнит "
                    "ваш тембр и будет глушить чужие голоса, даже громкие.")
            color = MUTED
        else:
            hint = ("⚠ Нейросеть RNNoise не найдена — работает упрощённый режим. "
                    "Установите: python -m pip install pyrnnoise")
            color = WARN
        # распознавание вашего голоса нейросетью
        self.v_spk_on = tk.BooleanVar(value=self.denoise["speaker"])
        ttk.Checkbutton(box, text="Узнавать мой голос (нейросеть CAM++)", variable=self.v_spk_on,
                        command=self._denoise_changed).grid(row=2, column=0, sticky="w", pady=(4, 0))
        self.lbl_spk = tk.Label(box, text="", bg=PANEL, fg=MUTED, font=FONT, anchor="w")
        self.lbl_spk.grid(row=2, column=1, columnspan=3, sticky="w", padx=(16, 0), pady=(4, 0))
        self.b_enroll = self._btn(box, "🎤 Записать мой голос", self._open_enroll)
        self.b_enroll.grid(row=2, column=4, padx=(24, 0), sticky="we", pady=(4, 0))
        self._update_spk_status()

        self.lbl_dn_hint = tk.Label(box, text=hint, bg=PANEL, fg=color, font=("Segoe UI", 9),
                                    anchor="w", justify="left", wraplength=1000)
        self.lbl_dn_hint.grid(row=3, column=0, columnspan=5, sticky="we", pady=(6, 0))
        box.columnconfigure(2, weight=1)
        self._update_denoise_labels()

    def _update_spk_status(self):
        p = self.profile
        if not speaker_id.sherpa_available():
            self.lbl_spk.configure(text="⚠ нужна библиотека: python -m pip install sherpa-onnx",
                                   fg=WARN)
        elif p is None:
            self.lbl_spk.configure(text="Голос ещё не записан — нажмите «Записать мой голос»",
                                   fg=WARN)
        else:
            self.lbl_spk.configure(text=f"✓ Голос записан {p.get('created', '')} "
                                        f"({p.get('seconds', 0):.0f} с речи)", fg=GOOD)
        self.b_enroll.configure(text="🎤 Перезаписать голос" if p else "🎤 Записать мой голос")

    def _get_recognizer(self):
        if self.recognizer is None:
            self.recognizer = speaker_id.SpeakerRecognizer()
        return self.recognizer

    def _attach_speaker(self):
        """Подключает распознавание голоса к работающему движку."""
        iso = self.router.engine.iso if self.router.engine else None
        if iso is None:
            return
        if self.profile is None or not self.denoise["speaker"] or not speaker_id.model_available():
            iso.close()
            return
        try:
            rec = self._get_recognizer()
        except Exception as e:  # noqa: BLE001
            self.lbl_spk.configure(text=f"⚠ Нейросеть не загрузилась: {e}", fg=BAD)
            return
        iso.close()
        iso.speaker = speaker_id.LiveSpeakerCheck(rec, self.profile)
        iso.speaker.set_strictness(self.denoise["strictness"])

    def _open_enroll(self):
        EnrollDialog(self)

    def _update_denoise_labels(self):
        self.lbl_dn_strength.configure(text=f"{self.v_dn_strength.get() * 100:.0f}%")
        self.lbl_focus_strict.configure(text=f"{self.v_focus_strict.get() * 100:.0f}%")

    def _denoise_changed(self):
        self.denoise.update(enabled=self.v_dn_on.get(), focus=self.v_focus_on.get(),
                            strength=round(self.v_dn_strength.get(), 2),
                            strictness=round(self.v_focus_strict.get(), 2),
                            speaker=self.v_spk_on.get())
        self._update_denoise_labels()
        self._push_denoise()
        self._schedule_save()

    def _push_denoise(self):
        iso = self.router.engine.iso if self.router.engine else None
        if iso is None:
            return
        iso.enabled = self.denoise["enabled"]
        iso.focus = self.denoise["focus"]
        iso.strength = self.denoise["strength"]
        iso.strictness = self.denoise["strictness"]
        iso.spk_enabled = self.denoise["speaker"]
        if self.denoise["speaker"] and iso.speaker is None and self.profile is not None:
            self._attach_speaker()
        if iso.speaker is not None:
            iso.speaker.set_strictness(self.denoise["strictness"])

    def _calibrate(self):
        if not self.router.running:
            messagebox.showinfo("Настройка под голос", "Сначала нажмите «▶ Запустить», "
                                                       "потом нажмите эту кнопку и говорите.")
            return
        self.router.engine.iso.start_calibration(4.0)
        self.b_calib.configure(bg=WARN, fg="#1a1200")

    def _tick_denoise(self, e):
        iso = e.iso if e else None
        if iso is None:
            self.lbl_voice.configure(text="● Остановлено", fg=MUTED)
            return
        prog = iso.calib_progress
        if prog is not None:
            left = max(1, int(round(4.0 * (1.0 - prog) + 0.49)))
            self.b_calib.configure(text=f"🗣 Говорите обычным голосом… {left}")
        elif iso.calib_result is not None:
            kind, lvl = iso.calib_result
            iso.calib_result = None
            self.b_calib.configure(text="🎙 Настроить под мой голос", bg=PANEL2, fg=FG)
            if kind == "ok":
                self.denoise["my_level"] = round(lvl, 1)
                self.denoise["level_floor"] = round(iso.level_floor, 1)
                self._save_config()
                self.lbl_dn_hint.configure(
                    text=f"✓ Готово: программа запомнила ваш голос ({lvl:.0f} дБ). Речь заметно "
                         "тише этой — чужая и будет заглушена. Слишком режет вас — уменьшите "
                         "«Строгость»; слышно других — увеличьте.", fg=GOOD)
            else:
                self.lbl_dn_hint.configure(
                    text="✗ Не услышал речь. Нажмите «Настроить» ещё раз и говорите все 4 секунды "
                         "обычным голосом.", fg=BAD)
        if not (self.denoise["focus"] or self.denoise["enabled"]):
            self.lbl_voice.configure(text="● Шумоподавление выключено", fg=MUTED)
        elif iso.state_label == "me":
            text = "● Это вы (узнал) — пропускаю" if iso.spk_label == "me" \
                else "● Говорите вы — пропускаю"
            self.lbl_voice.configure(text=text, fg=GOOD)
        elif iso.state_label == "other" and self.denoise["focus"]:
            text = "● Чужой голос (нейросеть) — глушу" if iso.spk_label == "other" \
                else "● Чужой голос — глушу"
            self.lbl_voice.configure(text=text, fg=BAD)
        else:
            self.lbl_voice.configure(text="● Тишина", fg=MUTED)

    def _on_wheel(self, e):
        w = self.root.winfo_containing(e.x_root, e.y_root)
        while w is not None:
            if w is self.p_canvas or w is getattr(self, "m_canvas", None):
                w.yview_scroll(int(-e.delta / 120), "units")
                return
            w = w.master

    # --------------------------------------------------------------- мемы
    def _build_memes_tab(self, t):
        mc = self.cfg.get("memes", {})
        self.board = memes.MemeBoard()
        self.meme_buttons = {}
        tk.Label(t, text="Нажмите на мем — его услышат собеседники, даже если микрофон "
                         "выключен. Ctrl+Alt+1…9 — первые девять мемов, Ctrl+Alt+0 — стоп. "
                         "Правая кнопка мыши — прослушать, переименовать, удалить.",
                 bg=PANEL, fg=MUTED, font=("Segoe UI", 9), wraplength=420,
                 justify="left", anchor="w").pack(fill="x")
        wrap = tk.Frame(t, bg=PANEL)
        wrap.pack(fill="both", expand=True, pady=(6, 6))
        self.m_canvas = tk.Canvas(wrap, bg=PANEL, highlightthickness=0, width=430)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.m_canvas.yview)
        self.m_inner = tk.Frame(self.m_canvas, bg=PANEL)
        self.m_inner.bind("<Configure>", lambda e: self.m_canvas.configure(
            scrollregion=self.m_canvas.bbox("all")))
        self.m_canvas.create_window((0, 0), window=self.m_inner, anchor="nw")
        self.m_canvas.configure(yscrollcommand=sb.set)
        self.m_canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        row = tk.Frame(t, bg=PANEL)
        row.pack(fill="x")
        self._btn(row, "➕ Добавить свой звук", self._add_meme).pack(side="left")
        self._btn(row, "⏹ Стоп", self._stop_memes).pack(side="left", padx=6)
        row2 = tk.Frame(t, bg=PANEL)
        row2.pack(fill="x", pady=(8, 0))
        tk.Label(row2, text="Громкость", bg=PANEL, fg=MUTED, font=FONT).pack(side="left")
        self.v_mvol = tk.DoubleVar(value=float(mc.get("volume", 1.0)))
        ttk.Scale(row2, from_=0, to=1.5, variable=self.v_mvol, orient="horizontal", length=140,
                  command=lambda v: self._meme_settings()).pack(side="left", padx=8)
        self.l_mvol = tk.Label(row2, text="", bg=PANEL, fg=ACCENT, font=FONT_B, width=5)
        self.l_mvol.pack(side="left")
        self.v_mhear = tk.BooleanVar(value=bool(mc.get("hear", True)))
        ttk.Checkbutton(row2, text="Слышать мемы самому", variable=self.v_mhear,
                        command=self._meme_hear_changed).pack(side="left", padx=(10, 0))
        self._build_meme_buttons()
        self._meme_settings(save=False)
        # встроенные мемы готовим заранее, чтобы первое нажатие было мгновенным
        threading.Thread(target=lambda: [self.board.sound(n) for n, _, _ in memes.BUILTIN],
                         daemon=True).start()

    def _build_meme_buttons(self):
        for w in self.m_inner.winfo_children():
            w.destroy()
        self.meme_buttons = {}
        for i, (name, emoji, own) in enumerate(self.board.items()):
            key = f"\nCtrl+Alt+{i + 1}" if i < 9 else ""
            b = tk.Button(self.m_inner, text=f"{emoji} {name}{key}",
                          command=lambda n=name: self._play_meme(n),
                          bg=PANEL2, fg=FG, activebackground=ACCENT, activeforeground="#fff",
                          relief="flat", bd=0, font=FONT, cursor="hand2", width=15, height=3,
                          wraplength=135)
            b.grid(row=i // 3, column=i % 3, padx=3, pady=3, sticky="we")
            b.bind("<Button-3>", lambda e, n=name, o=own: self._meme_menu(e, n, o))
            self.meme_buttons[name] = b
        self.m_inner.update_idletasks()
        self.m_canvas.configure(width=self.m_inner.winfo_reqwidth())

    def _meme_settings(self, save=True):
        v = round(float(self.v_mvol.get()), 2)
        self.l_mvol.configure(text=f"{v * 100:.0f}%")
        self.router.set_meme_volume(v)
        self.cfg["memes"] = {"volume": v, "hear": bool(self.v_mhear.get())}
        if save:
            self._schedule_save()

    def _meme_hear_changed(self):
        self.router.hear_memes = bool(self.v_mhear.get())
        self._meme_settings()
        if self.router.running:
            self._start()          # открыть/закрыть вывод в наушники

    def _meme_sound(self, name):
        try:
            return self.board.sound(name)
        except Exception as ex:  # noqa: BLE001
            self.v_status.set(f"Не получилось открыть звук «{name}»: {ex}")
            self.lbl_status.configure(fg=BAD)
            return None

    def _play_meme(self, name):
        s = self._meme_sound(name)
        if s is None:
            return
        if not self.router.play_meme(s):
            self._preview_meme(name)
            self.v_status.set("Мем проигран только вам. Чтобы его услышали собеседники, "
                              "нажмите «▶ Запустить».")
            self.lbl_status.configure(fg=WARN)
            return
        b = self.meme_buttons.get(name)
        if b is not None:
            b.configure(bg=ACCENT)
            self.root.after(int(len(s) / 48), lambda: b.winfo_exists() and b.configure(bg=PANEL2))

    def _preview_meme(self, name):
        """Прослушать мем только самому (в наушники), не в микрофон."""
        s = self._meme_sound(name)
        if s is None:
            return
        dev = self._dev_index(self.out_devs, self.v_mon.get())
        try:
            import sounddevice as sd
            sd.play(s * float(self.v_mvol.get()), 48000, device=dev)
        except Exception as ex:  # noqa: BLE001
            self.v_status.set(f"Не получилось проиграть: {ex}")

    def _stop_memes(self):
        self.router.stop_memes()
        try:
            import sounddevice as sd
            sd.stop()
        except Exception:  # noqa: BLE001
            pass

    def _meme_by_index(self, i):
        items = self.board.items()
        if 0 <= i < len(items):
            self._play_meme(items[i][0])

    def _meme_menu(self, e, name, own):
        m = tk.Menu(self.root, tearoff=0, bg=PANEL2, fg=FG, activebackground=ACCENT,
                    font=FONT)
        m.add_command(label="🎧 Прослушать самому", command=lambda: self._preview_meme(name))
        if own:
            m.add_command(label="✏ Переименовать", command=lambda: self._rename_meme(name))
            m.add_command(label="🗑 Удалить", command=lambda: self._delete_meme(name))
        m.tk_popup(e.x_root, e.y_root)

    def _add_meme(self):
        from tkinter import filedialog
        files = filedialog.askopenfilenames(
            title="Выберите звуки для мемов",
            filetypes=[("Звуки", "*.mp3 *.wav *.ogg *.flac *.opus *.m4a *.aac *.mp4 *.webm"),
                       ("Все файлы", "*.*")])
        added, bad = [], []
        for f in files:
            try:
                added.append(self.board.add(f))
            except Exception as ex:  # noqa: BLE001
                bad.append(f"{os.path.basename(f)}: {ex}")
        if added:
            self._build_meme_buttons()
            self.v_status.set("Добавлено в мемы: " + ", ".join(added) +
                              f". Звуки длиннее {memes.MAX_SECONDS} с обрезаются.")
            self.lbl_status.configure(fg=GOOD)
        if bad:
            messagebox.showwarning("Не получилось добавить",
                                   "Эти файлы не удалось открыть (подходят mp3, wav, ogg, flac, "
                                   "m4a, aac, mp4):"
                                   "\n\n" + "\n".join(bad))

    def _rename_meme(self, name):
        new = simpledialog.askstring("Переименовать", "Новое название:", initialvalue=name,
                                     parent=self.root)
        if new and new.strip() != name:
            if not self.board.rename(name, new):
                messagebox.showerror("Переименовать", "Такое название уже есть или недопустимо.")
            self._build_meme_buttons()

    def _delete_meme(self, name):
        if messagebox.askyesno("Удалить", f"Удалить звук «{name}» из мемов?"):
            self.board.remove(name)
            self._build_meme_buttons()

    def _all_presets(self):
        items = [(n, p, False) for n, p in BUILTIN_PRESETS.items()]
        items += [(n, p, True) for n, p in self.custom.items()]
        return items

    def _build_preset_buttons(self):
        for w in self.p_inner.winfo_children():
            w.destroy()
        self.preset_buttons = {}
        cols = 3
        for i, (name, _, custom) in enumerate(self._all_presets()):
            text = ("★ " + name) if custom else name
            b = tk.Button(self.p_inner, text=text, command=lambda n=name: self._select_preset(n),
                          bg=PANEL2, fg=FG, activebackground=ACCENT, activeforeground="#fff",
                          relief="flat", bd=0, font=FONT, cursor="hand2", width=15, height=2)
            b.grid(row=i // cols, column=i % cols, padx=3, pady=3, sticky="we")
            self.preset_buttons[name] = b
        self._highlight_preset()
        self.p_inner.update_idletasks()
        self.p_canvas.configure(width=self.p_inner.winfo_reqwidth())

    def _highlight_preset(self):
        for name, b in self.preset_buttons.items():
            b.configure(bg=ACCENT if name == self.current_preset else PANEL2)

    # ------------------------------------------------------------ devices
    def _refresh_hostapis(self):
        apis = host_apis()
        # WDM-KS часто нестабилен — убираем в конец
        order = sorted(apis, key=lambda a: {"Windows WASAPI": 0, "MME": 1,
                                            "Windows DirectSound": 2}.get(a, 3))
        self.cb_api["values"] = order
        saved = self.cfg.get("hostapi")
        self.v_api.set(saved if saved in order else order[0])
        self._refresh_devices(initial=True)

    def _refresh_devices(self, initial=False):
        api = self.v_api.get()
        self.in_devs = list_devices(api, "input")
        self.out_devs = list_devices(api, "output")
        self.cb_in["values"] = [n for _, n in self.in_devs]
        self.cb_out["values"] = [n for _, n in self.out_devs]
        self.cb_mon["values"] = [n for _, n in self.out_devs]

        def pick(var, devs, saved_name, fallback_idx):
            names = [n for _, n in devs]
            if saved_name in names:
                var.set(saved_name)
                return
            for i, n in devs:
                if i == fallback_idx:
                    var.set(n)
                    return
            var.set(names[0] if names else "")

        virt = find_virtual_output(self.out_devs)
        d_in = default_device(api, "input")
        d_out = default_device(api, "output")
        pick(self.v_in, self.in_devs, self.cfg.get("input") if initial else None, d_in)
        pick(self.v_out, self.out_devs, self.cfg.get("output") if initial else None,
             virt if virt is not None else d_out)
        pick(self.v_mon, self.out_devs, self.cfg.get("monitor") if initial else None, d_out)
        self._update_cable_warning()
        if not initial:
            self._devices_changed()

    def _update_cable_warning(self):
        if find_virtual_output(self.out_devs) is None:
            self.v_status.set("⚠ Виртуальный кабель не найден. Установите VB-CABLE "
                              "(см. README.md), иначе Discord/Telegram не услышат изменённый "
                              "голос. Сейчас можно проверить звук через прослушку.")
            self.lbl_status.configure(fg=WARN)

    def _dev_index(self, devs, name):
        for i, n in devs:
            if n == name:
                return i
        return None

    def _devices_changed(self):
        self._save_config()
        if self.router.running:
            self._start()

    def _monitor_toggled(self):
        self.router.set_monitor(self.v_mon_on.get())
        self._save_config()
        if self.router.running:
            self._start()

    # -------------------------------------------------------------- audio
    def _quality_key(self):
        return next(q[1] for q in QUALITIES if q[0] == self.v_quality.get())

    def _start(self):
        in_dev = self._dev_index(self.in_devs, self.v_in.get())
        out_dev = self._dev_index(self.out_devs, self.v_out.get())
        # наушники открываем, если вы хотите слышать себя или мемы
        want_mon = self.v_mon_on.get() or self.v_mhear.get()
        mon_dev = self._dev_index(self.out_devs, self.v_mon.get()) if want_mon else None
        self.router.hear_memes = bool(self.v_mhear.get())
        if in_dev is None or out_dev is None:
            messagebox.showerror("Ошибка", "Выберите микрофон и устройство вывода.")
            return

        try:
            self.router.set_monitor(self.v_mon_on.get())
            self.router.start(in_dev, out_dev, mon_dev, self._quality_key(), self.params)
            self.router.engine.bypass = self.bypass
            self.router.engine.mute = self.mute
            iso = self.router.engine.iso
            iso.my_level = float(self.denoise["my_level"])
            iso.level_floor = float(self.denoise["level_floor"])
            self._attach_speaker()
            self._push_denoise()
        except Exception as e:  # noqa: BLE001
            self.v_status.set(f"Ошибка запуска: {e}")
            self.lbl_status.configure(fg=BAD)
            self.b_start.configure(text="▶  Запустить", bg=GOOD, fg="#0b1a12")
            return
        self.b_start.configure(text="■  Остановить", bg=BAD, fg="#fff")
        out_name = self.v_out.get()
        virt = find_virtual_output(self.out_devs)
        if virt is not None and self._dev_index(self.out_devs, out_name) == virt:
            tip = "В Discord/Telegram выберите микрофон «CABLE Output»."
        else:
            tip = ("Выход идёт не в виртуальный кабель — собеседники не услышат эффект. "
                   "Выберите «CABLE Input» в поле «Выход».")
        self.v_status.set(f"● Работает  •  {self.router.sr} Гц  •  задержка ≈ "
                          f"{self.router.latency_ms():.0f} мс  •  {tip}")
        self.lbl_status.configure(fg=GOOD if virt is not None else WARN)

    def _toggle_start(self):
        if self.router.running:
            self.router.stop()
            self.b_start.configure(text="▶  Запустить", bg=GOOD, fg="#0b1a12")
            self.v_status.set("Остановлено")
            self.lbl_status.configure(fg=MUTED)
            self._update_cable_warning()
        else:
            self._start()

    def _toggle_bypass(self):
        self.bypass = not self.bypass
        if self.router.engine:
            self.router.engine.bypass = self.bypass
        self.b_bypass.configure(text="Эффект: ВЫКЛ" if self.bypass else "Эффект: ВКЛ",
                                bg=WARN if self.bypass else PANEL2,
                                fg="#1a1200" if self.bypass else FG)

    def _toggle_mute(self):
        self.mute = not self.mute
        if self.router.engine:
            self.router.engine.mute = self.mute
        self.b_mute.configure(text="Микрофон: ВЫКЛ" if self.mute else "Микрофон: ВКЛ",
                              bg=BAD if self.mute else PANEL2)

    # ------------------------------------------------------------- params
    def _push_params(self):
        if self.router.engine:
            self.router.engine.set_params(self.params)

    def _fmt(self, key, v):
        res = self.res[key]
        if key == "gate" and v <= -80:
            return "выкл"
        if (key == "lowcut" and v < 20) or (key == "highcut" and v >= 16000) or \
                (key == "bits" and v >= 16) or (key == "downsample" and v <= 1):
            return "выкл"
        if res >= 1:
            return f"{v:.0f}"
        return f"{v:+.1f}" if key in ("pitch", "formant", "input_gain", "output_gain") \
            else f"{v:.2f}"

    def _slider_changed(self, key):
        if self._loading:
            return
        res = self.res[key]
        v = round(self.vars[key].get() / res) * res
        v = int(round(v)) if key in ("bits", "downsample") else round(float(v), 4)
        self.val_labels[key].configure(text=self._fmt(key, v))
        if self.params.get(key) == v:
            return
        self.params[key] = v
        self._push_params()
        self._schedule_save()

    def _mode_changed(self):
        self.params["mode"] = self.v_mode.get()
        self._push_params()
        self._schedule_save()

    def _apply_params_to_ui(self):
        self._loading = True
        for k, var in self.vars.items():
            var.set(self.params[k])
            self.val_labels[k].configure(text=self._fmt(k, self.params[k]))
        self.v_mode.set(self.params["mode"])
        self._loading = False

    def _select_preset(self, name):
        preset = BUILTIN_PRESETS.get(name)
        if preset is None:
            preset = self.custom.get(name, {})
        # громкость и гейт пользователя сохраняем при смене голоса
        keep = {k: self.params[k] for k in ("input_gain", "gate")}
        self.params = dict(DEFAULT_PARAMS)
        self.params.update(preset)
        if "input_gain" not in preset:
            self.params["input_gain"] = keep["input_gain"]
        if "gate" not in preset:
            self.params["gate"] = keep["gate"]
        self.current_preset = name
        self._apply_params_to_ui()
        self._push_params()
        self._highlight_preset()
        self._save_config()

    def _step_preset(self, d):
        names = [n for n, _, _ in self._all_presets()]
        i = names.index(self.current_preset) if self.current_preset in names else 0
        self._select_preset(names[(i + d) % len(names)])

    def _reset_params(self):
        self._select_preset("Без эффекта")

    def _save_preset(self):
        name = simpledialog.askstring("Свой голос", "Название нового голоса:", parent=self.root)
        if not name:
            return
        name = name.strip()
        if name in BUILTIN_PRESETS:
            messagebox.showerror("Ошибка", "Такое имя уже занято встроенным голосом.")
            return
        diff = {k: v for k, v in self.params.items() if DEFAULT_PARAMS.get(k) != v}
        self.custom[name] = diff
        self.current_preset = name
        self._build_preset_buttons()
        self._save_config()

    def _delete_preset(self):
        if self.current_preset not in self.custom:
            messagebox.showinfo("Удаление", "Выберите свой голос (со звёздочкой ★), "
                                            "чтобы удалить его.")
            return
        if messagebox.askyesno("Удаление", f"Удалить голос «{self.current_preset}»?"):
            del self.custom[self.current_preset]
            self.current_preset = "Без эффекта"
            self._build_preset_buttons()
            self._select_preset("Без эффекта")

    # ------------------------------------------------------------- config
    def _schedule_save(self):
        if getattr(self, "_save_job", None):
            self.root.after_cancel(self._save_job)
        self._save_job = self.root.after(800, self._save_config)

    def _save_config(self):
        self._save_job = None
        if self.router.engine is not None:
            # программа подстраивается под вашу громкость — запоминаем
            self.denoise["my_level"] = round(float(self.router.engine.iso.my_level), 1)
        cfg = {
            "hostapi": self.v_api.get(),
            "input": self.v_in.get(),
            "output": self.v_out.get(),
            "monitor": self.v_mon.get(),
            "monitor_on": self.v_mon_on.get(),
            "quality": self._quality_key(),
            "preset": self.current_preset,
            "params": self.params,
            "custom_presets": self.custom,
            "denoise": self.denoise,
            "memes": self.cfg.get("memes", {}),
        }
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except Exception:  # noqa: BLE001
            pass

    # --------------------------------------------------------------- loop
    def _draw_meter(self, canvas, db):
        canvas.delete("all")
        w = int(canvas["width"])
        frac = max(0.0, min(1.0, (db + 60.0) / 60.0))
        color = GOOD if db < -12 else (WARN if db < -3 else BAD)
        canvas.create_rectangle(0, 0, int(w * frac), 12, fill=color, width=0)

    def _tick(self):
        e = self.router.engine if self.router.running else None
        self._draw_meter(self.m_in, e.in_level if e else -90)
        self._draw_meter(self.m_out, e.out_level if e else -90)
        self._tick_denoise(e)
        try:
            while True:
                ev = self.hotkeys.events.get_nowait()
                if ev == "toggle":
                    self._toggle_bypass()
                elif ev == "mute":
                    self._toggle_mute()
                elif ev == "next":
                    self._step_preset(1)
                elif ev == "prev":
                    self._step_preset(-1)
                elif ev == "meme_stop":
                    self._stop_memes()
                elif ev.startswith("meme"):
                    self._meme_by_index(int(ev[4:]) - 1)
        except queue.Empty:
            pass
        self.root.after(60, self._tick)

    def _on_close(self):
        self._save_config()
        self.router.stop()
        self.hotkeys.stop()
        self.root.destroy()


ENROLL_TEXT = (
    "Привет! Сейчас я записываю свой голос, чтобы программа узнавала меня и не пропускала "
    "чужие голоса. Я говорю обычным голосом, так же, как разговариваю с друзьями в Discord. "
    "Сегодня я хочу поиграть, обсудить новости и просто пообщаться.\n\n"
    "Раз, два, три, четыре, пять, шесть, семь, восемь, девять, десять. "
    "Съешь же ещё этих мягких французских булок, да выпей чаю. "
    "Широкая электрификация южных губерний даст мощный толчок подъёму сельского хозяйства.\n\n"
    "Если текст закончился, а полоса ещё не заполнилась — просто расскажите, "
    "как прошёл ваш день."
)


class EnrollDialog:
    """Окно записи голоса: вы читаете текст, программа строит «отпечаток» голоса."""

    def __init__(self, app):
        self.app = app
        self.iso = None
        self.recording = False
        self._job = None
        w = self.win = tk.Toplevel(app.root)
        w.title("Запись вашего голоса")
        w.configure(bg=PANEL)
        w.transient(app.root)
        w.resizable(False, False)
        w.protocol("WM_DELETE_WINDOW", self.close)
        pad = {"padx": 18}
        tk.Label(w, text="Запись вашего голоса", bg=PANEL, fg=FG, font=FONT_H).pack(
            anchor="w", pady=(16, 4), **pad)
        tk.Label(w, text="Нажмите «Начать запись» и прочитайте текст вслух — обычным голосом, "
                         "на обычном расстоянии от микрофона, как в звонке. Нужно около 20 секунд "
                         "речи. Паузы не считаются.",
                 bg=PANEL, fg=MUTED, font=FONT, wraplength=620, justify="left").pack(anchor="w", **pad)
        tk.Label(w, text=ENROLL_TEXT, bg=PANEL2, fg=FG, font=("Segoe UI", 12), wraplength=600,
                 justify="left", padx=14, pady=12).pack(fill="x", pady=12, **pad)
        self.bar = tk.Canvas(w, height=14, width=620, bg=PANEL2, highlightthickness=0)
        self.bar.pack(**pad)
        self.v_status = tk.StringVar(value="Готово к записи.")
        self.lbl = tk.Label(w, textvariable=self.v_status, bg=PANEL, fg=MUTED, font=FONT_B,
                            wraplength=620, justify="left")
        self.lbl.pack(anchor="w", pady=(8, 0), **pad)
        btns = tk.Frame(w, bg=PANEL)
        btns.pack(fill="x", pady=16, **pad)
        self.b_rec = app._btn(btns, "● Начать запись", self.start, color=GOOD, fg="#0b1a12")
        self.b_rec.pack(side="left")
        self.b_done = app._btn(btns, "✓ Готово", self.finish, state="disabled")
        self.b_done.pack(side="left", padx=6)
        if app.profile is not None:
            app._btn(btns, "🗑 Удалить мой голос", self.delete).pack(side="left")
        app._btn(btns, "Закрыть", self.close).pack(side="right")
        w.grab_set()

    def _status(self, text, color=MUTED):
        self.v_status.set(text)
        self.lbl.configure(fg=color)

    def _draw(self, frac):
        self.bar.delete("all")
        self.bar.create_rectangle(0, 0, int(620 * max(0.0, min(1.0, frac))), 14, fill=ACCENT, width=0)

    # --- шаг 0: нейросеть на месте?
    def start(self):
        if self.recording:
            return self.cancel()
        if not speaker_id.sherpa_available():
            self._status("Не установлена библиотека sherpa-onnx. Выполните в терминале: "
                         "python -m pip install sherpa-onnx", BAD)
            return
        if not speaker_id.model_available():
            ok = messagebox.askyesno(
                "Нейросеть распознавания голоса",
                "Для распознавания голоса нужна нейросеть CAM++ (файл 28 МБ).\n\n"
                "Скачать её с официальной страницы проекта sherpa-onnx на GitHub?",
                parent=self.win)
            if ok:
                self._download()
            return
        if not self.app.router.running:
            self.app._start()
            if not self.app.router.running:
                self._status("Не удалось запустить звук — проверьте микрофон в главном окне.", BAD)
                return
        try:
            self.app._get_recognizer()
        except Exception as e:  # noqa: BLE001
            self._status(f"Нейросеть не загрузилась: {e}", BAD)
            return
        self.iso = self.app.router.engine.iso
        self.iso.start_enroll()
        self.recording = True
        self.b_rec.configure(text="✕ Отменить", bg=BAD, fg="#fff")
        self._status("🔴 Идёт запись — читайте текст вслух…", WARN)
        self._poll()

    def _download(self):
        state = {"p": 0.0, "done": False, "err": None}

        def work():
            try:
                speaker_id.download_model(lambda f: state.__setitem__("p", f))
                state["done"] = True
            except Exception as e:  # noqa: BLE001
                state["err"] = str(e)

        threading.Thread(target=work, daemon=True).start()
        self.b_rec.configure(state="disabled")

        def poll():
            if state["err"]:
                self.b_rec.configure(state="normal")
                self._status(f"Не удалось скачать: {state['err']}", BAD)
            elif state["done"]:
                self.b_rec.configure(state="normal")
                self._draw(0)
                self._status("Нейросеть скачана. Нажмите «Начать запись».", GOOD)
            else:
                self._draw(state["p"])
                self._status(f"Скачиваю нейросеть… {state['p'] * 100:.0f}%")
                self.win.after(150, poll)
        poll()

    # --- шаг 1: запись
    def _poll(self):
        if not self.recording:
            return
        e = self.app.router.engine
        if not self.app.router.running or e is None or e.iso is not self.iso:
            self.recording = False
            self.b_rec.configure(text="● Начать запись", bg=GOOD, fg="#0b1a12")
            self._status("Запись прервана: звук был перезапущен. Начните заново.", BAD)
            return
        secs = self.iso.enroll_seconds
        self._draw(secs / speaker_id.ENROLL_SECONDS)
        self._status(f"🔴 Идёт запись — читайте текст вслух…  Речи записано: "
                     f"{secs:.0f} из {speaker_id.ENROLL_SECONDS:.0f} с", WARN)
        if secs >= speaker_id.ENROLL_MIN_SECONDS:
            self.b_done.configure(state="normal")
        if secs >= speaker_id.ENROLL_SECONDS:
            self.finish()
            return
        self._job = self.win.after(100, self._poll)

    def cancel(self):
        if self.recording and self.iso is not None:
            self.iso.stop_enroll()
        self.recording = False
        self.b_rec.configure(text="● Начать запись", bg=GOOD, fg="#0b1a12")
        self.b_done.configure(state="disabled")
        self._draw(0)
        self._status("Запись отменена.")

    # --- шаг 2: строим отпечаток голоса
    def finish(self):
        if not self.recording:
            return
        frames = self.iso.stop_enroll()
        self.recording = False
        self.b_rec.configure(text="● Начать запись", bg=GOOD, fg="#0b1a12", state="disabled")
        self.b_done.configure(state="disabled")
        self._status("Нейросеть изучает ваш голос…")
        state = {"res": None, "done": False, "err": None}

        def work():
            try:
                state["res"] = speaker_id.build_profile(self.app._get_recognizer(), frames)
            except Exception as e:  # noqa: BLE001
                state["err"] = str(e)
            state["done"] = True

        threading.Thread(target=work, daemon=True).start()

        def poll():
            if not state["done"]:
                self.win.after(100, poll)
                return
            self.b_rec.configure(state="normal")
            p = state["res"]
            if state["err"] or p is None:
                self._status(state["err"] or "Слишком мало речи. Запишите ещё раз — нужно хотя бы "
                                             f"{speaker_id.ENROLL_MIN_SECONDS:.0f} с.", BAD)
                return
            speaker_id.save_profile(p)
            self.app.profile = p
            self.app._update_spk_status()
            self.app._attach_speaker()
            q = p["self_score"]
            quality = ("отличное" if q >= 0.6 else "хорошее" if q >= 0.5
                       else "так себе — лучше перезаписать в тишине")
            self._status(f"✓ Готово! Голос запомнен ({p['seconds']:.0f} с речи), качество записи: "
                         f"{quality}. Теперь программа узнаёт вас и глушит чужие голоса.", GOOD)
        poll()

    def delete(self):
        if messagebox.askyesno("Удаление", "Удалить запись вашего голоса?", parent=self.win):
            speaker_id.delete_profile()
            self.app.profile = None
            if self.app.router.engine is not None:
                self.app.router.engine.iso.close()
            self.app._update_spk_status()
            self._status("Запись голоса удалена.")

    def close(self):
        if self.recording and self.iso is not None:
            self.iso.stop_enroll()
        self.recording = False
        try:
            self.win.grab_release()
        except tk.TclError:
            pass
        self.win.destroy()


def selftest(out_path, model_path=None):
    """Самопроверка собранного VoiceChanger.exe: VoiceChanger.exe --selftest отчёт.txt [модель]."""
    import traceback
    lines = []

    def log(*a):
        lines.append(" ".join(str(x) for x in a))

    try:
        import numpy as np
        import sounddevice as sd
        from presets import BUILTIN_PRESETS
        from voice_engine import VoiceEngine
        log("собран в exe:", paths.FROZEN, "| папка данных:", paths.DATA_DIR)
        log("RNNoise:", rnnoise_available())
        log("sherpa-onnx:", speaker_id.sherpa_available())
        if model_path:
            rec = speaker_id.SpeakerRecognizer(model_path)
            e = rec.embed48(np.random.randn(48000).astype(np.float32) * 0.1)
            log("нейросеть CAM++ работает, отпечаток:", len(e))
        devs = sd.query_devices()
        log("аудиоустройств:", len(devs), "| VB-CABLE:",
            any("cable input" in d["name"].lower() for d in devs))
        eng = VoiceEngine(48000)
        eng.set_params(BUILTIN_PRESETS["Женский"])
        y = eng.process((np.random.randn(48000) * 0.1).astype(np.float32))
        log("движок голоса:", len(y), "сэмплов, шумоподавление нейросетью:", eng.iso.neural)
        boom = memes.normalize(memes.boom())
        import soundfile  # noqa: F401
        try:
            import av  # noqa: F401
            has_av = True
        except ImportError:
            has_av = False
        log("мемы: встроенных", len(memes.BUILTIN), "| «Бум»", round(len(boom) / 48000, 1),
            "с | mp3/wav/ogg: да | m4a:", has_av)
        log("версия:", __version__)
        root = tk.Tk()
        app = App(root)
        for _ in range(20):
            root.update()
        log("окно:", root.winfo_reqwidth(), "x", root.winfo_reqheight(), "| голосов:",
            len(app.preset_buttons), "| кнопок мемов:", len(app.meme_buttons))
        app.hotkeys.stop()
        root.destroy()
        log("ИТОГ: OK")
    except Exception:  # noqa: BLE001
        log(traceback.format_exc())
        log("ИТОГ: ОШИБКА")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def main():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001
        pass
    if "--selftest" in sys.argv:
        i = sys.argv.index("--selftest")
        args = [a for a in sys.argv[i + 1:i + 3] if not a.startswith("--")]
        selftest(args[0], args[1] if len(args) > 1 else None)
        return
    if "--update-test" in sys.argv:
        # проверка самообновления: VoiceChanger.exe --update-test отчёт.txt --pretend-version 1.0.0
        out = sys.argv[sys.argv.index("--update-test") + 1]
        with open(out, "w", encoding="utf-8") as f:
            info = updater.check()
            f.write(f"текущая (притворная): {updater.current_version()} | на GitHub: "
                    f"{info and info['version']} | может обновиться сам: "
                    f"{updater.can_self_update(info)}\n")
            if info and updater.can_self_update(info):
                path = updater.download(info)
                f.write(f"скачано: {os.path.getsize(path)} байт\n")
                updater.install_and_restart(path, args=f'--selftest "{out}.after.txt"')
        return
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
