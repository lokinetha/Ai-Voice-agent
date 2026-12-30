"""
RecordVoiceTurn Command and CommandHandler.
"""

from __future__ import annotations

from dataclasses import dataclass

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
class RecordVoiceTurnCommand(Command):
    """Command recording one finished exchange of a live session: words, audio and timings.

    ``reply`` is the part of the answer that was spoken; it is empty if there was none.
    Timings are ``None`` when the step did not happen.
    """

    session_id: str
    transcript: str
    confidence: float = 1.0
    reply: str = ""
    audio_seconds: float = 0.0
    bytes_received: int = 0
    bytes_sent: tuple[int, ...] = ()
    latency_ms: float | None = None
    stt_ms: float | None = None
    tts_ms: float | None = None


class RecordVoiceTurnHandler(CommandHandler[RecordVoiceTurnCommand, VoiceSessionDTO]):
    """Handler executing RecordVoiceTurnCommand."""

    def __init__(
        self, session_repository: VoiceSessionRepository, unit_of_work: UnitOfWork
    ) -> None:
        self._repo = session_repository
        self._uow = unit_of_work

    async def handle(self, command: RecordVoiceTurnCommand) -> Result[VoiceSessionDTO]:
        """Add the exchange to the session."""
        session = await self._repo.get_by_id(EntityId(command.session_id))
        if session is None:
            return Result.fail(Error("NOT_FOUND", f"VoiceSession '{command.session_id}' not found"))

        customer_turn = session.start_turn("USER")
        if customer_turn.is_failure:
            return Result.fail(customer_turn.error)
        session.record_speech_transcribed(
            str(customer_turn.value.id.value), command.transcript, command.confidence
        )
        if command.reply:
            agent_turn_id = str(session.start_turn("AGENT").value.id.value)
            session.record_agent_response(agent_turn_id, command.reply)
            if command.bytes_sent:
                session.record_speech_synthesized(agent_turn_id, sum(command.bytes_sent))

        for stream in session.streams:
            if stream.stream_type == "OUTBOUND":
                for size in command.bytes_sent:
                    stream.record_chunk(size)
            elif command.bytes_received:
                stream.record_chunk(command.bytes_received)
        session.record_measurements(
            latency_ms=command.latency_ms,
            stt_ms=command.stt_ms,
            tts_ms=command.tts_ms,
            audio_seconds=command.audio_seconds,
        )

        async with self._uow:
            await self._repo.save(session)
            await self._uow.commit()
        return Result.ok(VoiceMapper.to_dto(session))
