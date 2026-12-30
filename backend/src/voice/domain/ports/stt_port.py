"""
STTPort Interface for Voice Bounded Context.

Abstract port for Speech-to-Text transcription.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from voice.domain.value_objects.audio_chunk import AudioChunk
from voice.domain.value_objects.audio_format import AudioFormat


class STTProviderError(Exception):
    """Controlled exception for Speech-to-Text provider errors."""

    def __init__(self, message: str, code: str = "STT_PROVIDER_ERROR") -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class TranscriptionResult:
    """Provider-independent transcription outcome; ``text`` is empty when nobody spoke."""

    text: str
    confidence: float = 1.0
    language: str = "en-IN"
    duration_seconds: float = 0.0
    latency_ms: float = 0.0


class STTPort(ABC):
    """Abstract port for Speech-to-Text transcription."""

    @abstractmethod
    async def transcribe_audio_chunk(
        self,
        chunk: AudioChunk,
        audio_format: AudioFormat,
        language: str | None = None,
    ) -> tuple[str, float]:
        """Transcribe an audio chunk into text.

        Args:
            chunk: AudioChunk payload.
            audio_format: AudioFormat configuration.
            language: Optional target language code (e.g. 'en', 'te', 'auto').

        Returns:
            Tuple of (transcript_text, confidence_score).
        """
        ...

    async def transcribe_detailed(
        self,
        chunk: AudioChunk,
        audio_format: AudioFormat,
        language: str | None = None,
        max_seconds: float | None = None,
    ) -> TranscriptionResult:
        """Transcribe an audio chunk and report the spoken language.

        Providers that cannot detect the language or limit the duration inherit this version,
        which reports the requested language.

        Args:
            chunk: AudioChunk payload: raw PCM, or a complete file in any common container.
            audio_format: Layout of raw PCM payloads; files describe themselves.
            language: Optional target language code (e.g. 'en', 'te', 'auto').
            max_seconds: Refuse longer audio (error code ``AUDIO_TOO_LONG``).

        Returns:
            TranscriptionResult with the text and detected language.

        Raises:
            STTProviderError: ``INVALID_AUDIO`` or ``AUDIO_TOO_LONG`` when the audio is at fault.
        """
        text, confidence = await self.transcribe_audio_chunk(chunk, audio_format, language)
        known = language if language and language != "auto" else TranscriptionResult.language
        return TranscriptionResult(text=text, confidence=confidence, language=known)
