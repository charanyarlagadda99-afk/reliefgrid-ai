from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect


class OperationalWebSocketManager:
    """Broadcasts real operational state changes to connected frontend command consoles."""

    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self._connections.add(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        self._connections.discard(websocket)

    async def broadcast(self, event_type: str, payload: dict[str, Any] | None = None) -> None:
        if not self._connections:
            return
        message = {
            "type": event_type,
            "payload": payload or {},
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        stale: list[WebSocket] = []
        for ws in list(self._connections):
            try:
                await ws.send_json(message)
            except (WebSocketDisconnect, RuntimeError, OSError):
                stale.append(ws)
        for ws in stale:
            self.disconnect(ws)


ws_manager = OperationalWebSocketManager()
