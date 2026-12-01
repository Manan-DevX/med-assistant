import asyncio
import json
from typing import Any

from fastapi import WebSocket


class ConnectionManager:
    """Tiny in-memory manager — fine for a single-elder demo. Broadcasts JSON events to every
    connected companion client."""

    def __init__(self) -> None:
        self._connections: list[WebSocket] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        # Sync callables invoked on the event loop for every broadcast event (the robot
        # controller listens for family_message events here).
        self._listeners: list = []

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Lets broadcast_threadsafe work even before any companion client has connected."""
        self._loop = loop

    def add_listener(self, fn) -> None:
        if fn not in self._listeners:
            self._listeners.append(fn)

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self._connections.append(websocket)
        self._loop = asyncio.get_running_loop()

    def disconnect(self, websocket: WebSocket) -> None:
        if websocket in self._connections:
            self._connections.remove(websocket)

    async def broadcast(self, event: dict[str, Any]) -> None:
        for listener in list(self._listeners):
            try:
                listener(event)
            except Exception:
                pass
        dead = []
        for ws in self._connections:
            try:
                await ws.send_text(json.dumps(event))
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)

    def broadcast_threadsafe(self, event: dict[str, Any]) -> None:
        """Called from the APScheduler background thread, which has no running event loop."""
        if self._loop is None:
            return
        asyncio.run_coroutine_threadsafe(self.broadcast(event), self._loop)


manager = ConnectionManager()
