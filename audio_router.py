"""Захват микрофона, обработка и вывод в виртуальный кабель / наушники."""
import threading
import numpy as np
import sounddevice as sd

from memes import SoundPlayer
from voice_engine import VoiceEngine

VIRTUAL_KEYWORDS = ("cable input", "voicemeeter input", "voicemeeter aux input",
                    "vb-audio", "virtual")


class Fifo:
    """Потокобезопасный буфер с подкачкой (jitter buffer) и защитой от дрейфа часов."""

    def __init__(self, prefill, max_fill):
        self.prefill = prefill
        self.max_fill = max_fill
        self.buf = np.zeros(0, dtype=np.float32)
        self.lock = threading.Lock()
        self.buffering = True

    def push(self, x):
        with self.lock:
            self.buf = np.concatenate([self.buf, x])
            if len(self.buf) > self.max_fill:
                # устройство вывода отстаёт — выкидываем лишнее, держим задержку низкой
                self.buf = self.buf[-self.prefill:]

    def pop(self, n):
        out = np.zeros(n, dtype=np.float32)
        with self.lock:
            if self.buffering:
                if len(self.buf) < self.prefill:
                    return out
                self.buffering = False
            m = min(n, len(self.buf))
            out[:m] = self.buf[:m]
            self.buf = self.buf[m:]
            if m < n:
                self.buffering = True
        return out

    def clear(self):
        with self.lock:
            self.buf = np.zeros(0, dtype=np.float32)
            self.buffering = True


def host_apis():
    return [h["name"] for h in sd.query_hostapis()]


def list_devices(hostapi_name, kind):
    """kind: 'input' | 'output'. Возвращает [(index, name)]."""
    apis = sd.query_hostapis()
    api_idx = next((i for i, h in enumerate(apis) if h["name"] == hostapi_name), None)
    res = []
    for i, d in enumerate(sd.query_devices()):
        if api_idx is not None and d["hostapi"] != api_idx:
            continue
        ch = d["max_input_channels"] if kind == "input" else d["max_output_channels"]
        if ch > 0:
            res.append((i, d["name"]))
    return res


def default_device(hostapi_name, kind):
    for h in sd.query_hostapis():
        if h["name"] == hostapi_name:
            return h["default_input_device" if kind == "input" else "default_output_device"]
    return None


def find_virtual_output(devices):
    for idx, name in devices:
        low = name.lower()
        if any(k in low for k in VIRTUAL_KEYWORDS[:3]):
            return idx
    for idx, name in devices:
        if any(k in name.lower() for k in VIRTUAL_KEYWORDS[3:]):
            return idx
    return None


class AudioRouter:
    def __init__(self):
        self.engine = None
        self.streams = []
        self.out_fifo = None
        self.mon_fifo = None
        self.monitor_enabled = False
        self.sr = 48000
        self.running = False
        self.errors = []
        # мемы: подмешиваются в виртуальный микрофон и (по желанию) в ваши наушники
        self.memes_out = SoundPlayer()
        self.memes_mon = SoundPlayer()
        self.hear_memes = True
        self.has_monitor = False

    def _extra(self, dev):
        api = sd.query_hostapis(sd.query_devices(dev)["hostapi"])["name"]
        if "WASAPI" in api:
            return sd.WasapiSettings(auto_convert=True)
        return None

    def _open(self, cls, dev, channels, callback):
        last_err = None
        for sr in (48000, 44100, int(sd.query_devices(dev)["default_samplerate"])):
            if self.sr and sr != self.sr and self.streams:
                continue  # все потоки должны идти с одной частотой
            try:
                s = cls(device=dev, samplerate=sr, channels=channels, dtype="float32",
                        blocksize=256, latency="low", callback=callback,
                        extra_settings=self._extra(dev))
                self.sr = sr
                return s
            except Exception as e:  # noqa: BLE001
                last_err = e
        raise RuntimeError(f"Не удалось открыть устройство {dev}: {last_err}")

    def start(self, in_dev, out_dev, mon_dev=None, quality="balanced", params=None):
        self.stop()
        self.streams = []
        self.sr = None
        in_info = sd.query_devices(in_dev)
        in_ch = max(1, min(2, in_info["max_input_channels"]))

        def in_cb(indata, frames, t, status):
            x = indata.mean(axis=1) if indata.shape[1] > 1 else indata[:, 0]
            y = self.engine.process(x)
            if len(y):
                self.out_fifo.push(y)
                if self.monitor_enabled and self.mon_fifo is not None:
                    self.mon_fifo.push(y)

        def make_out_cb(fifo_getter, player):
            def cb(outdata, frames, t, status):
                fifo = fifo_getter()
                y = fifo.pop(frames) if fifo is not None else np.zeros(frames, np.float32)
                m = player.read(frames)          # мем поверх голоса
                if m is not None:
                    y = np.clip(y + m, -1.0, 1.0)
                outdata[:] = y[:, None]
            return cb

        try:
            ins = self._open(sd.InputStream, in_dev, in_ch, in_cb)
            self.streams.append(ins)
            self.engine = VoiceEngine(self.sr, quality)
            if params:
                self.engine.set_params(params)
            prefill = 768
            self.out_fifo = Fifo(prefill, int(self.sr * 0.12))
            self.mon_fifo = Fifo(prefill, int(self.sr * 0.12))

            out_ch = max(1, min(2, sd.query_devices(out_dev)["max_output_channels"]))
            outs = self._open(sd.OutputStream, out_dev, out_ch,
                              make_out_cb(lambda: self.out_fifo, self.memes_out))
            self.streams.append(outs)

            self.has_monitor = False
            if mon_dev is not None and mon_dev != out_dev:
                mch = max(1, min(2, sd.query_devices(mon_dev)["max_output_channels"]))
                mons = self._open(sd.OutputStream, mon_dev, mch,
                                  make_out_cb(lambda: self.mon_fifo, self.memes_mon))
                self.streams.append(mons)
                self.has_monitor = True

            for s in self.streams:
                s.start()
            self.running = True
        except Exception:
            self.stop()
            raise

    def stop(self):
        if self.engine is not None:
            self.engine.iso.close()   # останавливаем поток распознавания голоса
        for s in self.streams:
            try:
                s.stop()
                s.close()
            except Exception:  # noqa: BLE001
                pass
        self.streams = []
        self.running = False
        self.has_monitor = False
        self.stop_memes()

    def play_meme(self, sound):
        """Мем в виртуальный микрофон (собеседникам) и, если включено, вам в наушники."""
        if not self.running:
            return False
        self.memes_out.play(sound)
        if self.hear_memes and self.has_monitor:
            self.memes_mon.play(sound)
        return True

    def stop_memes(self):
        self.memes_out.stop()
        self.memes_mon.stop()

    def set_meme_volume(self, v):
        self.memes_out.volume = self.memes_mon.volume = float(v)

    def set_monitor(self, enabled):
        self.monitor_enabled = enabled
        if self.mon_fifo is not None and not enabled:
            self.mon_fifo.clear()

    def latency_ms(self):
        if not self.running or self.engine is None:
            return 0.0
        dev = sum(float(np.max(np.atleast_1d(s.latency))) for s in self.streams[:2])
        return (self.engine.latency_samples + 768) / self.sr * 1000.0 + dev * 1000.0
