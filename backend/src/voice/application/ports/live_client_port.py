"""
LiveClientPort: the person at the other end of a live voice session.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class ClientGone(Exception):
    """The connection to the client was closed."""


class LiveClientPort(ABC):
    """Abstract port delivering live events. Sending raises ``ClientGone``."""

    @abstractmethod
    async def send_event(self, event: dict[str, Any]) -> None:
        """Send one JSON event."""
        ...

    @abstractmethod
    async def send_audio(self, event: dict[str, Any], audio: bytes) -> None:
        """Send an ``audio`` event together with its sound; nothing may come in between."""
        ...

    @abstractmethod
    def abandon(self) -> None:
        """Stop waiting for a client that accepts no data: it counts as gone from now on."""
        ...
