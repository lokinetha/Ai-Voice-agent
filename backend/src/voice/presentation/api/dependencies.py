"""
Construction of the voice handlers that need the application's shared runtime.
"""

from __future__ import annotations

from typing import Any

from fastapi import Depends
from shared.presentation.http import get_session
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import HTTPConnection

from voice.bootstrap.dependency_injection import VoiceContainer


def create_voice_container(app: Any, session: AsyncSession) -> VoiceContainer:
    """Wire the voice context with the speech models and the agent runtime of ``app``."""
    runtime = app.state.runtime
    return VoiceContainer(
        session,
        stt_port=runtime.stt,
        tts_port=runtime.tts,
        llm_runtime_port=runtime.llm,
        agent_runtime_service=runtime.agent_runtime_service(session),
    )


def get_voice_container(
    connection: HTTPConnection, session: AsyncSession = Depends(get_session)
) -> VoiceContainer:
    """Dependency for routes whose handler talks to an agent."""
    return create_voice_container(connection.app, session)
