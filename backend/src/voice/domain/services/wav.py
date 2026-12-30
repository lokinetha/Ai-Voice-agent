"""
Minimal WAV helpers for uncompressed 16-bit PCM audio.
"""

from __future__ import annotations

import io
import wave


def pcm_to_wav(pcm: bytes, sample_rate: int = 16000, channels: int = 1) -> bytes:
    """Wrap raw little-endian 16-bit PCM samples into a WAV file."""
    frame_size = 2 * channels
    if len(pcm) % frame_size:
        pcm += b"\x00" * (frame_size - len(pcm) % frame_size)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(channels)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(pcm)
    return buffer.getvalue()


def wav_duration_seconds(wav: bytes) -> float:
    """Return the playing time of a WAV file."""
    with wave.open(io.BytesIO(wav), "rb") as wav_file:
        return wav_file.getnframes() / wav_file.getframerate()
