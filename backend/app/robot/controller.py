"""Robot controller: asyncio state machine offline|idle|listening|thinking|speaking.

One interaction "flow" runs at a time (self._task). TALK / DONE / POST listen|say preempt the
current flow; wake word, reminders, greetings and family messages only start when idle. A
0.2 s tick loop handles online/offline, reminder repeats/timeouts, arrivals, the camera fps
policy, idle expression and robot_state pushes (<= 5 Hz).
"""

from __future__ import annotations

import asyncio
import collections
import datetime
import json
import logging
import os
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable

import numpy as np
from sqlalchemy import select

from app.config import settings
from app.database import SessionLocal
from app.models import (
    ConversationRole,
    ConversationTurn,
    Elder,
    Medication,
    Message,
    MessageKind,
    ReminderEvent,
    ReminderStatus,
    now_local,
)
from app.robot import audio_dsp, live
from app.robot.audio_dsp import SR, TTSCache, spk_frames
from app.robot.config_store import VOLUME_HARD_CAP, config_store
from app.robot.hub import DashboardHub, HubLogHandler
from app.robot.link import T_JPG, T_JSON, T_LOG, T_MIC, T_SPK, RobotLink
from app.services import apify_service, scheduler as scheduler_service
from app.services.gemini_service import (
    EXPRESSIONS,
    FamilySocialInfo,
    MedicationInfo,
    summarize_messages,
    summarize_social,
    synthesize_speech,
    understand_and_reply,
)
from app.services.ws_manager import manager as companion_manager

log = logging.getLogger("app.robot.controller")

TONES = {"listen", "ding", "hello", "error"}
ICONS = {"none", "pill", "check", "heart"}
LED_OFF = (0, 0, 0)
LED_BLUE = (0, 60, 255)
LED_AMBER = (255, 110, 0)

SPK_FRAME_S = audio_dsp.SPK_FRAME_SAMPLES / SR
SPK_LEAD_S = 1.0
SPK_ABORT_ACK_S = 0.5  # max wait for the robot's spk_done after a spk_stop before speaking again
TICK_S = 0.2
CAM_ACTIVE_HOLD_S = 20.0
IDLE_EXPR_REVERT_S = 8.0
SLEEPY_AFTER_S = 300.0
MAX_FOLLOWUP_TURNS = 6
SOCIAL_RECENT_DAYS = 7  # only family posts this recent are mentioned on greeting
DIGEST_MIN_MESSAGES = 4  # this many waiting messages get one spoken catch-up instead
MESSAGE_REPLAY_WINDOW_MIN = 12 * 60  # unplayed messages this recent are re-queued after a restart


def _setup_console_logging() -> None:
    root = logging.getLogger("app.robot")
    if not any(getattr(h, "_robot_console", False) for h in root.handlers):
        h = logging.StreamHandler(sys.stdout)
        h.setFormatter(logging.Formatter("%(asctime)s [robot] %(levelname)s %(message)s", "%H:%M:%S"))
        h._robot_console = True  # type: ignore[attr-defined]
        root.addHandler(h)
    root.setLevel(logging.INFO)
    root.propagate = False


def _scrub(text: str) -> str:
    key = settings.gemini_api_key
    if key:
        text = text.replace(key, "***")
    return text[:300]


@dataclass
class PendingReminder:
    event_id: int
    medication_name: str
    dosage: str
    attempts: int = 0
    next_at: float = 0.0  # monotonic time of the next attempt (or timeout after the last)

    def as_status(self) -> dict:
        return {
            "event_id": self.event_id,
            "medication_name": self.medication_name,
            "dosage": self.dosage,
            "attempt": self.attempts,
        }


class Controller:
    def __init__(self) -> None:
        self.config = config_store
        self.hub = DashboardHub()
        self.tts = TTSCache()
        self.link = RobotLink(
            get_config=self.config.all,
            on_frame=self._on_frame,
            on_connection=self._on_connection,
            make_cfg=self._make_cfg,
        )
        self.vision = None  # VisionWorker, created in start()
        self.mic = None  # MicPipeline, created in start()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.started = False

        self.online = False
        self.state = "offline"
        self.expression = "neutral"
        self._expr_time = 0.0
        self._led: tuple[int, int, int] | None = None
        self.fw: str | None = None
        self.reset_reason: str | None = None
        self.pir = {"left": 0, "right": 0}
        self.mic_level = 0.0
        self.warm = False
        self._last_rx_wall = 0.0

        self._task: asyncio.Task | None = None
        self._task_name = ""
        self._tick_task: asyncio.Task | None = None
        self._spk_done: asyncio.Event | None = None
        self._spk_stop_at = 0.0  # monotonic time of the last spk_stop (0 = none pending)
        self._talk_held = False

        self.pending: list[PendingReminder] = []
        self._jobs: collections.deque[tuple[str, Any]] = collections.deque(maxlen=20)
        self._person_last_seen: dict[str, float] = {}
        self._greeted_at: dict[str, float] = {}
        self._arrival: tuple[str, float] | None = None
        self._cam_fps = 2
        self._after_reply: tuple[str, dict | None] | None = None
        self._cam_active_at = 0.0
        self._last_state_json = ""
        self._last_db_poll = 0.0
        self._elder_name_db = ""
        self._last_attention = time.monotonic()

    # ================================================================= lifecycle
    async def start(self) -> None:
        if self.started:
            return
        _setup_console_logging()
        self.loop = asyncio.get_running_loop()
        self.hub.bind_loop(self.loop)
        logging.getLogger("app.robot").addHandler(HubLogHandler(self.hub))
        self._spk_done = asyncio.Event()
        self._live_expr_after: str | None = None
        companion_manager.bind_loop(self.loop)
        companion_manager.add_listener(self._on_companion_event)
        scheduler_service.add_reminder_listener(self._on_reminder_threadsafe)

        from app.robot.mic import MicPipeline
        from app.robot.vision import VisionWorker

        self.vision = await asyncio.to_thread(
            VisionWorker, self.config.all, self._send_look_threadsafe, self._on_vision_event
        )
        self.mic = MicPipeline(self.config.all, self._on_wake_threadsafe)
        await asyncio.to_thread(self._sync_elder_name_startup)
        await asyncio.to_thread(self._load_open_reminders)
        self.vision.start()
        self.mic.start()
        if os.environ.get("ROBOT_DISABLE_SERIAL") != "1":
            self.link.start()
        self._tick_task = asyncio.create_task(self._tick_loop())
        self.started = True
        log.info(
            "Robot controller started (port=%s, robot_name=%s)",
            self.config.get("serial_port"),
            self.config.get("robot_name"),
        )

    async def stop(self) -> None:
        if not self.started:
            return
        self.started = False
        scheduler_service.remove_reminder_listener(self._on_reminder_threadsafe)
        for t in (self._tick_task, self._task):
            if t is not None and not t.done():
                t.cancel()
        for t in (self._tick_task, self._task):
            if t is not None:
                try:
                    await asyncio.wait_for(asyncio.gather(t, return_exceptions=True), 3)
                except Exception:
                    pass
        await asyncio.to_thread(self.link.stop)
        if self.mic:
            await asyncio.to_thread(self.mic.stop)
        if self.vision:
            await asyncio.to_thread(self.vision.stop)
        log.info("Robot controller stopped")

    # ================================================================= robot output helpers
    def _make_cfg(self) -> dict:
        cfg = self.config.all()
        return {
            "volume": min(float(cfg["volume"]), VOLUME_HARD_CAP),
            "mic_gain": cfg["mic_gain"],
            "pir_swap": bool(cfg["pir_swap"]),
            "cam_fps": self._cam_fps,
            "led": bool(cfg["led_enabled"]),
        }

    def send(self, msg: dict) -> bool:
        return self.link.send_json(msg)

    def set_expression(self, name: str) -> None:
        if name not in EXPRESSIONS:
            name = "neutral"
        self.expression = name
        self._expr_time = time.monotonic()
        self.send({"t": "expr", "name": name})

    def tone(self, name: str) -> None:
        if name in TONES:
            self.send({"t": "tone", "name": name})

    def text(self, line1: str, line2: str = "", icon: str = "none", ms: int = 4000) -> None:
        self.send(
            {
                "t": "text",
                "line1": line1[:24],
                "line2": line2[:24],
                "icon": icon if icon in ICONS else "none",
                "ms": int(ms),
            }
        )

    def look(self, x: float) -> None:
        self.send({"t": "look", "x": round(max(-1.0, min(1.0, float(x))), 2)})

    def led(self, rgb: tuple[int, int, int]) -> None:
        if not self.config.get("led_enabled"):
            rgb = LED_OFF
        if rgb == self._led:
            return
        if self.send({"t": "led", "r": rgb[0], "g": rgb[1], "b": rgb[2]}):
            self._led = rgb

    def _base_led(self) -> tuple[int, int, int]:
        return LED_AMBER if any(r.attempts > 0 for r in self.pending) else LED_OFF

    def _send_look_threadsafe(self, x: float) -> None:
        # called from the vision thread; link.send_json is thread-safe
        if self.online:
            self.link.send_json({"t": "look", "x": x})

    # ================================================================= incoming (serial thread)
    def _on_frame(self, ftype: int, payload: bytes) -> None:
        self._last_rx_wall = time.time()
        if ftype == T_MIC:
            if self.mic is not None:
                self.mic.push(payload)
        elif ftype == T_JPG:
            if self.vision is not None:
                self.vision.submit(payload)
        elif ftype == T_JSON:
            if self.loop is not None:
                self.loop.call_soon_threadsafe(self._handle_json, payload)
        elif ftype == T_LOG:
            line = payload.decode("utf-8", "replace").strip()
            if line:
                log.info("robot> %s", line[:200])

    def _on_connection(self, opened: bool) -> None:
        # serial thread; the tick loop derives online/offline from link.robot_alive
        if not opened:
            self._led = None

    def _handle_json(self, payload: bytes) -> None:
        try:
            msg = json.loads(payload)
        except ValueError:
            return
        t = msg.get("t")
        if t == "hb":
            self.mic_level = float(msg.get("mic", 0.0) or 0.0)
            self.warm = bool(msg.get("warm", self.warm))
        elif t == "hello":
            self.fw = msg.get("fw")
            reset = msg.get("reset")
            if reset != self.reset_reason and reset in ("BROWNOUT", "PANIC", "WDT"):
                log.warning("Robot reset reason: %s (check the power supply)", reset)
            self.reset_reason = reset
            self._led = None
        elif t == "btn":
            self._on_button(str(msg.get("name")), str(msg.get("state")))
        elif t == "pir":
            self._on_pir(int(msg.get("left", 0) or 0), int(msg.get("right", 0) or 0))
        elif t == "spk_done":
            if self._spk_done is not None:
                self._spk_done.set()
        elif t == "pong":
            pass

    def _on_button(self, name: str, state: str) -> None:
        log.info("Button %s %s", name.upper(), state)
        if name == "talk":
            if state == "down":
                self._talk_held = True
                if self.online:
                    self.start_flow("talk", lambda: self._listen_flow(hold=True), preempt=True)
            elif state == "up":
                self._talk_held = False
                if self.mic is not None:
                    self.mic.release_hold()
        elif name == "done" and state == "down":
            if self.online:
                self.start_flow("done", self._done_flow, preempt=True)

    def _on_pir(self, left: int, right: int) -> None:
        self.pir = {"left": left, "right": right}
        if not self.config.get("pir_enabled") or not (left or right):
            return
        self._mark_attention()
        if self.vision is not None and not self.vision.presence(1.5) and self._is_idle():
            self.look(-0.7 if (left and not right) else 0.7 if (right and not left) else 0.0)

    def _mark_attention(self) -> None:
        self._cam_active_at = time.monotonic()
        self._last_attention = time.monotonic()

    # ================================================================= other threads -> loop
    def _on_wake_threadsafe(self, hit, preroll: list[bytes]) -> None:
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self._on_wake, hit, preroll)

    def _on_wake(self, hit, preroll: list[bytes]) -> None:
        if not self.online or not self._is_idle():
            return
        self.hub.publish({"type": "wake", "phrase": hit.phrase})
        self.start_flow("wake", lambda: self._listen_flow(preroll=preroll), preempt=False)

    def _on_vision_event(self, kind: str, data: dict) -> None:
        self.hub.publish_threadsafe({"type": kind, **data})

    def _on_reminder_threadsafe(self, payload: dict) -> None:
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self._add_reminder, payload)

    def _add_reminder(self, payload: dict) -> None:
        eid = int(payload["event_id"])
        if any(r.event_id == eid for r in self.pending):
            return
        self.pending.append(
            PendingReminder(eid, str(payload.get("medication_name") or ""), str(payload.get("dosage") or ""))
        )
        log.info("Reminder fired: %s %s (event %d)", payload.get("medication_name"), payload.get("dosage") or "", eid)

    def _on_companion_event(self, event: dict) -> None:
        if event.get("type") == "family_message" and event.get("message_id") is not None:
            self._queue_job("message", int(event["message_id"]))

    def _queue_job(self, kind: str, arg: Any) -> None:
        if (kind, arg) not in self._jobs:
            self._jobs.append((kind, arg))

    # ================================================================= flows
    def _is_idle(self) -> bool:
        return self._task is None or self._task.done()

    def start_flow(self, name: str, factory: Callable[[], Any], preempt: bool = False) -> bool:
        prev = self._task
        if prev is not None and not prev.done():
            if not preempt:
                return False
            prev.cancel()
        else:
            prev = None
        self._task_name = name
        self._task = asyncio.create_task(self._run_flow(name, factory, prev))
        return True

    async def _run_flow(self, name: str, factory: Callable[[], Any], prev: asyncio.Task | None) -> None:
        if prev is not None:
            await asyncio.wait({prev}, timeout=3)
        if self.mic is not None:
            self.mic.set_wake_paused(True)
        try:
            await factory()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("Flow '%s' failed: %s", name, _scrub(str(exc)))
        finally:
            if self.mic is not None:
                self.mic.cancel_capture()
            if asyncio.current_task() is self._task:
                self.state = "idle" if self.online else "offline"
                self.led(self._base_led())

    async def _tts(self, text: str) -> np.ndarray | None:
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(self.tts.synth, text, settings.gemini_tts_voice, synthesize_speech), 30
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.error("Text-to-speech failed: %s", _scrub(f"{exc.__class__.__name__}: {exc}"))
            return None

    async def say(self, text: str, expression: str | None = None, overlay: bool = True) -> bool:
        """Speak `text` (TTS) with 'talking' eyes, then show `expression` (or the previous one)."""
        text = text.strip()
        if not text:
            return False
        if expression:
            self.set_expression(expression)
        pcm = await self._tts(text)
        if pcm is None:
            # No voice (no key / network): at least show it and beep.
            self.tone("error")
            if overlay:
                self.text(text[:24], text[24:48], ms=6000)
            return False
        log.info("Speaking: %s", text[:120])
        await self.play(pcm, expression_after=expression)
        return True

    def _abort_playback(self) -> None:
        """spk_stop + drop queued audio. The robot answers with a spk_done; remember when we
        asked so _spk_begin can wait for it instead of mistaking it for the next playback's."""
        self.send({"t": "spk_stop"})
        self.link.flush_speaker()
        self._spk_stop_at = time.monotonic()

    async def _spk_begin(self) -> None:
        """Clear the done flag and send spk_start, first giving the robot a moment to answer a
        just-sent spk_stop (otherwise its late spk_done would cut the new playback short)."""
        assert self._spk_done is not None
        if self._spk_stop_at:
            wait = SPK_ABORT_ACK_S - (time.monotonic() - self._spk_stop_at)
            if wait > 0 and not self._spk_done.is_set():
                try:
                    await asyncio.wait_for(self._spk_done.wait(), wait)
                except asyncio.TimeoutError:
                    pass
            self._spk_stop_at = 0.0
        self._spk_done.clear()
        self.send({"t": "spk_start"})

    async def play(self, pcm: np.ndarray, expression_after: str | None = None) -> None:
        assert self._spk_done is not None
        prev_expr = self.expression
        self.state = "speaking"
        self.set_expression("talking")
        frames = spk_frames(pcm)
        duration = len(pcm) / SR
        loop = asyncio.get_running_loop()
        aborted = False
        started = False
        try:
            await self._spk_begin()
            started = True
            t0 = loop.time()
            for i, frame in enumerate(frames):
                if self._spk_done.is_set():  # robot aborted locally (TALK pressed)
                    aborted = True
                    break
                delay = t0 + i * SPK_FRAME_S - SPK_LEAD_S - loop.time()
                if delay > 0:
                    await asyncio.sleep(delay)
                self.link.send_frame(T_SPK, frame)
            if not aborted:
                self.send({"t": "spk_end"})
                remaining = max(0.0, t0 + duration - loop.time())
                try:
                    await asyncio.wait_for(self._spk_done.wait(), remaining + 3.0)
                except asyncio.TimeoutError:
                    log.warning("No spk_done from robot (timeout)")
        except asyncio.CancelledError:
            if started:
                self._abort_playback()
            raise
        finally:
            self.set_expression(expression_after or (prev_expr if prev_expr != "talking" else "neutral"))
            if self.state == "speaking":
                self.state = "idle" if self.online else "offline"

    # ---------------------------------------------------------------- listening / conversation
    async def _capture(self, hold: bool, start_timeout_s: float, preroll: list[bytes] | None = None) -> np.ndarray | None:
        assert self.mic is not None and self.loop is not None
        started = asyncio.Event()
        fut = self.mic.start_capture(
            self.loop,
            mode="hold" if hold else "vad",
            start_timeout_s=start_timeout_s,
            is_held=(lambda: self._talk_held) if hold else None,
            on_speech_start=started.set,
            preroll=preroll,
        )
        try:
            # Wall-clock limits too, in case mic frames stop arriving (robot muted / unplugged).
            if not hold:
                done, _ = await asyncio.wait({fut}, timeout=start_timeout_s + 0.5)
                if not done and not started.is_set():
                    return None
            return await asyncio.wait_for(fut, 15.0)
        except asyncio.TimeoutError:
            return None
        finally:
            if not fut.done():
                self.mic.cancel_capture()

    async def _listen_flow(self, hold: bool = False, preroll: list[bytes] | None = None) -> None:
        self.state = "listening"
        self.tone("listen")
        self.set_expression("listening")
        self.led(LED_BLUE)
        log.info("Listening (%s)", "TALK held" if hold else "speak now")
        pcm = await self._capture(hold, 6.0, preroll)
        if pcm is None:
            log.info("Nothing heard")
            self.set_expression("neutral")
            return
        await self._conversation(pcm)

    async def _followup_capture(self) -> np.ndarray | None:
        window = float(self.config.get("followup_window_s") or 0)
        if window <= 0 or not self.online:
            return None
        self.state = "listening"
        self.set_expression("listening")
        self.led(LED_BLUE)
        pcm = await self._capture(False, window)
        if pcm is None:
            self.set_expression("neutral")
            self.led(self._base_led())
        return pcm

    async def _conversation(self, pcm: np.ndarray | None) -> None:
        turns = 0
        while pcm is not None and turns < MAX_FOLLOWUP_TURNS:
            turns += 1
            self._after_reply = None
            heard = await self._converse_once(pcm)
            action, self._after_reply = self._after_reply, None
            if action is not None:
                await self._run_after_reply(action)
            if not heard:
                break
            pcm = await self._followup_capture()

    # ---------------------------------------------------------------- WhatsApp (elder -> family)
    @staticmethod
    def _wa_send(body: dict) -> tuple[bool, str]:
        import httpx

        try:
            resp = httpx.post(f"{settings.whatsapp_bridge_url}/send", json=body, timeout=40.0)
            data = resp.json() if resp.content else {}
        except (httpx.HTTPError, ValueError):
            return False, "The WhatsApp link is not running right now."
        if resp.status_code >= 400:
            return False, str(data.get("detail") or "WhatsApp could not send it.")
        return True, str(data.get("group") or "the family group")

    @staticmethod
    def _find_voice_note(elder_id: int, person_name: str | None) -> dict | None:
        db = SessionLocal()
        try:
            rows = db.execute(
                select(Message)
                .where(Message.elder_id == elder_id, Message.kind == MessageKind.audio, Message.audio_path.is_not(None))
                .order_by(Message.id.desc())
                .limit(30)
            ).scalars().all()
            rows = [m for m in rows if (settings.audio_upload_dir / m.audio_path).exists()]
            if not rows:
                return None
            pick = rows[0]
            words = [w for w in (person_name or "").lower().split() if len(w) > 2]
            for m in rows:
                if words and any(w in m.sender_name.lower() for w in words):
                    pick = m
                    break
            return {
                "id": pick.id,
                "sender": pick.sender_name,
                "when": pick.created_at.strftime("%b %d, %I:%M %p") if pick.created_at else "",
                "path": str(settings.audio_upload_dir / pick.audio_path),
            }
        finally:
            db.close()

    async def _whatsapp_tool(self, name: str, args: dict, ctx: dict) -> dict:
        if name == "send_family_message":
            text = " ".join(str(args.get("text") or "").split())[:1000]
            if not text:
                return {"sent": False, "reason": "The message was empty."}
            ok, detail = await asyncio.to_thread(self._wa_send, {"text": text})
            log.info("WhatsApp text to family: %s (%s)", "sent" if ok else "NOT sent", detail)
            if ok:
                self.hub.publish({"type": "whatsapp_sent", "kind": "text", "text": text, "group": detail})
                return {"sent": True, "group": detail}
            return {"sent": False, "reason": detail}
        if name == "record_voice_message":
            self._after_reply = ("record", None)
            return {"ok": True, "next": "Recording starts right after you finish speaking. Say one short sentence."}
        if name == "play_family_voice_note":
            person = str(args.get("person_name") or "") or None
            found = await asyncio.to_thread(self._find_voice_note, ctx["elder_id"], person)
            if found is None:
                return {"found": False, "reason": "No family voice notes have arrived yet."}
            self._after_reply = ("play", found)
            return {"found": True, "from": found["sender"], "received": found["when"]}
        if name == "play_melody":
            song = str(args.get("song") or "")
            if song not in audio_dsp.MELODIES:
                return {"ok": False, "reason": "I don't have that tune."}
            self._after_reply = ("melody", {"song": song})
            return {"ok": True, "next": "The tune plays right after you finish singing."}
        return {"ok": False, "error": "unknown tool"}

    async def _run_after_reply(self, action: tuple[str, dict | None]) -> None:
        kind, data = action
        if kind == "melody" and data:
            log.info("Playing melody: %s", data["song"])
            self.text("Playing", data["song"].replace("_", " ").title(), icon="heart", ms=8000)
            pcm = await asyncio.to_thread(audio_dsp.melody, data["song"])
            await self.play(pcm, expression_after="happy")
            return
        if kind == "play" and data:
            try:
                pcm = await asyncio.to_thread(audio_dsp.decode_audio_file, data["path"])
            except Exception as exc:
                log.warning("Could not decode voice note: %s", exc.__class__.__name__)
                pcm = None
            if pcm is None or not pcm.size:
                await self.say("I'm sorry, I couldn't play that voice note.", expression="sad")
                return
            log.info("Playing voice note %d from %s on request", data["id"], data["sender"])
            self.text("Voice note from", data["sender"], icon="heart", ms=6000)
            await self.play(pcm, expression_after="happy")
            return
        if kind == "record":
            self.state = "listening"
            self.tone("listen")
            self.set_expression("listening")
            self.led(LED_BLUE)
            self.text("Recording", "speak now", icon="heart", ms=8000)
            log.info("Recording a voice message for the family")
            pcm = await self._capture(False, 8.0)
            if pcm is None or len(pcm) < SR // 2:
                await self.say("I didn't hear anything, so I haven't sent a message.", expression="neutral")
                return
            self.state = "thinking"
            self.set_expression("thinking")
            try:
                wav = await asyncio.to_thread(audio_dsp.prepare_utterance, pcm)
                x, _ = audio_dsp.read_wav(wav)
                ogg = await asyncio.to_thread(audio_dsp.encode_ogg_opus, audio_dsp.float_to_int16(x))
                import base64

                ok, detail = await asyncio.to_thread(
                    self._wa_send, {"audio_b64": base64.b64encode(ogg).decode("ascii")}
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                ok, detail = False, exc.__class__.__name__
            log.info("WhatsApp voice note to family (%.1f s): %s (%s)", len(pcm) / SR, "sent" if ok else "NOT sent", detail)
            if ok:
                self.hub.publish({"type": "whatsapp_sent", "kind": "audio", "group": detail})
                self.tone("ding")
                await self.say("Done. Your voice message is on its way to the family.", expression="happy")
            else:
                await self.say("I'm sorry, I couldn't send your voice message just now.", expression="sad")

    def _load_context(self) -> dict:
        db = SessionLocal()
        try:
            elder = db.execute(select(Elder)).scalars().first()
            if elder is None:
                raise RuntimeError("No elder in the database")
            rows = (
                db.execute(
                    select(ConversationTurn)
                    .where(ConversationTurn.elder_id == elder.id)
                    .order_by(ConversationTurn.created_at.desc())
                    .limit(10)
                )
                .scalars()
                .all()
            )
            meds = (
                db.execute(select(Medication).where(Medication.elder_id == elder.id, Medication.active.is_(True)))
                .scalars()
                .all()
            )
            updates = apify_service.get_recent_family_updates(db, elder.id, limit=5)
            return {
                "elder_id": elder.id,
                "elder_name": self.config.get("elder_name") or elder.name,
                "history": [(r.role.value, r.content_text) for r in reversed(rows)],
                "meds": [MedicationInfo(name=m.name, dosage=m.dosage, schedule_times=m.schedule_times) for m in meds],
                "family_updates": [
                    FamilySocialInfo(
                        member_name=u.member_name,
                        relationship_label=u.relationship_label,
                        summary=u.summary,
                        posted_date=u.posted_at.strftime("%b %d") if u.posted_at else "",
                    )
                    for u in updates
                ],
            }
        finally:
            db.close()

    def _save_turns(self, elder_id: int, transcript: str | None, reply: str) -> None:
        db = SessionLocal()
        try:
            if transcript:
                db.add(ConversationTurn(elder_id=elder_id, role=ConversationRole.user, content_text=transcript))
            db.add(ConversationTurn(elder_id=elder_id, role=ConversationRole.assistant, content_text=reply))
            db.commit()
        finally:
            db.close()

    def current_person(self) -> str | None:
        v = self.vision
        if v is None or not v.presence(float(self.config.get("presence_timeout_s") or 8)):
            return None
        return v.person

    def _speaker_label(self) -> str:
        person = self.current_person()
        if person:
            return person
        if self.vision is not None and self.vision.presence(float(self.config.get("presence_timeout_s") or 8)):
            return "unrecognized person"
        return "unrecognized person (no face visible)"

    def _active_reminder(self) -> PendingReminder | None:
        return self.pending[0] if self.pending else None

    async def _converse_once(self, pcm: np.ndarray) -> bool:
        self.state = "thinking"
        self.set_expression("thinking")
        self.led(self._base_led())
        log.info("Thinking (%.1f s of audio)", len(pcm) / SR)
        wav = await asyncio.to_thread(audio_dsp.prepare_utterance, pcm)
        ctx = await asyncio.to_thread(self._load_context)
        rem = self._active_reminder()
        pending_text = None
        if rem is not None:
            pending_text = rem.medication_name + (f", {rem.dosage}" if rem.dosage else "")
        if settings.gemini_live_model and settings.gemini_api_key:
            heard = await self._converse_live(wav, ctx, rem, pending_text)
            if heard is not None:
                return heard
            log.warning("Falling back to the understand + TTS pipeline")
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(
                    understand_and_reply,
                    wav,
                    "audio/wav",
                    ctx["history"],
                    ctx["elder_name"],
                    ctx["meds"],
                    robot_name=self.config.get("robot_name"),
                    speaker=self._speaker_label(),
                    pending_reminder=pending_text,
                    family_updates=ctx.get("family_updates"),
                ),
                45,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.error("Gemini conversation failed: %s", _scrub(f"{exc.__class__.__name__}: {exc}"))
            self.set_expression("sad")
            self.tone("error")
            self.text("Sorry, I can't", "think right now", ms=5000)
            return False

        person = self.current_person()
        if result.heard_speech:
            log.info("Transcript (%s): %s", person or "unknown", result.transcript[:200])
            self.hub.publish({"type": "transcript", "text": result.transcript, "person": person})
        else:
            log.info("No clear speech in the clip")

        reply, expr = result.reply_text, result.expression
        confirmed_rem = None
        if result.heard_speech and result.confirms_pending_reminder and rem is not None:
            if self.identity_ok():
                confirmed_rem = rem
                await self.confirm_reminder(rem, by="voice")
            else:
                reply = f"Please come in front of me so I can see it's you, {self.elder_name()}."
                expr = "neutral"
                log.info("Voice confirmation refused: elder not recognized recently")

        await asyncio.to_thread(self._save_turns, ctx["elder_id"], result.transcript if result.heard_speech else None, reply)
        self.hub.publish({"type": "reply", "text": reply, "expression": expr})
        if confirmed_rem is not None:
            self.tone("ding")
            self.text("Well done!", confirmed_rem.medication_name, icon="check", ms=4000)
        await self.say(reply, expression=expr)
        return result.heard_speech

    async def _converse_live(
        self, wav: bytes, ctx: dict, rem: PendingReminder | None, pending_text: str | None
    ) -> bool | None:
        """One turn over Gemini Live with the reply streamed to the speaker as it arrives.
        Returns whether speech was heard, or None if Live failed before any audio played."""
        x, _ = audio_dsp.read_wav(wav)
        pcm = audio_dsp.float_to_int16(x)
        instruction = live.build_instruction(
            self.config.get("robot_name"),
            ctx["elder_name"],
            ctx["meds"],
            self._speaker_label(),
            pending_text,
            ctx["history"],
            family_updates=ctx.get("family_updates"),
        )
        queue: asyncio.Queue[np.ndarray | None] = asyncio.Queue()
        self._live_expr_after = None
        player = asyncio.create_task(self._play_stream(queue))
        confirmed: list[PendingReminder] = []

        def on_expression(name: str) -> None:
            self._live_expr_after = name

        async def on_confirm() -> dict:
            if rem is None:
                return {"recorded": False, "reason": "There is no pending medicine reminder."}
            if not self.identity_ok():
                log.info("Voice confirmation refused: elder not recognized recently")
                return {
                    "recorded": False,
                    "reason": (
                        f"Not recorded: {self.elder_name()} is not visible to the camera. Ask "
                        "them to come in front of you so you can see it's them."
                    ),
                }
            await self.confirm_reminder(rem, by="voice")
            confirmed.append(rem)
            return {"recorded": True}

        async def on_family_updates(person_name: str | None) -> dict:
            def _fetch() -> list[dict]:
                db = SessionLocal()
                try:
                    updates = apify_service.get_recent_family_updates(
                        db, ctx["elder_id"], person_name=person_name, limit=4
                    )
                    if not updates and person_name:
                        # Speech-to-text often spells names differently ("Ria" for "Riya"):
                        # hand Gemini everything recent and let it pick the right person.
                        updates = apify_service.get_recent_family_updates(db, ctx["elder_id"], limit=4)
                    return [
                        {
                            "member": u.member_name,
                            "relationship": u.relationship_label,
                            "posted": u.posted_at.strftime("%b %d") if u.posted_at else "",
                            "summary": u.summary,
                        }
                        for u in updates
                    ]
                finally:
                    db.close()

            def _messages() -> list[dict]:
                db = SessionLocal()
                try:
                    rows = db.execute(
                        select(Message)
                        .where(Message.elder_id == ctx["elder_id"])
                        .order_by(Message.id.desc())
                        .limit(8)
                    ).scalars().all()
                    return [
                        {
                            "from": m.sender_name,
                            "when": m.created_at.strftime("%b %d %I:%M %p") if m.created_at else "",
                            "text": (m.content_text or "(voice note)")[:300],
                        }
                        for m in reversed(rows)
                    ]
                finally:
                    db.close()

            items = await asyncio.to_thread(_fetch)
            msgs = await asyncio.to_thread(_messages)
            return {"instagram_updates": items, "whatsapp_and_family_messages": msgs}

        try:
            res = await asyncio.wait_for(
                live.live_turn(
                    pcm,
                    instruction,
                    with_confirm=rem is not None,
                    on_audio=queue.put_nowait,
                    on_expression=on_expression,
                    on_confirm=on_confirm,
                    on_family_updates=on_family_updates,
                    on_tool=lambda name, args: self._whatsapp_tool(name, args, ctx),
                ),
                90,
            )
        except asyncio.CancelledError:
            player.cancel()
            raise
        except Exception as exc:
            queue.put_nowait(None)
            played = await player
            log.error("Gemini Live failed: %s", _scrub(f"{exc.__class__.__name__}: {exc}"))
            return True if played else None
        queue.put_nowait(None)
        await player

        heard = bool(res.transcript)
        if not heard and res.audio_s == 0:
            self.set_expression("neutral")
        person = self.current_person()
        if heard:
            log.info("Transcript (%s): %s", person or "unknown", res.transcript[:200])
            self.hub.publish({"type": "transcript", "text": res.transcript, "person": person})
        log.info("Replied (live, %.1f s audio, tools=%s): %s", res.audio_s, res.tool_calls, res.reply_text[:160])
        if res.reply_text:
            self.hub.publish({"type": "reply", "text": res.reply_text, "expression": res.expression})
            await asyncio.to_thread(
                self._save_turns, ctx["elder_id"], res.transcript if heard else None, res.reply_text
            )
        if confirmed:
            self.tone("ding")
            self.text("Well done!", confirmed[0].medication_name, icon="check", ms=4000)
        return heard or res.audio_s > 0

    async def _play_stream(self, queue: asyncio.Queue) -> bool:
        """Speaker playback fed by a queue of int16 16 kHz chunks (None = end). Starts once
        ~250 ms is buffered, then paces SPK frames like play(). Returns whether anything played."""
        assert self._spk_done is not None
        loop = asyncio.get_running_loop()
        frame = audio_dsp.SPK_FRAME_SAMPLES
        buf = np.zeros(0, dtype=np.int16)
        prev_expr = self.expression
        started = False
        sent = 0
        t0 = 0.0
        try:
            while True:
                chunk = await queue.get()
                end = chunk is None
                if not end and chunk.size:
                    buf = np.concatenate([buf, chunk])
                if not started:
                    if not end and buf.size < int(0.5 * SR):
                        continue
                    if buf.size == 0:
                        return False
                    await self._spk_begin()
                    started = True
                    self.state = "speaking"
                    self.set_expression("talking")
                    t0 = loop.time()
                n = buf.size if end else (buf.size // frame) * frame
                for i in range(0, n, frame):
                    if self._spk_done.is_set():  # robot aborted locally (TALK pressed)
                        return True
                    delay = t0 + sent / SR - SPK_LEAD_S - loop.time()
                    if delay > 0:
                        await asyncio.sleep(delay)
                    part = buf[i : min(i + frame, n)]
                    self.link.send_frame(T_SPK, part.astype("<i2").tobytes())
                    sent += part.size
                buf = buf[n:]
                if end:
                    break
            self.send({"t": "spk_end"})
            remaining = max(0.0, t0 + sent / SR - loop.time())
            try:
                await asyncio.wait_for(self._spk_done.wait(), remaining + 3.0)
            except asyncio.TimeoutError:
                log.warning("No spk_done from robot (timeout)")
            return True
        except asyncio.CancelledError:
            if started:
                self._abort_playback()
            raise
        finally:
            if started:
                after = self._live_expr_after or (prev_expr if prev_expr not in ("talking", "thinking") else "happy")
                self.set_expression(after)
                if self.state == "speaking":
                    self.state = "idle" if self.online else "offline"

    # ---------------------------------------------------------------- reminders
    def elder_name(self) -> str:
        return self.config.get("elder_name") or self._elder_name_db or "friend"

    def identity_ok(self) -> bool:
        if not self.config.get("strict_identity"):
            return True
        if self.vision is None:
            return True
        names = self.vision.faces.names()
        if not names:
            return True
        grace = float(self.config.get("identity_grace_s") or 90)
        elder = self.elder_name().lower()
        match = next((n for n in names if n.lower() == elder), None)
        if match is not None:
            return self.vision.seen_within(match, grace)
        return any(self.vision.seen_within(n, grace) for n in names)

    def reminder_text(self, rem: PendingReminder) -> str:
        dosage = f", {rem.dosage}" if rem.dosage else ""
        return (
            f"{self.elder_name()}, it's time for your {rem.medication_name}{dosage}. "
            "Have you taken it? Press the DONE button or tell me."
        )

    async def _reminder_flow(self, rem: PendingReminder, count: bool = True) -> None:
        max_attempts = int(self.config.get("reminder_max_attempts") or 3)
        if count and rem.attempts < max_attempts:
            rem.attempts += 1
            rem.next_at = time.monotonic() + float(self.config.get("reminder_repeat_minutes") or 2) * 60
        log.info("Reminder attempt %d/%d: %s", rem.attempts, max_attempts, rem.medication_name)
        self.hub.publish({"type": "reminder_due", **rem.as_status()})
        self.led(LED_AMBER)
        self.text(rem.medication_name, rem.dosage, icon="pill", ms=20000)
        self.set_expression("happy")
        await self.say(self.reminder_text(rem), expression="neutral")
        if rem in self.pending:
            # let them answer by voice without the wake word
            await self._conversation(await self._followup_capture())

    async def _done_flow(self) -> None:
        rem = self._active_reminder()
        if rem is None:
            self.tone("ding")
            self.set_expression("happy")
            return
        if not self.identity_ok():
            log.info("DONE refused: elder not recognized recently")
            await self.say(f"Please come in front of me so I can see it's you, {self.elder_name()}.", expression="neutral")
            return
        await self.confirm_reminder(rem, by="button")
        self.tone("ding")
        self.text("Well done!", rem.medication_name, icon="check", ms=4000)
        self.set_expression("happy")
        await asyncio.sleep(0.3)
        await self.say("Thank you, well done!", expression="happy")

    @staticmethod
    def _db_set_status(event_id: int, status: ReminderStatus, only_if_open: bool) -> bool:
        db = SessionLocal()
        try:
            event = db.get(ReminderEvent, event_id)
            if event is None:
                return False
            if only_if_open and (event.status != ReminderStatus.delivered or event.responded_at is not None):
                return False
            event.status = status
            if status == ReminderStatus.confirmed:
                event.responded_at = now_local()  # same update as POST /events/{id}/confirm
            db.commit()
            return True
        finally:
            db.close()

    async def confirm_reminder(self, rem: PendingReminder, by: str) -> None:
        if rem in self.pending:
            self.pending.remove(rem)  # before the await, so the DB poller can't report it too
        await asyncio.to_thread(self._db_set_status, rem.event_id, ReminderStatus.confirmed, False)
        log.info("Reminder confirmed by %s: %s (event %d)", by, rem.medication_name, rem.event_id)
        self.hub.publish({"type": "reminder_result", "event_id": rem.event_id, "status": "confirmed", "by": by})
        if not self.pending:
            self.led(LED_OFF)

    async def _timeout_reminder(self, rem: PendingReminder) -> None:
        if rem in self.pending:
            self.pending.remove(rem)
        changed = await asyncio.to_thread(self._db_set_status, rem.event_id, ReminderStatus.missed, True)
        if changed:
            log.info("Reminder missed (no confirmation): %s (event %d)", rem.medication_name, rem.event_id)
            self.hub.publish({"type": "reminder_result", "event_id": rem.event_id, "status": "missed", "by": "timeout"})
        if not self.pending:
            self.led(LED_OFF)

    def _load_open_reminders(self) -> None:
        cutoff = now_local() - datetime.timedelta(minutes=settings.reminder_missed_after_minutes)
        db = SessionLocal()
        try:
            rows = db.execute(
                select(ReminderEvent, Medication)
                .join(Medication, ReminderEvent.medication_id == Medication.id)
                .where(
                    ReminderEvent.status == ReminderStatus.delivered,
                    ReminderEvent.responded_at.is_(None),
                    ReminderEvent.delivered_at >= cutoff,
                )
                .order_by(ReminderEvent.scheduled_for)
            ).all()
        finally:
            db.close()
        for ev, med in rows:
            payload = {"event_id": ev.id, "medication_name": med.name, "dosage": med.dosage}
            if self.loop is not None:
                self.loop.call_soon_threadsafe(self._add_reminder, payload)

    def _poll_db(self) -> dict:
        """Thread: statuses of pending events + elder name."""
        ids = [r.event_id for r in self.pending]
        db = SessionLocal()
        try:
            statuses = {}
            for eid in ids:
                ev = db.get(ReminderEvent, eid)
                statuses[eid] = None if ev is None else ev.status
            elder = db.execute(select(Elder)).scalars().first()
            return {"statuses": statuses, "elder": elder.name if elder else ""}
        finally:
            db.close()

    async def _apply_db_poll(self) -> None:
        data = await asyncio.to_thread(self._poll_db)
        self._elder_name_db = data["elder"]
        for rem in list(self.pending):
            status = data["statuses"].get(rem.event_id, ReminderStatus.delivered)
            if status == ReminderStatus.delivered:
                continue
            if rem in self.pending:
                self.pending.remove(rem)
            if status is None:
                continue
            kind = status.value if hasattr(status, "value") else str(status)
            by = "timeout" if kind == "missed" else "dashboard"
            log.info("Reminder %s via %s: %s", kind, by, rem.medication_name)
            self.hub.publish({"type": "reminder_result", "event_id": rem.event_id, "status": kind, "by": by})
            if kind == "confirmed" and self.online and self._is_idle():
                self.tone("ding")
                self.text("Well done!", rem.medication_name, icon="check", ms=3000)
                self.set_expression("happy")
        if not self.pending and self._led == LED_AMBER:
            self.led(LED_OFF)

    def _sync_elder_name_startup(self) -> None:
        name = self.config.get("elder_name")
        db = SessionLocal()
        try:
            elder = db.execute(select(Elder)).scalars().first()
            if elder is None:
                return
            if name and elder.name != name:
                elder.name = name
                db.commit()
            self._elder_name_db = elder.name
        finally:
            db.close()

    # ---------------------------------------------------------------- greetings & messages
    async def _greet_flow(self, person: str) -> None:
        log.info("Greeting %s", person)
        self.text(f"Hi {person}!", "", icon="heart", ms=4000)
        self.set_expression("happy")
        self.tone("hello")
        await asyncio.sleep(0.4)
        await self.say(self._greeting_text(person), expression="happy")
        if not self.pending:
            await self._offer_family_updates()

    async def _offer_family_updates(self) -> None:
        """New family Instagram posts get ONE short mention and an offer, never a post-by-post
        reading. The elder can say yes (or ask later) and the conversation fills in the details."""
        updates = await asyncio.to_thread(self._pop_unshared_family_updates)
        if not updates:
            return
        names = list(dict.fromkeys(u.member_name for u in updates))
        who = names[0] if len(names) == 1 else f"{names[0]} and {len(names) - 1} more of the family"
        count = "a new post" if len(updates) == 1 else f"{len(updates)} new posts"
        gist = ""
        try:
            lines = [f"{u.member_name}: {u.summary}" for u in updates[:8]]
            gist = await asyncio.wait_for(asyncio.to_thread(summarize_social, lines), 15)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("Could not summarize family posts: %s", exc.__class__.__name__)
        line = f"By the way, {who} shared {count} on Instagram. {gist} Would you like to hear more?"
        log.info("Offering %d family Instagram updates", len(updates))
        if await self.say(" ".join(line.split()), expression="happy"):
            await self._conversation(await self._followup_capture())

    @staticmethod
    def _pop_unshared_family_updates() -> list[apify_service.FamilyUpdateInfo]:
        """All not-yet-mentioned posts, marked as mentioned in one go. Only recent ones are
        returned: the backlog that arrives when a profile is first added stays quiet."""
        cutoff = now_local() - datetime.timedelta(days=SOCIAL_RECENT_DAYS)
        db = SessionLocal()
        try:
            elder = db.execute(select(Elder)).scalars().first()
            if elder is None:
                return []
            fresh = []
            for upd in apify_service.get_recent_family_updates(db, elder.id, limit=50):
                if upd.shared_already:
                    continue
                apify_service.mark_update_shared(db, upd.post_id)
                if upd.posted_at is None or upd.posted_at >= cutoff:
                    fresh.append(upd)
            return fresh
        finally:
            db.close()

    def _load_message(self, message_id: int) -> dict | None:
        db = SessionLocal()
        try:
            msg = db.get(Message, message_id)
            if msg is None or msg.played_at is not None:
                return None
            return {
                "id": msg.id,
                "sender": msg.sender_name,
                "kind": msg.kind,
                "text": msg.content_text,
                "audio_path": msg.audio_path,
            }
        finally:
            db.close()

    @staticmethod
    def _mark_played(message_id: int) -> None:
        db = SessionLocal()
        try:
            msg = db.get(Message, message_id)
            if msg is not None and msg.played_at is None:
                msg.played_at = now_local()
                db.commit()
        finally:
            db.close()

    async def _message_flow(self, message_id: int) -> None:
        msg = await asyncio.to_thread(self._load_message, message_id)
        if msg is None:
            return
        sender = msg["sender"] or "your family"
        log.info("Playing family message %d from %s", message_id, sender)
        self.text("Message from", sender, icon="heart", ms=6000)
        self.set_expression("happy")
        self.tone("hello")
        await asyncio.sleep(0.4)
        if msg["kind"] == MessageKind.text:
            ok = await self.say(f"Message from {sender}: {msg['text']}", expression="happy")
        else:
            ok = False
            pcm = None
            if msg["audio_path"]:
                try:
                    path = str(settings.audio_upload_dir / msg["audio_path"])
                    pcm = await asyncio.to_thread(audio_dsp.decode_audio_file, path)
                except Exception as exc:
                    log.warning("Could not decode voice message: %s", exc.__class__.__name__)
            if pcm is not None and pcm.size:
                await self.say(f"Here is a voice message from {sender}.", expression="happy")
                await self.play(pcm, expression_after="happy")
                ok = True
            else:
                ok = await self.say(f"You have a voice message from {sender} on the dashboard.", expression="happy")
        if ok:
            await asyncio.to_thread(self._mark_played, message_id)

    def _someone_present(self, cfg: dict) -> bool:
        if not cfg.get("messages_wait_for_presence", True) or self.vision is None:
            return True
        return self.vision.presence(float(cfg.get("presence_timeout_s") or 8))

    async def _digest_flow(self, message_ids: list[int]) -> None:
        """Many messages piled up while the elder was away: one short catch-up, then voice notes."""
        msgs = [m for m in [await asyncio.to_thread(self._load_message, i) for i in message_ids] if m]
        if not msgs:
            return
        texts = [m for m in msgs if m["kind"] == MessageKind.text]
        voices = [m for m in msgs if m["kind"] != MessageKind.text]
        log.info("Catching up on %d family messages (%d voice notes)", len(msgs), len(voices))
        self.text(f"{len(msgs)} new", "family messages", icon="heart", ms=6000)
        self.set_expression("happy")
        self.tone("hello")
        await asyncio.sleep(0.4)
        if texts:
            lines = [f"{m['sender']}: {m['text']}" for m in texts]
            try:
                summary = await asyncio.wait_for(
                    asyncio.to_thread(summarize_messages, lines, self.elder_name()), 30
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Could not summarize messages: %s", exc.__class__.__name__)
                summary = ""
            if not summary:  # no Gemini: read the latest few as they are
                summary = " ".join(f"{m['sender']} said: {m['text']}." for m in texts[-3:])
            ok = await self.say(f"You have {len(msgs)} new family messages. {summary}", expression="happy")
            if ok:
                for m in texts:
                    await asyncio.to_thread(self._mark_played, m["id"])
        for m in voices:
            await self._message_flow(m["id"])

    def _recent_unplayed(self) -> list[int]:
        cutoff = now_local() - datetime.timedelta(minutes=MESSAGE_REPLAY_WINDOW_MIN)
        db = SessionLocal()
        try:
            rows = db.execute(
                select(Message.id).where(Message.played_at.is_(None), Message.created_at >= cutoff).order_by(Message.created_at)
            ).all()
            return [r[0] for r in rows]
        finally:
            db.close()

    def _active_med_lines(self) -> list[str]:
        db = SessionLocal()
        try:
            meds = db.execute(select(Medication).where(Medication.active.is_(True))).scalars().all()
            return [
                self.reminder_text(PendingReminder(0, m.name, m.dosage or "")) for m in meds
            ]
        finally:
            db.close()

    def _greeting_text(self, person: str) -> str:
        hour = datetime.datetime.now().hour
        part = "morning" if hour < 12 else "afternoon" if hour < 17 else "evening"
        return f"Hi {person}! Good {part}."

    async def _prewarm_tts(self) -> None:
        """Gemini TTS takes several seconds, so synthesize the fixed lines ahead of time."""
        if not settings.gemini_api_key:
            return
        elder = self.elder_name()
        phrases = [
            "Thank you, well done!",
            self._greeting_text(elder),
            f"Please come in front of me so I can see it's you, {elder}.",
        ]
        try:
            phrases += await asyncio.to_thread(self._active_med_lines)
        except Exception:
            pass
        for text in phrases:
            if not self.online:
                return
            if self.tts.get(text, settings.gemini_tts_voice) is None:
                await self._tts(text)
        log.info("Speech cache warmed (%d phrases)", len(phrases))

    # ================================================================= tick loop
    async def _tick_loop(self) -> None:
        while True:
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Controller tick failed")
            await asyncio.sleep(TICK_S)

    async def _set_online(self, online: bool) -> None:
        self.online = online
        if online:
            log.info("Robot ONLINE on %s (fw %s)", self.link.port, self.fw or "?")
            self.state = "idle"
            self._led = None
            self.set_expression("happy")
            self.led(self._base_led())
            self.send({"t": "cam", "fps": self._cam_fps})
            for mid in await asyncio.to_thread(self._recent_unplayed):
                self._queue_job("message", mid)
            asyncio.create_task(self._prewarm_tts())
        else:
            log.warning("Robot OFFLINE")
            if self._task is not None and not self._task.done():
                self._task.cancel()
            self.state = "offline"
            if self.mic is not None:
                self.mic.cancel_capture()
                self.mic.set_wake_paused(True)

    async def _tick(self) -> None:
        now = time.monotonic()
        cfg = self.config.all()
        online = self.link.robot_alive and self.link.cfg_sent_at > 0
        if online != self.online:
            await self._set_online(online)

        if now - self._last_db_poll > 2.0:
            self._last_db_poll = now
            await self._apply_db_poll()

        if self.online:
            idle = self._is_idle()
            if idle and self.state not in ("idle",):
                self.state = "idle"
            if self.mic is not None:
                self.mic.set_wake_paused(not idle)
            self._camera_policy(now, cfg)
            self._track_arrivals(now, cfg)
            self._reminder_timeouts(now, cfg)
            if idle:
                self._start_next_job(now, cfg)
            if self._is_idle():
                self._idle_expression(now, cfg)
        self._push_state()

    def _camera_policy(self, now: float, cfg: dict) -> None:
        v = self.vision
        active = (
            self.state != "idle"
            or (cfg.get("pir_enabled") and (self.pir["left"] or self.pir["right"]))
            or (v is not None and (v.presence(float(cfg["presence_timeout_s"])) or now - v.last_motion_time < 5 or v.enroll))
        )
        if active:
            self._cam_active_at = now
        want = 8 if now - self._cam_active_at < CAM_ACTIVE_HOLD_S else 2
        if want != self._cam_fps:
            self._cam_fps = want
            self.send({"t": "cam", "fps": want})

    def _track_arrivals(self, now: float, cfg: dict) -> None:
        v = self.vision
        if v is None:
            return
        person = v.person if v.presence(float(cfg["presence_timeout_s"])) else None
        if person:
            self._last_attention = now
            prev = self._person_last_seen.get(person, 0.0)
            if prev == 0.0 or now - prev > float(cfg["presence_timeout_s"]):
                self._arrival = (person, now)
            self._person_last_seen[person] = now
        if self._arrival and now - self._arrival[1] > 15:
            self._arrival = None  # stale: they've been around a while, don't greet late

    def _reminder_timeouts(self, now: float, cfg: dict) -> None:
        max_attempts = int(cfg["reminder_max_attempts"])
        for rem in list(self.pending):
            if rem.attempts >= max_attempts and now >= rem.next_at:
                if self._is_idle() or self._task_name != "reminder":
                    asyncio.create_task(self._timeout_reminder(rem))
                    self.pending.remove(rem)  # avoid scheduling twice; _timeout_reminder tolerates it

    def _start_next_job(self, now: float, cfg: dict) -> None:
        max_attempts = int(cfg["reminder_max_attempts"])
        elder = self.elder_name().lower()

        # 1) arrival of the elder with a pending reminder -> deliver it now
        if self._arrival and self.pending:
            person = self._arrival[0]
            if person.lower() == elder or not any(n.lower() == elder for n in (self.vision.faces.names() if self.vision else [])):
                rem = self.pending[0]
                self._arrival = None
                self._greeted_at[person] = now
                count = rem.attempts < max_attempts
                self.start_flow("reminder", lambda: self._reminder_flow(rem, count=count))
                return

        # 2) reminders due (first attempt or repeat)
        for rem in self.pending:
            if rem.attempts == 0 or (rem.attempts < max_attempts and now >= rem.next_at):
                self.start_flow("reminder", lambda r=rem: self._reminder_flow(r))
                return

        # 3) family messages: held until someone is in front of the robot, so they are heard
        if self._jobs and self._someone_present(cfg):
            if len(self._jobs) >= DIGEST_MIN_MESSAGES:
                ids = [arg for kind, arg in self._jobs if kind == "message"]
                self._jobs.clear()
                self.start_flow("message", lambda: self._digest_flow(ids))
                return
            kind, arg = self._jobs.popleft()
            if kind == "message":
                self.start_flow("message", lambda: self._message_flow(arg))
                return

        # 4) greeting on arrival
        if self._arrival:
            person, _ = self._arrival
            self._arrival = None
            last = self._greeted_at.get(person, -1e9)
            if now - last >= float(cfg["greet_cooldown_s"]):
                self._greeted_at[person] = now
                self.start_flow("greet", lambda: self._greet_flow(person))

    def _idle_expression(self, now: float, cfg: dict) -> None:
        if self.vision is not None and (now - self.vision.last_motion_time < 5):
            self._last_attention = max(self._last_attention, self.vision.last_motion_time)
        if now - self._last_attention > SLEEPY_AFTER_S:
            if self.expression != "sleepy":
                self.set_expression("sleepy")
        elif self.expression not in ("neutral",) and now - self._expr_time > IDLE_EXPR_REVERT_S:
            self.set_expression("neutral")

    # ================================================================= status
    def status(self) -> dict:
        cfg = self.config.all()
        v = self.vision
        timeout = float(cfg["presence_timeout_s"])
        presence = bool(v and v.presence(timeout))
        person = v.person if (v and presence) else None
        rem = self._active_reminder()
        return {
            "connected": self.online,
            "port": self.link.port,
            "fw": self.fw,
            "reset": self.reset_reason,
            "presence": presence,
            "person": person,
            "face_score": round(float(v.score), 3) if (v and presence) else 0.0,
            "state": self.state if self.online else "offline",
            "expression": self.expression,
            "pir": dict(self.pir),
            "mic_level": round(self.mic_level, 3),
            "warm": self.warm,
            "pending_reminder": rem.as_status() if rem else None,
            "config": cfg,
            "last_seen_at": (
                datetime.datetime.fromtimestamp(self._last_rx_wall).isoformat(timespec="seconds")
                if self._last_rx_wall
                else None
            ),
        }

    def _push_state(self) -> None:
        if not self.hub.client_count:
            return
        st = self.status()
        key = json.dumps({k: v for k, v in st.items() if k != "last_seen_at"}, sort_keys=True, default=str)
        if key != self._last_state_json:
            self._last_state_json = key
            self.hub.publish({"type": "robot_state", "status": st})

    # ================================================================= config changes
    async def apply_config_change(self, changed: dict) -> None:
        cfg_keys = {}
        if "volume" in changed:
            cfg_keys["volume"] = min(float(changed["volume"]), VOLUME_HARD_CAP)
        if "mic_gain" in changed:
            cfg_keys["mic_gain"] = changed["mic_gain"]
        if "pir_swap" in changed:
            cfg_keys["pir_swap"] = bool(changed["pir_swap"])
        if "led_enabled" in changed:
            cfg_keys["led"] = bool(changed["led_enabled"])
            self._led = None
            self.led(self._base_led())
        if cfg_keys:
            self.send({"t": "cfg", **cfg_keys})
        if "serial_port" in changed or "baud" in changed:
            self.link.reconnect()
        if self.mic is not None:
            if "robot_name" in changed:
                await asyncio.to_thread(self.mic.set_wake_name, changed["robot_name"])
            if "vad_margin_db" in changed or "noise_floor" in changed:
                self.mic.apply_config(self.config.all())

    async def calibrate_noise(self) -> float:
        assert self.mic is not None
        value = await asyncio.to_thread(self.mic.measure, 3.0)
        value = round(min(max(value, 0.0), 1.0), 5)
        self.config.update({"noise_floor": value})
        self.mic.apply_config(self.config.all())
        log.info("Noise floor calibrated: %.5f (%.1f dBFS)", value, audio_dsp.to_db(value))
        return value


controller = Controller()
