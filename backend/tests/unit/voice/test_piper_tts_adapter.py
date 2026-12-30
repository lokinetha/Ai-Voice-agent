"""
Unit tests for PiperTTSAdapter and the real Piper voices (when present on disk).

Verifies WAV output and metadata, voice selection by script, cleaning of the text, sharing of
loaded voices and error mapping.
"""

from __future__ import annotations

import asyncio
import io
import os
import wave
from types import SimpleNamespace

import numpy as np
import pytest
from shared.config.settings import settings
from voice.domain.ports.tts_port import TTSProviderError
from voice.domain.value_objects.audio_format import AudioFormat
from voice.infrastructure.adapters import piper_tts_adapter
from voice.infrastructure.adapters.local_tts_adapter import LocalTTSAdapter
from voice.infrastructure.adapters.piper_tts_adapter import PiperTTSAdapter


class FakePiperVoice:
    """Stands in for piper.PiperVoice."""

    def __init__(self, chunks: int = 2, error: Exception | None = None) -> None:
        self.chunks = chunks
        self.error = error
        self.texts: list[str] = []
        self.configs: list = []

    def synthesize(self, text, syn_config=None):
        self.texts.append(text)
        self.configs.append(syn_config)
        if self.error:
            raise self.error
        for _ in range(self.chunks):
            yield SimpleNamespace(audio_int16_bytes=b"\x00\x01" * 1100, sample_rate=22050)


def speak(adapter, text: str, language: str | None = None):
    return asyncio.run(adapter.synthesize_detailed(text, "default", AudioFormat(), language))


def read_wav(audio: bytes) -> tuple[int, np.ndarray]:
    with wave.open(io.BytesIO(audio), "rb") as wav_file:
        assert (wav_file.getnchannels(), wav_file.getsampwidth()) == (1, 2)
        samples = np.frombuffer(wav_file.readframes(wav_file.getnframes()), dtype=np.int16)
        return wav_file.getframerate(), samples


def test_result_is_one_wav_with_the_sample_rate_of_the_voice():
    voice = FakePiperVoice(chunks=3)
    result = speak(PiperTTSAdapter(piper_engine=voice, length_scale=1.1, noise_scale=0.6), "Hi. You.")
    rate, samples = read_wav(result.audio_bytes)
    assert (rate, len(samples)) == (22050, 3300)
    assert result.audio_format.sample_rate == 22050
    assert result.duration_seconds == pytest.approx(0.15)
    assert result.latency_ms > 0
    assert (voice.configs[0].length_scale, voice.configs[0].noise_scale) == (1.1, 0.6)


def test_markup_is_not_read_aloud():
    voice = FakePiperVoice()
    speak(PiperTTSAdapter(piper_engine=voice), "**Hello** 😊, see [our site](https://a.com/x?y=1)!")
    assert voice.texts == ["Hello , see our site!"]


def test_text_without_anything_to_pronounce_gives_a_short_pause():
    voice = FakePiperVoice()
    _, samples = read_wav(speak(PiperTTSAdapter(piper_engine=voice), "👍 ...").audio_bytes)
    assert voice.texts == []
    assert 0 < len(samples) < 22050 and not samples.any()


@pytest.fixture
def voices(monkeypatch, tmp_path):
    """Configure two voices whose files exist, and record what gets loaded."""
    monkeypatch.setattr(piper_tts_adapter, "_engines", {})
    for language in ("en", "te"):
        model = tmp_path / f"{language}.onnx"
        model.touch()
        monkeypatch.setenv(f"PIPER_{language.upper()}_MODEL_PATH", str(model))
        monkeypatch.setenv(f"PIPER_{language.upper()}_CONFIG_PATH", str(tmp_path / f"{language}.json"))
    loaded: dict[str, FakePiperVoice] = {}
    calls: list[tuple[str, str]] = []

    def load(model_path, config_path, use_cuda):
        language = os.path.basename(model_path)[:2]
        calls.append((language, os.path.basename(config_path)))
        loaded[language] = FakePiperVoice()
        return loaded[language]

    monkeypatch.setattr("piper.PiperVoice.load", load)
    return SimpleNamespace(loaded=loaded, calls=calls)


@pytest.mark.parametrize(
    ("text", "language", "voice"),
    [
        ("Hello there", "en-IN", "en"),
        ("నమస్కారం", "te-IN", "te"),
        ("Hello there", "te-IN", "en"),
        ("నమస్కారం", "en-IN", "te"),
        ("మీ order ఎక్కడ ఉంది?", "en-IN", "te"),
        ("100", "te-IN", "te"),
        ("100", "en-IN", "en"),
    ],
)
def test_the_script_of_the_text_selects_the_voice(voices, text, language, voice):
    speak(PiperTTSAdapter(), text, language)
    assert voices.loaded[voice].texts == [text]


def test_voices_are_loaded_once_per_process_with_their_configuration(voices):
    for _ in range(3):
        asyncio.run(PiperTTSAdapter().warm_up())
    assert sorted(voices.calls) == [("en", "en.json"), ("te", "te.json")]


def test_failures_are_mapped(voices, monkeypatch):
    def code_of(adapter: PiperTTSAdapter, text: str = "Hello", language: str = "en-IN") -> str:
        with pytest.raises(TTSProviderError) as error:
            speak(adapter, text, language)
        return error.value.code

    assert code_of(PiperTTSAdapter(), "  ") == "INVALID_TEXT"
    assert code_of(PiperTTSAdapter(model_path="/non_existent/voice.onnx")) == "MODEL_NOT_FOUND"
    assert code_of(PiperTTSAdapter(piper_engine=FakePiperVoice(chunks=0))) == "SYNTHESIS_FAILED"
    crash = FakePiperVoice(error=RuntimeError("onnxruntime"))
    assert code_of(PiperTTSAdapter(piper_engine=crash)) == "SYNTHESIS_FAILED"

    def broken(*args, **options):
        raise ValueError("not a model")

    monkeypatch.setattr("piper.PiperVoice.load", broken)
    assert code_of(PiperTTSAdapter()) == "MODEL_LOAD_FAILED"


def test_pyttsx3_fallback_adapter_remains_functional():
    pytest.importorskip("pyttsx3")
    audio = asyncio.run(
        LocalTTSAdapter().synthesize_speech("Fallback pyttsx3 test", "default", AudioFormat())
    )
    with wave.open(io.BytesIO(audio), "rb") as wav_file:
        assert wav_file.getnframes() > 0


HAS_VOICES = os.path.exists(settings.piper_en_model_path) and os.path.exists(
    settings.piper_te_model_path
)


@pytest.mark.skipif(not HAS_VOICES, reason="Piper models are not on disk")
@pytest.mark.parametrize(
    ("text", "language"),
    [
        ("Hello, this is a direct Piper synthesis test.", "en-IN"),
        ("నమస్కారం, మీకు ఎలా సహాయపడగలను?", "te-IN"),
        ("మీ order number 4521, delivery రేపు ఉదయం 10 గంటలకు వస్తుంది.", "te-IN"),
        ("Sorry, I can only say this in English.", "te-IN"),
        ("మీ ధర ₹1,499.50 మాత్రమే! 🎉 [వెబ్‌సైట్](https://example.com/a?b=c) చూడండి.", "te-IN"),
        ("**Total:** $20 — café naïve 你好", "en-IN"),
    ],
)
def test_real_voices_speak_audibly(text, language):
    result = speak(PiperTTSAdapter(), text, language)
    rate, samples = read_wav(result.audio_bytes)
    assert rate == result.audio_format.sample_rate
    assert result.duration_seconds > 1
    assert np.abs(samples).max() > 3000


@pytest.mark.skipif(not HAS_VOICES, reason="Piper models are not on disk")
def test_real_voice_can_be_used_by_several_callers_at_once():
    texts = [f"Sentence number {number} is spoken now." for number in range(4)]

    async def run() -> list[bytes]:
        adapter = PiperTTSAdapter()
        return await asyncio.gather(
            *(adapter.synthesize_speech(text, "default", AudioFormat()) for text in texts)
        )

    for audio in asyncio.run(run()):
        _, samples = read_wav(audio)
        assert len(samples) > 22050 and np.abs(samples).max() > 3000
