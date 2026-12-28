"""
Pydantic Request Schemas for Voice Presentation Layer.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field

# PostgreSQL text cannot contain NUL.
NO_NUL = r"^[^\x00]*$"

_Name = Annotated[str, Field(min_length=1, max_length=50, pattern=NO_NUL)]
_Id = Annotated[str, Field(min_length=1, max_length=64, pattern=NO_NUL)]


class StartVoiceSessionRequest(BaseModel):
    """HTTP Request schema for starting a voice session."""

    workspace_id: _Id = Field(..., description="Workspace ID")
    agent_id: _Id = Field(..., description="Agent ID")
    conversation_id: _Id = Field(..., description="Conversation ID")
    stt_provider_name: _Name = Field(default="fake_stt", description="STT Provider identifier")
    tts_provider_name: _Name = Field(default="fake_tts", description="TTS Provider identifier")
    telephony_provider_name: _Name = Field(
        default="fake_telephony", description="Telephony Provider identifier"
    )
    sample_rate: int = Field(default=16000, ge=8000, le=48000, description="Audio sample rate in Hz")
    channels: int = Field(default=1, ge=1, le=2, description="Channel count (1=mono, 2=stereo)")
    encoding: _Name = Field(default="pcm_s16le", description="Audio encoding codec")


class ProcessTranscriptRequest(BaseModel):
    """HTTP Request schema for processing user transcript."""

    transcript: str = Field(
        ..., min_length=1, max_length=10000, pattern=NO_NUL, description="Transcribed speech text"
    )
    confidence: float = Field(default=1.0, ge=0, le=1, description="Transcription confidence score")


class GenerateAgentResponseRequest(BaseModel):
    """HTTP Request schema for generating AI Agent response."""

    user_prompt: str = Field(
        default="", max_length=10000, pattern=NO_NUL, description="Optional user prompt text override"
    )


class SynthesizeResponseRequest(BaseModel):
    """HTTP Request schema for TTS audio synthesis."""

    voice_id: str = Field(
        default="default_agent_voice", max_length=255, description="TTS Voice ID model"
    )


class EndVoiceSessionRequest(BaseModel):
    """HTTP Request schema for ending a voice session."""

    reason: str = Field(
        default="User hangup", max_length=500, description="Reason for session end"
    )
