import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.database import Base, SessionLocal, engine
from app.robot.controller import controller as robot_controller
from app.robot.router import router as robot_router
from app.robot.router import ws_router as robot_ws_router
from app.routers import auth, conversation, family_social, logs, messages, reminders, whatsapp, ws
from app.seed import run_seed
from app.services.scheduler import start_scheduler, stop_scheduler


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        run_seed(db)
    finally:
        db.close()
    start_scheduler()
    robot_enabled = os.environ.get("ROBOT_DISABLED") != "1"
    if robot_enabled:
        await robot_controller.start()
    try:
        yield
    finally:
        if robot_enabled:
            await robot_controller.stop()
        stop_scheduler()


app = FastAPI(title="ElderCompanion API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/media", StaticFiles(directory=str(settings.audio_upload_dir)), name="media")

app.include_router(auth.router)
app.include_router(conversation.router)
app.include_router(reminders.router)
app.include_router(messages.router)
app.include_router(logs.router)
app.include_router(family_social.router)
app.include_router(whatsapp.router)
app.include_router(ws.router)
app.include_router(robot_router)
app.include_router(robot_ws_router)


@app.exception_handler(RuntimeError)
async def runtime_error_handler(request: Request, exc: RuntimeError) -> JSONResponse:
    # Covers the "GEMINI_API_KEY is not set" case so the frontend/demo shows a clear
    # message instead of a bare 500.
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok"}
