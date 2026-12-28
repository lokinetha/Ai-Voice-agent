"""
Pydantic Schemas of the live voice API.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, TypeAdapter

ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"

_ResourceId = Annotated[str, Field(pattern=ID_PATTERN)]


class LiveStartMessage(BaseModel):
    """First message of the client: who is calling and which agent to talk to."""

    type: Literal["start"]
    token: str = Field(max_length=8192)
    agent_id: _ResourceId
    language: str = Field(default="auto", max_length=20)
    conversation_id: _ResourceId | None = None


class LiveTextMessage(BaseModel):
    """A typed utterance."""

    type: Literal["text"]
    text: str


class LiveControlMessage(BaseModel):
    """Turn-taking signals without further content."""

    type: Literal["end_of_utterance", "stop"]


class LiveInterruptMessage(BaseModel):
    """Stop the agent, because the customer talks on or, with ``discard``, wants to drop it."""

    type: Literal["interrupt"]
    discard: bool = False


LiveMessage = Annotated[
    LiveStartMessage | LiveTextMessage | LiveInterruptMessage | LiveControlMessage,
    Field(discriminator="type"),
]
parse_live_message = TypeAdapter(LiveMessage).validate_json


class LiveTurnMetricsResponse(BaseModel):
    stt_ms: float
    llm_ms: float
    tts_ms: float
    total_ms: float


class LiveTurnResponse(BaseModel):
    """HTTP Response schema of one complete voice turn."""

    conversation_id: str
    transcript: str
    language: str
    response_text: str
    audio_base64: str = Field(description="The agent's answer as a WAV file")
    metrics: LiveTurnMetricsResponse
