"""/ws/dashboard fan-out. Each client gets its own bounded queue + sender task so one slow
browser can never stall the robot controller."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import WebSocket

log = logging.getLogger("app.robot.hub")


class DashboardHub:
    def __init__(self) -> None:
        self._clients: dict[WebSocket, asyncio.Queue] = {}
        self.loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop

    @property
    def client_count(self) -> int:
        return len(self._clients)

    def publish(self, event: dict[str, Any]) -> None:
        """Must be called on the event loop thread."""
        if not self._clients:
            return
        text = json.dumps(event, default=str)
        for q in list(self._clients.values()):
            if q.full():
                try:
                    q.get_nowait()  # drop the oldest
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(text)

    def publish_threadsafe(self, event: dict[str, Any]) -> None:
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self.publish, event)
        except RuntimeError:
            pass

    async def serve(self, websocket: WebSocket, first_event: dict[str, Any] | None = None) -> None:
        """Runs for the lifetime of an accepted websocket."""
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self._clients[websocket] = q
        if first_event is not None:
            q.put_nowait(json.dumps(first_event, default=str))

        async def sender() -> None:
            while True:
                text = await q.get()
                await websocket.send_text(text)

        async def receiver() -> None:
            while True:
                await websocket.receive_text()  # dashboard sends nothing; detects disconnect

        tasks = [asyncio.create_task(sender()), asyncio.create_task(receiver())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                if not t.done():
                    t.cancel()
                elif not t.cancelled():
                    t.exception()  # retrieve the WebSocketDisconnect so asyncio doesn't log it
            self._clients.pop(websocket, None)


class HubLogHandler(logging.Handler):
    """Forwards robot log lines to dashboards as {"type":"log"} events."""

    def __init__(self, hub: DashboardHub) -> None:
        super().__init__(level=logging.INFO)
        self.hub = hub

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level = "error" if record.levelno >= logging.ERROR else "warn" if record.levelno >= logging.WARNING else "info"
            self.hub.publish_threadsafe({"type": "log", "level": level, "msg": record.getMessage()})
        except Exception:
            pass
