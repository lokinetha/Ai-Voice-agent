"""
Translation of speech provider failures into errors that are safe to show to users.
"""

from __future__ import annotations

import logging

from shared.kernel.result import Error

from voice.domain.ports.stt_port import STTProviderError
from voice.domain.ports.tts_port import TTSProviderError

logger = logging.getLogger(__name__)


def to_stt_error(err: Exception) -> Error:
    """Problems with the caller's audio are explained; internal details only go to the log."""
    if isinstance(err, STTProviderError):
        if err.code == "INVALID_AUDIO":
            return Error("INVALID_AUDIO", err.message)
        if err.code == "AUDIO_TOO_LONG":
            return Error("PAYLOAD_TOO_LARGE", err.message)
    logger.error("Speech recognition failed", exc_info=err)
    return Error("STT_FAILURE", "Speech recognition failed")


def to_tts_error(err: Exception) -> Error:
    """Log the details and return a neutral message."""
    if isinstance(err, TTSProviderError) and err.code == "INVALID_TEXT":
        return Error("VALIDATION_ERROR", err.message)
    logger.error("Speech synthesis failed", exc_info=err)
    return Error("TTS_FAILURE", "Speech synthesis failed")
