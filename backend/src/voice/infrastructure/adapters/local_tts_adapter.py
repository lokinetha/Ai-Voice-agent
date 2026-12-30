"""
LocalTTSAdapter implementing TTSPort for Voice Bounded Context.

Uses a local, offline Text-to-Speech engine (pyttsx3/SAPI5/eSpeak) without
external cloud API keys or paid vendor dependencies.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from voice.domain.ports.tts_port import TTSPort, TTSProviderError
from voice.domain.services.wav import wav_duration_seconds
from voice.domain.value_objects.audio_format import AudioFormat

__all__ = ["LocalTTSAdapter", "LocalTTSSynthesisResult", "TTSProviderError"]


@dataclass(frozen=True)
class LocalTTSSynthesisResult:
    """Detailed provider-independent TTS synthesis metadata result."""

    audio_bytes: bytes
    audio_format: AudioFormat
    duration_seconds: float = 0.0
    latency_ms: float = 0.0


class LocalTTSAdapter(TTSPort):
    """Local offline Text-to-Speech adapter implementing TTSPort."""

    def __init__(
        self,
        voice_id: str | None = None,
        rate: int | None = None,
        volume: float | None = None,
        tts_engine: Any | None = None,
    ) -> None:
        """Initialize LocalTTSAdapter."""
        self._voice_id = voice_id or os.getenv("TTS_VOICE", "default").strip()
        env_rate = os.getenv("TTS_RATE", "150").strip()
        self._rate = rate if rate is not None else int(env_rate if env_rate.isdigit() else "150")
        env_vol = os.getenv("TTS_VOLUME", "1.0").strip()
        try:
            self._volume = volume if volume is not None else float(env_vol)
        except ValueError:
            self._volume = 1.0
        self._tts_engine = tts_engine
        self._engine_lock = threading.Lock()

    @property
    def voice_id(self) -> str:
        return self._voice_id

    @property
    def rate(self) -> int:
        return self._rate

    @property
    def volume(self) -> float:
        return self._volume

    def _create_engine(self) -> Any:
        """Create a pyttsx3 engine; its drivers may only be used by the thread that did."""
        if self._tts_engine is not None:
            return self._tts_engine
        try:
            import pyttsx3

            engine = pyttsx3.init()
            engine.setProperty("rate", self._rate)
            engine.setProperty("volume", self._volume)
            return engine
        except Exception as exc:
            raise TTSProviderError(f"Failed to initialize local pyttsx3 engine: {exc}") from exc

    async def synthesize_speech(
        self,
        text: str,
        voice_id: str,
        audio_format: AudioFormat,
        language: str | None = None,
    ) -> bytes:
        """Synthesize input text into audio bytes."""
        result = await self.synthesize_detailed(text, voice_id, audio_format, language)
        return result.audio_bytes

    async def synthesize_detailed(
        self,
        text: str,
        voice_id: str,
        audio_format: AudioFormat,
        language: str | None = None,
    ) -> LocalTTSSynthesisResult:
        """Synthesize text and return detailed result including format and duration metadata."""
        if not text or not text.strip():
            raise TTSProviderError("Input text for TTS synthesis cannot be empty", code="INVALID_TEXT")

        started = time.perf_counter()
        voice = voice_id if voice_id and voice_id != "default" else self._voice_id
        try:
            audio_bytes = await asyncio.to_thread(self._synthesize, text, voice)
            duration = wav_duration_seconds(audio_bytes)
        except TTSProviderError:
            raise
        except Exception as exc:
            raise TTSProviderError(f"Local TTS synthesis failed: {exc}") from exc
        return LocalTTSSynthesisResult(
            audio_bytes=audio_bytes,
            audio_format=replace(audio_format, container="wav"),
            duration_seconds=round(duration, 2),
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
        )

    def _synthesize(self, text: str, voice: str) -> bytes:
        with self._engine_lock, tempfile.TemporaryDirectory() as directory:
            engine = self._create_engine()
            if voice != "default":
                for candidate in engine.getProperty("voices"):
                    if voice.lower() in f"{candidate.name} {candidate.id}".lower():
                        engine.setProperty("voice", candidate.id)
                        break
            output = Path(directory) / "speech.wav"
            engine.save_to_file(text, str(output))
            engine.runAndWait()
            if not output.is_file() or output.stat().st_size <= 44:
                raise TTSProviderError("The local speech engine produced no audio")
            return output.read_bytes()
