"""
WebSocketClient implementing LiveClientPort.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from starlette.websockets import WebSocket, WebSocketDisconnect

from voice.application.ports.live_client_port import ClientGone, LiveClientPort
from voice.application.services.cancellation import finish_even_if_cancelled


class WebSocketClient(LiveClientPort):
    """Sends live events as JSON text frames and audio as binary frames."""

    def __init__(self, websocket: WebSocket) -> None:
        self._websocket = websocket
        self._sending = asyncio.Lock()
        self._transmission: asyncio.Task[None] | None = None
        self._abandoned = False

    async def send_event(self, event: dict[str, Any]) -> None:
        async with self._sending:
            await self._send(event)

    async def send_audio(self, event: dict[str, Any], audio: bytes) -> None:
        async with self._sending:
            # An interruption must not separate the event from its sound.
            await finish_even_if_cancelled(self._send(event, audio))

    def abandon(self) -> None:
        self._abandoned = True
        if self._transmission is not None:
            self._transmission.cancel()

    async def _send(self, event: dict[str, Any], audio: bytes | None = None) -> None:
        if self._abandoned:
            raise ClientGone
        self._transmission = asyncio.create_task(self._transmit(event, audio))
        try:
            await self._transmission
        except asyncio.CancelledError:
            if self._abandoned:
                raise ClientGone from None
            raise
        finally:
            self._transmission = None

    async def _transmit(self, event: dict[str, Any], audio: bytes | None) -> None:
        try:
            await self._websocket.send_text(json.dumps(event, ensure_ascii=False))
            if audio is not None:
                await self._websocket.send_bytes(audio)
        except (WebSocketDisconnect, RuntimeError) as exc:
            # Starlette reports sending on a closed connection as a RuntimeError.
            raise ClientGone from exc
