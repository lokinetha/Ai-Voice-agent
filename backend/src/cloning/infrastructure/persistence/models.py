"""
SQLAlchemy persistence model for agent-cloning jobs.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class CloningBase(DeclarativeBase):
    """Declarative base for Cloning models."""


class CloningJobModel(CloningBase):
    """A request to build an agent from recordings/transcripts of real conversations."""

    __tablename__ = "cloning_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    agent_name: Mapped[str] = mapped_column(String(255), nullable=False)
    language: Mapped[str] = mapped_column(String(10), nullable=False, default="auto")
    # QUEUED | TRANSCRIBING | ANALYZING | BUILDING | COMPLETED | FAILED
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="QUEUED", index=True)
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # [{"file_name", "storage_key", "kind": "audio"|"text", "transcript": str|None, "attempts": int}]
    # attempts: how often processing of the file was started. transcript: None until the text has
    # been extracted, and again when the job ends.
    sources: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    # The generated AgentBlueprint, for display.
    blueprint: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    agent_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    error_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
