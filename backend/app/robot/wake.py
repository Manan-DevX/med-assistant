"""Wake word detection with Vosk in grammar mode.

Grammar: ["hey <name>", "<name>", "[unk]"] — everything else collapses into [unk], so the
name word only wins when it is acoustically close. We accept a hit when the final result
contains the name word(s) with confidence >= WAKE_CONF. To keep latency low, once a partial
result has shown the name for a few consecutive 20 ms chunks we force-finalize with
FinalResult() (which carries per-word confidence) instead of waiting for Vosk's endpointer.
"""

from __future__ import annotations

import collections
import json
import logging
import re
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

from app.config import BASE_DIR

log = logging.getLogger("app.robot.wake")

MODELS_DIR = BASE_DIR / "models"
# en-us first: on Sunny's INMP441 it caught every "Sunny" (conf 0.94-1.0) where en-in caught 1 in 3.
MODEL_CANDIDATES = ["vosk-model-small-en-us-0.15", "vosk-model-small-en-in-0.4"]
GREETINGS = ("hey", "hi", "hello", "ok")
WAKE_CONF = 0.75
PARTIAL_STABLE_CHUNKS = 4
SR = 16000
# Grammar mode can map a whole unrelated sentence onto the name word. A real wake phrase starts
# after a pause, so reject hits whose 0.5 s before the phrase was mostly speech (energy VAD).
PRE_WINDOW_S = (0.6, 0.1)
PRE_MAX_SPEECH = 0.3


def model_path() -> Path | None:
    for name in MODEL_CANDIDATES:
        p = MODELS_DIR / name
        if (p / "am" / "final.mdl").exists():
            return p
    return None


def name_words(name: str) -> list[str]:
    return [w for w in re.split(r"[^a-z']+", name.lower()) if w]


@dataclass
class WakeHit:
    phrase: str
    conf: float
    end_s: float  # end time of the name word, seconds since the recognizer was created
    start_s: float = 0.0  # start of the whole phrase (incl. "hey")


class WakeWordDetector:
    def __init__(self, name: str) -> None:
        import vosk

        vosk.SetLogLevel(-1)
        path = model_path()
        if path is None:
            raise RuntimeError("No Vosk model found in backend/models (run download_models.py)")
        self._vosk = vosk
        self._model = vosk.Model(str(path))
        self.model_name = path.name
        self._lock = threading.Lock()
        self._rec = None
        self.name = ""
        self.words: list[str] = []
        self._partial_hits = 0
        self._fed_samples = 0
        self._speech_flags: collections.deque[tuple[int, bool]] = collections.deque(maxlen=200)
        self.set_name(name)
        log.info("Wake word ready: '%s' (model %s)", self.name, self.model_name)

    def set_name(self, name: str) -> None:
        words = name_words(name)
        if not words:
            raise ValueError("empty wake name")
        phrase = " ".join(words)
        grammar = json.dumps([f"{g} {phrase}" for g in GREETINGS] + [phrase, "[unk]"])
        rec = self._vosk.KaldiRecognizer(self._model, SR, grammar)
        rec.SetWords(True)
        with self._lock:
            self._rec = rec
            self.name = name
            self.words = words
            self._partial_hits = 0
            self._fed_samples = 0
            self._speech_flags.clear()

    def reset(self) -> None:
        with self._lock:
            if self._rec is not None:
                self._rec.Reset()
            self._partial_hits = 0
            # _fed_samples is NOT zeroed: Vosk word times keep counting across Reset()

    @property
    def fed_seconds(self) -> float:
        return self._fed_samples / SR

    def _check(self, result_json: str) -> WakeHit | None:
        try:
            res = json.loads(result_json)
        except ValueError:
            return None
        words = res.get("result") or []
        tokens = [w.get("word", "") for w in words]
        n = len(self.words)
        for i in range(len(tokens) - n + 1):
            if tokens[i : i + n] == self.words:
                seg = words[i : i + n]
                conf = sum(float(w.get("conf", 0.0)) for w in seg) / n
                if conf < WAKE_CONF:
                    log.info("Wake candidate rejected (conf %.2f)", conf)
                    continue
                start = float(seg[0].get("start", 0.0))
                if i > 0 and tokens[i - 1] in GREETINGS and float(words[i - 1].get("conf", 0.0)) >= 0.5:
                    start = float(words[i - 1].get("start", start))
                frac = self._speech_fraction(start - PRE_WINDOW_S[0], start - PRE_WINDOW_S[1])
                if frac is not None and frac > PRE_MAX_SPEECH:
                    log.info("Wake candidate ignored (name heard inside a sentence)")
                    continue
                phrase = " ".join(tokens[max(0, i - 1) : i + n]) if i > 0 and tokens[i - 1] in GREETINGS else " ".join(self.words)
                return WakeHit(phrase=phrase, conf=conf, end_s=float(seg[-1].get("end", 0.0)), start_s=start)
        return None

    def _speech_fraction(self, t0: float, t1: float) -> float | None:
        f0, f1 = int(t0 * SR / 320), int(t1 * SR / 320)
        flags = [sp for idx, sp in self._speech_flags if f0 <= idx < f1]
        if len(flags) < (f1 - f0) // 2:
            return None  # no VAD info for that span (e.g. right after start)
        return sum(flags) / len(flags)

    def feed(self, pcm_bytes: bytes, is_speech: bool | None = None) -> WakeHit | None:
        """Feed one 20 ms chunk (+ the energy-VAD decision for it). Returns a WakeHit when the
        name was heard."""
        with self._lock:
            rec = self._rec
            if rec is None:
                return None
            if is_speech is not None:
                self._speech_flags.append((self._fed_samples // 320, bool(is_speech)))
            self._fed_samples += len(pcm_bytes) // 2
            if rec.AcceptWaveform(pcm_bytes):
                self._partial_hits = 0
                return self._check(rec.Result())
            partial = rec.PartialResult()
            if any(w in partial for w in self.words) and self._contains_name(partial):
                self._partial_hits += 1
                if self._partial_hits >= PARTIAL_STABLE_CHUNKS:
                    self._partial_hits = 0
                    hit = self._check(rec.FinalResult())  # FinalResult also resets the stream
                    return hit
            else:
                self._partial_hits = 0
        return None

    def _contains_name(self, partial_json: str) -> bool:
        try:
            text = json.loads(partial_json).get("partial", "")
        except ValueError:
            return False
        return " ".join(self.words) in text


# ----------------------------------------------------------------- vocab check
_vocab_cache: dict[tuple[str, str], list[str]] = {}
_vocab_lock = threading.Lock()

_CHECK_SCRIPT = r"""
import json, sys, vosk
vosk.SetLogLevel(0)
m = vosk.Model(sys.argv[1])
words = json.loads(sys.argv[2])
vosk.KaldiRecognizer(m, 16000, json.dumps([" ".join(words), "[unk]"]))
print("OK")
"""


def missing_words(name: str) -> list[str]:
    """Words of `name` that are not in the Vosk model vocabulary (empty list = valid).

    Runs a short subprocess because the 'missing in vocabulary' warning is printed by the
    C++ layer straight to stderr. Results are cached per (model, word)."""
    words = name_words(name)
    if not words:
        return [name]
    path = model_path()
    if path is None:
        raise RuntimeError("No Vosk model found")
    missing: list[str] = []
    unknown: list[str] = []
    with _vocab_lock:
        for w in words:
            key = (path.name, w)
            if key in _vocab_cache:
                missing += _vocab_cache[key]
            else:
                unknown.append(w)
    if unknown:
        proc = subprocess.run(
            [sys.executable, "-c", _CHECK_SCRIPT, str(path), json.dumps(unknown)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if "OK" not in proc.stdout:
            raise RuntimeError("Vosk vocabulary check failed to run")
        bad = set(re.findall(r"missing in vocabulary: '([^']+)'", proc.stderr))
        with _vocab_lock:
            for w in unknown:
                _vocab_cache[(path.name, w)] = [w] if w in bad else []
        missing += [w for w in unknown if w in bad]
    return missing
