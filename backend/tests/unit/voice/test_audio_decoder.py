"""Unit tests for decoding recordings of any common format."""

from __future__ import annotations

import io

import av
import numpy as np
import pytest
from voice.domain.ports.stt_port import STTProviderError
from voice.domain.services.wav import pcm_to_wav, wav_duration_seconds
from voice.domain.value_objects.audio_format import AudioFormat
from voice.infrastructure.adapters.audio_decoder import decode_audio, is_audio_file


def tone(seconds: float, rate: int = 16000) -> np.ndarray:
    time = np.arange(int(seconds * rate)) / rate
    return (np.sin(2 * np.pi * 440 * time) * 12000).astype(np.int16)


def encode(container: str, codec: str, rate: int = 48000, seconds: float = 1.0) -> bytes:
    """Encode a tone the way a browser or phone would."""
    buffer = io.BytesIO()
    with av.open(buffer, "w", format=container) as output:
        stream = output.add_stream(codec, rate=rate, layout="mono")
        frame = av.AudioFrame.from_ndarray(tone(seconds, rate)[None], format="s16", layout="mono")
        frame.sample_rate = rate
        fifo = av.AudioFifo()
        resampler = av.AudioResampler(stream.format, "mono", rate)
        for block in resampler.resample(frame):
            block.pts = None
            fifo.write(block)
        size = stream.codec_context.frame_size or 1024
        while (block := fifo.read(size)) or (block := fifo.read(0)):
            output.mux(stream.encode(block))
        output.mux(stream.encode(None))
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("container", "codec"),
    [("webm", "libopus"), ("ogg", "libopus"), ("mp3", "libmp3lame"), ("ipod", "aac"), ("flac", "flac")],
)
def test_compressed_recordings(container, codec):
    payload = encode(container, codec)
    assert is_audio_file(payload)
    samples = decode_audio(payload, AudioFormat(), max_seconds=60)
    assert samples.dtype == np.float32
    assert len(samples) == pytest.approx(16000, abs=2000)
    assert np.abs(samples).max() == pytest.approx(12000 / 32768, abs=0.05)


def test_raw_pcm_is_read_as_the_given_format():
    pcm = tone(0.5, 8000)
    samples = decode_audio(pcm.tobytes(), AudioFormat(sample_rate=8000), max_seconds=60)
    assert len(samples) == pytest.approx(8000, abs=50)
    stereo = np.repeat(tone(0.5), 2).tobytes()
    samples = decode_audio(stereo, AudioFormat(sample_rate=16000, channels=2), max_seconds=60)
    assert len(samples) == 8000


def test_wav_header_wins_over_the_given_format():
    payload = pcm_to_wav(tone(1, 44100).tobytes(), sample_rate=44100)
    samples = decode_audio(payload, AudioFormat(sample_rate=16000), max_seconds=60)
    assert len(samples) == pytest.approx(16000, abs=50)


def test_loud_pcm_is_not_mistaken_for_mp3():
    assert not is_audio_file(np.full(100, -1, dtype=np.int16).tobytes())
    assert not is_audio_file(b"\xff")
    assert not is_audio_file(b"Hello")


def test_recording_cut_off_in_the_middle_is_still_usable():
    payload = encode("webm", "libopus", seconds=2.0)
    samples = decode_audio(payload[: len(payload) * 3 // 4], AudioFormat(), max_seconds=60)
    assert 16000 < len(samples) < 32000


@pytest.mark.parametrize(
    "payload",
    [b"RIFF", b"RIFF\x00\x00\x00\x00WAVEjunk", b"\x1a\x45\xdf\xa3broken", b"OggS" + bytes(50)],
)
def test_damaged_files(payload):
    with pytest.raises(STTProviderError) as error:
        decode_audio(payload, AudioFormat(), max_seconds=60)
    assert error.value.code == "INVALID_AUDIO"


def test_length_limit():
    payload = encode("mp3", "libmp3lame", seconds=3.0)
    assert len(decode_audio(payload, AudioFormat(), max_seconds=4))
    with pytest.raises(STTProviderError) as error:
        decode_audio(payload, AudioFormat(), max_seconds=2)
    assert error.value.code == "AUDIO_TOO_LONG"


def test_wav_helpers():
    wav = pcm_to_wav(b"\x01\x00" * 800 + b"\x01", sample_rate=8000)  # half a sample too much
    assert wav_duration_seconds(wav) == pytest.approx(0.1, abs=0.001)
