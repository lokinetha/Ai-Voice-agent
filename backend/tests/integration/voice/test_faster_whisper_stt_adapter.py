"""
Integration tests for FasterWhisperSTTAdapter.

Runs model-dependent integration tests on GPU/CUDA when models/faster-whisper-large-v3 is present.
Skips cleanly if model or CUDA environment is unavailable.
"""

from __future__ import annotations

import asyncio
import io
import os
import unittest

import av
import numpy as np
from shared.config.settings import settings
from voice.domain.value_objects.audio_chunk import AudioChunk
from voice.domain.value_objects.audio_format import AudioFormat
from voice.infrastructure.adapters.faster_whisper_stt_adapter import (
    FasterWhisperSTTAdapter,
)
from voice.infrastructure.adapters.local_whisper_stt_adapter import is_telugu_text

# Resolve model path
MODEL_PATH = str(settings.project_root / "models" / "faster-whisper-large-v3")
HAS_MODEL = os.path.exists(MODEL_PATH)
TELUGU_WAV_PATH = str(settings.project_root / "telugu_input.wav")
ENGLISH_WAV_PATH = str(settings.project_root / "sample_input.wav")


@unittest.skipUnless(HAS_MODEL, "faster-whisper large-v3 model not found on disk at models/faster-whisper-large-v3")
class TestFasterWhisperIntegration(unittest.TestCase):
    """Hardware and GPU integration test for FasterWhisperSTTAdapter."""

    def setUp(self) -> None:
        """Initialize FasterWhisperSTTAdapter configured for CUDA large-v3."""
        self.adapter = FasterWhisperSTTAdapter(
            model_path=MODEL_PATH,
            device="cuda",
            compute_type="int8_float16",
        )

    def test_cuda_faster_whisper_telugu_transcription(self) -> None:
        """Integration test: Transcribe Telugu speech audio with large-v3 on CUDA."""
        if not os.path.exists(TELUGU_WAV_PATH):
            self.skipTest(f"Telugu audio file not found at '{TELUGU_WAV_PATH}'")

        with open(TELUGU_WAV_PATH, "rb") as f:
            audio_bytes = f.read()

        async def run() -> None:
            chunk = AudioChunk(payload=audio_bytes)
            fmt = AudioFormat(sample_rate=16000)

            res = await self.adapter.transcribe_detailed(chunk, fmt, language="auto")

            self.assertEqual(res.language, "te-IN")
            self.assertTrue(len(res.text.strip()) > 0)
            self.assertTrue(is_telugu_text(res.text))
            self.assertGreater(res.confidence, 0.5)

        asyncio.run(run())

    def test_cuda_faster_whisper_english_transcription(self) -> None:
        """Integration test: Transcribe English speech audio with large-v3 on CUDA."""
        if not os.path.exists(ENGLISH_WAV_PATH):
            self.skipTest(f"English audio file not found at '{ENGLISH_WAV_PATH}'")

        with open(ENGLISH_WAV_PATH, "rb") as f:
            audio_bytes = f.read()

        async def run() -> None:
            chunk = AudioChunk(payload=audio_bytes)
            fmt = AudioFormat(sample_rate=16000)

            res = await self.adapter.transcribe_detailed(chunk, fmt, language="en-IN")

            self.assertEqual(res.language, "en-IN")
            self.assertTrue(len(res.text.strip()) > 0)

        asyncio.run(run())

    def test_automatic_detection_recognises_english_in_a_browser_recording(self) -> None:
        """Integration test: WebM/Opus, as recorded by browsers, with language detection."""
        with open(ENGLISH_WAV_PATH, "rb") as f:
            recording = to_webm(f.read())

        async def run() -> None:
            expected = await self.adapter.transcribe_detailed(
                AudioChunk(payload=recording), AudioFormat(), language="en-IN"
            )
            detected = await self.adapter.transcribe_detailed(
                AudioChunk(payload=recording), AudioFormat(), language="auto"
            )
            self.assertEqual(detected.language, "en-IN")
            self.assertTrue(detected.text)
            self.assertEqual(detected.text, expected.text)

        asyncio.run(run())

    def test_silence_and_noise_give_no_text(self) -> None:
        """Integration test: nothing is invented for audio without speech."""
        noise = np.random.default_rng(3).normal(0, 400, 16000 * 4).astype(np.int16)

        async def run() -> None:
            for payload in (bytes(16000 * 2 * 4), noise.tobytes()):
                res = await self.adapter.transcribe_detailed(
                    AudioChunk(payload=payload), AudioFormat(), language="auto"
                )
                self.assertEqual(res.text, "")

        asyncio.run(run())


def to_webm(wav: bytes) -> bytes:
    """Convert a recording to what MediaRecorder produces."""
    output = io.BytesIO()
    with av.open(io.BytesIO(wav)) as source, av.open(output, "w", format="webm") as target:
        stream = target.add_stream("libopus", rate=48000, layout="mono")
        for frame in source.decode(audio=0):
            frame.pts = None
            target.mux(stream.encode(frame))
        target.mux(stream.encode(None))
    return output.getvalue()


if __name__ == "__main__":
    unittest.main()
