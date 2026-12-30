"""
LiveStorePort: what a live voice session needs from the rest of the application.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator
from dataclasses import dataclass

from voice.application.commands.record_voice_turn import RecordVoiceTurnCommand


class LiveVoiceError(Exception):
    """A failure with a message that is safe to show to the client."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class LiveAgent:
    """The agent a client talks to."""

    id: str
    workspace_id: str
    name: str
    max_concurrent_sessions: int


class LiveStorePort(ABC):
    """Abstract port to agents, conversations and voice sessions.

    A live session lasts for minutes, so implementations must not keep a database connection
    between calls. Expected failures are raised as ``LiveVoiceError``.
    """

    @abstractmethod
    async def get_agent(self, agent_id: str) -> LiveAgent:
        """Load the agent."""
        ...

    @abstractmethod
    async def open_session(
        self, agent: LiveAgent, conversation_id: str | None, language: str
    ) -> tuple[str, str]:
        """Start a voice session in the given conversation, or in a new one.

        Returns:
            Tuple of (voice session id, conversation id).
        """
        ...

    @abstractmethod
    async def add_message(self, conversation_id: str, role: str, content: str) -> None:
        """Add a message of the CUSTOMER or the AGENT to the conversation."""
        ...

    @abstractmethod
    def stream_reply(
        self, agent: LiveAgent, conversation_id: str, text: str, language: str
    ) -> AsyncGenerator[str]:
        """Yield the agent's answer to ``text`` piece by piece."""
        ...

    @abstractmethod
    async def record_turn(self, turn: RecordVoiceTurnCommand) -> None:
        """Add a finished turn to the voice session."""
        ...

    @abstractmethod
    async def close_session(self, session_id: str, error_message: str = "") -> None:
        """Mark the voice session as ended, or as failed if there is an error message."""
        ...
