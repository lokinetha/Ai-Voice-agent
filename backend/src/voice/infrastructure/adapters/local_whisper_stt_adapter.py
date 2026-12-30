"""
LocalWhisperSTTAdapter implementing STTPort for Voice Bounded Context.

Uses a local Whisper-compatible model for Speech-to-Text transcription
supporting automatic language detection and multilingual transcription (English, Telugu).
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
from typing import Any

from voice.domain.ports.stt_port import (
    STTPort,
    STTProviderError,
    TranscriptionResult,
)
from voice.domain.services.speech_text import is_telugu_text
from voice.domain.value_objects.audio_chunk import AudioChunk
from voice.domain.value_objects.audio_format import AudioFormat
from voice.infrastructure.adapters.audio_decoder import SAMPLE_RATE, decode_audio

# Names used by other contexts from before these types moved into the domain layer.
WhisperTranscriptionResult = TranscriptionResult

__all__ = [
    "LocalWhisperSTTAdapter",
    "STTProviderError",
    "WhisperTranscriptionResult",
    "is_telugu_text",
    "normalize_language_code",
]

MAX_RECORDING_SECONDS = 3600.0


def normalize_language_code(lang: str | None) -> str | None:
    """Normalize language code for Whisper (e.g. 'te-IN' -> 'te', 'en-IN' -> 'en', 'auto' -> None)."""
    if not lang or lang.strip().lower() == "auto":
        return None
    return lang.strip().lower().split("-")[0]


class LocalWhisperSTTAdapter(STTPort):
    """Local Whisper Speech-to-Text adapter implementing STTPort."""

    def __init__(
        self,
        model_name: str | None = None,
        model_path: str | None = None,
        device: str | None = None,
        model_engine: Any | None = None,
    ) -> None:
        """Initialize LocalWhisperSTTAdapter."""
        self._model_name = model_name or os.getenv("WHISPER_MODEL", "tiny").strip()
        self._model_path = model_path or os.getenv("WHISPER_MODEL_PATH", "").strip()
        self._device = device or os.getenv("WHISPER_DEVICE", "cpu").strip()
        self._model_engine = model_engine
        self._engine_lock = threading.Lock()

    @property
    def model_name(self) -> str:
        return self._model_name

    def _get_engine(self) -> Any:
        """Retrieve or lazily initialize the Whisper model engine."""
        if self._model_engine is None:
            try:
                import whisper

                kwargs: dict[str, Any] = {"device": self._device}
                if self._model_path and os.path.exists(self._model_path):
                    kwargs["download_root"] = self._model_path
                self._model_engine = whisper.load_model(self._model_name, **kwargs)
            except Exception as exc:
                raise STTProviderError(
                    f"Failed to load local Whisper model '{self._model_name}': {exc}"
                ) from exc
        return self._model_engine

    async def transcribe_audio_chunk(
        self,
        chunk: AudioChunk,
        audio_format: AudioFormat,
        language: str | None = None,
    ) -> tuple[str, float]:
        """Transcribe an audio chunk using local Whisper model."""
        result = await self.transcribe_detailed(chunk, audio_format, language)
        return result.text, result.confidence

    async def transcribe_detailed(
        self,
        chunk: AudioChunk,
        audio_format: AudioFormat,
        language: str | None = None,
        max_seconds: float | None = None,
    ) -> TranscriptionResult:
        """Detailed transcription returning text, confidence, language, and timing metadata."""
        if not chunk.payload:
            raise STTProviderError("Audio chunk payload cannot be empty", code="INVALID_AUDIO")
        try:
            return await asyncio.to_thread(
                self._transcribe,
                chunk.payload,
                audio_format,
                normalize_language_code(language),
                max_seconds or MAX_RECORDING_SECONDS,
            )
        except STTProviderError:
            raise
        except Exception as exc:
            raise STTProviderError(f"Local Whisper transcription failed: {exc}") from exc

    def _transcribe(
        self, payload: bytes, audio_format: AudioFormat, language: str | None, max_seconds: float
    ) -> TranscriptionResult:
        started = time.perf_counter()
        audio = decode_audio(payload, audio_format, max_seconds)
        # task="transcribe" (not "translate") keeps the text in the spoken language.
        with self._engine_lock:
            result = self._get_engine().transcribe(audio, task="transcribe", language=language)

        code = result.get("language") or language or "en"
        segments = result.get("segments", [])
        average_log_probability = (
            sum(segment.get("avg_logprob", 0.0) for segment in segments) / len(segments)
            if segments
            else 0.0
        )
        return TranscriptionResult(
            text=result.get("text", "").strip(),
            confidence=max(0.0, min(1.0, 1.0 + average_log_probability)),
            language={"te": "te-IN", "en": "en-IN"}.get(code, code),
            duration_seconds=round(len(audio) / SAMPLE_RATE, 2),
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
        )
