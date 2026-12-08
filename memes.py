"""
Мемные звуки: встроенные (синтезируются программой — свои, без чужих записей)
и ваши собственные файлы (mp3, wav, ogg, flac).

Мем подмешивается прямо в виртуальный микрофон, поэтому собеседники слышат его,
даже когда ваш микрофон выключен.
"""
import os
import re
import shutil
import threading

import numpy as np
from scipy.signal import butter, sosfilt, resample_poly

import paths

SR = 48000
SOUNDS_DIR = paths.data("sounds")
MAX_SECONDS = 60
AUDIO_EXT = (".mp3", ".wav", ".ogg", ".flac", ".opus")
# эти форматы (Telegram, видео) при добавлении перекодируются в .ogg через PyAV
CONVERT_EXT = (".m4a", ".aac", ".mp4", ".webm", ".wma", ".mkv", ".mov")
RNG = np.random.default_rng(7)


# ----------------------------------------------------------------- синтез
def _t(sec):
    return np.arange(int(sec * SR)) / SR


def _env(n, a=0.005, r=0.05):
    """Огибающая: короткое нарастание и спад, чтобы не было щелчков."""
    e = np.ones(n)
    na, nr = max(1, int(a * SR)), max(1, int(r * SR))
    e[:na] = np.linspace(0, 1, na)
    e[-nr:] *= np.linspace(1, 0, nr)
    return e


def _saw(freq, sec):
    ph = np.cumsum(np.full(int(sec * SR), freq) if np.isscalar(freq) else freq) / SR
    return 2 * (ph % 1) - 1


def _lp(x, fc, order=2):
    return sosfilt(butter(order, fc, "low", fs=SR, output="sos"), x)


def _hp(x, fc, order=2):
    return sosfilt(butter(order, fc, "high", fs=SR, output="sos"), x)


def _bp(x, lo, hi, order=2):
    return sosfilt(butter(order, [lo, hi], "band", fs=SR, output="sos"), x)


def _note(name):
    """Нота -> частота: 'A4' = 440 Гц."""
    names = {"C": -9, "C#": -8, "D": -7, "D#": -6, "E": -5, "F": -4, "F#": -3, "G": -2,
             "G#": -1, "A": 0, "A#": 1, "B": 2}
    m = re.match(r"([A-G]#?)(\d)", name)
    return 440.0 * 2 ** ((names[m.group(1)] + 12 * (int(m.group(2)) - 4)) / 12)


def _reverb(x, size=0.3, mix=0.25):
    """Простая реверберация: несколько затухающих повторов."""
    y = x.copy()
    for d, g in ((0.029, 0.5), (0.037, 0.45), (0.041, 0.4), (0.053, 0.35)):
        k = int(d * SR * (1 + size))
        z = np.zeros(len(x) + k * 8)
        z[:len(x)] += x
        for i in range(1, 8):
            z[i * k:i * k + len(x)] += x * g ** i
        y = y + mix * z[:len(x)] / 4
    return y


def _brass(freq, sec, vib=0.0):
    t = _t(sec)
    f = freq * (1 + vib * np.sin(2 * np.pi * 5.5 * t))
    x = _saw(f, sec) + 0.5 * _saw(f * 1.003, sec)
    return _lp(x, 1800) * _env(len(t), 0.02, 0.06)


def airhorn():
    out = []
    for dur in (0.18, 0.18, 0.9):
        f = np.array([480.0, 606.0, 718.0])
        x = sum(_saw(fr, dur) for fr in f)
        x = np.tanh(_lp(x, 3500) * 2.5) * _env(int(dur * SR), 0.01, 0.04)
        out += [x, np.zeros(int(0.06 * SR))]
    return _reverb(np.concatenate(out), 0.2, 0.15)


def boom():
    t = _t(1.6)
    f = 40 + 110 * np.exp(-t * 9)
    x = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 2.3)
    x = np.tanh(x * 3) + 0.3 * _lp(RNG.standard_normal(len(t)), 200) * np.exp(-t * 12)
    return _reverb(x, 0.6, 0.3)


def sad_trombone():
    notes = [("D4", 0.38), ("C#4", 0.38), ("C4", 0.38), ("B3", 1.3)]
    parts = [_brass(_note(n), d, vib=0.03 if i == 3 else 0.0) for i, (n, d) in enumerate(notes)]
    return _reverb(np.concatenate(parts), 0.3, 0.2)


def _tom(freq, sec=0.35):
    t = _t(sec)
    f = freq * (1 + 0.6 * np.exp(-t * 30))
    return np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 11)


def _cymbal(sec=1.6, decay=3.0):
    t = _t(sec)
    return _hp(RNG.standard_normal(len(t)), 6000) * np.exp(-t * decay) * 0.6


def rimshot():
    gap = np.zeros(int(0.12 * SR))
    x = np.concatenate([_tom(180), gap, _tom(140), np.zeros(int(0.05 * SR))])
    hit = _tom(110, 0.5) * 0.8
    c = _cymbal()
    c[:len(hit)] += hit
    return np.concatenate([x, c])


def wrong_buzzer():
    t = _t(0.9)
    x = np.sign(np.sin(2 * np.pi * 110 * t)) + np.sign(np.sin(2 * np.pi * 116.5 * t))
    return _lp(x, 2500) * _env(len(t), 0.01, 0.08) * 0.5


def _bell(freq, sec=1.0):
    t = _t(sec)
    x = sum(a * np.sin(2 * np.pi * freq * k * t) * np.exp(-t * (3 + 2 * k))
            for k, a in ((1, 1.0), (2.76, 0.4), (5.4, 0.2)))
    return x * _env(len(t), 0.002, 0.05)


def correct_ding():
    a, b = _bell(1046.5, 0.35), _bell(1568.0, 1.0)
    return np.concatenate([a, b])


def tada():
    seq = [("C5", 0.11), ("E5", 0.11), ("G5", 0.11), ("C6", 0.7)]
    parts = [_brass(_note(n), d, vib=0.02 if i == 3 else 0) for i, (n, d) in enumerate(seq)]
    x = np.concatenate(parts)
    c = _cymbal(len(x) / SR, 2.0) * 0.4
    return _reverb(x + np.concatenate([np.zeros(len(x) - len(c)), c]), 0.4, 0.25)


def crickets():
    out = np.zeros(int(3.2 * SR))
    for start in np.arange(0.2, 3.0, 0.55):
        for k in range(3):
            t = _t(0.035)
            chirp = np.sin(2 * np.pi * 4700 * t) * np.sin(np.pi * t / 0.035) ** 2
            i = int((start + k * 0.05 + RNG.uniform(0, 0.02)) * SR)
            out[i:i + len(chirp)] += chirp * 0.5
    return _reverb(out, 0.8, 0.4)


def bonk():
    t = _t(0.5)
    f = 420 * np.exp(-t * 6) + 180
    x = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 14)
    x += _bp(RNG.standard_normal(len(t)), 300, 1800) * np.exp(-t * 60) * 0.8
    return np.tanh(x * 2)


def boing():
    t = _t(1.2)
    f = 180 + 120 * t + 90 * np.sin(2 * np.pi * 14 * t) * np.exp(-t * 2.5)
    return np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 2.2) * _env(len(t), 0.003, 0.1)


def siren():
    t = _t(2.6)
    f = np.where((t * 1.6) % 1 < 0.5, 960.0, 770.0)
    f = _lp(f, 30)
    x = _saw(f, 2.6)
    return _lp(x, 3000) * 0.5 * _env(len(t), 0.03, 0.2)


def dramatic():
    def chord(notes, sec, trem=0.0):
        t = _t(sec)
        x = sum(_saw(_note(n), sec) for n in notes) / len(notes)
        x = _lp(x, 1400) * _env(len(t), 0.01, 0.3)
        return x * (1 - trem * (0.5 + 0.5 * np.sin(2 * np.pi * 7 * t)))
    gap = np.zeros(int(0.08 * SR))
    x = np.concatenate([chord(["D3", "F3", "A3"], 0.35), gap, chord(["D3", "F3", "A3"], 0.35),
                        gap, chord(["C#3", "F3", "A#3"], 1.8, trem=0.35)])
    return _reverb(x, 0.6, 0.3)


def slide_whistle():
    t = _t(1.4)
    f = np.where(t < 0.6, 500 + 1500 * (t / 0.6) ** 1.3, 2000 - 1500 * ((t - 0.6) / 0.8) ** 0.8)
    x = np.sin(2 * np.pi * np.cumsum(f) / SR) * (1 + 0.1 * np.sin(2 * np.pi * 6 * t))
    return x * _env(len(t), 0.03, 0.08) * 0.6


def metal_pipe():
    def clang(sec, amp):
        t = _t(sec)
        parts = [(523, 1.0), (1410, 0.7), (2280, 0.55), (3120, 0.4), (4870, 0.3), (6650, 0.2)]
        x = sum(a * np.sin(2 * np.pi * f * t + RNG.uniform(0, 6)) * np.exp(-t * (1.5 + f / 2500))
                for f, a in parts)
        x += _hp(RNG.standard_normal(len(t)), 2000) * np.exp(-t * 40) * 0.8
        return x * amp
    a = clang(1.8, 1.0)
    b = clang(1.2, 0.5)
    i = int(0.22 * SR)
    a[i:i + len(b)] += b[:len(a) - i]
    return _reverb(a, 0.7, 0.35)


def record_scratch():
    t = _t(0.55)
    rate = 1 + 2.5 * np.sin(2 * np.pi * 3.5 * t) ** 2
    src = _bp(RNG.standard_normal(len(t) * 4), 300, 4000)
    pos = np.clip(np.cumsum(rate * 2).astype(int), 0, len(src) - 1)
    return src[pos] * _env(len(t), 0.005, 0.05) * np.sin(np.pi * t / t[-1]) * 0.8


def fart():
    t = _t(0.8)
    f = 85 + 25 * np.sin(2 * np.pi * 3 * t) + 15 * RNG.standard_normal(len(t)).cumsum() / 400
    x = np.sign(np.sin(2 * np.pi * np.cumsum(f) / SR)) * (0.6 + 0.4 * RNG.random(len(t)))
    return _lp(x, 700) * _env(len(t), 0.02, 0.15)


def applause():
    out = np.zeros(int(3.0 * SR))
    for _ in range(420):
        i = int(RNG.uniform(0, 2.6) * SR)
        n = int(0.012 * SR)
        clap = _bp(RNG.standard_normal(n), 800, 5000) * np.exp(-np.arange(n) / (0.003 * SR))
        out[i:i + n] += clap * RNG.uniform(0.3, 1.0)
    return _reverb(out * _env(len(out), 0.3, 0.6), 0.5, 0.3)


# название, значок, генератор
BUILTIN = [
    ("Воздушный горн", "📯", airhorn),
    ("Бум", "💥", boom),
    ("Грустный тромбон", "🎺", sad_trombone),
    ("Ба-дум-тсс", "🥁", rimshot),
    ("Неправильно", "❌", wrong_buzzer),
    ("Правильно", "✅", correct_ding),
    ("Та-да!", "🎉", tada),
    ("Сверчки", "🦗", crickets),
    ("Бонк", "🔨", bonk),
    ("Боинг", "🌀", boing),
    ("Сирена", "🚨", siren),
    ("Драма", "😱", dramatic),
    ("Свисток", "🪈", slide_whistle),
    ("Железная труба", "🔩", metal_pipe),
    ("Скретч", "💿", record_scratch),
    ("Пук", "💨", fart),
    ("Аплодисменты", "👏", applause),
]


def normalize(x, target_db=-16.0, peak=0.9):
    """Одинаковая громкость у всех мемов."""
    x = np.asarray(x, dtype=np.float64)
    loud = x[np.abs(x) > 1e-4]
    if len(loud) == 0:
        return x.astype(np.float32)
    rms = np.sqrt(np.mean(loud ** 2))
    x = x * (10 ** (target_db / 20) / rms)
    p = np.max(np.abs(x))
    if p > peak:
        x = x * (peak / p)
    return x.astype(np.float32)


def decode_av(path):
    """m4a, aac, mp4 и др. -> моно 48 кГц (через PyAV, если он установлен)."""
    try:
        import av
    except ImportError:
        raise ValueError("этот формат здесь не поддерживается — сохраните звук как mp3 или wav")
    chunks = []
    with av.open(path) as c:
        if not c.streams.audio:
            raise ValueError("в файле нет звука")
        res = av.AudioResampler(format="flt", layout="mono", rate=SR)
        for frame in c.decode(c.streams.audio[0]):
            for f in res.resample(frame):
                chunks.append(f.to_ndarray().reshape(-1))
            if sum(len(x) for x in chunks) > MAX_SECONDS * SR:
                break
        for f in res.resample(None):
            chunks.append(f.to_ndarray().reshape(-1))
    if not chunks:
        raise ValueError("не удалось прочитать звук")
    return np.concatenate(chunks)[:MAX_SECONDS * SR].astype(np.float32)


def load_file(path):
    """Звук из файла -> моно 48 кГц, не длиннее MAX_SECONDS."""
    import soundfile as sf
    data, sr = sf.read(path, dtype="float32", always_2d=True, frames=-1)
    x = data.mean(axis=1)
    x = x[:int(MAX_SECONDS * sr)]
    if sr != SR:
        g = np.gcd(int(sr), SR)
        x = resample_poly(x, SR // g, int(sr) // g)
    return normalize(x)


# ----------------------------------------------------------------- проигрывание
class SoundPlayer:
    """Микшер: несколько мемов одновременно, read() вызывается из звукового потока."""

    def __init__(self):
        self.voices = []                  # [массив, позиция]
        self.lock = threading.Lock()
        self.volume = 1.0

    def play(self, sound):
        with self.lock:
            if len(self.voices) >= 6:     # не больше 6 одновременно
                self.voices.pop(0)
            self.voices.append([sound, 0])

    def stop(self):
        with self.lock:
            self.voices = []

    @property
    def playing(self):
        return bool(self.voices)

    def read(self, n):
        with self.lock:
            if not self.voices:
                return None
            out = np.zeros(n, dtype=np.float32)
            alive = []
            for v in self.voices:
                s, pos = v
                k = min(n, len(s) - pos)
                out[:k] += s[pos:pos + k]
                v[1] = pos + k
                if v[1] < len(s):
                    alive.append(v)
            self.voices = alive
        return out * self.volume


# ----------------------------------------------------------------- набор мемов
class MemeBoard:
    def __init__(self):
        os.makedirs(SOUNDS_DIR, exist_ok=True)
        self.builtin = {}                 # название -> звук (синтезируются при первом нажатии)
        self.user = {}                    # название -> путь к файлу
        self.cache = {}
        self.refresh()

    def refresh(self):
        self.user = {}
        for f in sorted(os.listdir(SOUNDS_DIR), key=str.lower):
            if f.lower().endswith(AUDIO_EXT):
                self.user[os.path.splitext(f)[0]] = os.path.join(SOUNDS_DIR, f)

    def items(self):
        """[(название, значок, свой?)] в порядке кнопок."""
        res = [(n, e, False) for n, e, _ in BUILTIN]
        res += [(n, "🎵", True) for n in self.user]
        return res

    def sound(self, name):
        if name in self.cache:
            return self.cache[name]
        gen = next((g for n, _, g in BUILTIN if n == name), None)
        if gen is not None:
            s = normalize(gen())
        elif name in self.user:
            s = load_file(self.user[name])
        else:
            return None
        self.cache[name] = s
        return s

    def add(self, path):
        """Копирует ваш файл в папку мемов. Возвращает название."""
        low = path.lower()
        if not low.endswith(AUDIO_EXT + CONVERT_EXT):
            raise ValueError("поддерживаются mp3, wav, ogg, flac, opus, m4a, aac, mp4")
        convert = low.endswith(CONVERT_EXT)
        x = decode_av(path) if convert else None
        if not convert:
            load_file(path)               # проверяем, что файл читается
        base = os.path.splitext(os.path.basename(path))[0].strip() or "Звук"
        base = re.sub(r'[\\/:*?"<>|]', "_", base)[:40]
        name, i = base, 2
        while name in self.user or any(name == n for n, _, _ in BUILTIN):
            name, i = f"{base} {i}", i + 1
        if convert:
            import soundfile as sf
            # пишем кусками по 1 с: libsndfile падает, если отдать ogg весь звук разом
            with sf.SoundFile(os.path.join(SOUNDS_DIR, name + ".ogg"), "w", SR, 1,
                              format="OGG", subtype="VORBIS") as f:
                for i in range(0, len(x), SR):
                    f.write(x[i:i + SR])
        else:
            shutil.copyfile(path, os.path.join(SOUNDS_DIR, name + os.path.splitext(path)[1].lower()))
        self.refresh()
        return name

    def remove(self, name):
        p = self.user.get(name)
        if p and os.path.exists(p):
            os.remove(p)
        self.cache.pop(name, None)
        self.refresh()

    def rename(self, name, new):
        new = re.sub(r'[\\/:*?"<>|]', "_", new.strip())[:40]
        p = self.user.get(name)
        if not p or not new or new in self.user or any(new == n for n, _, _ in BUILTIN):
            return False
        os.rename(p, os.path.join(SOUNDS_DIR, new + os.path.splitext(p)[1]))
        self.cache[new] = self.cache.pop(name, None)
        if self.cache[new] is None:
            del self.cache[new]
        self.refresh()
        return True
