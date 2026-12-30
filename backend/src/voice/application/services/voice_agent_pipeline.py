"""
VoiceAgentPipeline Application Orchestrator for End-to-End Voice Turns.

Orchestrates Multilingual STT -> Conversation -> AgentRuntimeService (Gemini + Prompt + Knowledge)
-> Conversation -> Multilingual TTS -> Output Audio File.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from pathlib import Path

from agent_runtime.application.services.agent_runtime_service import (
    AgentRuntimeService,
)
from shared.config.settings import settings
from shared.kernel.result import Error, Result

from voice.application.dto.voice_pipeline_dto import (
    VoiceTurnInput,
    VoiceTurnResult,
)
from voice.application.services.languages import supported_language
from voice.application.services.provider_errors import to_stt_error, to_tts_error
from voice.domain.ports.conversation_port import (
    ConversationPort,
    ConversationPortError,
)
from voice.domain.ports.stt_port import STTPort, TranscriptionResult
from voice.domain.ports.tts_port import TTSPort
from voice.domain.value_objects.audio_chunk import AudioChunk
from voice.domain.value_objects.audio_format import AudioFormat

logger = logging.getLogger(__name__)


class VoiceAgentPipeline:
    """End-to-End Multilingual Voice Agent Pipeline Orchestrator."""

    def __init__(
        self,
        stt_port: STTPort,
        agent_runtime_service: AgentRuntimeService,
        tts_port: TTSPort,
        conversation_port: ConversationPort,
    ) -> None:
        self._stt_port = stt_port
        self._runtime_service = agent_runtime_service
        self._tts_port = tts_port
        self._conv_port = conversation_port

    async def execute_voice_turn(self, turn_input: VoiceTurnInput) -> Result[VoiceTurnResult]:
        """Execute complete end-to-end multilingual voice turn pipeline."""
        transcription = await self.transcribe(turn_input)
        if transcription.is_failure:
            return Result.fail(transcription.error)
        return await self.respond(turn_input, transcription.value)

    async def transcribe(self, turn_input: VoiceTurnInput) -> Result[TranscriptionResult]:
        """Turn the customer's recording into text in one of the supported languages."""
        language = supported_language(turn_input.language or settings.whisper_language)
        if language is None:
            return self._unsupported(turn_input.language or "")

        audio = turn_input.audio_bytes
        if turn_input.audio_file_path:
            path = Path(turn_input.audio_file_path)
            try:
                audio = await asyncio.to_thread(path.read_bytes)
            except FileNotFoundError:
                return Result.fail(Error("FILE_NOT_FOUND", f"Input audio file not found: {path}"))
            except OSError as err:
                return Result.fail(Error("READ_ERROR", f"Failed to read input audio file: {err}"))
        if not audio:
            return Result.fail(Error("INVALID_AUDIO", "Input audio payload cannot be empty"))

        started = time.perf_counter()
        try:
            transcription = await self._stt_port.transcribe_detailed(
                AudioChunk(payload=audio),
                AudioFormat(sample_rate=16000),
                language=language,
                max_seconds=turn_input.max_audio_seconds,
            )
        except Exception as err:
            return Result.fail(to_stt_error(err))

        if not transcription.text.strip():
            return Result.fail(Error("STT_EMPTY_TRANSCRIPT", "No speech was found in the audio"))
        detected = supported_language(transcription.language)
        if detected is None:
            return self._unsupported(transcription.language)
        return Result.ok(
            replace(transcription, language=detected, latency_ms=_elapsed_ms(started))
        )

    async def respond(
        self, turn_input: VoiceTurnInput, transcription: TranscriptionResult
    ) -> Result[VoiceTurnResult]:
        """Record what the customer said, generate the agent's reply and speak it."""
        started = time.perf_counter()
        correlation_id = (
            turn_input.correlation_id or f"{turn_input.workspace_id}:{turn_input.conversation_id}"
        )
        try:
            await self._conv_port.append_message_to_conversation(
                conversation_id=turn_input.conversation_id,
                role="CUSTOMER",
                content=transcription.text,
            )
        except ConversationPortError as err:
            return Result.fail(Error(err.code, err.message))

        llm_started = time.perf_counter()
        response = await self._runtime_service.execute_turn(
            workspace_id=turn_input.workspace_id,
            agent_id=turn_input.agent_id,
            conversation_id=turn_input.conversation_id,
            message_text=transcription.text,
            correlation_id=correlation_id,
            language=transcription.language,
        )
        if response.is_failure:
            return Result.fail(response.error)
        reply = response.value.content
        llm_latency = _elapsed_ms(llm_started)

        tts_started = time.perf_counter()
        try:
            audio = await self._tts_port.synthesize_speech(
                text=reply,
                voice_id=turn_input.voice_id,
                audio_format=AudioFormat(sample_rate=16000),
                language=transcription.language,
            )
        except Exception as err:
            return Result.fail(to_tts_error(err))
        tts_latency = _elapsed_ms(tts_started)

        if turn_input.output_audio_path:
            try:
                await asyncio.to_thread(_write_file, Path(turn_input.output_audio_path), audio)
            except OSError as err:
                logger.warning(
                    "Failed to write output audio file to '%s': %s",
                    turn_input.output_audio_path,
                    err,
                )

        return Result.ok(
            VoiceTurnResult(
                transcript=transcription.text,
                agent_response_text=reply,
                audio_bytes=audio,
                output_audio_path=turn_input.output_audio_path,
                workspace_id=turn_input.workspace_id,
                agent_id=turn_input.agent_id,
                conversation_id=turn_input.conversation_id,
                correlation_id=correlation_id,
                detected_language=transcription.language,
                stt_latency_ms=transcription.latency_ms,
                llm_latency_ms=llm_latency,
                tts_latency_ms=tts_latency,
                total_latency_ms=round(transcription.latency_ms + _elapsed_ms(started), 2),
            )
        )

    @staticmethod
    def _unsupported(language: str) -> Result[TranscriptionResult]:
        supported = ", ".join(settings.supported_languages)
        return Result.fail(
            Error(
                "UNSUPPORTED_LANGUAGE",
                f"Language '{language}' is not supported. Supported languages: {supported}",
            )
        )


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 2)


def _write_file(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
