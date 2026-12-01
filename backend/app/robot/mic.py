"""Mic pipeline thread: consumes MIC frames (50/s) off the serial thread, runs the energy VAD,
the wake word recognizer (while idle) and any active utterance capture / noise measurement.
Results are handed to the asyncio loop with call_soon_threadsafe.
"""

from __future__ import annotations

import asyncio
import collections
import logging
import queue
import threading
import time
from typing import Callable

import numpy as np

from app.robot.audio_dsp import FRAME_SAMPLES, EnergyVAD, UtteranceCapture, rms_of, to_db
from app.robot.wake import WakeHit, WakeWordDetector

log = logging.getLogger("app.robot.mic")

RING_FRAMES = 75  # 1.5 s of recent audio for wake-word pre-roll


class MicPipeline:
    def __init__(self, get_config: Callable[[], dict], on_wake: Callable[[WakeHit, list[bytes]], None]) -> None:
        self._get_config = get_config
        self._on_wake = on_wake
        self._q: queue.Queue[bytes] = queue.Queue(maxsize=250)
        self._running = False
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        cfg = get_config()
        self.vad = EnergyVAD(float(cfg.get("vad_margin_db", 8)), float(cfg.get("noise_floor", 0.0)))
        self.wake: WakeWordDetector | None = None
        self.wake_error: str | None = None
        self.wake_paused = True  # controller enables when idle & online
        self._capture: UtteranceCapture | None = None
        self._capture_cb: Callable[[np.ndarray | None], None] | None = None
        self._measure: list[float] | None = None
        self._ring: collections.deque[bytes] = collections.deque(maxlen=RING_FRAMES)
        self.level = 0.0
        self.is_speech = False
        self.last_frame_time = 0.0
        self.dropped = 0

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="robot-mic", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=2)

    def _init_wake(self) -> None:
        try:
            self.wake = WakeWordDetector(str(self._get_config().get("robot_name") or "Sunny"))
            self.wake_error = None
        except Exception as exc:
            self.wake = None
            self.wake_error = str(exc)
            log.error("Wake word disabled: %s", exc)

    def set_wake_name(self, name: str) -> None:
        if self.wake is not None:
            try:
                self.wake.set_name(name)
                log.info("Wake word changed to '%s'", name)
            except Exception as exc:
                log.error("Could not set wake word '%s': %s", name, exc)

    def apply_config(self, cfg: dict) -> None:
        self.vad.margin_db = float(cfg.get("vad_margin_db", 8))
        self.vad.set_calibrated(float(cfg.get("noise_floor", 0.0)))

    # ---------------------------------------------------------------- feeding
    def push(self, pcm: bytes) -> None:
        """Called from the serial thread — must stay cheap."""
        try:
            self._q.put_nowait(pcm)
        except queue.Full:
            self.dropped += 1

    def set_wake_paused(self, paused: bool) -> None:
        if paused == self.wake_paused:
            return
        self.wake_paused = paused
        if not paused and self.wake is not None:
            self.wake.reset()

    # ---------------------------------------------------------------- capture API
    def start_capture(
        self,
        loop: asyncio.AbstractEventLoop,
        mode: str = "vad",
        start_timeout_s: float = 6.0,
        is_held: Callable[[], bool] | None = None,
        on_speech_start: Callable[[], None] | None = None,
        preroll: list[bytes] | None = None,
    ) -> asyncio.Future:
        fut: asyncio.Future = loop.create_future()

        def deliver(result: np.ndarray | None) -> None:
            def _set() -> None:
                if not fut.done():
                    fut.set_result(result)

            loop.call_soon_threadsafe(_set)

        def speech_start() -> None:
            if on_speech_start is not None:
                loop.call_soon_threadsafe(on_speech_start)

        cap = UtteranceCapture(mode, start_timeout_s, is_held, speech_start)
        with self._lock:
            if self._capture_cb is not None:
                self._capture_cb(None)
            for pcm in preroll or []:
                arr = np.frombuffer(pcm, dtype="<i2")
                cap.feed(arr, self.vad.classify(to_db(rms_of(arr))))
            self._capture = cap
            self._capture_cb = deliver
        return fut

    def cancel_capture(self) -> None:
        with self._lock:
            cb, self._capture, self._capture_cb = self._capture_cb, None, None
        if cb is not None:
            cb(None)

    def release_hold(self) -> None:
        with self._lock:
            cap = self._capture
            if cap is not None and cap.mode == "hold":
                cap.hold_released()
                self._finish_capture_locked()

    def _finish_capture_locked(self) -> None:
        cap, cb = self._capture, self._capture_cb
        if cap is not None and cap.done:
            self._capture, self._capture_cb = None, None
            if cb is not None:
                cb(cap.result)

    def measure(self, seconds: float) -> float:
        """Blocking: mean RMS (0..1) of incoming mic frames over `seconds`."""
        with self._lock:
            self._measure = []
        time.sleep(seconds)
        with self._lock:
            vals, self._measure = self._measure or [], None
        if not vals:
            raise RuntimeError("No microphone audio received from the robot")
        # median of frame RMS ignores the odd click
        return float(np.median(vals))

    # ---------------------------------------------------------------- thread
    def _loop(self) -> None:
        self._init_wake()
        while self._running:
            try:
                pcm = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            if len(pcm) < 2:
                continue
            try:
                self._process(pcm)
            except Exception:
                log.exception("Mic frame processing failed")

    def _process(self, pcm: bytes) -> None:
        arr = np.frombuffer(pcm[: len(pcm) - (len(pcm) % 2)], dtype="<i2")
        rms = rms_of(arr)
        self.level = rms
        self.last_frame_time = time.monotonic()
        speech = self.vad.update(to_db(rms))
        self.is_speech = speech
        self._ring.append(pcm)
        with self._lock:
            if self._measure is not None:
                self._measure.append(rms)
            cap = self._capture
            if cap is not None:
                cap.feed(arr, speech)
                self._finish_capture_locked()
                return
        if self.wake is None or self.wake_paused or not self._get_config().get("wake_word_enabled", True):
            return
        hit = self.wake.feed(pcm, speech)
        if hit is None:
            return
        self.wake_paused = True  # controller resumes when it is idle again
        # Audio after the name word (the start of the question) is replayed into the capture.
        after_s = max(0.0, self.wake.fed_seconds - hit.end_s)
        n = min(len(self._ring), int(after_s / (FRAME_SAMPLES / 16000)))
        preroll = list(self._ring)[-n:] if n > 0 else []
        log.info("Wake word heard: '%s' (conf %.2f)", hit.phrase, hit.conf)
        try:
            self._on_wake(hit, preroll)
        except Exception:
            log.exception("on_wake handler failed")
