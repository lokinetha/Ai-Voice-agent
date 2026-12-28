"""
LiveStoreAdapter implementing LiveStorePort with a short database session per operation.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractAsyncContextManager, aclosing
from typing import TYPE_CHECKING

from agent.application.queries.get_agent import GetAgentQuery
from agent.bootstrap.dependency_injection import AgentContainer
from agent_runtime.application.services.agent_runtime_service import AgentTurnError
from shared.kernel.result import Result
from sqlalchemy.ext.asyncio import AsyncSession

from voice.application.commands.end_voice_session import EndVoiceSessionCommand
from voice.application.commands.record_voice_turn import RecordVoiceTurnCommand
from voice.application.commands.start_voice_session import StartVoiceSessionCommand
from voice.application.ports.live_store_port import (
    LiveAgent,
    LiveStorePort,
    LiveVoiceError,
)
from voice.domain.ports.conversation_port import ConversationPortError

if TYPE_CHECKING:
    from voice.bootstrap.dependency_injection import VoiceContainer


class LiveStoreAdapter(LiveStorePort):
    """Runs every operation through the normal application handlers."""

    def __init__(
        self,
        open_database: Callable[[], AbstractAsyncContextManager[AsyncSession]],
        create_container: Callable[[AsyncSession], VoiceContainer],
        stt_provider_name: str,
        tts_provider_name: str,
    ) -> None:
        self._open_database = open_database
        self._create_container = create_container
        self._stt_provider_name = stt_provider_name
        self._tts_provider_name = tts_provider_name

    async def get_agent(self, agent_id: str) -> LiveAgent:
        async with self._open_database() as session:
            handler = AgentContainer(session).get_agent_handler()
            agent = _unwrap(await handler.handle(GetAgentQuery(agent_id)))
        return LiveAgent(
            id=agent.id,
            workspace_id=agent.workspace_id,
            name=agent.name,
            max_concurrent_sessions=agent.runtime_config.max_concurrent_sessions,
        )

    async def open_session(
        self, agent: LiveAgent, conversation_id: str | None, language: str
    ) -> tuple[str, str]:
        async with self._open_database() as session:
            container = self._create_container(session)
            if conversation_id is None:
                conversation_id = _unwrap(
                    await container.conversations.start(agent.workspace_id, agent.id, language)
                )
            else:
                _unwrap(
                    await container.conversations.require_open(
                        agent.workspace_id, agent.id, conversation_id
                    )
                )
            voice_session = _unwrap(
                await container.get_start_voice_session_handler().handle(
                    StartVoiceSessionCommand(
                        workspace_id=agent.workspace_id,
                        agent_id=agent.id,
                        conversation_id=conversation_id,
                        stt_provider_name=self._stt_provider_name,
                        tts_provider_name=self._tts_provider_name,
                        telephony_provider_name="browser",
                    )
                )
            )
        return voice_session.id, conversation_id

    async def add_message(self, conversation_id: str, role: str, content: str) -> None:
        async with self._open_database() as session:
            conversations = self._create_container(session).conversation_port
            try:
                await conversations.append_message_to_conversation(conversation_id, role, content)
            except ConversationPortError as err:
                raise LiveVoiceError(err.code, err.message) from err

    async def stream_reply(
        self, agent: LiveAgent, conversation_id: str, text: str, language: str
    ) -> AsyncGenerator[str]:
        async with self._open_database() as session:
            runtime = self._create_container(session).agent_runtime_service
            stream = runtime.execute_turn_stream(
                workspace_id=agent.workspace_id,
                agent_id=agent.id,
                conversation_id=conversation_id,
                message_text=text,
                language=language,
            )
            try:
                async with aclosing(stream) as deltas:
                    async for delta in deltas:
                        # Everything has been read: do not occupy a connection while the
                        # model writes. Without an open transaction this costs nothing.
                        await session.commit()
                        yield delta
            except AgentTurnError as err:
                raise LiveVoiceError(err.code, err.message) from err

    async def record_turn(self, turn: RecordVoiceTurnCommand) -> None:
        async with self._open_database() as session:
            handler = self._create_container(session).get_record_voice_turn_handler()
            _unwrap(await handler.handle(turn))

    async def close_session(self, session_id: str, error_message: str = "") -> None:
        async with self._open_database() as session:
            handler = self._create_container(session).get_end_voice_session_handler()
            _unwrap(
                await handler.handle(
                    EndVoiceSessionCommand(session_id, error_message=error_message)
                )
            )


def _unwrap[T](result: Result[T]) -> T:
    if result.is_failure:
        raise LiveVoiceError(result.error.code, result.error.message)
    return result.value
