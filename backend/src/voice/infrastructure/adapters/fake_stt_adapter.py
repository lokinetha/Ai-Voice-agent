"""
FakeSTTAdapter implementing STTPort.

Deterministic Speech-to-Text test double: the audio payload is the UTF-8 transcript.
"""

from __future__ import annotations

import io
import wave

from voice.domain.ports.stt_port import STTPort, TranscriptionResult
from voice.domain.services.speech_text import is_telugu_text
from voice.domain.value_objects.audio_chunk import AudioChunk
from voice.domain.value_objects.audio_format import AudioFormat


class FakeSTTAdapter(STTPort):
    """Fake Speech-to-Text adapter."""

    async def transcribe_audio_chunk(
        self,
        chunk: AudioChunk,
        audio_format: AudioFormat,
        language: str | None = None,
    ) -> tuple[str, float]:
        """Return deterministic transcript for input chunk payload."""
        res = await self.transcribe_detailed(chunk, audio_format, language)
        return res.text, res.confidence

    async def transcribe_detailed(
        self,
        chunk: AudioChunk,
        audio_format: AudioFormat,
        language: str | None = None,
        max_seconds: float | None = None,
    ) -> TranscriptionResult:
        """Return the payload as text, a fixed text for real speech, or "" for silence."""
        payload = chunk.payload
        if payload.startswith(b"RIFF"):
            try:
                with wave.open(io.BytesIO(payload), "rb") as wav_file:
                    payload = wav_file.readframes(wav_file.getnframes())
            except (wave.Error, EOFError):
                pass
        payload = payload.strip(b"\x00")
        confidence = 0.95
        try:
            text = payload.decode("utf-8").strip()
        except UnicodeDecodeError:
            text = f"Transcribed speech payload chunk #{chunk.sequence_number}"
            confidence = 0.90
        if is_telugu_text(text):
            detected = "te-IN"
        else:
            detected = language if language and language != "auto" else "en-IN"
        return TranscriptionResult(text=text, confidence=confidence, language=detected)
