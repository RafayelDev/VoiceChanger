"""
Звуковой движок войсченджера.

Обработка идёт блоками по `hop` сэмплов:
  шумовой гейт -> спектральное ядро (высота / форманты / робот / шёпот)
  -> кольцевая модуляция -> дисторшн -> биткрашер -> фильтры
  -> тремоло -> шум -> эхо -> реверберация -> громкость -> лимитер
"""
import numpy as np
from scipy.signal import butter, sosfilt, sosfilt_zi, lfilter

from noise_suppressor import VoiceIsolator

TWO_PI = 2.0 * np.pi

DEFAULT_PARAMS = {
    # Голос
    "pitch": 0.0,            # полутоны, высота голоса
    "formant": 0.0,          # полутоны, тембр (размер "горла")
    "mode": "normal",        # normal | robot | whisper
    "robot_f0": 110.0,       # Гц, высота голоса робота
    "vibrato_rate": 5.0,     # Гц
    "vibrato_depth": 0.0,    # полутоны
    # Эффекты
    "ring_freq": 80.0,       # Гц
    "ring_mix": 0.0,         # 0..1
    "distortion": 0.0,       # 0..1
    "bits": 16,              # 16 = выкл
    "downsample": 1,         # 1 = выкл
    "lowcut": 0.0,           # Гц, 0 = выкл
    "highcut": 16000.0,      # Гц, >= 16000 = выкл
    "tremolo_rate": 5.0,     # Гц
    "tremolo_depth": 0.0,    # 0..1
    "noise": 0.0,            # 0..1
    # Пространство
    "echo_delay": 300.0,     # мс
    "echo_feedback": 0.3,    # 0..0.9
    "echo_mix": 0.0,         # 0..1
    "reverb_size": 0.5,      # 0..1
    "reverb_damp": 0.5,      # 0..1
    "reverb_mix": 0.0,       # 0..1
    # Общее
    "input_gain": 0.0,       # дБ
    "output_gain": 0.0,      # дБ
    "gate": -55.0,           # дБ, -80 = выкл
}


def db_to_lin(db):
    return 10.0 ** (db / 20.0)


def rms_db(x):
    return 20.0 * np.log10(np.sqrt(np.mean(x * x)) + 1e-9)


# ----------------------------------------------------------------------------
# Спектральное ядро (фазовый вокодер + огибающая через кепстр)
# ----------------------------------------------------------------------------
class SpectralVoice:
    def __init__(self, sr, n_fft=2048, hop=256):
        self.sr = sr
        self.N = n_fft
        self.hop = hop
        self.nb = n_fft // 2 + 1
        self.k = np.arange(self.nb, dtype=np.float64)
        self.win = np.hanning(n_fft + 1)[:n_fft]
        self.scale = hop / np.sum(self.win ** 2)
        self.expct = TWO_PI * hop / n_fft
        self.osamp = n_fft / hop
        # граница кепстрального фильтра: ~1.2 мс (меньше периода любого голоса)
        self.lifter = max(8, min(int(sr * 0.0012), n_fft // 4))
        self.inbuf = np.zeros(n_fft)
        self.outacc = np.zeros(n_fft)
        self.last_phase = np.zeros(self.nb)
        self.sum_phase = np.zeros(self.nb)
        self.carrier_buf = np.zeros(n_fft)
        self.carrier_phase = 0.0
        self.lfo_phase = 0.0
        self.gain_smooth = 1.0
        self.rng = np.random.default_rng()

    def envelope(self, mag):
        cep = np.fft.irfft(np.log(mag + 1e-9), self.N)
        L = self.lifter
        cep[L:self.N - L + 1] = 0.0
        return np.exp(np.fft.rfft(cep).real)

    def _carrier(self, f0):
        """Импульсная последовательность без алиасинга (ядро Дирихле)."""
        f0 = float(np.clip(f0, 30.0, 1000.0))
        H = max(1, int((self.sr * 0.5 - 1.0) / f0))
        step = TWO_PI * f0 / self.sr
        th = np.mod(self.carrier_phase + step * np.arange(1, self.hop + 1), TWO_PI)
        self.carrier_phase = th[-1]
        den = 2.0 * np.sin(th * 0.5)
        small = np.abs(den) < 1e-6
        s = np.where(small, float(H),
                     np.sin((H + 0.5) * th) / np.where(small, 1.0, den) - 0.5)
        s /= H
        self.carrier_buf[:-self.hop] = self.carrier_buf[self.hop:]
        self.carrier_buf[-self.hop:] = s
        return np.fft.rfft(self.carrier_buf * self.win)

    def process(self, x, p):
        hop, N = self.hop, self.N
        self.inbuf[:-hop] = self.inbuf[hop:]
        self.inbuf[-hop:] = x

        # вибрато
        vib = 0.0
        if p["vibrato_depth"] > 0.0:
            vib = p["vibrato_depth"] * np.sin(self.lfo_phase)
            self.lfo_phase = (self.lfo_phase + TWO_PI * p["vibrato_rate"] * hop / self.sr) % TWO_PI
        semis = p["pitch"] + vib
        mode = p["mode"]

        if mode == "normal" and abs(semis) < 1e-3 and abs(p["formant"]) < 1e-3:
            # Без изменений: точная реконструкция без "фазовости"
            self.outacc += self.inbuf * self.win * self.win * self.scale
        else:
            shift = 2.0 ** (semis / 12.0)
            fshift = 2.0 ** (p["formant"] / 12.0)
            X = np.fft.rfft(self.inbuf * self.win)
            mag = np.abs(X)
            env = self.envelope(mag)
            if abs(fshift - 1.0) > 1e-4:
                env_new = np.interp(self.k / fshift, self.k, env, right=env[-1] * 0.1)
            else:
                env_new = env

            if mode == "robot":
                C = self._carrier(p["robot_f0"] * shift)
                Y = C * env_new
            elif mode == "whisper":
                ph = self.rng.uniform(-np.pi, np.pi, self.nb)
                Y = env_new * np.exp(1j * ph)
            else:
                ph = np.angle(X)
                dphi = ph - self.last_phase
                self.last_phase = ph
                dphi -= self.k * self.expct
                dphi = np.mod(dphi + np.pi, TWO_PI) - np.pi
                true_bin = self.k + dphi * self.osamp / TWO_PI

                exc = mag / env
                idx = np.round(self.k * shift).astype(np.int64)
                ok = idx < self.nb
                new_exc = np.zeros(self.nb)
                np.add.at(new_exc, idx[ok], exc[ok])
                new_freq = np.zeros(self.nb)
                new_freq[idx[ok]] = true_bin[ok] * shift
                self.sum_phase = np.mod(self.sum_phase + new_freq * self.expct, TWO_PI)
                Y = new_exc * env_new * np.exp(1j * self.sum_phase)

            # выравнивание громкости с исходным кадром
            e_in = np.sum(mag * mag)
            e_out = np.sum(np.abs(Y) ** 2)
            g = np.sqrt(e_in / (e_out + 1e-12)) if e_out > 1e-12 else 0.0
            g = float(np.clip(g, 0.0, 50.0))
            self.gain_smooth = 0.6 * self.gain_smooth + 0.4 * g
            y = np.fft.irfft(Y * self.gain_smooth, N) * self.win * self.scale
            self.outacc += y

        out = self.outacc[:hop].copy()
        self.outacc[:-hop] = self.outacc[hop:]
        self.outacc[-hop:] = 0.0
        return out


# ----------------------------------------------------------------------------
# Линии задержки (обработка кусками <= задержки, поэтому без циклов по сэмплам)
# ----------------------------------------------------------------------------
class DelayLine:
    def __init__(self, max_delay):
        self.size = int(max_delay) + 8192
        self.buf = np.zeros(self.size)
        self.w = 0

    def read(self, delay, n):
        idx = (self.w - delay + np.arange(n)) % self.size
        return self.buf[idx]

    def write(self, x):
        idx = (self.w + np.arange(len(x))) % self.size
        self.buf[idx] = x
        self.w = (self.w + len(x)) % self.size

    def clear(self):
        self.buf[:] = 0.0


class Comb:
    def __init__(self, delay):
        self.delay = int(delay)
        self.line = DelayLine(self.delay)
        self.zi = np.zeros(1)

    def process(self, x, feedback, damp):
        out = np.empty_like(x)
        pos, n = 0, len(x)
        while pos < n:
            m = min(self.delay, n - pos)
            o = self.line.read(self.delay, m)
            lp, self.zi = lfilter([1.0 - damp], [1.0, -damp], o, zi=self.zi)
            self.line.write(x[pos:pos + m] + feedback * lp)
            out[pos:pos + m] = o
            pos += m
        return out


class Allpass:
    def __init__(self, delay, feedback=0.5):
        self.delay = int(delay)
        self.fb = feedback
        self.line = DelayLine(self.delay)

    def process(self, x):
        out = np.empty_like(x)
        pos, n = 0, len(x)
        while pos < n:
            m = min(self.delay, n - pos)
            o = self.line.read(self.delay, m)
            seg = x[pos:pos + m]
            out[pos:pos + m] = o - seg
            self.line.write(seg + self.fb * o)
            pos += m
        return out


class Reverb:
    """Моно-реверберация в стиле Freeverb."""
    COMBS = (1116, 1188, 1277, 1356, 1422, 1491, 1557, 1617)
    ALLPASSES = (556, 441, 341, 225)

    def __init__(self, sr):
        r = sr / 44100.0
        self.combs = [Comb(d * r) for d in self.COMBS]
        self.allpasses = [Allpass(d * r) for d in self.ALLPASSES]

    def process(self, x, size, damp):
        fb = 0.7 + 0.28 * size
        dm = 0.4 * damp
        inp = x * 0.015
        acc = np.zeros_like(x)
        for c in self.combs:
            acc += c.process(inp, fb, dm)
        for a in self.allpasses:
            acc = a.process(acc)
        return acc * 3.0


class Echo:
    def __init__(self, sr, max_ms=2000):
        self.sr = sr
        self.line = DelayLine(sr * max_ms / 1000.0)
        self.max = int(sr * max_ms / 1000.0)

    def process(self, x, delay_ms, feedback, mix):
        d = int(np.clip(delay_ms * self.sr / 1000.0, 16, self.max))
        out = np.empty_like(x)
        pos, n = 0, len(x)
        while pos < n:
            m = min(d, n - pos)
            o = self.line.read(d, m)
            seg = x[pos:pos + m]
            self.line.write(seg + feedback * o)
            out[pos:pos + m] = seg + mix * o
            pos += m
        return out


# ----------------------------------------------------------------------------
# Основной движок
# ----------------------------------------------------------------------------
QUALITY = {
    "low_latency": (1024, 256),   # ~21 мс окно
    "balanced": (2048, 256),      # ~43 мс окно, лучше звук
}


class VoiceEngine:
    def __init__(self, sr=48000, quality="balanced"):
        self.sr = sr
        n_fft, hop = QUALITY.get(quality, QUALITY["balanced"])
        self.hop = hop
        self.params = dict(DEFAULT_PARAMS)
        self.bypass = False
        self.mute = False
        self.core = SpectralVoice(sr, n_fft, hop)
        self.reverb = Reverb(sr)
        self.echo = Echo(sr)
        self.pending = np.zeros(0)
        self.ring_phase = 0.0
        self.trem_phase = 0.0
        self.crush_count = 0
        self.crush_held = 0.0
        self.gate_gain = 0.0
        self.gate_hold = 0
        self.lim_gain = 1.0
        self.noise_env = 0.0
        self.rng = np.random.default_rng()
        self._hp = (None, None, None)   # (cutoff, sos, zi)
        self._lp = (None, None, None)
        self.in_level = -90.0
        self.out_level = -90.0
        # шумоподавление + фильтр «только мой голос» (стоит первым в цепочке)
        self.iso = VoiceIsolator(sr, lookahead=2 if quality == "low_latency" else 4)
        # задержка: окно минус шаг + шумоподавление
        self.latency_samples = n_fft - hop + self.iso.latency_samples

    def set_params(self, params):
        p = dict(DEFAULT_PARAMS)
        p.update(params)
        self.params = p  # атомарная замена ссылки — безопасно для аудиопотока

    # -- фильтры --
    def _filter(self, x, which, cutoff):
        state = self._hp if which == "hp" else self._lp
        if state[0] != cutoff:
            btype = "highpass" if which == "hp" else "lowpass"
            sos = butter(2, cutoff, btype=btype, fs=self.sr, output="sos")
            zi = sosfilt_zi(sos) * 0.0
            state = (cutoff, sos, zi)
        y, zi = sosfilt(state[1], x, zi=state[2])
        state = (state[0], state[1], zi)
        if which == "hp":
            self._hp = state
        else:
            self._lp = state
        return y

    def _gate(self, x, thr_db):
        n = len(x)
        if thr_db <= -79.0:
            target = 1.0
        else:
            if rms_db(x) > thr_db:
                self.gate_hold = int(0.25 * self.sr)
                target = 1.0
            else:
                self.gate_hold = max(0, self.gate_hold - n)
                target = 1.0 if self.gate_hold > 0 else 0.0
        coef = 0.5 if target > self.gate_gain else 0.15
        new = self.gate_gain + (target - self.gate_gain) * coef
        ramp = np.linspace(self.gate_gain, new, n, endpoint=False)
        self.gate_gain = new
        return x * ramp

    def _block(self, x):
        p = self.params
        n = len(x)
        x = x * db_to_lin(p["input_gain"])
        self.in_level = rms_db(x)
        # работает всегда (и при выключенном эффекте), задержка постоянная
        x = self.iso.process(x)

        if self.bypass:
            y = x
        else:
            # простой гейт нужен, только если шумоподавление выключено
            y = x if self.iso.active else self._gate(x, p["gate"])
            y = self.core.process(y, p)

            if p["ring_mix"] > 0.0:
                step = TWO_PI * p["ring_freq"] / self.sr
                ph = self.ring_phase + step * np.arange(n)
                self.ring_phase = (ph[-1] + step) % TWO_PI
                y = y * (1.0 - p["ring_mix"]) + y * np.sin(ph) * p["ring_mix"]

            if p["distortion"] > 0.0:
                g = 1.0 + 40.0 * p["distortion"]
                y = np.tanh(g * y) / np.sqrt(g)

            bits = int(p["bits"])
            if bits < 16:
                q = 2.0 ** (bits - 1)
                y = np.round(y * q) / q
            ds = int(p["downsample"])
            if ds > 1:
                pos = (self.crush_count + np.arange(n)) % ds
                ar = np.arange(n)
                last = np.maximum.accumulate(np.where(pos == 0, ar, -1))
                y = np.where(last >= 0, y[np.maximum(last, 0)], self.crush_held)
                self.crush_held = y[-1]
                self.crush_count = (self.crush_count + n) % ds

            if p["lowcut"] >= 20.0:
                y = self._filter(y, "hp", float(p["lowcut"]))
            if p["highcut"] < 16000.0:
                y = self._filter(y, "lp", float(min(p["highcut"], self.sr * 0.45)))

            if p["tremolo_depth"] > 0.0:
                step = TWO_PI * p["tremolo_rate"] / self.sr
                ph = self.trem_phase + step * np.arange(n)
                self.trem_phase = (ph[-1] + step) % TWO_PI
                y = y * (1.0 - p["tremolo_depth"] * (0.5 + 0.5 * np.sin(ph)))

            if p["noise"] > 0.0:
                lvl = np.sqrt(np.mean(y * y))
                self.noise_env = 0.8 * self.noise_env + 0.2 * lvl
                y = y + self.rng.standard_normal(n) * self.noise_env * p["noise"] * 1.5

            if p["echo_mix"] > 0.0:
                y = self.echo.process(y, p["echo_delay"], p["echo_feedback"], p["echo_mix"])

            if p["reverb_mix"] > 0.0:
                wet = self.reverb.process(y, p["reverb_size"], p["reverb_damp"])
                m = p["reverb_mix"]
                y = y * (1.0 - 0.5 * m) + wet * m

            y = y * db_to_lin(p["output_gain"])

        if self.mute:
            y = np.zeros(n)

        # лимитер
        peak = float(np.max(np.abs(y))) if n else 0.0
        target = min(1.0, 0.95 / peak) if peak > 1e-9 else 1.0
        new = target if target < self.lim_gain else self.lim_gain + (target - self.lim_gain) * 0.05
        y = y * np.minimum(np.linspace(self.lim_gain, new, n, endpoint=False), target)
        self.lim_gain = new
        y = np.clip(y, -1.0, 1.0)
        self.out_level = rms_db(y)
        return y

    def process(self, x):
        """Принимает любое число сэмплов, возвращает обработанные (кратно hop)."""
        if len(self.pending):
            x = np.concatenate([self.pending, x])
        nblocks = len(x) // self.hop
        if nblocks == 0:
            self.pending = x
            return np.zeros(0, dtype=np.float32)
        out = np.empty(nblocks * self.hop)
        for i in range(nblocks):
            s = i * self.hop
            out[s:s + self.hop] = self._block(x[s:s + self.hop].astype(np.float64))
        self.pending = x[nblocks * self.hop:]
        return out.astype(np.float32)
