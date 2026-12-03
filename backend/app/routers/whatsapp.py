"""WhatsApp family group -> Sunny.

The Node bridge in /whatsapp links a WhatsApp account (like WhatsApp Web) and POSTs each new
message from the chosen family group to /api/whatsapp/incoming. Here they become ordinary
family messages, so the robot reads them out through the path it already has. The other
endpoints proxy the bridge's local API for the dashboard (QR code, group picker).
"""

import base64
import logging
import re
import uuid

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import get_current_caregiver
from app.config import settings
from app.database import get_db
from app.deps import get_the_elder
from app.models import Caregiver, Elder, Message, MessageKind
from app.services.gemini_service import describe_image
from app.services.ws_manager import manager

log = logging.getLogger("app.robot.whatsapp")

router = APIRouter(prefix="/api/whatsapp", tags=["whatsapp"])

MAX_TEXT_CHARS = 2000
MAX_MEDIA_BYTES = 8 * 1024 * 1024
LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def _bridge(method: str, path: str, body: dict | None = None) -> dict | list:
    try:
        resp = httpx.request(method, f"{settings.whatsapp_bridge_url}{path}", json=body, timeout=15.0)
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=503,
            detail="The WhatsApp bridge isn't running. Start it with start.bat (or `npm start` in the whatsapp folder).",
        ) from exc
    if resp.status_code >= 400:
        detail = resp.json().get("detail", "WhatsApp bridge error") if resp.content else "WhatsApp bridge error"
        raise HTTPException(status_code=resp.status_code, detail=detail)
    return resp.json()


class GroupChoice(BaseModel):
    id: str | None = None
    name: str = ""


class BridgeOptions(BaseModel):
    includeOwn: bool


@router.get("/status")
def status(caregiver: Caregiver = Depends(get_current_caregiver)) -> dict:
    try:
        return _bridge("GET", "/status")  # type: ignore[return-value]
    except HTTPException as exc:
        if exc.status_code == 503:
            return {"state": "bridge_offline", "qr": None, "me": None, "group": None, "includeOwn": False}
        raise


@router.get("/groups")
def groups(caregiver: Caregiver = Depends(get_current_caregiver)) -> list:
    return _bridge("GET", "/groups")  # type: ignore[return-value]


@router.put("/group")
def choose_group(body: GroupChoice, caregiver: Caregiver = Depends(get_current_caregiver)) -> dict:
    return _bridge("POST", "/group", body.model_dump())  # type: ignore[return-value]


@router.put("/options")
def options(body: BridgeOptions, caregiver: Caregiver = Depends(get_current_caregiver)) -> dict:
    return _bridge("POST", "/options", body.model_dump())  # type: ignore[return-value]


@router.post("/logout")
def logout(caregiver: Caregiver = Depends(get_current_caregiver)) -> dict:
    return _bridge("POST", "/logout")  # type: ignore[return-value]


class IncomingMessage(BaseModel):
    group: str = Field(default="family group", max_length=200)
    sender: str = Field(default="Someone", max_length=200)
    kind: str = "text"  # text | audio | image | video | other
    text: str = ""
    media_b64: str | None = None
    mimetype: str = ""
    ts: int = 0


def _clean(text: str) -> str:
    """Links and emoji read badly out loud."""
    text = re.sub(r"https?://\S+", "a link", text)
    text = re.sub(r"[\U0001F000-\U0001FAFF☀-➿️‍]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()[:MAX_TEXT_CHARS]


@router.post("/incoming")
async def incoming(
    body: IncomingMessage,
    request: Request,
    db: Session = Depends(get_db),
    elder: Elder = Depends(get_the_elder),
) -> dict:
    """Called by the local bridge only: no login, so it is restricted to this machine."""
    if request.client is None or request.client.host not in LOOPBACK:
        raise HTTPException(status_code=403, detail="Only the local WhatsApp bridge may post here")

    sender = f"{_clean(body.sender) or 'Someone'} in {_clean(body.group) or 'the family group'}"
    media = None
    if body.media_b64:
        try:
            media = base64.b64decode(body.media_b64)
        except ValueError:
            media = None
        if media is not None and len(media) > MAX_MEDIA_BYTES:
            media = None

    kind = MessageKind.text
    audio_path = None
    caption = _clean(body.text)
    if body.kind == "text":
        text = caption
    elif body.kind == "audio":
        if media:
            filename = f"wa_{uuid.uuid4().hex}.ogg"
            (settings.audio_upload_dir / filename).write_bytes(media)
            kind, audio_path, text = MessageKind.audio, filename, ""
        else:
            text = "sent a voice note that I couldn't download."
    elif body.kind == "image":
        description = ""
        if media and settings.gemini_api_key:
            try:
                from fastapi.concurrency import run_in_threadpool

                description = await run_in_threadpool(describe_image, media, body.mimetype or "image/jpeg")
            except Exception as exc:
                log.warning("Could not describe WhatsApp photo: %s", exc.__class__.__name__)
        text = "sent a photo." + (f" {description}" if description else "") + (f" They wrote: {caption}" if caption else "")
    elif body.kind == "video":
        text = "sent a video." + (f" They wrote: {caption}" if caption else "")
    else:
        text = caption or "sent something I can't read out."

    if kind == MessageKind.text and not text:
        return {"ok": True, "skipped": True}

    msg = Message(elder_id=elder.id, sender_name=sender[:255], kind=kind, content_text=text, audio_path=audio_path)
    db.add(msg)
    db.commit()
    db.refresh(msg)
    log.info("WhatsApp message from %s (%s)", sender, body.kind)

    await manager.broadcast(
        {
            "type": "family_message",
            "message_id": msg.id,
            "sender_name": msg.sender_name,
            "kind": msg.kind.value,
            "content_text": msg.content_text,
            "audio_url": f"/media/{msg.audio_path}" if msg.audio_path else None,
        }
    )
    return {"ok": True, "message_id": msg.id}
