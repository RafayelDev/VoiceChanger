"""
Распознавание вашего голоса нейросетью (CAM++, библиотека sherpa-onnx).

Запись голоса: из ~20 секунд вашей речи строится «отпечаток» голоса (вектор из
512 чисел). В реальном времени отдельный поток каждые ~0.08 с берёт последние
0.5 с речи, считает её отпечаток и сравнивает с вашим (косинусное сходство):
  - высокое сходство -> «это вы»
  - низкое -> «чужой голос», звук глушится
  - между ними -> решение не меняется (гистерезис)
Решение привязано к фразе: после паузы 0.2 с новая фраза начинается с «не знаю»,
и её начало решает быстрый фильтр по громкости — поэтому ваши слова не обрезаются.
"""
import json
import os
import threading
import time
import urllib.request
from collections import deque

import numpy as np
from scipy.signal import resample_poly

APP_DIR = os.path.dirname(os.path.abspath(__file__))
MODEL_NAME = "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"
MODEL_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/"
             "speaker-recongition-models/" + MODEL_NAME)
MODEL_PATH = os.path.join(APP_DIR, "models", MODEL_NAME)
PROFILE_PATH = os.path.join(APP_DIR, "voice_profile.json")

ENROLL_SECONDS = 20.0      # сколько речи записывать
ENROLL_MIN_SECONDS = 10.0  # минимум, чтобы построить отпечаток
MIN_SPEECH_FRAMES = 30     # 0.3 с речи до первого решения
WINDOW_FRAMES = 50         # распознаём по последним 0.5 с речи (быстро реагирует на смену говорящего)
PAUSE_FRAMES = 20          # 0.2 с тишины = новая фраза


def sherpa_available():
    try:
        import sherpa_onnx  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def model_available():
    return os.path.exists(MODEL_PATH) and os.path.getsize(MODEL_PATH) > 1_000_000


def download_model(progress=None):
    """Скачивает модель с официальной страницы sherpa-onnx на GitHub."""
    os.makedirs(os.path.dirname(MODEL_PATH), exist_ok=True)
    tmp = MODEL_PATH + ".part"
    req = urllib.request.Request(MODEL_URL, headers={"User-Agent": "VoiceChanger"})
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(1 << 16)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if progress and total:
                progress(done / total)
    os.replace(tmp, MODEL_PATH)


class SpeakerRecognizer:
    def __init__(self, model_path=MODEL_PATH):
        import sherpa_onnx
        cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=model_path, num_threads=1,
                                                         provider="cpu")
        self.ext = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
        self.lock = threading.Lock()

    def embed48(self, x48):
        """Отпечаток голоса для звука 48 кГц."""
        x16 = resample_poly(np.asarray(x48, dtype=np.float64), 1, 3).astype(np.float32)
        with self.lock:
            s = self.ext.create_stream()
            s.accept_waveform(16000, x16)
            s.input_finished()
            v = np.array(self.ext.compute(s), dtype=np.float32)
        return v / (np.linalg.norm(v) + 1e-9)


def build_profile(recognizer, frames48):
    """frames48 — список кадров речи по 10 мс (48 кГц). Возвращает профиль или None."""
    if len(frames48) < ENROLL_MIN_SECONDS * 100:
        return None
    x = np.concatenate(frames48)
    win, hop = 24000, 12000  # окна по 0.5 с — как при распознавании в реальном времени
    embs = [recognizer.embed48(x[i:i + win]) for i in range(0, len(x) - win + 1, hop)]
    prof = np.mean(embs, axis=0)
    prof /= np.linalg.norm(prof) + 1e-9
    # насколько стабилен ваш голос на коротких кусках — по этому выбираем порог «это вы»
    scores = np.array([float(e @ prof) for e in embs])
    mu, sd = float(scores.mean()), float(scores.std())
    # порог «это вы» пониже: так ваша речь сразу после чужой не обрезается
    thr_me = float(np.clip(mu - 2.0 * sd, 0.40, 0.55))
    return {
        "model": MODEL_NAME,
        "embedding": [round(float(v), 6) for v in prof],
        "self_score": round(mu, 3),
        "thr_me": round(thr_me, 3),
        "seconds": round(len(frames48) / 100.0, 1),
        "created": time.strftime("%Y-%m-%d %H:%M"),
    }


def save_profile(profile):
    with open(PROFILE_PATH, "w", encoding="utf-8") as f:
        json.dump(profile, f)


def load_profile():
    try:
        with open(PROFILE_PATH, "r", encoding="utf-8") as f:
            p = json.load(f)
        if p.get("model") == MODEL_NAME and len(p.get("embedding", [])) > 0:
            return p
    except Exception:  # noqa: BLE001
        pass
    return None


def delete_profile():
    try:
        os.remove(PROFILE_PATH)
    except OSError:
        pass


class LiveSpeakerCheck:
    """Фоновый поток: узнаёт, вы ли сейчас говорите."""

    def __init__(self, recognizer, profile):
        self.rec = recognizer
        self.prof = np.array(profile["embedding"], dtype=np.float32)
        self.thr_me = float(profile["thr_me"])
        self.set_strictness(0.65)
        self.others = []                # голоса других людей, выученные за сеанс
        self.q = deque()
        self.lock = threading.Lock()
        self.decision = (None, -1)      # ("me" | "other" | None, номер фразы)
        self.score = None
        self.busy_ms = 0.0
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def set_strictness(self, s):
        # 0 -> глушим только явно чужие голоса, 1 -> строже
        s = float(s)
        self.thr_other_short = 0.18 + 0.12 * s   # по 0.5 с речи
        self.thr_other_cum = 0.30 + 0.16 * s     # по накопленной речи говорящего

    def feed(self, frame, speech, utt):
        """Вызывается из звукового потока для каждого кадра 10 мс (очень быстро)."""
        with self.lock:
            self.q.append((frame, speech, utt))

    def close(self):
        self._stop.set()

    def _learn_other(self, e):
        """Запоминаем чужой голос, чтобы в следующий раз узнать его сразу."""
        for i, c in enumerate(self.others):
            if float(c @ e) > 0.55:
                c = 0.8 * c + 0.2 * e
                self.others[i] = c / (np.linalg.norm(c) + 1e-9)
                return
        self.others.append(e)
        if len(self.others) > 6:
            self.others.pop(0)

    def _decide(self, label, e, seg):
        """
        e   — отпечаток последних 0.5 с речи (быстро реагирует, но неточный);
        seg — накопленный отпечаток всего, что сказал текущий говорящий в этой фразе
              (чем дольше говорит, тем точнее).
        """
        s_me = float(e @ self.prof)
        acc = seg["acc"] + e
        c_me = float(acc @ self.prof) / (np.linalg.norm(acc) + 1e-9)
        s_oth = max((float(e @ c) for c in self.others), default=0.0)
        known_other = s_oth >= 0.6 and s_oth - s_me >= 0.25
        clearly_not_me = s_me <= self.thr_other_short + 0.05
        seg["low"] = seg["low"] + 1 if clearly_not_me else 0

        if label == "me" and seg["low"] >= 3:
            # сменился говорящий внутри фразы (0.3 с явно не вашей речи подряд):
            # начинаем копить заново, иначе старая «ваша» часть прикрывала бы чужого
            seg["acc"] = e.copy()
            seg["n"] = 1
            label = "other"
        else:
            seg["acc"] = acc
            seg["n"] += 1
            if (s_me >= self.thr_me or c_me >= self.thr_me) and not known_other:
                label = "me"
            elif label != "me" and (c_me <= self.thr_other_cum or
                                    s_me <= self.thr_other_short or known_other):
                label = "other"

        if label == "other" and clearly_not_me and c_me <= self.thr_other_cum:
            self._learn_other(seg["acc"] / (np.linalg.norm(seg["acc"]) + 1e-9))
        return label, c_me

    def _run(self):
        utt_frames = []
        seg = None
        cur = -1
        label = None
        last_n = 0
        while not self._stop.wait(0.06):
            with self.lock:
                items = list(self.q)
                self.q.clear()
            for frame, speech, utt in items:
                if utt != cur:
                    cur, utt_frames, label, last_n = utt, [], None, 0
                    seg = {"acc": np.zeros_like(self.prof), "n": 0, "low": 0}
                    self.decision = (None, cur)
                if speech:
                    utt_frames.append(frame)
            n = len(utt_frames)
            # первое решение — после 0.3 с речи (уже знакомый чужой голос — после 0.2 с),
            # дальше — каждые 0.08 с новой речи
            early = bool(self.others) and n >= 20 and last_n == 0
            # пока решения нет — проверяем часто, потом реже (экономим процессор)
            step = 8 if (label is None or seg["n"] < 3) else 16
            if (n < MIN_SPEECH_FRAMES and not early) or (last_n and n - last_n < step):
                continue
            if n < MIN_SPEECH_FRAMES:
                e = self.rec.embed48(np.concatenate(utt_frames))
                s_me = float(e @ self.prof)
                s_oth = max(float(e @ c) for c in self.others)
                last_n = n
                if s_oth >= 0.6 and s_oth - s_me >= 0.25:
                    label = "other"
                    self.decision = (label, cur)
                continue
            last_n = n
            t0 = time.perf_counter()
            try:
                e = self.rec.embed48(np.concatenate(utt_frames[-WINDOW_FRAMES:]))
            except Exception:  # noqa: BLE001
                continue
            self.busy_ms = (time.perf_counter() - t0) * 1000
            label, self.score = self._decide(label, e, seg)
            if n > 1200:   # длинная фраза: храним только хвост
                utt_frames = utt_frames[-WINDOW_FRAMES:]
                last_n = WINDOW_FRAMES
            self.decision = (label, cur)
