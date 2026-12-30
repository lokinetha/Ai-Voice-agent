"""
Decoding of recordings in any common container into the samples Whisper expects.
"""

from __future__ import annotations

import io
from typing import Any

from voice.domain.ports.stt_port import STTProviderError
from voice.domain.services.wav import pcm_to_wav
from voice.domain.value_objects.audio_format import AudioFormat

SAMPLE_RATE = 16000

_CONTAINER_SIGNATURES = (
    b"RIFF",
    b"\x1a\x45\xdf\xa3",  # WebM / Matroska
    b"OggS",
    b"ID3",
    b"fLaC",
    b"FORM",  # AIFF
    b"#!AMR",
)


def is_audio_file(payload: bytes) -> bool:
    """Tell a self-describing audio file from raw PCM samples."""
    if payload.startswith(_CONTAINER_SIGNATURES) or payload[4:8] == b"ftyp":
        return True
    # MP3 without tags and AAC start with a frame header. Checking its reserved values keeps
    # PCM that happens to begin with 0xFF from being mistaken for one.
    if len(payload) < 4 or payload[0] != 0xFF or payload[1] & 0xE0 != 0xE0:
        return False
    if payload[1] & 0xF6 == 0xF0:
        return (payload[2] >> 2) & 0x0F <= 12  # AAC sampling frequency index
    version, layer = (payload[1] >> 3) & 3, (payload[1] >> 1) & 3
    bitrate, frequency = payload[2] >> 4, (payload[2] >> 2) & 3
    return version != 1 and layer != 0 and bitrate not in (0, 15) and frequency != 3


def decode_audio(payload: bytes, audio_format: AudioFormat, max_seconds: float) -> Any:
    """Return 16 kHz mono float32 samples of a file or of raw PCM laid out as ``audio_format``.

    Raises:
        STTProviderError: ``INVALID_AUDIO`` or ``AUDIO_TOO_LONG``.
    """
    import av
    import numpy as np

    if not is_audio_file(payload):
        payload = pcm_to_wav(payload, audio_format.sample_rate, audio_format.channels)

    resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    blocks = []
    sample_count = 0
    try:
        with av.open(io.BytesIO(payload), mode="r", metadata_errors="ignore") as container:
            if not container.streams.audio:
                raise STTProviderError("The file contains no audio", code="INVALID_AUDIO")
            for packet in container.demux(audio=0):
                try:
                    frames = packet.decode()
                except av.error.InvalidDataError:
                    continue  # recordings cut off mid-frame are still usable
                for frame in frames:
                    frame.pts = None
                    for block in resampler.resample(frame):
                        blocks.append(block.to_ndarray().reshape(-1))
                        sample_count += block.samples
                if sample_count > max_seconds * SAMPLE_RATE:
                    raise STTProviderError(
                        f"The audio is longer than {max_seconds:.0f} seconds",
                        code="AUDIO_TOO_LONG",
                    )
            blocks.extend(block.to_ndarray().reshape(-1) for block in resampler.resample(None))
    except (av.error.FFmpegError, ValueError) as exc:
        raise STTProviderError("The audio could not be decoded", code="INVALID_AUDIO") from exc
    if not sample_count:
        raise STTProviderError("The audio is empty", code="INVALID_AUDIO")
    return np.concatenate(blocks).astype(np.float32) / 32768.0
