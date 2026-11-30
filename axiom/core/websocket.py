"""WebSocket connection manager for real-time analysis push (PRD §7.8)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import WebSocket

logger = logging.getLogger(__name__)

SEND_TIMEOUT_S = 1.0


class ConnectionManager:
    """Tracks connected clients per project and broadcasts events to them."""

    def __init__(self) -> None:
        self._connections: dict[str, set[WebSocket]] = {}

    async def connect(self, project_id: str, websocket: WebSocket, *, accept: bool = True) -> None:
        """Register a socket (accepting the handshake unless the caller already did)."""
        if accept:
            await websocket.accept()
        self._connections.setdefault(project_id, set()).add(websocket)
        logger.info("WS client connected to project %s (%d)", project_id, self.count(project_id))

    async def disconnect(self, project_id: str, websocket: WebSocket) -> None:
        """Forget a socket; drops the project entry when empty."""
        self._discard(project_id, websocket)
        logger.info("WS client disconnected from project %s", project_id)

    def count(self, project_id: str) -> int:
        """Number of live connections for a project."""
        return len(self._connections.get(project_id, ()))

    def _discard(self, project_id: str, ws: WebSocket) -> None:
        conns = self._connections.get(project_id)
        if conns is not None:
            conns.discard(ws)
            if not conns:
                del self._connections[project_id]

    async def _send(self, ws: WebSocket, message: dict[str, Any]) -> bool:
        try:
            await asyncio.wait_for(ws.send_json(message), SEND_TIMEOUT_S)
            return True
        except Exception as exc:  # noqa: BLE001 - any send failure means a dead/slow client
            logger.debug("WS send failed, dropping client: %s", exc)
            return False

    async def broadcast(self, project_id: str, message: dict[str, Any]) -> None:
        """Send a JSON message to every client of a project; slow/dead ones are pruned."""
        targets = list(self._connections.get(project_id, ()))
        if not targets:
            return
        message = {**message, "project_id": project_id}
        results = await asyncio.gather(*(self._send(ws, message) for ws in targets))
        for ws, ok in zip(targets, results, strict=False):
            if not ok:
                self._discard(project_id, ws)


manager = ConnectionManager()
