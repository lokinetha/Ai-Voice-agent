"""
FakeTTSAdapter implementing TTSPort.

Provider-independent fake Text-to-Speech adapter.
"""

from __future__ import annotations

from voice.domain.ports.tts_port import TTSPort
from voice.domain.services.wav import pcm_to_wav
from voice.domain.value_objects.audio_format import AudioFormat


class FakeTTSAdapter(TTSPort):
    """Fake Text-to-Speech adapter."""

    async def synthesize_speech(
        self,
        text: str,
        voice_id: str,
        audio_format: AudioFormat,
        language: str | None = None,
    ) -> bytes:
        """Return a valid, very short WAV whose samples spell out the request."""
        label = f"[TTS:{voice_id}:{language or 'en-IN'}:{audio_format.sample_rate}Hz] {text}"
        return pcm_to_wav(label.encode(), audio_format.sample_rate, audio_format.channels)
