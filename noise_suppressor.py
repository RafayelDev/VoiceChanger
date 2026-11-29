"""
Шумоподавление и фильтр «только мой голос».

1. RNNoise (нейросеть) убирает всё, что не похоже на речь: вентилятор, клавиатуру,
   улицу, музыку, гул. Заодно она выдаёт вероятность речи (VAD) для каждых 10 мс.
2. Фильтр «только мой голос» пропускает только речь, которая звучит громко,
   как ваш голос у микрофона. Тихую речь людей подальше и звук из колонок он глушит.
   Чтобы не было обрывов:
     - «заглядывание вперёд»: звук задерживается на 20 мс, и фильтр открывается
       ещё до начала слова, поэтому начало не съедается;
     - удержание: между словами фильтр держится открытым 450 мс;
     - гистерезис: открыться сложнее, чем остаться открытым;
     - плавные нарастание и спад громкости без щелчков.
"""
import ctypes
import importlib.util
import os
from collections import deque

import numpy as np

import paths

FRAME = 480            # RNNoise работает кадрами по 10 мс при 48 кГц
RNN_SR = 48000
HOLD_FRAMES = 45       # 450 мс удержания между словами
LOOKAHEAD = 4          # 40 мс заглядывания вперёд (в режиме «Низкая задержка» — 20 мс)
TALK_FRAMES = 300      # 3 с после вашей речи фильтр мягче к вашим тихим словам
TALK_BONUS = 5.0       # дБ
SPK_BONUS = 8.0        # дБ: насколько мягче фильтр, когда нейросеть узнала вас
PAUSE_FRAMES = 20      # 0.2 с тишины = новая фраза (как в speaker_id)
RNN_DELAY = 2          # RNNoise сама задерживает звук на 2 кадра (измерено)


def _find_rnnoise_dll():
    name = {"nt": "rnnoise.dll"}.get(os.name, "librnnoise.so")
    # 1) вшита в VoiceChanger.exe
    p = paths.bundled(name)
    if os.path.exists(p):
        return p
    # 2) из пакета pyrnnoise (запуск из исходников), без импорта его тяжёлых зависимостей
    spec = importlib.util.find_spec("pyrnnoise")
    if spec is None or not spec.submodule_search_locations:
        return None
    p = os.path.join(list(spec.submodule_search_locations)[0], name)
    return p if os.path.exists(p) else None


def _load_rnnoise():
    try:
        path = _find_rnnoise_dll()
        if path is None:
            return None
        lib = ctypes.CDLL(path)
        lib.rnnoise_create.argtypes = [ctypes.c_void_p]
        lib.rnnoise_create.restype = ctypes.c_void_p
        lib.rnnoise_destroy.argtypes = [ctypes.c_void_p]
        lib.rnnoise_process_frame.argtypes = [ctypes.c_void_p,
                                              ctypes.POINTER(ctypes.c_float),
                                              ctypes.POINTER(ctypes.c_float)]
        lib.rnnoise_process_frame.restype = ctypes.c_float
        lib.rnnoise_get_frame_size.restype = ctypes.c_int
        if lib.rnnoise_get_frame_size() != FRAME:
            return None
        return lib
    except Exception:  # noqa: BLE001
        return None


_LIB = _load_rnnoise()


def rnnoise_available():
    return _LIB is not None


def _db(x):
    return 20.0 * np.log10(np.sqrt(np.mean(x * x)) + 1e-9)


class VoiceIsolator:
    def __init__(self, sr, lookahead=LOOKAHEAD):
        self.sr = sr
        self.neural = _LIB is not None and sr == RNN_SR
        self._state = _LIB.rnnoise_create(None) if self.neural else None
        self._buf = np.zeros(FRAME, dtype=np.float32)
        self._ptr = self._buf.ctypes.data_as(ctypes.POINTER(ctypes.c_float))

        # настройки (меняются из окна программы)
        self.enabled = True        # убрать шум
        self.strength = 1.0        # 0..1 сила шумоподавления
        self.focus = True          # только мой голос
        self.strictness = 0.65     # 0..1 строгость к чужим голосам
        self.my_level = -35.0      # дБ, типичная громкость вашей речи
        self.level_floor = -60.0   # после калибровки уровень не опустится ниже

        self.lookahead = lookahead
        # кадрирование + заглядывание вперёд (+ 2 кадра внутренней задержки RNNoise)
        self.latency_samples = FRAME * (1 + lookahead + (RNN_DELAY if self.neural else 0))
        self._run = 0
        self._confident = 0
        self._since_me = TALK_FRAMES
        self._in = np.zeros(0, dtype=np.float64)
        self._out = np.zeros(FRAME, dtype=np.float64)   # постоянная задержка 1 кадр
        self._dry = deque(np.zeros(FRAME) for _ in range(RNN_DELAY))  # выравнивание сухого сигнала
        self._delay = deque(np.zeros(FRAME) for _ in range(lookahead))
        self._open = False
        self._hold = 0
        self._gain = 0.0
        self._noise_floor = -70.0

        # распознавание голоса нейросетью (speaker_id.LiveSpeakerCheck)
        self.speaker = None
        self.spk_enabled = True
        self.spk_label = None          # "me" | "other" | None — решение для текущей фразы
        self._utt = 0                  # номер фразы
        self._sil = PAUSE_FRAMES
        self._enroll = None            # кадры речи во время записи голоса

        # для окна программы
        self.vad = 0.0
        self.state_label = "silence"   # silence | me | other
        # калибровка
        self._calib_left = 0
        self._calib_total = 0
        self._calib_levels = []
        self.calib_result = None       # None | ("ok", уровень) | ("fail", "")

    def __del__(self):
        if self._state is not None and _LIB is not None:
            try:
                _LIB.rnnoise_destroy(self._state)
            except Exception:  # noqa: BLE001
                pass

    @property
    def active(self):
        return self.enabled or self.focus

    def close(self):
        if self.speaker is not None:
            self.speaker.close()
            self.speaker = None

    # -------------------------------------------------------- запись голоса
    def start_enroll(self):
        self._enroll = []

    def stop_enroll(self):
        frames, self._enroll = self._enroll or [], None
        return frames

    @property
    def enroll_seconds(self):
        return len(self._enroll) / 100.0 if self._enroll is not None else 0.0

    # ---------------------------------------------------------- калибровка
    def start_calibration(self, seconds=4.0):
        self._calib_levels = []
        self._calib_total = int(seconds * self.sr / FRAME)
        self._calib_left = self._calib_total
        self.calib_result = None

    @property
    def calib_progress(self):
        if self._calib_total == 0 or self._calib_left == 0:
            return None
        return 1.0 - self._calib_left / self._calib_total

    def _calib_step(self, vad, lvl):
        if vad > 0.6 and lvl > -70.0:
            self._calib_levels.append(lvl)
        self._calib_left -= 1
        if self._calib_left == 0:
            if len(self._calib_levels) >= 40:   # минимум 0.4 с речи
                lvl = float(np.percentile(self._calib_levels, 80))
                self.my_level = lvl
                self.level_floor = lvl - 6.0
                self.calib_result = ("ok", lvl)
            else:
                self.calib_result = ("fail", "")

    # ------------------------------------------------------------ обработка
    def _frame(self, raw):
        # 1) шумоподавление + вероятность речи
        if self.neural:
            self._buf[:] = raw * 32768.0
            vad = float(_LIB.rnnoise_process_frame(self._state, self._ptr, self._ptr))
            den = self._buf.astype(np.float64) / 32768.0
            # RNNoise отдаёт звук с задержкой в 2 кадра — выравниваем сухой сигнал
            self._dry.append(raw.copy())
            dry = self._dry.popleft()
            if self.enabled:
                s = self.strength
                clean = den * s + dry * (1.0 - s) if s < 1.0 else den
            else:
                clean = dry
        else:
            # запасной вариант без нейросети: детектор по громкости
            clean = raw
            lvl_raw = _db(raw)
            if lvl_raw < self._noise_floor:
                self._noise_floor = 0.8 * self._noise_floor + 0.2 * lvl_raw
            else:
                self._noise_floor += 0.02
            vad = float(np.clip((lvl_raw - self._noise_floor - 6.0) / 10.0, 0.0, 1.0))
        self.vad = vad
        lvl = _db(clean)

        if self._calib_left > 0:
            self._calib_step(vad, lvl)

        speech = vad > 0.5
        # фразы: после 0.2 с тишины начинается новая фраза
        if speech:
            if self._sil >= PAUSE_FRAMES:
                self._utt += 1
            self._sil = 0
        else:
            self._sil += 1
        if self._enroll is not None and speech:
            self._enroll.append(clean.astype(np.float32))

        # решение нейросети «вы / не вы» — только для текущей фразы
        spk = None
        if self.speaker is not None and self.spk_enabled and self.focus:
            self.speaker.feed(clean.astype(np.float32), speech, self._utt)
            label, utt = self.speaker.decision
            if utt == self._utt:
                spk = label
        self.spk_label = spk

        # 2) фильтр «только мой голос»
        if self.focus:
            margin = 20.0 - 14.0 * self.strictness          # 20 дБ (мягко) .. 6 дБ (строго)
            thr = self.my_level - margin
            # «режим разговора»: пока вы недавно говорили, ваши тихие слова проходят легче
            self._since_me += 1
            thr_open = thr - TALK_BONUS if self._since_me < TALK_FRAMES else thr
            thr_keep = thr - 8.0
            if spk == "me":
                # нейросеть узнала вас — пропускаем даже тихие слова
                thr_open -= SPK_BONUS
                thr_keep -= SPK_BONUS
            loud = speech and lvl > thr_open
            self._run = self._run + 1 if loud else 0
            # закрытый фильтр открывается только после 2 громких кадров подряд —
            # одиночные всплески чужой речи не проходят
            mine = loud and (self._open or self._run >= 2)
            keep = self._open and vad > 0.2 and lvl > thr_keep
            if spk == "other":
                # нейросеть уверена, что это не вы — глушим, как бы громко ни было
                mine = keep = False
                self._hold = 0

            # подстройка под вашу громкость: быстро вверх, очень медленно вниз
            if mine and self._calib_left == 0:
                if lvl > self.my_level:
                    self.my_level += 0.05 * (lvl - self.my_level)
                else:
                    self.my_level = max(self.level_floor, self.my_level - 0.003)

            if mine:
                if not self._open:
                    self._confident = 0
                self._open = True
                self._confident += 1
                # долгое удержание между словами — только после 80 мс уверенной речи
                self._hold = HOLD_FRAMES if self._confident >= 8 else 15
                if self._confident >= 8 and lvl > thr:
                    self._since_me = 0
            elif keep:
                self._hold = max(self._hold, 15)
            else:
                self._hold -= 1
                if self._hold <= 0:
                    self._open = False
            target = 1.0 if self._open else 0.0
            if self._open:
                self.state_label = "me"
            elif spk == "other" and speech:
                self.state_label = "other"
            elif speech and lvl > -65.0:
                self.state_label = "other"
            else:
                self.state_label = "silence"
        else:
            target = 1.0
            self.state_label = "me" if vad > 0.5 else "silence"

        # плавная огибающая: открытие за 1 кадр (до слова благодаря заглядыванию),
        # закрытие ~150 мс
        if target >= self._gain:
            new = target
        else:
            new = self._gain * (0.5 if spk == "other" else 0.72)
            if new < 1e-3:
                new = 0.0
        ramp = np.linspace(self._gain, new, FRAME, endpoint=False)
        self._gain = new

        # 3) применяем решение к звуку, задержанному на lookahead кадров
        self._delay.append(clean)
        out = self._delay.popleft()
        return out * ramp

    def process(self, x):
        """Любое число сэмплов на входе -> столько же на выходе (с постоянной задержкой)."""
        n = len(x)
        self._in = np.concatenate([self._in, x])
        frames = len(self._in) // FRAME
        if frames:
            outs = [self._frame(self._in[i * FRAME:(i + 1) * FRAME]) for i in range(frames)]
            self._in = self._in[frames * FRAME:]
            self._out = np.concatenate([self._out] + outs)
        y = self._out[:n]
        self._out = self._out[n:]
        return y
