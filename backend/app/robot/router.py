"""REST + WS + MJPEG endpoints for the robot (contract sections 2 and 3)."""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, Request, UploadFile, WebSocket
from fastapi.responses import Response, StreamingResponse
from jose import JWTError, jwt
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.config import settings
from app.database import SessionLocal
from app.models import Caregiver, Elder
from app.robot.config_store import ConfigError
from app.robot.controller import TONES, controller
from app.robot.vision import ENROLL_TARGET, PLACEHOLDER_JPEG, normalize_name
from app.robot.wake import missing_words
from app.services.gemini_service import EXPRESSIONS

log = logging.getLogger("app.robot.router")

router = APIRouter(prefix="/api/robot", tags=["robot"])
ws_router = APIRouter(tags=["robot"])

MAX_PHOTOS = 20
MAX_PHOTO_BYTES = 15 * 1024 * 1024


# ----------------------------------------------------------------- auth
def token_is_valid(token: str | None) -> bool:
    if not token:
        return False
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
        caregiver_id = int(payload.get("sub"))
    except (JWTError, TypeError, ValueError):
        return False
    db = SessionLocal()
    try:
        return db.get(Caregiver, caregiver_id) is not None
    finally:
        db.close()


def require_auth(request: Request, token: str | None = Query(default=None)) -> None:
    """Bearer header, or ?token= (for <img src> MJPEG / snapshot and WS)."""
    header = request.headers.get("authorization") or ""
    bearer = header[7:].strip() if header.lower().startswith("bearer ") else None
    if not token_is_valid(bearer or token):
        raise HTTPException(status_code=401, detail="Could not validate credentials", headers={"WWW-Authenticate": "Bearer"})


Auth = Depends(require_auth)


def _require_online() -> None:
    if not controller.online:
        raise HTTPException(status_code=409, detail="Robot is not connected")


# ----------------------------------------------------------------- models
class ConnectRequest(BaseModel):
    port: str | None = None


class SayRequest(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    expression: str | None = None


class ExpressionRequest(BaseModel):
    name: str


class LookRequest(BaseModel):
    x: float = Field(ge=-1.0, le=1.0)


class ToneRequest(BaseModel):
    name: str


class EnrollLiveRequest(BaseModel):
    name: str = Field(min_length=1, max_length=40)


# ----------------------------------------------------------------- status / connection
@router.get("/status", dependencies=[Auth])
def robot_status() -> dict:
    return controller.status()


@router.post("/connect", dependencies=[Auth])
def robot_connect(body: ConnectRequest | None = Body(default=None)) -> dict:
    port = (body.port if body else None) or "auto"
    if port != "auto":
        try:
            clean = controller.config.validate({"serial_port": port})
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        port = clean["serial_port"]
    controller.link.connect(port)
    log.info("Connect requested (port=%s)", port)
    return {"ok": True, "port": port}


@router.post("/disconnect", dependencies=[Auth])
def robot_disconnect() -> dict:
    controller.link.disconnect()
    log.info("Disconnected by dashboard")
    return {"ok": True}


# ----------------------------------------------------------------- config
@router.get("/config", dependencies=[Auth])
def get_config() -> dict:
    return controller.config.all()


def _rename_elder(name: str) -> None:
    db = SessionLocal()
    try:
        elder = db.execute(select(Elder)).scalars().first()
        if elder is not None and elder.name != name:
            elder.name = name
            db.commit()
    finally:
        db.close()


@router.put("/config", dependencies=[Auth])
async def put_config(patch: dict = Body(...)) -> dict:
    try:
        clean = controller.config.validate(patch)
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    new_name = clean.get("robot_name")
    if new_name and new_name.lower() != str(controller.config.get("robot_name")).lower():
        try:
            missing = await asyncio.to_thread(missing_words, new_name)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Could not check the wake word: {exc}")
        if missing:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"robot_name: '{', '.join(missing)}' is not in the speech model's vocabulary, so the "
                    "robot could not hear its name. Please choose another name."
                ),
            )
    changed = controller.config.update(clean)
    if clean.get("elder_name"):
        await asyncio.to_thread(_rename_elder, clean["elder_name"])
    if changed:
        log.info("Config updated: %s", ", ".join(sorted(changed)))
        await controller.apply_config_change(changed)
    return controller.config.all()


# ----------------------------------------------------------------- media
async def _mjpeg():
    # Starlette cancels this generator when the client disconnects.
    last_seq, last_sent = -1, 0.0
    loop = asyncio.get_running_loop()
    while True:
        vision = controller.vision
        jpeg, seq = vision.jpeg() if vision is not None else (PLACEHOLDER_JPEG, 0)
        now = loop.time()
        if seq != last_seq or now - last_sent > 1.0:
            last_seq, last_sent = seq, now
            yield (
                b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                + str(len(jpeg)).encode()
                + b"\r\n\r\n"
                + jpeg
                + b"\r\n"
            )
        await asyncio.sleep(0.125)  # <= 8 fps


@router.get("/stream.mjpg", dependencies=[Auth])
async def stream_mjpg() -> StreamingResponse:
    return StreamingResponse(
        _mjpeg(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-cache, no-store", "Pragma": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/snapshot.jpg", dependencies=[Auth])
def snapshot() -> Response:
    vision = controller.vision
    jpeg = vision.jpeg()[0] if vision is not None else PLACEHOLDER_JPEG
    return Response(content=jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-cache"})


# ----------------------------------------------------------------- actions
@router.post("/say", dependencies=[Auth])
async def robot_say(body: SayRequest) -> dict:
    _require_online()
    expr = body.expression if body.expression in EXPRESSIONS else None
    text = body.text.strip()
    controller.start_flow("say", lambda: controller.say(text, expression=expr), preempt=True)
    return {"ok": True}


@router.post("/expression", dependencies=[Auth])
async def robot_expression(body: ExpressionRequest) -> dict:
    if body.name not in EXPRESSIONS:
        raise HTTPException(status_code=400, detail=f"name must be one of: {', '.join(EXPRESSIONS)}")
    _require_online()
    controller.set_expression(body.name)
    return {"ok": True}


@router.post("/look", dependencies=[Auth])
async def robot_look(body: LookRequest) -> dict:
    _require_online()
    controller.look(body.x)
    return {"ok": True}


@router.post("/tone", dependencies=[Auth])
async def robot_tone(body: ToneRequest) -> dict:
    if body.name not in TONES:
        raise HTTPException(status_code=400, detail=f"name must be one of: {', '.join(sorted(TONES))}")
    _require_online()
    controller.tone(body.name)
    return {"ok": True}


@router.post("/listen", dependencies=[Auth])
async def robot_listen() -> dict:
    _require_online()
    controller.start_flow("listen", lambda: controller._listen_flow(), preempt=True)
    return {"ok": True}


# ----------------------------------------------------------------- faces
@router.get("/faces", dependencies=[Auth])
def list_faces() -> list[dict]:
    if controller.vision is None:
        return []
    return controller.vision.faces.list()


@router.delete("/faces/{name}", dependencies=[Auth])
def delete_face(name: str) -> dict:
    if controller.vision is None or not controller.vision.faces.delete(normalize_name(name) or name):
        raise HTTPException(status_code=404, detail="No enrolled face with that name")
    log.info("Deleted face enrollment: %s", name)
    return {"ok": True}


@router.post("/faces/enroll-live", dependencies=[Auth])
async def enroll_live(body: EnrollLiveRequest) -> dict:
    name = normalize_name(body.name)
    if not name:
        raise HTTPException(status_code=400, detail="name is required")
    _require_online()
    vision = controller.vision
    if vision is None:
        raise HTTPException(status_code=503, detail="Vision is not running")
    if vision.enroll is not None:
        raise HTTPException(status_code=409, detail="An enrollment is already running")
    log.info("Live enrollment started for %s (target %d samples)", name, ENROLL_TARGET)
    controller.text("Look at me", name, ms=12000)
    controller.set_expression("happy")
    result = await asyncio.to_thread(vision.enroll_live, name)
    controller.text("", "", ms=0)
    if result["ok"]:
        controller.tone("ding")
    return result


@router.post("/faces/enroll-upload", dependencies=[Auth])
async def enroll_upload(name: str = Form(...), photos: list[UploadFile] = File(...)) -> dict:
    clean = normalize_name(name)
    if not clean:
        raise HTTPException(status_code=400, detail="name is required")
    if not photos:
        raise HTTPException(status_code=400, detail="at least one photo is required")
    if len(photos) > MAX_PHOTOS:
        raise HTTPException(status_code=400, detail=f"at most {MAX_PHOTOS} photos")
    datas = []
    for p in photos:
        data = await p.read()
        if len(data) > MAX_PHOTO_BYTES:
            raise HTTPException(status_code=400, detail=f"{p.filename}: photo too large (max 15 MB)")
        datas.append(data)
    vision = controller.vision
    if vision is None:
        raise HTTPException(status_code=503, detail="Vision is not running")
    return await asyncio.to_thread(vision.enroll_photos, clean, datas)


# ----------------------------------------------------------------- calibration
@router.post("/calibrate/noise", dependencies=[Auth])
async def calibrate_noise() -> dict:
    _require_online()
    try:
        value = await controller.calibrate_noise()
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return {"noise_floor": value}


@router.post("/calibrate/volume-test", dependencies=[Auth])
async def volume_test() -> dict:
    _require_online()
    vol = controller.config.get("volume")
    text = "Hello! This is how loud I am now. Is this comfortable to hear?"
    controller.start_flow("say", lambda: controller.say(text, expression="happy"), preempt=True)
    return {"ok": True, "volume": vol}


# ----------------------------------------------------------------- dashboard websocket
@ws_router.websocket("/ws/dashboard")
async def dashboard_socket(websocket: WebSocket, token: str | None = Query(default=None)) -> None:
    if not await asyncio.to_thread(token_is_valid, token):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    try:
        await controller.hub.serve(websocket, first_event={"type": "robot_state", "status": controller.status()})
    except Exception:
        pass
