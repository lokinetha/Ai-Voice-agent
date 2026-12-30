"""
FasterWhisperSTTAdapter implementing STTPort for Voice Bounded Context.

Uses CTranslate2 / faster-whisper for fast offline speech recognition with GPU acceleration
and multilingual transcription support (English, Telugu).
"""

from __future__ import annotations

import asyncio
import ctypes
import logging
import math
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from shared.config.settings import settings

from voice.domain.ports.stt_port import (
    STTPort,
    STTProviderError,
    TranscriptionResult,
)
from voice.domain.value_objects.audio_chunk import AudioChunk
from voice.domain.value_objects.audio_format import AudioFormat
from voice.infrastructure.adapters.audio_decoder import SAMPLE_RATE, decode_audio

logger = logging.getLogger(__name__)

# Bounds the memory one uploaded recording can take (about 350 MB while decoding).
MAX_RECORDING_SECONDS = 3600.0

# Up to this much speech is transcribed without giving other callers a turn in between.
_SINGLE_JOB_SECONDS = 60
# Whisper prepares all the audio it is given at once, which takes about 50 MB per minute and
# keeps everybody else waiting. Longer recordings are therefore passed on in pieces.
_MAX_PIECE_SECONDS = 300

# CTranslate2 loads these on first use. On Linux it aborts the process when cuDNN is missing.
_LINUX_CUDA_LIBRARIES = ("libcublas.so.12", "libcudnn.so.9")


def normalize_faster_whisper_input_language(lang: str | None) -> str | None:
    """Normalize input locale/language code for faster-whisper (e.g. 'te-IN' -> 'te', 'auto' -> None)."""
    if not lang or lang.strip().lower() == "auto":
        return None
    return lang.strip().lower().split("-")[0]


def map_whisper_language_to_locale(lang_code: str | None) -> str:
    """Map raw Whisper language code back to application locale code (e.g. 'te' -> 'te-IN')."""
    if not lang_code:
        return settings.default_language
    code = lang_code.strip().lower()
    for locale in settings.supported_languages:
        if locale.lower().split("-")[0] == code:
            return locale
    return lang_code


class _SharedModel:
    """One loaded Whisper model and the only thread that may use it.

    The single worker thread serialises GPU access and serves callers in order of arrival.
    A long recording submits one job per audio window, but an utterance is a single job. So a
    live turn that arrives while a recording is being processed waits for one window only.
    """

    _instances: dict[tuple[str, str, str], _SharedModel] = {}
    _instances_lock = threading.Lock()

    def __init__(self, load: Callable[[], Any]) -> None:
        self._load = load
        self._model: Any = None
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="whisper")

    @classmethod
    def get(cls, path: str, device: str, compute_type: str) -> _SharedModel:
        """Return the process-wide model for this configuration."""
        key = (path, device, compute_type)
        with cls._instances_lock:
            if key not in cls._instances:
                cls._instances[key] = cls(lambda: _load_model(path, device, compute_type))
            return cls._instances[key]

    async def run[T](self, job: Callable[[Any], T]) -> T:
        """Run ``job(model)`` on the model's thread, loading the model first if necessary."""

        def work() -> T:
            if self._model is None:
                self._model = self._load()
            return job(self._model)

        return await asyncio.get_running_loop().run_in_executor(self._executor, work)


def _load_model(path: str, device: str, compute_type: str) -> Any:
    """Load the model on the configured device, or on the CPU when CUDA cannot be used."""
    if (os.path.sep in path or "/" in path) and not os.path.exists(path):
        raise STTProviderError(
            f"faster-whisper model directory not found at path: '{path}'", code="MODEL_NOT_FOUND"
        )
    if device != "cpu":
        try:
            return _load_on_cuda(path, compute_type)
        except Exception as exc:
            logger.warning(
                "Whisper cannot use CUDA (%s); using the CPU with int8 instead, "
                "which is many times slower",
                exc,
            )
            compute_type = "int8"
    try:
        return _load_on_cpu(path, compute_type)
    except Exception as exc:
        raise STTProviderError(
            f"faster-whisper model loading failed from '{path}': {exc}", code="MODEL_LOAD_FAILED"
        ) from exc


def _load_on_cuda(path: str, compute_type: str) -> Any:
    import ctranslate2
    import numpy as np
    from faster_whisper import WhisperModel

    if ctranslate2.get_cuda_device_count() == 0:
        raise RuntimeError("no CUDA device found")
    if sys.platform == "win32":
        try:
            import torch  # noqa: F401 - makes the CUDA DLLs bundled with it loadable
        except ImportError:
            pass
    else:
        for library in _LINUX_CUDA_LIBRARIES:
            ctypes.CDLL(library)

    model = WhisperModel(path, device="cuda", compute_type=compute_type)
    # Missing CUDA libraries and lack of memory only show up when the model is used.
    model.detect_language(np.zeros(SAMPLE_RATE, dtype=np.float32))
    return model


def _load_on_cpu(path: str, compute_type: str) -> Any:
    import ctranslate2
    from faster_whisper import WhisperModel

    if compute_type not in ("auto", "default", *ctranslate2.get_supported_compute_types("cpu")):
        compute_type = "int8"  # e.g. the GPU-only default 'int8_float16'
    return WhisperModel(
        path, device="cpu", compute_type=compute_type, cpu_threads=(os.cpu_count() or 8) // 2
    )


@dataclass
class _Transcript:
    """Text put together from the segments Whisper returns."""

    pieces: list[str] = field(default_factory=list)
    tokens: int = 0
    log_probability: float = 0.0

    def start_piece(self) -> None:
        self.pieces.append("")

    def add(self, segment: Any) -> None:
        self.pieces[-1] += segment.text
        self.tokens += len(segment.tokens)
        self.log_probability += segment.avg_logprob * len(segment.tokens)

    @property
    def text(self) -> str:
        return " ".join(text for piece in self.pieces if (text := piece.strip()))

    @property
    def confidence(self) -> float:
        """The average probability of the tokens."""
        if not self.tokens:
            return 0.0
        return round(min(math.exp(self.log_probability / self.tokens), 1.0), 3)


class FasterWhisperSTTAdapter(STTPort):
    """Production local Speech-to-Text adapter using faster-whisper / CTranslate2."""

    def __init__(
        self,
        model_path: str | None = None,
        model_name: str | None = None,
        device: str | None = None,
        compute_type: str | None = None,
        beam_size: int = 5,
        temperature: float = 0.0,
        whisper_model_instance: Any | None = None,
    ) -> None:
        """Initialize the adapter; the model is loaded on first use or by ``warm_up``."""
        raw_path = (model_path or "").strip() or settings.whisper_model_path
        if not raw_path:
            self._model_path = (model_name or "").strip() or settings.whisper_model
        elif "/" in raw_path or "\\" in raw_path:
            self._model_path = str(settings.project_root / Path(raw_path))
        else:
            self._model_path = raw_path  # a model name such as 'large-v3'

        self._device = ((device or "").strip() or settings.whisper_device).lower()
        self._compute_type = (compute_type or "").strip() or settings.whisper_compute_type
        self._beam_size = beam_size
        self._temperature = temperature
        if whisper_model_instance is not None:
            self._model = _SharedModel(lambda: whisper_model_instance)
        else:
            self._model = _SharedModel.get(self._model_path, self._device, self._compute_type)

    @property
    def model_path(self) -> str:
        return self._model_path

    @property
    def device(self) -> str:
        return self._device

    @property
    def compute_type(self) -> str:
        return self._compute_type

    @property
    def beam_size(self) -> int:
        return self._beam_size

    @property
    def temperature(self) -> float:
        return self._temperature

    async def warm_up(self) -> None:
        """Load the model now, so the first transcription is not delayed."""
        await self._model.run(lambda model: None)

    async def transcribe_audio_chunk(
        self,
        chunk: AudioChunk,
        audio_format: AudioFormat,
        language: str | None = None,
    ) -> tuple[str, float]:
        """Transcribe an audio chunk using faster-whisper."""
        result = await self.transcribe_detailed(chunk, audio_format, language)
        return result.text, result.confidence

    async def transcribe_detailed(
        self,
        chunk: AudioChunk,
        audio_format: AudioFormat,
        language: str | None = None,
        max_seconds: float | None = None,
    ) -> TranscriptionResult:
        """Transcribe raw PCM or an audio file; audio without speech gives an empty text."""
        if not chunk.payload:
            raise STTProviderError("Audio chunk payload cannot be empty", code="INVALID_AUDIO")

        started = time.perf_counter()
        try:
            pieces, duration = await asyncio.to_thread(
                self._extract_speech,
                chunk.payload,
                audio_format,
                max_seconds or MAX_RECORDING_SECONDS,
            )
            whisper_language = normalize_faster_whisper_input_language(language)
            text, confidence = "", 0.0
            if pieces:
                transcript, whisper_language = await self._transcribe(pieces, whisper_language)
                text, confidence = transcript.text, transcript.confidence
        except STTProviderError:
            raise
        except Exception as exc:
            raise STTProviderError(
                f"faster-whisper transcription failed: {exc}", code="TRANSCRIPTION_FAILED"
            ) from exc

        return TranscriptionResult(
            text=text,
            confidence=confidence,
            language=map_whisper_language_to_locale(whisper_language),
            duration_seconds=round(duration, 2),
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
        )

    @staticmethod
    def _extract_speech(
        payload: bytes, audio_format: AudioFormat, max_seconds: float
    ) -> tuple[list[Any], float]:
        """Decode audio and cut out silence and noise, for which Whisper invents text.

        Returns the speech samples, cut at pauses into pieces of at most ``_MAX_PIECE_SECONDS``
        (none without speech), and the duration of the whole audio.
        """
        import numpy as np
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        audio = decode_audio(payload, audio_format, max_seconds)
        spans = get_speech_timestamps(
            audio,
            VadOptions(min_speech_duration_ms=100, max_speech_duration_s=_MAX_PIECE_SECONDS),
        )
        pieces: list[list[Any]] = []
        room = 0
        for span in spans:
            part = audio[span["start"] : span["end"]]
            if len(part) > room:
                pieces.append([])
                room = _MAX_PIECE_SECONDS * SAMPLE_RATE
            pieces[-1].append(part)
            room -= len(part)
        return [np.concatenate(parts) for parts in pieces], len(audio) / SAMPLE_RATE

    async def _transcribe(
        self, pieces: list[Any], language: str | None
    ) -> tuple[_Transcript, str]:
        """Return the transcript and its language, which is detected if none is given."""
        transcript = _Transcript()
        abandoned = threading.Event()

        def transcribe_at_once(model: Any) -> str:
            detected = language or self._detect_language(model, pieces[0])
            if abandoned.is_set():
                return detected
            transcript.start_piece()
            for segment in self._segments(model, pieces[0], detected):
                transcript.add(segment)
                if abandoned.is_set():
                    break
            return detected

        if len(pieces) == 1 and len(pieces[0]) <= _SINGLE_JOB_SECONDS * SAMPLE_RATE:
            try:
                # In several jobs, it would wait for a window of a long recording before each.
                return transcript, await self._model.run(transcribe_at_once)
            finally:
                # Cancelling does not stop the thread: tell it that nobody needs the rest.
                abandoned.set()

        if language is None:
            language = await self._model.run(
                lambda model: self._detect_language(model, pieces[0])
            )
        for piece in pieces:
            transcript.start_piece()
            segments = await self._model.run(
                lambda model, piece=piece: self._segments(model, piece, language)
            )
            # Segments are computed lazily: every step below is GPU work.
            while (
                segment := await self._model.run(
                    lambda model, segments=segments: next(segments, None)
                )
            ) is not None:
                transcript.add(segment)
        return transcript, language

    @staticmethod
    def _detect_language(model: Any, speech: Any) -> str:
        """Return the most likely supported language.

        Whisper knows about 100 languages and often mistakes short utterances for one that is
        not supported here, so the others are left out of the comparison.
        """
        _, _, probabilities = model.detect_language(speech)
        supported = {locale.lower().split("-")[0] for locale in settings.supported_languages}
        candidates = [(probability, code) for code, probability in probabilities if code in supported]
        return max(candidates)[1]

    def _segments(self, model: Any, speech: Any, language: str) -> Iterator[Any]:
        """Start transcribing; the segments are computed while iterating."""
        options: dict[str, Any] = {
            "language": language,
            "task": "transcribe",
            "beam_size": self._beam_size,
            "temperature": self._temperature,
            "condition_on_previous_text": False,
        }
        # On unintelligible audio Whisper may repeat itself up to its length limit, which takes
        # seconds. Nobody speaks this many tokens (twice the actual limit) in so short a time.
        max_new_tokens = 60 + int(60 * len(speech) / SAMPLE_RATE)
        if max_new_tokens < 400:
            options["max_new_tokens"] = max_new_tokens
        segments, _ = model.transcribe(speech, **options)
        return iter(segments)
