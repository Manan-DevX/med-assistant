"""Audio processing helpers (pure functions + small stateful VAD/capture classes).

Mic side (robot -> laptop): 16 kHz int16 frames of 320 samples (20 ms).
  - EnergyVAD: per-frame dBFS vs. a tracked noise floor + `vad_margin_db`.
  - UtteranceCapture: start on speech, end after ~900 ms silence, max 12 s, min 300 ms;
    or 'hold' mode (TALK button) capturing until released.
  - prepare_utterance: noisereduce (stationary) + peak normalize -3 dBFS -> WAV bytes.

Speaker side (laptop -> robot): Gemini TTS WAV 24 kHz -> 16 kHz -> 200 Hz HPF ->
peak normalize -> soft-clip limiter 0.9 -> int16.
"""

from __future__ import annotations

import collections
import io
import logging
import math
import threading
import wave
from typing import Callable

import numpy as np
from scipy.signal import butter, resample_poly, sosfilt

log = logging.getLogger("app.robot.audio")

SR = 16000
FRAME_SAMPLES = 320  # 20 ms
FRAME_S = FRAME_SAMPLES / SR
SPK_FRAME_SAMPLES = 640  # 40 ms per SPK frame

_HPF_SOS = butter(2, 200, btype="highpass", fs=SR, output="sos")


# ----------------------------------------------------------------- basic helpers
def rms_of(pcm: np.ndarray) -> float:
    if pcm.size == 0:
        return 0.0
    x = pcm.astype(np.float32) / 32768.0
    return float(np.sqrt(np.mean(x * x)))


def to_db(rms: float) -> float:
    return 20.0 * math.log10(max(rms, 1e-6))


def wav_bytes(samples: np.ndarray, sr: int = SR) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(np.asarray(samples, dtype="<i2").tobytes())
    return buf.getvalue()


def read_wav(data: bytes) -> tuple[np.ndarray, int]:
    """Returns (float32 mono -1..1, sample_rate)."""
    with wave.open(io.BytesIO(data), "rb") as wf:
        sr = wf.getframerate()
        ch = wf.getnchannels()
        width = wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())
    if width != 2:
        raise ValueError("only 16-bit WAV supported")
    x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return x, sr


def peak_normalize(x: np.ndarray, target: float) -> np.ndarray:
    peak = float(np.max(np.abs(x))) if x.size else 0.0
    if peak < 1e-4:
        return x
    return x * (target / peak)


def soft_clip(x: np.ndarray, knee: float = 0.9) -> np.ndarray:
    """Linear below `knee`, tanh-compressed above it; output never exceeds 1.0."""
    y = x.copy()
    a = np.abs(x)
    over = a > knee
    if np.any(over):
        head = 1.0 - knee
        y[over] = np.sign(x[over]) * (knee + head * np.tanh((a[over] - knee) / head))
    return y


def float_to_int16(x: np.ndarray) -> np.ndarray:
    return np.clip(np.round(x * 32767.0), -32768, 32767).astype(np.int16)


# ----------------------------------------------------------------- speaker prep
def prepare_speaker(x: np.ndarray, sr: int) -> np.ndarray:
    """float mono at `sr` -> int16 16 kHz ready for SPK frames."""
    if sr != SR:
        g = math.gcd(int(sr), SR)
        x = resample_poly(x, SR // g, int(sr) // g)
    x = sosfilt(_HPF_SOS, x.astype(np.float64))
    x = peak_normalize(x, 1.0)
    x = soft_clip(x, 0.9)
    # 5 ms fades avoid clicks at start/stop
    fade = int(0.005 * SR)
    if x.size > 2 * fade:
        ramp = np.linspace(0.0, 1.0, fade)
        x[:fade] *= ramp
        x[-fade:] *= ramp[::-1]
    return float_to_int16(x)


def prepare_speaker_wav(wav: bytes) -> np.ndarray:
    x, sr = read_wav(wav)
    return prepare_speaker(x, sr)


def decode_audio_file(path: str) -> np.ndarray:
    """Decode any container/codec (webm/opus, mp3, m4a, wav...) with PyAV -> int16 16 kHz."""
    import av  # optional dependency

    chunks = []
    with av.open(path) as container:
        stream = next(s for s in container.streams if s.type == "audio")
        resampler = av.AudioResampler(format="flt", layout="mono", rate=SR)
        for frame in container.decode(stream):
            for out in resampler.resample(frame):
                chunks.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):
            chunks.append(out.to_ndarray().reshape(-1))
    if not chunks:
        return np.zeros(0, dtype=np.int16)
    x = np.concatenate(chunks).astype(np.float32)
    return prepare_speaker(x, SR)


def encode_ogg_opus(pcm: np.ndarray) -> bytes:
    """int16 16 kHz mono -> OGG/Opus bytes (the format WhatsApp voice notes use)."""
    import io

    import av

    x = np.asarray(pcm, dtype=np.float32) / 32768.0
    x = peak_normalize(x.astype(np.float64), 0.9).astype(np.float32)
    buf = io.BytesIO()
    with av.open(buf, mode="w", format="ogg") as container:
        stream = container.add_stream("libopus", rate=48000)
        stream.bit_rate = 32000
        stream.layout = "mono"
        resampler = av.AudioResampler(format=stream.format.name, layout="mono", rate=48000)
        frame = av.AudioFrame.from_ndarray(x.reshape(1, -1), format="flt", layout="mono")
        frame.sample_rate = SR
        fifo = av.AudioFifo()
        for out in resampler.resample(frame) + resampler.resample(None):
            fifo.write(out)
        size = stream.frame_size or 960
        while fifo.samples >= size:
            for packet in stream.encode(fifo.read(size)):
                container.mux(packet)
        if fifo.samples:
            for packet in stream.encode(fifo.read()):
                container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)
    return buf.getvalue()


# ----------------------------------------------------------------- melodies (public-domain tunes)
_NOTE = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def _freq(note: str) -> float:
    """'E5' / 'F#4' -> Hz (A4 = 440)."""
    semis = _NOTE[note[0]] + (1 if "#" in note else 0) + 12 * (int(note[-1]) + 1)
    return 440.0 * 2 ** ((semis - 69) / 12)


def _tune(text: str) -> list[tuple[str, float]]:
    """'E5:1 E5:1 E5:2' -> [(note, beats)]; '-' is a rest."""
    out = []
    for tok in text.split():
        note, beats = tok.split(":")
        out.append((note, float(beats)))
    return out


MELODIES: dict[str, tuple[int, list[tuple[str, float]]]] = {
    "jingle_bells": (
        200,
        _tune(
            "E5:1 E5:1 E5:2 E5:1 E5:1 E5:2 E5:1 G5:1 C5:1.5 D5:.5 E5:4 "
            "F5:1 F5:1 F5:1.5 F5:.5 F5:1 E5:1 E5:1 E5:.5 E5:.5 E5:1 D5:1 D5:1 E5:1 D5:2 G5:2 "
            "E5:1 E5:1 E5:2 E5:1 E5:1 E5:2 E5:1 G5:1 C5:1.5 D5:.5 E5:4 "
            "F5:1 F5:1 F5:1.5 F5:.5 F5:1 E5:1 E5:1 E5:.5 E5:.5 G5:1 G5:1 F5:1 D5:1 C5:4"
        ),
    ),
    "merry_christmas": (
        170,
        _tune(
            "G4:1 C5:1 C5:.5 D5:.5 C5:.5 B4:.5 A4:1 A4:1 A4:1 D5:1 D5:.5 E5:.5 D5:.5 C5:.5 B4:1 G4:1 G4:1 "
            "E5:1 E5:.5 F5:.5 E5:.5 D5:.5 C5:1 A4:1 G4:.5 G4:.5 A4:1 D5:1 B4:1 C5:3"
        ),
    ),
    "happy_birthday": (
        130,
        _tune(
            "G4:.75 G4:.25 A4:1 G4:1 C5:1 B4:2 G4:.75 G4:.25 A4:1 G4:1 D5:1 C5:2 "
            "G4:.75 G4:.25 G5:1 E5:1 C5:1 B4:1 A4:2 F5:.75 F5:.25 E5:1 C5:1 D5:1 C5:3"
        ),
    ),
    "twinkle_twinkle": (
        130,
        _tune(
            "C5:1 C5:1 G5:1 G5:1 A5:1 A5:1 G5:2 F5:1 F5:1 E5:1 E5:1 D5:1 D5:1 C5:2 "
            "G5:1 G5:1 F5:1 F5:1 E5:1 E5:1 D5:2 G5:1 G5:1 F5:1 F5:1 E5:1 E5:1 D5:2 "
            "C5:1 C5:1 G5:1 G5:1 A5:1 A5:1 G5:2 F5:1 F5:1 E5:1 E5:1 D5:1 D5:1 C5:3"
        ),
    ),
}


def melody(name: str) -> np.ndarray:
    """A built-in tune as bell-like notes -> int16 16 kHz, ready for the speaker."""
    bpm, notes = MELODIES[name]
    beat = 60.0 / bpm
    total = sum(b for _, b in notes) * beat + 1.0
    out = np.zeros(int(total * SR), dtype=np.float64)
    t0 = 0.0
    for note, beats in notes:
        dur = beats * beat
        if note != "-":
            n = int((dur + 0.6) * SR)  # let each bell ring a little into the next note
            t = np.arange(n) / SR
            f = _freq(note)
            tone = np.sin(2 * np.pi * f * t) + 0.45 * np.sin(2 * np.pi * 2 * f * t) + 0.2 * np.sin(2 * np.pi * 3 * f * t)
            env = np.exp(-t * 4.5) * np.minimum(1.0, t / 0.004)
            i = int(t0 * SR)
            seg = (tone * env)[: out.size - i]
            out[i : i + seg.size] += seg
        t0 += dur
    return float_to_int16(soft_clip(peak_normalize(out, 0.8), 0.9))


def spk_frames(pcm: np.ndarray) -> list[bytes]:
    pcm = np.asarray(pcm, dtype="<i2")
    return [pcm[i : i + SPK_FRAME_SAMPLES].tobytes() for i in range(0, pcm.size, SPK_FRAME_SAMPLES)]


# ----------------------------------------------------------------- utterance prep
def prepare_utterance(pcm: np.ndarray) -> bytes:
    """int16 16 kHz mic capture -> denoised, -3 dBFS peak-normalized WAV bytes."""
    x = pcm.astype(np.float32) / 32768.0
    try:
        import noisereduce as nr

        if x.size >= SR // 4:
            x = nr.reduce_noise(y=x, sr=SR, stationary=True, prop_decrease=0.8).astype(np.float32)
    except Exception as exc:  # noisereduce is a nicety, never a blocker
        log.warning("noisereduce failed (%s) - sending raw audio", exc.__class__.__name__)
    x = peak_normalize(x, 10 ** (-3 / 20))
    return wav_bytes(float_to_int16(x))


# ----------------------------------------------------------------- TTS cache
class TTSCache:
    """LRU of prepared int16 16 kHz speech keyed by (text, voice)."""

    def __init__(self, max_items: int = 64) -> None:
        self._items: collections.OrderedDict[tuple[str, str], np.ndarray] = collections.OrderedDict()
        self._max = max_items
        self._lock = threading.Lock()

    def get(self, text: str, voice: str) -> np.ndarray | None:
        with self._lock:
            key = (text, voice)
            if key in self._items:
                self._items.move_to_end(key)
                return self._items[key]
        return None

    def put(self, text: str, voice: str, pcm: np.ndarray) -> None:
        with self._lock:
            self._items[(text, voice)] = pcm
            self._items.move_to_end((text, voice))
            while len(self._items) > self._max:
                self._items.popitem(last=False)

    def synth(self, text: str, voice: str, synth_fn: Callable[[str], bytes]) -> np.ndarray:
        """Blocking: cached or synth_fn(text) -> WAV -> prepared int16."""
        cached = self.get(text, voice)
        if cached is not None:
            return cached
        pcm = prepare_speaker_wav(synth_fn(text))
        self.put(text, voice, pcm)
        return pcm


# ----------------------------------------------------------------- VAD
class EnergyVAD:
    ABS_GATE_DB = -55.0
    MIN_FLOOR_DB = -75.0

    def __init__(self, margin_db: float = 8.0, calibrated_floor: float = 0.0) -> None:
        self.margin_db = margin_db
        self.calibrated_db: float | None = None
        self.floor_db = -60.0
        self.set_calibrated(calibrated_floor)

    def set_calibrated(self, rms: float) -> None:
        if rms and rms > 0:
            self.calibrated_db = to_db(rms)
            self.floor_db = self.calibrated_db
        else:
            self.calibrated_db = None

    def classify(self, frame_db: float) -> bool:
        """Speech decision without touching the tracked floor."""
        return frame_db > max(self.floor_db + self.margin_db, self.ABS_GATE_DB)

    def update(self, frame_db: float) -> bool:
        speech = frame_db > max(self.floor_db + self.margin_db, self.ABS_GATE_DB)
        # Floor tracking: fast fall, slow rise (very slow while speech, so a new constant
        # noise source is eventually absorbed instead of counting as speech forever).
        if frame_db < self.floor_db:
            self.floor_db += 0.1 * (frame_db - self.floor_db)
        else:
            self.floor_db += (0.002 if speech else 0.02) * (frame_db - self.floor_db)
        lo = self.MIN_FLOOR_DB if self.calibrated_db is None else self.calibrated_db - 6.0
        self.floor_db = max(self.floor_db, lo)
        return speech


class UtteranceCapture:
    """Fed frame by frame from the mic thread. `done` -> `result` (int16 array or None)."""

    START_FRAMES = 3  # 60 ms of speech to start
    PREROLL_FRAMES = 15  # 300 ms kept before the start
    END_SILENCE_FRAMES = 45  # 900 ms
    MAX_FRAMES = int(12.0 / FRAME_S)
    MIN_SPEECH_FRAMES = 15  # 300 ms

    def __init__(
        self,
        mode: str = "vad",
        start_timeout_s: float = 6.0,
        is_held: Callable[[], bool] | None = None,
        on_speech_start: Callable[[], None] | None = None,
    ) -> None:
        self.mode = mode
        self.start_timeout_frames = max(1, int(start_timeout_s / FRAME_S))
        self.is_held = is_held
        self.on_speech_start = on_speech_start
        self.frames: list[np.ndarray] = []
        self.pre: collections.deque[np.ndarray] = collections.deque(maxlen=self.PREROLL_FRAMES)
        self.started = False
        self.run = 0
        self.silence = 0
        self.speech_frames = 0
        self.waited = 0
        self.done = False
        self.result: np.ndarray | None = None

    def _finish(self, keep: bool) -> None:
        self.done = True
        if keep and self.frames:
            self.result = np.concatenate(self.frames)

    def hold_released(self) -> None:
        if self.mode == "hold" and not self.done:
            self._finish(len(self.frames) >= self.MIN_SPEECH_FRAMES)

    def feed(self, pcm: np.ndarray, is_speech: bool) -> None:
        if self.done:
            return
        if self.mode == "hold":
            self.frames.append(pcm)
            if self.is_held is not None and not self.is_held():
                self._finish(len(self.frames) >= self.MIN_SPEECH_FRAMES)
            elif len(self.frames) >= self.MAX_FRAMES:
                self._finish(True)
            return

        if not self.started:
            self.waited += 1
            self.pre.append(pcm)
            self.run = self.run + 1 if is_speech else 0
            if self.run >= self.START_FRAMES:
                self.started = True
                self.frames = list(self.pre)
                self.speech_frames = self.run
                self.silence = 0
                if self.on_speech_start:
                    try:
                        self.on_speech_start()
                    except Exception:
                        pass
            elif self.waited >= self.start_timeout_frames:
                self._finish(False)
            return

        self.frames.append(pcm)
        if is_speech:
            self.speech_frames += 1
            self.silence = 0
        else:
            self.silence += 1
        if self.silence >= self.END_SILENCE_FRAMES:
            if self.speech_frames >= self.MIN_SPEECH_FRAMES:
                # trim most of the trailing silence, keep 200 ms
                self.frames = self.frames[: len(self.frames) - self.END_SILENCE_FRAMES + 10]
                self._finish(True)
            else:
                # too short (a click/cough): go back to waiting for real speech
                self.started = False
                self.frames = []
                self.run = 0
                self.pre.clear()
        elif len(self.frames) >= self.MAX_FRAMES:
            self._finish(True)
