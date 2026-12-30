"""
PiperTTSAdapter implementing TTSPort for Voice Bounded Context.

Uses local Piper TTS ONNX neural models for fast, high-quality offline speech synthesis
across multiple languages (English, Telugu) without external cloud API keys.
"""

from __future__ import annotations

import asyncio
import io
import os
import threading
import time
import wave
from dataclasses import replace
from typing import Any

from shared.config.settings import settings

from voice.domain.ports.tts_port import TTSPort, TTSProviderError
from voice.domain.services.speech_text import clean_for_speech, speech_language
from voice.domain.services.wav import pcm_to_wav, wav_duration_seconds
from voice.domain.value_objects.audio_format import AudioFormat
from voice.infrastructure.adapters.local_tts_adapter import LocalTTSSynthesisResult

# Loaded voices of this process by (model path, device); synthesis itself is thread-safe.
_engines: dict[tuple[str, str], Any] = {}
_engines_lock = threading.Lock()


def _load_engine(model_path: str, config_path: str, device: str) -> Any:
    """Return the process-wide PiperVoice for a model file, loading it once."""
    with _engines_lock:
        engine = _engines.get((model_path, device))
        if engine is None:
            try:
                from piper import PiperVoice

                engine = PiperVoice.load(
                    model_path, config_path=config_path, use_cuda=device == "cuda"
                )
            except Exception as exc:
                raise TTSProviderError(
                    f"Failed to load Piper TTS model from '{model_path}': {exc}",
                    code="MODEL_LOAD_FAILED",
                ) from exc
            _engines[(model_path, device)] = engine
        return engine


def _config_path_of(model_path: str) -> str:
    """Return the voice description configured for a model; by default it lies beside it."""
    configured = {
        settings.piper_en_model_path: settings.piper_en_config_path,
        settings.piper_te_model_path: settings.piper_te_config_path,
    }
    return configured.get(model_path) or f"{model_path}.json"


class PiperTTSAdapter(TTSPort):
    """Local Piper ONNX neural Text-to-Speech adapter supporting multilingual models."""

    def __init__(
        self,
        model_path: str | None = None,
        device: str | None = None,
        length_scale: float | None = None,
        noise_scale: float | None = None,
        noise_w_scale: float | None = None,
        piper_engine: Any | None = None,
    ) -> None:
        """Initialize the adapter; ``model_path`` overrides the configured English voice."""
        raw_model = (model_path or "").strip() or settings.piper_en_model_path
        self._model_path = str(settings.project_root / raw_model) if raw_model else ""
        self._device = (device if device is not None else settings.piper_device).lower()
        self._length_scale = (
            length_scale if length_scale is not None else settings.piper_length_scale
        )
        self._noise_scale = noise_scale if noise_scale is not None else settings.piper_noise_scale
        self._noise_w_scale = (
            noise_w_scale if noise_w_scale is not None else settings.piper_noise_w_scale
        )
        self._piper_engine = piper_engine

    @property
    def model_path(self) -> str:
        return self._model_path

    @property
    def device(self) -> str:
        return self._device

    def get_model_path_for_language(self, language: str | None) -> str:
        """Resolve Piper ONNX model file path for the requested language code."""
        is_telugu = (language or "").strip().lower().startswith("te")
        path = settings.piper_te_model_path if is_telugu else self._model_path
        if not path or not os.path.exists(path):
            raise TTSProviderError(
                f"Piper TTS model file for language '{language or 'en'}' "
                "is not configured or missing on disk",
                code="MODEL_NOT_FOUND",
            )
        return path

    def _get_voice_engine(self, language: str | None) -> Any:
        if self._piper_engine is not None:
            return self._piper_engine
        model_path = self.get_model_path_for_language(language)
        return _load_engine(model_path, _config_path_of(model_path), self._device)

    async def warm_up(self) -> None:
        """Load the voices of all supported languages now."""
        for language in settings.supported_languages:
            await self.synthesize_detailed("1", "default", AudioFormat(), language)

    async def synthesize_speech(
        self,
        text: str,
        voice_id: str,
        audio_format: AudioFormat,
        language: str | None = None,
    ) -> bytes:
        """Synthesize text string into speech WAV audio bytes."""
        result = await self.synthesize_detailed(text, voice_id, audio_format, language)
        return result.audio_bytes

    async def synthesize_detailed(
        self,
        text: str,
        voice_id: str,
        audio_format: AudioFormat,
        language: str | None = None,
    ) -> LocalTTSSynthesisResult:
        """Speak ``text`` with the voice that matches its script.

        ``language`` only decides for text without letters. The audio has the sample rate of the
        voice, which is reported in the result and in the WAV header.
        """
        if not text or not text.strip():
            raise TTSProviderError(
                "Input text for Piper TTS synthesis cannot be empty",
                code="INVALID_TEXT",
            )

        started = time.perf_counter()
        spoken = clean_for_speech(text)
        voice_language = speech_language(spoken, language or settings.default_language)
        try:
            audio_bytes = await asyncio.to_thread(self._synthesize, spoken, voice_language)
        except TTSProviderError:
            raise
        except Exception as exc:
            raise TTSProviderError(
                f"Piper TTS synthesis failed: {exc}", code="SYNTHESIS_FAILED"
            ) from exc

        with wave.open(io.BytesIO(audio_bytes), "rb") as wav_file:
            sample_rate = wav_file.getframerate()
        return LocalTTSSynthesisResult(
            audio_bytes=audio_bytes,
            audio_format=replace(audio_format, sample_rate=sample_rate, channels=1, container="wav"),
            duration_seconds=round(wav_duration_seconds(audio_bytes), 2),
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
        )

    def _synthesize(self, text: str, language: str) -> bytes:
        from piper.config import SynthesisConfig

        engine = self._get_voice_engine(language)
        config = SynthesisConfig(
            length_scale=self._length_scale,
            noise_scale=self._noise_scale,
            noise_w_scale=self._noise_w_scale,
        )
        chunks = list(engine.synthesize(text, syn_config=config)) if text else []
        if not chunks:
            if text:
                raise TTSProviderError("Piper TTS produced no audio", code="SYNTHESIS_FAILED")
            # Nothing pronounceable, e.g. only an emoji: a short pause keeps the reply valid.
            return pcm_to_wav(b"\x00\x00" * 2205, sample_rate=22050)
        pcm = b"".join(chunk.audio_int16_bytes for chunk in chunks)
        return pcm_to_wav(pcm, sample_rate=chunks[0].sample_rate)
