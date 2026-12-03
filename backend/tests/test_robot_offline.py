"""Offline tests for the robot backend — no hardware, no Gemini calls.

Run from backend/:   .venv/Scripts/python tests/test_robot_offline.py
(also works under pytest). Uses a throwaway DB/config/faces dir and ROBOT_SERIAL_PORT=COM99
so it never touches the real robot port.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import socket
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
TMP = Path(tempfile.mkdtemp(prefix="robot_test_"))
os.environ["DATABASE_URL"] = f"sqlite:///{(TMP / 'test.db').as_posix()}"
os.environ["ROBOT_CONFIG_PATH"] = str(TMP / "robot_config.json")
os.environ["ROBOT_FACES_DIR"] = str(TMP / "faces")
os.environ["ROBOT_SERIAL_PORT"] = "COM99"
os.environ["ROBOT_DISABLE_SERIAL"] = "1"  # in-process tests use a fake link

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from app.robot import audio_dsp  # noqa: E402
from app.robot.link import T_JPG, T_JSON, T_LOG, T_MIC, T_SPK, FrameParser, crc16, encode_frame, encode_json  # noqa: E402

PY = sys.executable


# ======================================================================== framer / CRC
def test_crc_check_value():
    assert crc16(b"123456789") == 0x29B1  # CRC-16/CCITT-FALSE check value


def test_framer_roundtrip_with_garbage_and_splits():
    rnd = random.Random(1)
    frames = [
        (T_JSON, json.dumps({"t": "hello", "fw": "1.0"}).encode()),
        (T_MIC, bytes(rnd.getrandbits(8) for _ in range(640))),
        (T_JPG, bytes([0xA5, 0x5A]) * 50 + bytes(rnd.getrandbits(8) for _ in range(3000))),  # magic inside payload
        (T_LOG, b"boot ok"),
        (T_SPK, bytes(1280)),
        (T_JSON, b"{}"),
    ]
    stream = bytearray(b"\x00\xA5garbage\xA5\x5A\xFF")  # garbage incl. a fake magic + bad type
    for i, (t, p) in enumerate(frames):
        stream += encode_frame(t, p)
        if i == 2:
            bad = bytearray(encode_frame(T_JSON, b'{"t":"corrupt"}'))
            bad[-1] ^= 0xFF  # broken CRC must be dropped
            stream += bad
            stream += b"\xA5\x5A\x01\xff\xff"  # truncated header claiming a huge frame... then real data
        stream += bytes(rnd.getrandbits(8) for _ in range(rnd.randint(0, 20)))
    for trial in range(5):
        parser = FrameParser()
        out = []
        pos = 0
        while pos < len(stream):
            n = rnd.randint(1, 700)
            out += parser.feed(bytes(stream[pos : pos + n]))
            pos += n
        got = [(t, p) for t, p in out if p != b'{"t":"corrupt"}']
        assert (T_JSON, b'{"t":"corrupt"}') not in out
        assert got == frames, f"trial {trial}: {[(t, len(p)) for t, p in got]}"


def test_framer_clean_stream_all_frames():
    rnd = random.Random(2)
    frames = [(T_MIC, bytes(rnd.getrandbits(8) for _ in range(640))) for _ in range(50)]
    frames += [(T_JPG, bytes(rnd.getrandbits(8) for _ in range(9000)))]
    stream = b"".join(encode_frame(t, p) for t, p in frames)
    parser = FrameParser()
    out = []
    for i in range(0, len(stream), 333):
        out += parser.feed(stream[i : i + 333])
    assert out == frames
    assert encode_json({"t": "ping"})[2] == T_JSON


# ======================================================================== audio DSP
def _sine(freq, seconds, sr, amp=0.5):
    t = np.arange(int(seconds * sr)) / sr
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def test_speaker_prep_resample_limiter():
    x = _sine(440, 1.0, 24000, amp=0.3)
    wav = audio_dsp.wav_bytes(audio_dsp.float_to_int16(x), 24000)
    pcm = audio_dsp.prepare_speaker_wav(wav)
    assert pcm.dtype == np.int16
    assert abs(len(pcm) - 16000) <= 2
    peak = int(np.max(np.abs(pcm)))
    assert 29000 < peak <= 32767 * 0.99, peak  # normalized, then soft-clipped below full scale
    # 50 Hz hum is removed by the 200 Hz high-pass
    hum = audio_dsp.prepare_speaker(np.concatenate([_sine(50, 1.0, 16000, 0.5), _sine(1000, 0.05, 16000, 0.5)]), 16000)
    assert np.max(np.abs(hum[4000:15000].astype(float))) < np.max(np.abs(hum[-700:].astype(float)))
    frames = audio_dsp.spk_frames(pcm)
    assert all(len(f) == 1280 for f in frames[:-1])
    soft = audio_dsp.soft_clip(np.array([0.5, 0.95, 2.0, -3.0]))
    assert soft[0] == 0.5 and 0.9 < soft[1] < 0.95 and soft[2] <= 1.0 and soft[3] >= -1.0


def test_utterance_prep_and_capture():
    rng = np.random.default_rng(0)
    noise = lambda s: (rng.normal(0, 30, int(s * 16000))).astype(np.int16)  # noqa: E731
    speech = (_sine(300, 1.0, 16000, 0.3) * 32767).astype(np.int16)
    sig = np.concatenate([noise(1.0), speech + noise(1.0), noise(1.5)])
    vad = audio_dsp.EnergyVAD(8.0)
    cap = audio_dsp.UtteranceCapture("vad", start_timeout_s=5)
    for i in range(0, len(sig), 320):
        fr = sig[i : i + 320]
        cap.feed(fr, vad.update(audio_dsp.to_db(audio_dsp.rms_of(fr))))
        if cap.done:
            break
    assert cap.done and cap.result is not None
    dur = len(cap.result) / 16000
    assert 1.1 < dur < 1.8, dur
    wav = audio_dsp.prepare_utterance(cap.result)
    with wave.open(__import__("io").BytesIO(wav)) as wf:
        assert wf.getframerate() == 16000 and wf.getnchannels() == 1
        data = np.frombuffer(wf.readframes(wf.getnframes()), np.int16)
    assert abs(np.max(np.abs(data)) / 32767 - 0.708) < 0.02
    # too-short blip + timeout -> None
    cap2 = audio_dsp.UtteranceCapture("vad", start_timeout_s=1.0)
    blip = np.concatenate([noise(0.3), speech[:1600], noise(2.0)])
    for i in range(0, len(blip), 320):
        fr = blip[i : i + 320]
        cap2.feed(fr, vad.update(audio_dsp.to_db(audio_dsp.rms_of(fr))))
    assert cap2.done and cap2.result is None


def test_voice_note_decode_pyav():
    try:
        import av
    except ImportError:
        print("  (PyAV not installed: skipped)")
        return
    path = TMP / "note.webm"
    with av.open(str(path), "w") as out:
        stream = out.add_stream("libopus", rate=48000)
        stream.layout = "mono"
        x = (_sine(440, 1.0, 48000, 0.4) * 32767).astype(np.int16).reshape(1, -1)
        for i in range(0, x.shape[1], 960):
            frame = av.AudioFrame.from_ndarray(x[:, i : i + 960], format="s16", layout="mono")
            frame.sample_rate = 48000
            for pkt in stream.encode(frame):
                out.mux(pkt)
        for pkt in stream.encode(None):
            out.mux(pkt)
    pcm = audio_dsp.decode_audio_file(str(path))
    assert pcm.dtype == np.int16 and 15000 < len(pcm) < 17500, len(pcm)
    assert np.max(np.abs(pcm)) > 25000


def test_tts_cache_lru():
    cache = audio_dsp.TTSCache(max_items=2)
    calls = []

    def synth(text):
        calls.append(text)
        return audio_dsp.wav_bytes(audio_dsp.float_to_int16(_sine(300, 0.2, 24000)), 24000)

    cache.synth("a", "Kore", synth)
    cache.synth("a", "Kore", synth)
    cache.synth("b", "Kore", synth)
    cache.synth("c", "Kore", synth)
    cache.synth("a", "Kore", synth)
    assert calls == ["a", "b", "c", "a"]


# ======================================================================== wake word
def _sapi_wav(text: str) -> bytes | None:
    """Synthesize speech with Windows SAPI (16 kHz mono) for a realistic wake test."""
    if os.name != "nt":
        return None
    out = TMP / f"sapi_{abs(hash(text))}.wav"
    ps = (
        "Add-Type -AssemblyName System.Speech; $s=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        "$f=New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000,"
        "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,[System.Speech.AudioFormat.AudioChannel]::Mono);"
        f"$s.SetOutputToWaveFile('{out}',$f); $s.Speak('{text}'); $s.Dispose()"
    )
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], timeout=60, capture_output=True)
        with wave.open(str(out)) as wf:
            return wf.readframes(wf.getnframes())
    except Exception:
        return None


def _run_wake(det, pcm: bytes):
    hits = []
    vad = audio_dsp.EnergyVAD(8.0)
    for i in range(0, len(pcm), 640):
        chunk = pcm[i : i + 640]
        speech = vad.update(audio_dsp.to_db(audio_dsp.rms_of(np.frombuffer(chunk, "<i2"))))
        h = det.feed(chunk, speech)
        if h:
            hits.append(h)
    return hits


def test_wake_word():
    from app.robot.wake import WakeWordDetector

    det = WakeWordDetector("Sunny")
    assert _run_wake(det, bytes(32000 * 3)) == []  # 3 s of silence
    rng = np.random.default_rng(1)
    assert _run_wake(det, rng.normal(0, 300, 16000 * 3).astype("<i2").tobytes()) == []  # noise
    hey = _sapi_wav("Hey Sunny.")
    if hey is not None:
        det.reset()
        hits = _run_wake(det, bytes(16000) + hey + bytes(64000))
        assert hits and hits[0].conf >= 0.75, hits
        for sentence in ("What is the weather like today in the city?", "Can you tell me a joke please?"):
            det.reset()
            other = _sapi_wav(sentence)
            assert other is None or _run_wake(det, bytes(16000) + other + bytes(64000)) == [], sentence
        det.reset()
        alone = _sapi_wav("Sunny, what time is it?")
        assert alone is None or _run_wake(det, bytes(16000) + alone + bytes(64000)), "name + question"
    else:
        print("  (SAPI not available: positive wake test skipped)")


def test_vocab_check():
    from app.robot.wake import missing_words

    assert missing_words("Sunny") == []
    assert missing_words("Zzqxw") == ["zzqxw"]
    assert missing_words("Sunny") == []  # cached path


# ======================================================================== vision
def _fake_cfg():
    from app.robot.config_store import DEFAULTS

    return dict(DEFAULTS)


def test_vision_blank_and_synthetic():
    from app.robot.vision import FaceDB, VisionWorker, normalize_name, safe_filename

    looks, events = [], []
    vw = VisionWorker(_fake_cfg, looks.append, lambda k, d: events.append((k, d)))
    assert vw.models_ok
    blank = cv2.imencode(".jpg", np.zeros((240, 320, 3), np.uint8))[1].tobytes()
    vw.process(blank)
    noise = cv2.imencode(".jpg", np.random.default_rng(0).integers(0, 255, (240, 320, 3), dtype=np.uint8))[1].tobytes()
    vw.process(noise)
    vw.process(b"not a jpeg")  # ignored, no crash
    jpeg, seq = vw.jpeg()
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert seq == 2 and img.shape[:2] == (320, 240)  # rotated 90 degrees
    assert vw.last_motion_time > 0  # blank -> noise is motion
    # SFace runs on a (fake) face box
    img = np.random.default_rng(0).integers(0, 255, (240, 320, 3), dtype=np.uint8)
    face = np.array([100, 60, 100, 120, 125, 100, 175, 100, 150, 130, 130, 155, 170, 155, 0.99], np.float32)
    feat = vw.embed(img, face)
    assert feat.shape == (128,)
    # FaceDB add / match / delete
    db = FaceDB(TMP / "faces_unit")
    db.add("Manan", [feat, feat * 1.01])
    name, score = db.match(feat)
    assert name == "Manan" and score > 0.99
    assert db.list()[0]["samples"] == 2
    assert FaceDB(TMP / "faces_unit").names() == ["Manan"]  # persisted
    assert db.delete("manan") and db.names() == []
    # uploads with no face -> clean failure
    res = vw.enroll_photos("Test", [blank])
    assert res["ok"] is False
    assert normalize_name("  manan   shah ") == "Manan Shah" and safe_filename("A/B..c") == "A_B_c"
    # look mapping: face on the image right (unmirrored) -> negative x (robot's screen left)
    vw._last_look = 0
    vw._maybe_look(0.8, False, time.monotonic() + 10)
    assert looks and looks[-1] == -0.8


# ======================================================================== controller (fake robot)
class FakeLink:
    """Stands in for RobotLink: records everything sent; auto-answers spk_end with spk_done."""

    def __init__(self):
        self.sent: list[dict] = []
        self.spk_frames = 0
        self.port = "FAKE"
        self.cfg_sent_at = 1.0
        self.robot_alive = True
        self.is_open = True
        self.loop = None
        self.ctrl = None

    def send_json(self, obj):
        self.sent.append(obj)
        if obj.get("t") == "spk_end" and self.loop:
            self.loop.call_soon_threadsafe(
                lambda: self.loop.call_later(0.05, self.ctrl._handle_json, b'{"t":"spk_done"}')
            )
        return True

    def send_frame(self, ftype, payload):
        if ftype == T_SPK:
            self.spk_frames += 1
        return True

    def flush_speaker(self):
        pass

    def start(self):
        pass

    def stop(self):
        pass

    def reconnect(self):
        pass

    def names(self):
        return [m.get("t") for m in self.sent]


async def _wait_for(pred, timeout=10.0, step=0.05):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        await asyncio.sleep(step)
    return False


def _feed_speech(ctrl, seconds=1.2, lead=0.3, tail=1.3):
    """Push fake mic frames (noise + loud tone) from a thread, in real time-ish."""

    def run():
        rng = np.random.default_rng(3)
        sig = np.concatenate(
            [
                rng.normal(0, 20, int(lead * 16000)),
                np.sin(2 * np.pi * 250 * np.arange(int(seconds * 16000)) / 16000) * 9000,
                rng.normal(0, 20, int(tail * 16000)),
            ]
        ).astype("<i2")
        for i in range(0, len(sig), 320):
            ctrl.mic.push(sig[i : i + 320].tobytes())
            time.sleep(0.004)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


async def _controller_scenario():
    from sqlalchemy import select

    from app.database import Base, SessionLocal, engine
    from app.models import Medication, Message, ReminderEvent, ReminderStatus
    from app.robot import controller as cmod
    from app.seed import run_seed
    from app.services import scheduler
    from app.services.gemini_service import ConverseResult
    from app.services.ws_manager import manager

    from app.config import settings

    settings.gemini_api_key = ""  # in-process only: no TTS prewarm, no real Gemini calls
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    run_seed(db)
    db.close()

    ctrl = cmod.Controller()
    fake = FakeLink()
    fake.loop = asyncio.get_running_loop()
    fake.ctrl = ctrl
    ctrl.link = fake
    events: list[dict] = []
    orig_publish = ctrl.hub.publish
    ctrl.hub.publish = lambda e: (events.append(e), orig_publish(e))  # type: ignore[assignment]
    spoken: list[str] = []

    async def fake_tts(text):
        spoken.append(text)
        return audio_dsp.float_to_int16(_sine(300, 0.3, 16000))

    ctrl._tts = fake_tts  # type: ignore[assignment]
    gemini_calls = []

    def fake_understand(audio, mime, history, elder, meds, robot_name=None, speaker=None, pending_reminder=None, **_kw):
        gemini_calls.append({"pending": pending_reminder, "speaker": speaker, "robot_name": robot_name, "bytes": len(audio)})
        assert audio[:4] == b"RIFF"
        return ConverseResult(
            heard_speech=True,
            transcript="Yes I took it",
            reply_text="Wonderful, thank you!",
            expression="happy",
            confirms_pending_reminder=pending_reminder is not None,
        )

    cmod.understand_and_reply = fake_understand
    await ctrl.start()
    try:
        assert await _wait_for(lambda: ctrl.online and ctrl.state == "idle"), "controller never went online"
        assert await _wait_for(lambda: ctrl.mic.wake is not None, 15), "wake recognizer not loaded"

        def med_id(name):
            s = SessionLocal()
            try:
                return s.execute(select(Medication).where(Medication.name == name)).scalars().first().id
            finally:
                s.close()

        def deliver(name):
            s = SessionLocal()
            try:
                return scheduler.deliver_reminder(s, s.get(Medication, med_id(name))).id
            finally:
                s.close()

        def status_of(eid):
            s = SessionLocal()
            try:
                return s.get(ReminderEvent, eid).status
            finally:
                s.close()

        # --- 1. reminder fires (from a worker thread, like APScheduler) -> spoken + DONE confirms
        eid = await asyncio.to_thread(deliver, "Metformin")
        assert await _wait_for(lambda: any("time for your Metformin" in s for s in spoken)), spoken
        assert any(m.get("t") == "text" and m.get("icon") == "pill" for m in fake.sent)
        assert {"t": "led", "r": 255, "g": 110, "b": 0} in fake.sent
        assert any(e["type"] == "reminder_due" and e["attempt"] == 1 for e in events)
        assert fake.spk_frames > 0 and "spk_start" in fake.names() and "spk_end" in fake.names()
        await asyncio.sleep(0.3)
        ctrl._handle_json(b'{"t":"btn","name":"done","state":"down"}')
        assert await _wait_for(lambda: status_of(eid) == ReminderStatus.confirmed)
        assert await _wait_for(lambda: any(e["type"] == "reminder_result" and e["by"] == "button" for e in events))
        assert await _wait_for(lambda: spoken.count("Thank you, well done!") >= 1)
        assert not any(e["type"] == "reminder_result" and e["by"] == "dashboard" for e in events)  # no double report
        assert not ctrl.pending
        print("  reminder + DONE button: ok")

        # --- 2. DONE outside a reminder -> ding + happy
        await _wait_for(ctrl._is_idle)
        n = len(fake.sent)
        ctrl._handle_json(b'{"t":"btn","name":"done","state":"down"}')
        await asyncio.sleep(0.2)
        assert {"t": "tone", "name": "ding"} in fake.sent[n:] and {"t": "expr", "name": "happy"} in fake.sent[n:]

        # --- 3. voice confirmation via TALK hold (mic -> capture -> Gemini -> DB)
        eid2 = await asyncio.to_thread(deliver, "Lisinopril")
        assert await _wait_for(lambda: any("Lisinopril" in s for s in spoken))
        assert await _wait_for(lambda: ctrl.state == "listening", 5)  # follow-up window after the reminder
        ctrl._handle_json(b'{"t":"btn","name":"talk","state":"down"}')
        await asyncio.sleep(0.2)
        feeder = _feed_speech(ctrl, seconds=1.0, tail=0.2)
        await asyncio.to_thread(feeder.join)
        ctrl._handle_json(b'{"t":"btn","name":"talk","state":"up"}')
        assert await _wait_for(lambda: status_of(eid2) == ReminderStatus.confirmed, 10), gemini_calls
        assert gemini_calls[-1]["pending"].startswith("Lisinopril") and gemini_calls[-1]["robot_name"] == "Sunny"
        assert await _wait_for(lambda: any(e["type"] == "transcript" for e in events) and any(e["type"] == "reply" for e in events))
        assert any(e["type"] == "reminder_result" and e["by"] == "voice" for e in events)
        assert await _wait_for(lambda: "Wonderful, thank you!" in spoken)
        print("  TALK hold -> Gemini -> voice confirm: ok")

        # --- 4. wake-word style listen (POST /listen path) with VAD end-pointing
        await _wait_for(ctrl._is_idle, 15)
        ncalls = len(gemini_calls)
        ctrl.start_flow("listen", lambda: ctrl._listen_flow(), preempt=True)
        await asyncio.sleep(0.2)
        await asyncio.to_thread(_feed_speech(ctrl, seconds=0.8, tail=1.3).join)
        assert await _wait_for(lambda: len(gemini_calls) > ncalls, 10)
        assert gemini_calls[-1]["pending"] is None
        print("  listen + VAD end-of-speech: ok")
        ctrl._task.cancel()
        await _wait_for(ctrl._is_idle)

        # --- 5. strict identity: an enrolled elder who was not seen cannot confirm
        ctrl.vision.faces.add(ctrl.elder_name(), [np.random.default_rng(5).normal(size=128).astype(np.float32)])
        eid3 = await asyncio.to_thread(deliver, "Vitamin D")
        assert await _wait_for(lambda: any("Vitamin D" in s for s in spoken))
        ctrl._handle_json(b'{"t":"btn","name":"done","state":"down"}')
        assert await _wait_for(lambda: any("so I can see it's you" in s for s in spoken))
        assert status_of(eid3) == ReminderStatus.delivered
        # ...but once recognized it works
        ctrl.vision.last_recognized[ctrl.elder_name()] = time.monotonic()
        await _wait_for(ctrl._is_idle)
        ctrl._handle_json(b'{"t":"btn","name":"done","state":"down"}')
        assert await _wait_for(lambda: status_of(eid3) == ReminderStatus.confirmed)
        print("  strict identity: ok")

        # --- 6. repeat exhausted -> missed by timeout
        await _wait_for(ctrl._is_idle)
        eid4 = await asyncio.to_thread(deliver, "Metformin")
        assert await _wait_for(lambda: bool(ctrl.pending) and ctrl.pending[0].attempts == 1)
        rem = ctrl.pending[0]
        rem.attempts = 3
        rem.next_at = time.monotonic() - 1
        assert await _wait_for(lambda: status_of(eid4) == ReminderStatus.missed, 12)
        assert any(e["type"] == "reminder_result" and e["status"] == "missed" and e["by"] == "timeout" for e in events)
        print("  reminder timeout -> missed: ok")

        # --- 7. confirmed from the dashboard -> controller clears its pending state
        await _wait_for(ctrl._is_idle, 15)
        eid5 = await asyncio.to_thread(deliver, "Lisinopril")
        assert await _wait_for(lambda: any(r.event_id == eid5 for r in ctrl.pending))

        def dash_confirm():
            s = SessionLocal()
            try:
                ev = s.get(ReminderEvent, eid5)
                ev.status = ReminderStatus.confirmed
                s.commit()
            finally:
                s.close()

        await asyncio.to_thread(dash_confirm)
        assert await _wait_for(lambda: not any(r.event_id == eid5 for r in ctrl.pending), 5)
        assert any(e["type"] == "reminder_result" and e["by"] == "dashboard" for e in events)
        print("  dashboard confirm clears pending: ok")

        # --- 8. family text message
        await _wait_for(ctrl._is_idle, 15)
        ctrl._task and ctrl._task.cancel()
        await _wait_for(ctrl._is_idle)

        def add_msg():
            s = SessionLocal()
            try:
                m = Message(elder_id=1, sender_name="Priya", content_text="Dinner at 8!")
                s.add(m)
                s.commit()
                return m.id
            finally:
                s.close()

        mid = await asyncio.to_thread(add_msg)
        # held while nobody is in front of the robot...
        ctrl.vision.last_face_time = 0
        await manager.broadcast({"type": "family_message", "message_id": mid, "sender_name": "Priya"})
        await asyncio.sleep(1.5)
        assert "Message from Priya: Dinner at 8!" not in spoken
        # ...and read out as soon as a face appears
        ctrl.vision.last_face_time = time.monotonic() + 3600
        assert await _wait_for(lambda: "Message from Priya: Dinner at 8!" in spoken, 10)

        def played():
            s = SessionLocal()
            try:
                return s.get(Message, mid).played_at is not None
            finally:
                s.close()

        assert await _wait_for(played, 5)
        print("  family message (held until present): ok")

        # --- 8b. several messages while away -> one spoken catch-up
        ctrl.vision.last_face_time = 0
        ids = [await asyncio.to_thread(add_msg) for _ in range(4)]
        for i in ids:
            await manager.broadcast({"type": "family_message", "message_id": i, "sender_name": "Priya"})
        await asyncio.sleep(1.0)
        ctrl.vision.last_face_time = time.monotonic() + 3600
        assert await _wait_for(lambda: any(t.startswith("You have 4 new family messages") for t in spoken), 40), spoken[-3:]

        def all_played():
            s = SessionLocal()
            try:
                return all(s.get(Message, i).played_at is not None for i in ids)
            finally:
                s.close()

        assert await _wait_for(all_played, 5)
        print("  message catch-up digest: ok")

        # --- 9. status shape
        st = ctrl.status()
        for key in ("connected", "port", "fw", "reset", "presence", "person", "face_score", "state", "expression",
                    "pir", "mic_level", "warm", "pending_reminder", "config", "last_seen_at"):
            assert key in st, key
        ctrl._handle_json(b'{"t":"hb","mic":0.12,"spk_buf_ms":0,"up":5,"warm":true}')
        ctrl._handle_json(b'{"t":"pir","left":1,"right":0}')
        assert ctrl.status()["mic_level"] == 0.12 and ctrl.status()["pir"] == {"left": 1, "right": 0}
    finally:
        await ctrl.stop()


def test_controller_with_fake_robot():
    asyncio.run(_controller_scenario())


# ======================================================================== live server (port 8011)
def _free(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def test_server_endpoints():
    import requests

    port = 8011
    assert _free(port), "port 8011 busy"
    env = dict(os.environ)
    env.pop("ROBOT_DISABLE_SERIAL", None)  # real link thread, but pointed at COM99
    env["DATABASE_URL"] = f"sqlite:///{(TMP / 'server.db').as_posix()}"
    env["ROBOT_CONFIG_PATH"] = str(TMP / "server_config.json")
    env["ROBOT_FACES_DIR"] = str(TMP / "server_faces")
    log_path = TMP / "server.log"
    logf = open(log_path, "w")
    proc = subprocess.Popen(
        [PY, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(BACKEND), env=env, stdout=logf, stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(120):
            try:
                if requests.get(f"{base}/api/health", timeout=1).json() == {"status": "ok"}:
                    break
            except Exception:
                time.sleep(0.25)
        else:
            raise AssertionError("server did not start:\n" + log_path.read_text())

        from app.config import settings

        r = requests.post(f"{base}/api/auth/login", json={"email": settings.demo_caregiver_email, "password": settings.demo_caregiver_password})
        assert r.status_code == 200, r.text
        token = r.json()["access_token"]
        H = {"Authorization": f"Bearer {token}"}

        assert requests.get(f"{base}/api/robot/status").status_code in (401, 403)
        assert requests.get(f"{base}/api/robot/status", headers={"Authorization": "Bearer nope"}).status_code == 401
        st = requests.get(f"{base}/api/robot/status", headers=H).json()
        assert st["connected"] is False and st["state"] == "offline" and st["config"]["serial_port"] == "COM99"
        assert requests.get(f"{base}/api/robot/status?token={token}").status_code == 200

        cfg = requests.get(f"{base}/api/robot/config", headers=H).json()
        assert cfg["robot_name"] == "Sunny" and cfg["camera_rotation"] == 270
        r = requests.put(f"{base}/api/robot/config", headers=H, json={"volume": 0.5, "followup_window_s": 5})
        assert r.status_code == 200 and r.json()["volume"] == 0.5
        assert requests.put(f"{base}/api/robot/config", headers=H, json={"volume": 0.9}).status_code == 400
        assert requests.put(f"{base}/api/robot/config", headers=H, json={"camera_rotation": 45}).status_code == 400
        assert requests.put(f"{base}/api/robot/config", headers=H, json={"bogus": 1}).status_code == 400
        r = requests.put(f"{base}/api/robot/config", headers=H, json={"robot_name": "Zzqxw"})
        assert r.status_code == 400 and "vocabulary" in r.json()["detail"], r.text
        r = requests.put(f"{base}/api/robot/config", headers=H, json={"robot_name": "Mitra"})
        assert r.status_code == 200 and r.json()["robot_name"] == "Mitra", r.text
        requests.put(f"{base}/api/robot/config", headers=H, json={"robot_name": "Sunny"})
        r = requests.put(f"{base}/api/robot/config", headers=H, json={"elder_name": "Manan"})
        assert r.status_code == 200
        login = requests.post(f"{base}/api/auth/login", json={"email": settings.demo_caregiver_email, "password": settings.demo_caregiver_password}).json()
        assert login["elder_name"] == "Manan"
        assert json.loads((TMP / "server_config.json").read_text())["volume"] == 0.5

        assert requests.get(f"{base}/api/robot/faces", headers=H).json() == []
        blank = cv2.imencode(".jpg", np.zeros((200, 200, 3), np.uint8))[1].tobytes()
        r = requests.post(f"{base}/api/robot/faces/enroll-upload", headers=H, data={"name": "manan"},
                          files=[("photos", ("a.jpg", blank, "image/jpeg"))])
        assert r.status_code == 200 and r.json()["ok"] is False, r.text
        assert requests.delete(f"{base}/api/robot/faces/nobody", headers=H).status_code == 404

        # robot absent -> actions say 409, not 500
        assert requests.post(f"{base}/api/robot/say", headers=H, json={"text": "hi"}).status_code == 409
        assert requests.post(f"{base}/api/robot/expression", headers=H, json={"name": "nope"}).status_code == 400
        assert requests.post(f"{base}/api/robot/listen", headers=H).status_code == 409

        snap = requests.get(f"{base}/api/robot/snapshot.jpg?token={token}")
        assert snap.status_code == 200 and snap.content[:2] == b"\xff\xd8"
        assert requests.get(f"{base}/api/robot/snapshot.jpg?token=bad").status_code == 401
        with requests.get(f"{base}/api/robot/stream.mjpg?token={token}", stream=True, timeout=5) as s:
            assert s.headers["content-type"].startswith("multipart/x-mixed-replace")
            chunk = next(s.iter_content(4096))
            assert chunk.startswith(b"--frame")

        # existing endpoints still fine
        assert requests.get(f"{base}/api/reminders/medications", headers=H).status_code == 200
        assert requests.get(f"{base}/api/logs/adherence", headers=H).status_code == 200

        # dashboard websocket: robot_state first, bad token rejected
        async def ws_check():
            import websockets

            async with websockets.connect(f"ws://127.0.0.1:{port}/ws/dashboard?token={token}") as ws:
                first = json.loads(await asyncio.wait_for(ws.recv(), 5))
                assert first["type"] == "robot_state" and "status" in first
            try:
                async with websockets.connect(f"ws://127.0.0.1:{port}/ws/dashboard?token=bad") as ws:
                    await asyncio.wait_for(ws.recv(), 3)
                raise AssertionError("bad token accepted")
            except AssertionError:
                raise
            except Exception:
                pass
            async with websockets.connect(f"ws://127.0.0.1:{port}/ws/companion"):
                pass

        asyncio.run(ws_check())
        r = requests.post(f"{base}/api/robot/connect", headers=H, json={"port": "COM98"})
        assert r.status_code == 200
        assert requests.post(f"{base}/api/robot/disconnect", headers=H).status_code == 200
    finally:
        import signal

        graceful = True
        try:
            proc.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
            proc.wait(timeout=20)
        except Exception:
            graceful = False
            proc.kill()
        logf.close()
    text = log_path.read_text(errors="replace")
    assert graceful, "server did not shut down within 20 s"
    assert "Robot controller stopped" in text and "Application shutdown complete" in text, text[-2000:]
    assert "Traceback" not in text, text
    assert "COM12" not in text, "test server touched COM12!"
    print("  server log tail:\n    " + "\n    ".join(text.strip().splitlines()[-6:]))


if __name__ == "__main__":
    tests = [(n, f) for n, f in list(globals().items()) if n.startswith("test_") and callable(f)]
    only = sys.argv[1:]
    failed = 0
    for name, fn in tests:
        if only and not any(o in name for o in only):
            continue
        t0 = time.time()
        try:
            fn()
            print(f"PASS {name} ({time.time() - t0:.1f}s)")
        except Exception:
            failed += 1
            import traceback

            traceback.print_exc()
            print(f"FAIL {name}")
    print(f"\n{'ALL PASSED' if not failed else f'{failed} FAILED'}  (tmp: {TMP})")
    sys.exit(1 if failed else 0)
