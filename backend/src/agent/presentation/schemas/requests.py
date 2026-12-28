"""
Pydantic Request Schemas for Agent Presentation Layer.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class CreateAgentRequest(BaseModel):
    """HTTP Request schema for creating a new Agent."""

    workspace_id: str = Field(..., description="Owning Workspace ID", examples=["ws-100"])
    name: str = Field(..., max_length=255, description="Agent name", examples=["Support Line"])
    agent_type: str = Field(
        default="SALES", description="Agent vertical category", examples=["SALES"]
    )
    language: str | None = Field(
        default=None, description="Spoken language code, e.g. en-IN or te-IN"
    )


class UpdateAgentRequest(BaseModel):
    """HTTP Request schema for updating Agent configurations."""

    name: str | None = Field(default=None, max_length=255, description="Updated name")
    playbook_id: str | None = Field(
        default=None, min_length=1, description="Associated Playbook ID"
    )
    prompt_id: str | None = Field(default=None, min_length=1, description="Associated Prompt ID")
    tts_provider: Literal["piper"] | None = Field(default=None, description="TTS provider")
    voice_id: str | None = Field(
        default=None, min_length=1, max_length=100, description="TTS voice identifier"
    )
    language: str | None = Field(
        default=None, description="Spoken language code, e.g. en-IN or te-IN"
    )
    llm_provider: Literal["gemini"] | None = Field(default=None, description="LLM provider")
    llm_model: str | None = Field(
        default=None,
        max_length=100,
        pattern=r"^gemini-[\w.-]+$",
        description="LLM model identifier",
    )
    temperature: float | None = Field(
        default=None, ge=0.0, le=2.0, description="Sampling temperature"
    )


class CloneAgentRequest(BaseModel):
    """HTTP Request schema for cloning an existing Agent."""

    new_name: str = Field(
        ..., max_length=255, description="Name for cloned agent", examples=["Support Line Copy"]
    )
