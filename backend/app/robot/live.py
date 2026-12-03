"""One conversation turn over the Gemini Live API.

The robot captures the elder's utterance locally (VAD), then this module opens a Live session,
sends the clip, and streams the spoken reply back as it is generated — the first audio arrives
~2 s after the clip ends, versus ~8 s for understand -> text -> TTS. Expressions and medicine
confirmations come back as tool calls. Any failure before the first audio chunk raises, so the
controller can fall back to the older pipeline.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Awaitable, Callable

import numpy as np
from google.genai import types
from scipy.signal import butter, firwin, lfilter, sosfilt, sosfilt_zi

from app.config import settings
from app.robot.audio_dsp import SR, soft_clip
from app.services.gemini_service import (
    EXPRESSIONS,
    FamilySocialInfo,
    MedicationInfo,
    _get_client,
    _grounding_block,
    persona_instruction,
)

log = logging.getLogger("app.robot.live")

LIVE_IN_RATE = 16000
LIVE_OUT_RATE = 24000
SEND_CHUNK_BYTES = 3200  # 100 ms of 16 kHz int16
IDLE_TIMEOUT_S = 8.0


@dataclass
class LiveResult:
    transcript: str = ""
    reply_text: str = ""
    expression: str = "happy"
    confirmed: bool = False
    audio_s: float = 0.0
    tool_calls: list[str] = field(default_factory=list)


class StreamingSpeakerDSP:
    """24 kHz int16 chunks -> 16 kHz int16 chunks for the robot speaker, with filter state carried
    across chunks so there are no clicks at chunk boundaries: 2x upsample -> anti-alias FIR ->
    3x decimate, then a 200 Hz high-pass (the tiny speaker can't reproduce bass; it only wastes
    power and distorts), a gentle AGC that only ever turns the gain down, and a soft-clip limiter."""

    def __init__(self) -> None:
        self._fir = firwin(96, 7000, fs=48000) * 2.0  # x2 compensates zero-stuffing loss
        self._fir_zi = np.zeros(self._fir.size - 1)
        self._phase = 0  # index into the 48 kHz stream modulo 3
        self._hpf = butter(2, 200, btype="highpass", fs=SR, output="sos")
        self._hpf_zi = sosfilt_zi(self._hpf) * 0.0
        self._gain = 3.0

    def process(self, pcm24: bytes) -> np.ndarray:
        x = np.frombuffer(pcm24, dtype="<i2").astype(np.float64) / 32768.0
        if x.size == 0:
            return np.zeros(0, dtype=np.int16)
        up = np.zeros(x.size * 2)
        up[::2] = x
        y, self._fir_zi = lfilter(self._fir, 1.0, up, zi=self._fir_zi)
        start = (-self._phase) % 3
        out = y[start::3]
        self._phase = (self._phase + up.size) % 3
        out, self._hpf_zi = sosfilt(self._hpf, out, zi=self._hpf_zi)
        peak = float(np.max(np.abs(out))) if out.size else 0.0
        if peak * self._gain > 0.95:
            self._gain = max(1.0, 0.95 / max(peak, 1e-6))
        out = soft_clip(out * self._gain, 0.9)
        return np.clip(np.round(out * 32767.0), -32768, 32767).astype(np.int16)


WHATSAPP_TOOLS = ("send_family_message", "record_voice_message", "play_family_voice_note", "play_melody")

COMPANION_STYLE = (
    " You are a companion first, not a help desk. Be warm, curious and a little playful: use "
    "the person's name now and then, remember what they told you earlier in the conversation, "
    "and when it fits end with one gentle question about their day, their family, their memories "
    "or how they are feeling, so the chat keeps going. If they sound lonely or low, say so kindly "
    "and offer something concrete: hearing a family voice note, sending the family a message, or "
    "just talking. Never refuse a chat, a story or a joke. Answer in the language the person "
    "speaks to you in (English, Hindi or a mix). "
    "You CAN use the family WhatsApp group: read the latest messages (get_family_updates), send "
    "a text for them (send_family_message), record and send their voice (record_voice_message) "
    "and play a family member's voice note (play_family_voice_note). Never say you have no "
    "access to WhatsApp or messages. "
    "You love to sing. When asked for a song, a carol, a bhajan, a lullaby, a poem or a story, "
    "do it happily and never say you cannot sing: actually sing the words with melody and "
    "rhythm in your voice, one verse and a chorus (about 20 seconds), then stop and ask if they "
    "want more. The 1-2 sentence limit does not apply to songs, poems and stories. For Jingle "
    "Bells, We Wish You a Merry Christmas, Happy Birthday and Twinkle Twinkle, also call "
    "play_melody so your chime plays the tune after you sing."
)


def build_instruction(
    robot_name: str | None,
    elder_name: str,
    meds: list[MedicationInfo],
    speaker: str,
    pending_reminder: str | None,
    history: list[tuple[str, str]],
    family_updates: list[FamilySocialInfo] | None = None,
) -> str:
    grounding = _grounding_block(
        elder_name, meds, robot_name, speaker, pending_reminder, family_updates
    )
    grounding = grounding.replace(
        "set confirms_pending_reminder to true", "call the confirm_medicine_taken tool"
    )
    history_text = "\n".join(f"{role}: {text}" for role, text in history[-10:]) or "(no prior turns)"
    return (
        persona_instruction(robot_name)
        + "\n\nYou are speaking out loud through a small robot speaker. Reply in 1-2 short, warm "
        "spoken sentences. Do not add disclaimers to ordinary answers; only the health safety "
        "rules above apply. At the start of every reply call set_expression with the face that "
        "fits what you are about to say. If the audio is silent, noise, or unintelligible, just "
        "ask kindly for them to say it again."
        + COMPANION_STYLE
        + "\n\n"
        f"Grounding facts:\n{grounding}\n\nRecent conversation:\n{history_text}"
    )


def _tools(with_confirm: bool, with_family_updates: bool = False, with_whatsapp: bool = False) -> list[types.Tool]:
    decls = [
        types.FunctionDeclaration(
            name="set_expression",
            description="Set the robot's eye expression to match what you are saying.",
            parameters=types.Schema(
                type="OBJECT",
                properties={"name": types.Schema(type="STRING", enum=list(EXPRESSIONS))},
                required=["name"],
            ),
        )
    ]
    if with_confirm:
        decls.append(
            types.FunctionDeclaration(
                name="confirm_medicine_taken",
                description=(
                    "Record that the person has taken the pending medicine. Call ONLY when they "
                    "clearly say they have taken it. The result tells you whether it was recorded."
                ),
            )
        )
    if with_family_updates:
        decls.append(
            types.FunctionDeclaration(
                name="get_family_updates",
                description=(
                    "Look up the latest messages from the family WhatsApp group and recent Instagram "
                    "posts from family members. You DO have access to these: always call this when "
                    "the person asks about WhatsApp, messages, the family group, Instagram, or what "
                    "a family member has been saying, doing or posting. Then give a short spoken "
                    "summary (who said what), not a word-by-word reading."
                ),
                parameters=types.Schema(
                    type="OBJECT",
                    properties={
                        "person_name": types.Schema(
                            type="STRING",
                            description="Optional family member name or relationship (e.g. granddaughter).",
                        )
                    },
                ),
            )
        )
    if with_whatsapp:
        decls.append(
            types.FunctionDeclaration(
                name="send_family_message",
                description=(
                    "Send a short text message to the family WhatsApp group on the person's behalf. "
                    "Use when they ask you to tell, ask or message their family (son, daughter, "
                    "anyone) something. Write the message in their own words, first person. The "
                    "result tells you whether it was sent."
                ),
                parameters=types.Schema(
                    type="OBJECT",
                    properties={"text": types.Schema(type="STRING", description="The message to send.")},
                    required=["text"],
                ),
            )
        )
        decls.append(
            types.FunctionDeclaration(
                name="record_voice_message",
                description=(
                    "Record the person's own voice and send it to the family WhatsApp group as a "
                    "voice note. Use when they want to send a voice message, or want the family to "
                    "hear their voice. After calling this, say only one short sentence telling them "
                    "to speak after the beep - the recording starts right after you finish."
                ),
            )
        )
        decls.append(
            types.FunctionDeclaration(
                name="play_family_voice_note",
                description=(
                    "Play the most recent voice note a family member sent, so the person can hear "
                    "their voice. Use when they say they miss someone or want to hear their son's, "
                    "daughter's or anyone's voice. If one is found it plays right after you finish "
                    "speaking, so just introduce it in one short sentence. If none is found, offer "
                    "to send the family a message asking for a voice note."
                ),
                parameters=types.Schema(
                    type="OBJECT",
                    properties={
                        "person_name": types.Schema(type="STRING", description="Optional name of the family member.")
                    },
                ),
            )
        )
        decls.append(
            types.FunctionDeclaration(
                name="play_melody",
                description=(
                    "Play one of your built-in tunes on your chime, right after you finish "
                    "speaking. Call this whenever the person asks you to sing or play one of "
                    "these songs: sing a verse of the words yourself first, then the tune plays."
                ),
                parameters=types.Schema(
                    type="OBJECT",
                    properties={
                        "song": types.Schema(
                            type="STRING",
                            enum=["jingle_bells", "merry_christmas", "happy_birthday", "twinkle_twinkle"],
                        )
                    },
                    required=["song"],
                ),
            )
        )
    return [types.Tool(function_declarations=decls)]


async def live_turn(
    pcm16k: np.ndarray,
    instruction: str,
    with_confirm: bool,
    on_audio: Callable[[np.ndarray], None],
    on_expression: Callable[[str], None],
    on_confirm: Callable[[], Awaitable[dict]],
    on_family_updates: Callable[[str | None], Awaitable[dict]] | None = None,
    voice: str | None = None,
    on_tool: Callable[[str, dict], Awaitable[dict]] | None = None,
) -> LiveResult:
    """Runs one Live turn. on_audio receives 16 kHz int16 chunks for the speaker as they arrive."""
    client = _get_client()
    cfg = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=instruction,
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(disabled=True)
        ),
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(
                    voice_name=voice or settings.gemini_tts_voice
                )
            )
        ),
        tools=_tools(
            with_confirm,
            with_family_updates=on_family_updates is not None,
            with_whatsapp=on_tool is not None,
        ),
    )
    result = LiveResult()
    dsp = StreamingSpeakerDSP()
    pcm_bytes = np.asarray(pcm16k, dtype="<i2").tobytes()
    async with client.aio.live.connect(model=settings.gemini_live_model, config=cfg) as session:
        await session.send_realtime_input(activity_start=types.ActivityStart())
        for i in range(0, len(pcm_bytes), SEND_CHUNK_BYTES):
            await session.send_realtime_input(
                audio=types.Blob(
                    data=pcm_bytes[i : i + SEND_CHUNK_BYTES],
                    mime_type=f"audio/pcm;rate={LIVE_IN_RATE}",
                )
            )
        await session.send_realtime_input(activity_end=types.ActivityEnd())

        # receive() ends at each turn_complete. A tool call ends a turn too, and the spoken
        # reply then arrives in a following turn — so keep reading until a turn finishes with
        # no tool response still waiting for the model to act on (max 4 turns).
        for _turn in range(4):
            tool_pending = False
            stream = session.receive().__aiter__()
            while True:
                # A stalled turn (e.g. tool call then silence) must not leave the elder waiting:
                # give up after IDLE_TIMEOUT_S so the controller can fall back.
                try:
                    msg = await asyncio.wait_for(stream.__anext__(), IDLE_TIMEOUT_S)
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError:
                    # A long reply (a song, a story) arrives faster than real time and the
                    # server only reports the turn complete much later: once audio is in hand
                    # the reply is done as far as the speaker is concerned.
                    if result.audio_s > 0:
                        tool_pending = False
                        break
                    raise
                if msg.tool_call and msg.tool_call.function_calls:
                    responses = []
                    for fc in msg.tool_call.function_calls:
                        result.tool_calls.append(fc.name or "")
                        if fc.name == "set_expression":
                            name = str((fc.args or {}).get("name", "")).lower()
                            if name in EXPRESSIONS:
                                result.expression = name
                                on_expression(name)
                            resp = {"ok": True}
                        elif fc.name == "confirm_medicine_taken" and with_confirm:
                            resp = await on_confirm()
                            result.confirmed = bool(resp.get("recorded"))
                        elif fc.name == "get_family_updates" and on_family_updates is not None:
                            person_arg = (fc.args or {}).get("person_name")
                            resp = await on_family_updates(str(person_arg) if person_arg else None)
                        elif on_tool is not None and fc.name in WHATSAPP_TOOLS:
                            resp = await on_tool(fc.name, dict(fc.args or {}))
                        else:
                            resp = {"ok": False, "error": "unknown tool"}
                        responses.append(types.FunctionResponse(id=fc.id, name=fc.name, response=resp))
                    await session.send_tool_response(function_responses=responses)
                    tool_pending = True
                sc = msg.server_content
                if sc is None:
                    continue
                if sc.input_transcription and sc.input_transcription.text:
                    result.transcript += sc.input_transcription.text
                if sc.output_transcription and sc.output_transcription.text:
                    result.reply_text += sc.output_transcription.text
                if sc.model_turn and sc.model_turn.parts:
                    for part in sc.model_turn.parts:
                        data = part.inline_data.data if part.inline_data else None
                        if data:
                            chunk = dsp.process(data)
                            result.audio_s += chunk.size / SR
                            on_audio(chunk)
                            tool_pending = False
                if sc.interrupted:
                    tool_pending = False
                    break
                if sc.turn_complete:
                    break
            if not tool_pending:
                break
    result.transcript = result.transcript.strip()
    result.reply_text = result.reply_text.strip()
    return result
