"""
Unit tests for LocalWhisperSTTAdapter and LocalTTSAdapter.

Tests successful transcription, synthesis, invalid input handling, and metadata
without external network calls or downloading large ML models.
"""

from __future__ import annotations

import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace

from voice.domain.services.wav import pcm_to_wav
from voice.domain.value_objects.audio_chunk import AudioChunk
from voice.domain.value_objects.audio_format import AudioFormat
from voice.infrastructure.adapters.local_tts_adapter import (
    LocalTTSAdapter,
    TTSProviderError,
)
from voice.infrastructure.adapters.local_whisper_stt_adapter import (
    LocalWhisperSTTAdapter,
    STTProviderError,
)


class MockWhisperEngine:
    """Mock engine simulating openai-whisper without model downloads."""

    def __init__(self, text: str = "Hello from local Whisper", avg_logprob: float = -0.04) -> None:
        self.text = text
        self.avg_logprob = avg_logprob

    def transcribe(self, audio: object, task: str, language: str | None) -> dict[str, object]:
        return {
            "text": f" {self.text}",
            "language": language or "en",
            "segments": [{"avg_logprob": self.avg_logprob}],
        }


class MockTTSEngine:
    """Mock engine simulating pyttsx3 without hardware audio calls."""

    def __init__(self, pcm_data: bytes = b"MOCK_AUDIO_SYNTHESIS") -> None:
        self.pcm_data = pcm_data
        self.voice = ""

    def getProperty(self, name: str) -> list[SimpleNamespace]:  # noqa: N802 - pyttsx3 API
        return [
            SimpleNamespace(id="HKEY/David", name="David"),
            SimpleNamespace(id="HKEY/Zira", name="Zira English_Female"),
        ]

    def setProperty(self, name: str, value: str) -> None:  # noqa: N802 - pyttsx3 API
        self.voice = value

    def save_to_file(self, text: str, path: str) -> None:
        self.path = path

    def runAndWait(self) -> None:  # noqa: N802 - pyttsx3 API
        if self.pcm_data:
            Path(self.path).write_bytes(pcm_to_wav(self.pcm_data))


class TestLocalSTTAdapter(unittest.TestCase):
    """Unit test suite for LocalWhisperSTTAdapter."""

    def test_transcribe_audio_chunk_success(self) -> None:
        async def run() -> None:
            mock_engine = MockWhisperEngine(text="Transcribed speech text", avg_logprob=-0.02)
            adapter = LocalWhisperSTTAdapter(
                model_name="tiny",
                model_engine=mock_engine,
            )

            chunk = AudioChunk(payload=bytes(3200), sequence_number=1)
            fmt = AudioFormat(sample_rate=16000)

            text, confidence = await adapter.transcribe_audio_chunk(chunk, fmt)
            self.assertEqual(text, "Transcribed speech text")
            self.assertAlmostEqual(confidence, 0.98)

        asyncio.run(run())

    def test_transcribe_detailed_metadata(self) -> None:
        async def run() -> None:
            mock_engine = MockWhisperEngine(text="Detailed transcript test", avg_logprob=-0.08)
            adapter = LocalWhisperSTTAdapter(model_engine=mock_engine)

            chunk = AudioChunk(payload=bytes(3200), sequence_number=1)
            fmt = AudioFormat(sample_rate=16000)

            res = await adapter.transcribe_detailed(chunk, fmt)
            self.assertEqual(res.text, "Detailed transcript test")
            self.assertAlmostEqual(res.confidence, 0.92)
            self.assertEqual(res.language, "en-IN")
            self.assertGreater(res.duration_seconds, 0.0)
            self.assertGreaterEqual(res.latency_ms, 0.0)

        asyncio.run(run())

    def test_transcribe_empty_payload_failure(self) -> None:
        async def run() -> None:
            adapter = LocalWhisperSTTAdapter(model_engine=MockWhisperEngine())
            chunk = AudioChunk(payload=b"", sequence_number=1)
            fmt = AudioFormat()

            with self.assertRaises(STTProviderError) as ctx:
                await adapter.transcribe_audio_chunk(chunk, fmt)
            self.assertEqual(ctx.exception.code, "INVALID_AUDIO")

        asyncio.run(run())


class TestLocalTTSAdapter(unittest.TestCase):
    """Unit test suite for LocalTTSAdapter."""

    def test_synthesize_speech_success(self) -> None:
        async def run() -> None:
            mock_engine = MockTTSEngine(pcm_data=b"AUDIO_DATA_PAYLOAD")
            adapter = LocalTTSAdapter(
                voice_id="english_female",
                rate=160,
                volume=0.9,
                tts_engine=mock_engine,
            )

            fmt = AudioFormat(sample_rate=22050)
            audio_bytes = await adapter.synthesize_speech(
                text="Hello local synthesis",
                voice_id="english_female",
                audio_format=fmt,
            )

            self.assertTrue(len(audio_bytes) > 0)
            self.assertIn(b"AUDIO_DATA_PAYLOAD", audio_bytes)
            self.assertEqual(mock_engine.voice, "HKEY/Zira")

        asyncio.run(run())

    def test_synthesize_detailed_metadata(self) -> None:
        async def run() -> None:
            mock_engine = MockTTSEngine(pcm_data=b"DETAILED_AUDIO" * 1000)
            adapter = LocalTTSAdapter(tts_engine=mock_engine)

            fmt = AudioFormat(sample_rate=16000)
            res = await adapter.synthesize_detailed(
                text="Detailed TTS synthesis test",
                voice_id="default",
                audio_format=fmt,
            )

            self.assertIn(b"DETAILED_AUDIO", res.audio_bytes)
            self.assertEqual(res.audio_format.sample_rate, 16000)
            self.assertGreater(res.duration_seconds, 0.0)
            self.assertGreaterEqual(res.latency_ms, 0.0)

        asyncio.run(run())

    def test_engine_without_output_failure(self) -> None:
        async def run() -> None:
            adapter = LocalTTSAdapter(tts_engine=MockTTSEngine(pcm_data=b""))
            with self.assertRaises(TTSProviderError):
                await adapter.synthesize_speech("Hello", "default", AudioFormat())

        asyncio.run(run())

    def test_synthesize_empty_text_failure(self) -> None:
        async def run() -> None:
            adapter = LocalTTSAdapter(tts_engine=MockTTSEngine())
            fmt = AudioFormat()

            with self.assertRaises(TTSProviderError) as ctx:
                await adapter.synthesize_speech("", "default", fmt)
            self.assertEqual(ctx.exception.code, "INVALID_TEXT")

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
