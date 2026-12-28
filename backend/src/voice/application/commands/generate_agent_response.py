"""
GenerateAgentResponse Command and CommandHandler.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from agent_runtime.application.services.agent_runtime_service import (
    AgentRuntimeService,
)
from shared.kernel.cqrs import Command, CommandHandler
from shared.kernel.result import Error, Result
from shared.kernel.unit_of_work import UnitOfWork
from shared.kernel.value_objects import EntityId

from voice.application.dto.voice_dto import VoiceSessionDTO
from voice.application.mappers.voice_mapper import VoiceMapper
from voice.domain.repositories.voice_session_repository import (
    VoiceSessionRepository,
)


@dataclass(frozen=True)
class GenerateAgentResponseCommand(Command):
    """Command requesting AI Agent text response generation via AgentRuntimeService."""

    session_id: str
    user_prompt: str = ""


class GenerateAgentResponseHandler(CommandHandler[GenerateAgentResponseCommand, VoiceSessionDTO]):
    """Handler executing GenerateAgentResponseCommand via AgentRuntimeService."""

    def __init__(
        self,
        session_repository: VoiceSessionRepository,
        agent_runtime_service: AgentRuntimeService,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._repo = session_repository
        self._runtime = agent_runtime_service
        self._uow = unit_of_work

    async def handle(self, command: GenerateAgentResponseCommand) -> Result[VoiceSessionDTO]:
        """Execute GenerateAgentResponseCommand."""
        if not command.session_id:
            return Result.fail(Error("VALIDATION_ERROR", "session_id required"))

        session = await self._repo.get_by_id(EntityId(command.session_id))
        if session is None:
            return Result.fail(Error("NOT_FOUND", f"VoiceSession '{command.session_id}' not found"))

        latest_turn = next((t for t in reversed(session.turns) if t.transcript), None)
        prompt_text = command.user_prompt or (latest_turn.transcript if latest_turn else "Hello")

        agent_turn_res = session.start_turn("AGENT")
        if agent_turn_res.is_failure:
            return Result.fail(agent_turn_res.error)

        # The runtime also records the reply in the Conversation.
        started = time.perf_counter()
        response = await self._runtime.execute_turn(
            workspace_id=str(session.workspace_id.value),
            agent_id=str(session.agent_id.value),
            conversation_id=str(session.conversation_id.value),
            message_text=prompt_text,
        )
        if response.is_failure:
            return Result.fail(response.error)

        session.record_agent_response(
            str(agent_turn_res.value.id.value), response.value.content
        )
        session.record_measurements(latency_ms=(time.perf_counter() - started) * 1000)

        async with self._uow:
            await self._repo.save(session)
            await self._uow.commit()

        return Result.ok(VoiceMapper.to_dto(session))
