"""
ExecuteVoiceTurn Command and CommandHandler.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from shared.kernel.cqrs import Command, CommandHandler
from shared.kernel.result import Result
from shared.kernel.unit_of_work import UnitOfWork

from voice.application.dto.voice_pipeline_dto import (
    VoiceTurnInput,
    VoiceTurnResult,
)
from voice.application.services.voice_agent_pipeline import VoiceAgentPipeline
from voice.application.services.voice_conversations import VoiceConversations


@dataclass(frozen=True)
class ExecuteVoiceTurnCommand(Command):
    """Command requesting execution of an end-to-end voice turn.

    Without ``conversation_id`` a new conversation is started once speech was recognised.
    """

    workspace_id: str
    agent_id: str
    audio_bytes: bytes
    conversation_id: str = ""
    language: str | None = None
    max_audio_seconds: float | None = None


class ExecuteVoiceTurnHandler(CommandHandler[ExecuteVoiceTurnCommand, VoiceTurnResult]):
    """CQRS Handler executing ExecuteVoiceTurnCommand via VoiceAgentPipeline."""

    def __init__(
        self,
        pipeline: VoiceAgentPipeline,
        conversations: VoiceConversations,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._pipeline = pipeline
        self._conversations = conversations
        self._uow = unit_of_work

    async def handle(self, command: ExecuteVoiceTurnCommand) -> Result[VoiceTurnResult]:
        """Execute end-to-end voice turn pipeline."""
        turn = VoiceTurnInput(
            workspace_id=command.workspace_id,
            agent_id=command.agent_id,
            conversation_id=command.conversation_id,
            audio_bytes=command.audio_bytes,
            language=command.language,
            max_audio_seconds=command.max_audio_seconds,
        )
        if command.conversation_id:
            check = await self._conversations.require_open(
                command.workspace_id, command.agent_id, command.conversation_id
            )
            if check.is_failure:
                return Result.fail(check.error)

        # Recognition may wait for the GPU: give the database connection back in the meantime.
        await self._uow.commit()
        transcription = await self._pipeline.transcribe(turn)
        if transcription.is_failure:
            return Result.fail(transcription.error)

        if not turn.conversation_id:
            started = await self._conversations.start(
                command.workspace_id, command.agent_id, transcription.value.language
            )
            if started.is_failure:
                return Result.fail(started.error)
            turn = replace(turn, conversation_id=started.value)
        return await self._pipeline.respond(turn, transcription.value)
