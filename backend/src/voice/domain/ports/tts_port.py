"""
TTSPort Interface for Voice Bounded Context.

Abstract port for Text-to-Speech synthesis.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from voice.domain.value_objects.audio_format import AudioFormat


class TTSProviderError(Exception):
    """Controlled exception for Text-to-Speech provider errors."""

    def __init__(self, message: str, code: str = "TTS_PROVIDER_ERROR") -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class TTSPort(ABC):
    """Abstract port for Text-to-Speech synthesis."""

    @abstractmethod
    async def synthesize_speech(
        self,
        text: str,
        voice_id: str,
        audio_format: AudioFormat,
        language: str | None = None,
    ) -> bytes:
        """Synthesize text into speech audio bytes.

        Args:
            text: Input text string.
            voice_id: Identifier of target voice model/voice.
            audio_format: Target AudioFormat.
            language: Optional target language code (e.g. 'en', 'te', 'en-IN', 'te-IN').

        Returns:
            Synthesized audio as a complete WAV file.

        Raises:
            TTSProviderError: If the text could not be spoken.
        """
        ...
