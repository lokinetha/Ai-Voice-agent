"""
Unit tests for FasterWhisperSTTAdapter with a simulated Whisper engine.

Verifies:
1. Model path configuration, lazy loading, and one shared model per configuration.
2. The model runs on a single worker thread, never on the event loop.
3. CUDA problems fall back to int8 on the CPU.
4. Language normalization, explicit language, and detection among the supported languages.
5. Transcription options (task, beam size, temperature, length limit).
6. Silence gives an empty transcript without using the model.
7. Error mapping without leaking faster-whisper exceptions.
"""

from __future__ import annotations

import asyncio
import logging
import math
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
from shared.config.settings import settings
from voice.domain.ports.stt_port import STTProviderError, TranscriptionResult
from voice.domain.value_objects.audio_chunk import AudioChunk
from voice.domain.value_objects.audio_format import AudioFormat
from voice.infrastructure.adapters import faster_whisper_stt_adapter
from voice.infrastructure.adapters.faster_whisper_stt_adapter import (
    FasterWhisperSTTAdapter,
    map_whisper_language_to_locale,
    normalize_faster_whisper_input_language,
)

TWO_SECONDS = bytes(2 * 16000 * 2)


class FakeWhisperModel:
    """Stands in for faster_whisper.WhisperModel; like the original, segments are lazy."""

    def __init__(self, *texts: str, probabilities=(("en", 0.9),), error=None, delay=0.0) -> None:
        self.texts = texts or ("Hello",)
        self.probabilities = list(probabilities)
        self.error = error
        self.delay = delay
        self.calls: list[dict] = []
        self.threads: set[str] = set()
        self.running = 0
        self.overlapped = False

    def _work(self) -> None:
        self.threads.add(threading.current_thread().name)
        self.running += 1
        self.overlapped |= self.running > 1
        time.sleep(self.delay)
        self.running -= 1
        if self.error:
            raise self.error

    def detect_language(self, audio):
        self._work()
        return *self.probabilities[0], self.probabilities

    def transcribe(self, audio, **options):
        self.calls.append(options | {"samples": len(audio)})

        def segments():
            for text in self.texts:
                self._work()
                yield SimpleNamespace(text=text, tokens=[1, 2, 3, 4], avg_logprob=math.log(0.8))

        return segments(), SimpleNamespace()


@pytest.fixture
def all_speech(monkeypatch):
    """Treat every recording as speech from beginning to end."""
    monkeypatch.setattr(
        "faster_whisper.vad.get_speech_timestamps",
        lambda audio, options: [{"start": 0, "end": len(audio)}],
    )


@pytest.fixture
def no_loaded_models(monkeypatch):
    monkeypatch.setattr(faster_whisper_stt_adapter._SharedModel, "_instances", {})


def transcribe(adapter: FasterWhisperSTTAdapter, payload=TWO_SECONDS, **options):
    return asyncio.run(adapter.transcribe_detailed(AudioChunk(payload=payload), AudioFormat(), **options))


# ── Configuration and loading ─────────────────────────────────────────────────


def test_model_path_configuration():
    adapter = FasterWhisperSTTAdapter(model_path="models/custom-model")
    assert adapter.model_path == str(settings.project_root / "models" / "custom-model")
    assert FasterWhisperSTTAdapter(model_path="large-v3").model_path == "large-v3"


def test_model_is_loaded_once_and_only_when_needed(monkeypatch, no_loaded_models, all_speech):
    loaded = []

    def load(path, device, compute_type):
        loaded.append((path, device, compute_type))
        return FakeWhisperModel()

    monkeypatch.setattr(faster_whisper_stt_adapter, "_load_model", load)

    def adapter(**options) -> FasterWhisperSTTAdapter:
        return FasterWhisperSTTAdapter(
            **{"model_path": "large-v3", "device": "cuda", "compute_type": "int8"} | options
        )

    first, second = adapter(), adapter()
    assert loaded == []

    async def use_both() -> None:
        await asyncio.gather(first.warm_up(), second.warm_up())
        for each in (first, second):
            await each.transcribe_audio_chunk(AudioChunk(payload=TWO_SECONDS), AudioFormat())

    asyncio.run(use_both())
    assert loaded == [("large-v3", "cuda", "int8")]
    asyncio.run(adapter(compute_type="float16").warm_up())
    assert len(loaded) == 2


def test_failed_load_is_attempted_again(monkeypatch, no_loaded_models, all_speech):
    outcomes = [STTProviderError("disk busy", code="MODEL_LOAD_FAILED"), FakeWhisperModel("Hi")]

    def load(*configuration):
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(faster_whisper_stt_adapter, "_load_model", load)
    adapter = FasterWhisperSTTAdapter(model_path="large-v3")
    with pytest.raises(STTProviderError) as error:
        asyncio.run(adapter.warm_up())
    assert error.value.code == "MODEL_LOAD_FAILED"
    assert transcribe(adapter, language="en-IN").text == "Hi"


def test_missing_model_directory(no_loaded_models):
    adapter = FasterWhisperSTTAdapter(model_path="models/non_existent_whisper_dir")
    with pytest.raises(STTProviderError) as error:
        asyncio.run(adapter.warm_up())
    assert error.value.code == "MODEL_NOT_FOUND"
    assert "model directory not found" in error.value.message


@pytest.mark.parametrize(
    "problem",
    [
        "no CUDA device found",
        "Library cublas64_12.dll is not found or cannot be loaded",
        "CUDA failed with error out of memory",
    ],
)
def test_unusable_cuda_falls_back_to_the_cpu(monkeypatch, no_loaded_models, caplog, problem):
    loads = []

    def whisper_model(path, device, compute_type, **options):
        loads.append((device, compute_type))
        if device == "cuda" and "memory" in problem:
            raise RuntimeError(problem)
        # Missing libraries are only noticed when the model is used.
        return FakeWhisperModel(error=RuntimeError(problem) if device == "cuda" else None)

    monkeypatch.setattr("faster_whisper.WhisperModel", whisper_model)
    monkeypatch.setattr(
        "ctranslate2.get_cuda_device_count", lambda: 0 if "device" in problem else 1
    )
    monkeypatch.setattr(faster_whisper_stt_adapter, "_LINUX_CUDA_LIBRARIES", ())
    adapter = FasterWhisperSTTAdapter(
        model_path="large-v3", device="cuda", compute_type="int8_float16"
    )
    with caplog.at_level(logging.WARNING):
        asyncio.run(adapter.warm_up())
    assert loads[-1] == ("cpu", "int8")
    assert problem in caplog.text


def test_model_that_cannot_be_loaded_at_all(monkeypatch, no_loaded_models):
    def broken(*args, **options):
        raise RuntimeError("Invalid model file")

    monkeypatch.setattr("faster_whisper.WhisperModel", broken)
    adapter = FasterWhisperSTTAdapter(model_path="large-v3", device="cpu")
    with pytest.raises(STTProviderError) as error:
        asyncio.run(adapter.warm_up())
    assert error.value.code == "MODEL_LOAD_FAILED"
    assert "model loading failed" in error.value.message


# ── Threads ───────────────────────────────────────────────────────────────────


def test_model_is_used_by_one_thread_and_never_blocks_the_event_loop(all_speech):
    model = FakeWhisperModel("One.", " Two.", delay=0.2)
    adapter = FasterWhisperSTTAdapter(whisper_model_instance=model)

    async def run() -> float:
        longest_pause = 0.0

        async def watch() -> None:
            nonlocal longest_pause
            while True:
                before = time.perf_counter()
                await asyncio.sleep(0.001)
                longest_pause = max(longest_pause, time.perf_counter() - before)

        watcher = asyncio.create_task(watch())
        results = await asyncio.gather(
            *(
                adapter.transcribe_detailed(AudioChunk(payload=TWO_SECONDS), AudioFormat())
                for _ in range(2)
            )
        )
        watcher.cancel()
        assert [r.text for r in results] == ["One. Two."] * 2
        return longest_pause

    assert asyncio.run(run()) < 0.15, "the event loop had to wait for the model"
    assert not model.overlapped
    assert len(model.threads) == 1
    assert model.threads.pop().startswith("whisper")


class RecordingModel:
    """Logs its work; one segment per 30 s window, as in the worst case for waiting callers."""

    def __init__(self, window_seconds: float = 0.0) -> None:
        self.window_seconds = window_seconds
        self.log: list[tuple[str, int]] = []
        self.at_work = threading.Event()

    def _work(self, step: str, samples: int) -> None:
        self.log.append((step, samples))
        self.at_work.set()
        time.sleep(self.window_seconds)

    def detect_language(self, audio):
        self._work("detect", len(audio))
        return "en", 0.9, [("en", 0.9)]

    def transcribe(self, audio, **options):
        self.log.append(("transcribe", len(audio)))

        def segments():
            for start in range(0, len(audio), 30 * 16000):
                self._work("window", len(audio))
                yield SimpleNamespace(text=f" {start}.", tokens=[1], avg_logprob=0.0)

        return segments(), SimpleNamespace()


def silence(seconds: float) -> AudioChunk:
    return AudioChunk(payload=bytes(int(seconds * 16000) * 2))


def test_an_utterance_waits_for_one_window_of_a_long_recording(all_speech):
    model = RecordingModel(window_seconds=0.03)
    adapter = FasterWhisperSTTAdapter(whisper_model_instance=model)

    async def run() -> None:
        recording = asyncio.create_task(adapter.transcribe_detailed(silence(1200), AudioFormat()))
        await asyncio.to_thread(model.at_work.wait, 10)
        for _ in range(3):
            await adapter.transcribe_detailed(silence(45), AudioFormat(), language="auto")
        assert not recording.done()
        recording.cancel()

    asyncio.run(run())
    steps = [(step, samples == 45 * 16000) for step, samples in model.log]
    starts = [i for i, step in enumerate(steps) if step == ("detect", True)]
    assert len(starts) == 3
    for i in starts:
        assert steps[i : i + 4] == [
            ("detect", True), ("transcribe", True), ("window", True), ("window", True),
        ], "the recording got in between"


def test_cancelled_utterances_do_not_keep_the_model_busy(all_speech):
    model = RecordingModel(window_seconds=0.4)
    adapter = FasterWhisperSTTAdapter(whisper_model_instance=model)

    async def run() -> None:
        def transcribe(seconds: int) -> asyncio.Task:
            return asyncio.create_task(
                adapter.transcribe_detailed(silence(seconds), AudioFormat(), language="en-IN")
            )

        running = transcribe(60)
        await asyncio.to_thread(model.at_work.wait, 10)
        waiting = transcribe(50)
        await asyncio.sleep(0.1)
        running.cancel()
        waiting.cancel()
        await asyncio.gather(running, waiting, return_exceptions=True)
        result = await adapter.transcribe_detailed(silence(2), AudioFormat(), language="en-IN")
        assert result.text == "0."

    asyncio.run(run())
    assert model.log == [
        ("transcribe", 60 * 16000),
        ("window", 60 * 16000),  # its second window is not computed
        ("transcribe", 2 * 16000),
        ("window", 2 * 16000),
    ]


# ── Languages ─────────────────────────────────────────────────────────────────


def test_language_normalization():
    assert normalize_faster_whisper_input_language("en-IN") == "en"
    assert normalize_faster_whisper_input_language("en") == "en"
    assert normalize_faster_whisper_input_language("te-IN") == "te"
    assert normalize_faster_whisper_input_language("te") == "te"
    for automatic in ("auto", "", None):
        assert normalize_faster_whisper_input_language(automatic) is None


def test_locale_mapping():
    assert map_whisper_language_to_locale("te") == "te-IN"
    assert map_whisper_language_to_locale("en") == "en-IN"
    assert map_whisper_language_to_locale("") == settings.default_language


def test_detection_chooses_among_the_supported_languages(all_speech):
    model = FakeWhisperModel(
        "నమస్కారం", probabilities=[("hi", 0.6), ("kn", 0.2), ("te", 0.1), ("en", 0.05)]
    )
    result = transcribe(FasterWhisperSTTAdapter(whisper_model_instance=model), language="auto")
    assert result.language == "te-IN"
    assert model.calls[0]["language"] == "te"


# ── Transcription ─────────────────────────────────────────────────────────────


def test_transcription_options_and_result(all_speech):
    model = FakeWhisperModel(" హలో.", " నాకు సహాయం కావాలి. ")
    result = transcribe(FasterWhisperSTTAdapter(whisper_model_instance=model), language="te-IN")
    assert isinstance(result, TranscriptionResult)
    assert result.text == "హలో. నాకు సహాయం కావాలి."
    assert result.language == "te-IN"
    assert result.confidence == pytest.approx(0.8)
    assert result.duration_seconds == 2.0
    assert result.latency_ms > 0

    options = model.calls[0]
    assert options["language"] == "te"
    assert options["task"] == "transcribe"
    assert options["beam_size"] == 5
    assert options["temperature"] == 0.0
    assert options["max_new_tokens"] == 180


def test_only_speech_reaches_the_model(monkeypatch):
    monkeypatch.setattr(
        "faster_whisper.vad.get_speech_timestamps",
        lambda audio, options: [{"start": 100, "end": 1100}, {"start": 5000, "end": 5500}],
    )
    model = FakeWhisperModel()
    transcribe(FasterWhisperSTTAdapter(whisper_model_instance=model))
    assert model.calls[0]["samples"] == 1500


def test_long_recordings_reach_the_model_in_pieces_cut_at_pauses(monkeypatch):
    second = 16000
    limits = []

    def spans(audio, options):
        limits.append(options.max_speech_duration_s)
        return [
            {"start": start * second, "end": end * second}
            for start, end in ((0, 200), (210, 300), (310, 330), (340, 640), (650, 651))
        ]

    monkeypatch.setattr("faster_whisper.vad.get_speech_timestamps", spans)
    model = RecordingModel()
    result = asyncio.run(
        FasterWhisperSTTAdapter(whisper_model_instance=model).transcribe_detailed(
            silence(660), AudioFormat(), language="auto"
        )
    )
    assert limits == [300], "speech without pauses must be cut as well"
    pieces = [samples // second for step, samples in model.log if step == "transcribe"]
    assert pieces == [290, 20, 300, 1]
    assert [step for step, _ in model.log].count("detect") == 1
    windows = [f"{start * second}." for piece in pieces for start in range(0, piece, 30)]
    assert result.text == " ".join(windows)
    assert (result.confidence, result.duration_seconds) == (1.0, 660.0)


@pytest.mark.parametrize("sound", ["silence", "noise"])
def test_audio_without_speech_gives_an_empty_text(sound):
    model = FakeWhisperModel("Thanks for watching!")
    samples = np.zeros(48000) if sound == "silence" else np.random.default_rng(1).normal(0, 300, 48000)
    result = transcribe(
        FasterWhisperSTTAdapter(whisper_model_instance=model),
        samples.astype(np.int16).tobytes(),
        language="auto",
    )
    assert (result.text, result.confidence) == ("", 0.0)
    assert model.calls == []


def test_audio_bytes_are_never_taken_for_a_transcript(all_speech):
    adapter = FasterWhisperSTTAdapter(whisper_model_instance=FakeWhisperModel("What was said"))
    assert transcribe(adapter, b"Hello, I am plain text!").text == "What was said"


# ── Failures ──────────────────────────────────────────────────────────────────


def test_empty_payload():
    with pytest.raises(STTProviderError) as error:
        transcribe(FasterWhisperSTTAdapter(whisper_model_instance=FakeWhisperModel()), b"")
    assert error.value.code == "INVALID_AUDIO"


def test_audio_longer_than_allowed():
    with pytest.raises(STTProviderError) as error:
        transcribe(
            FasterWhisperSTTAdapter(whisper_model_instance=FakeWhisperModel()), max_seconds=1
        )
    assert error.value.code == "AUDIO_TOO_LONG"


def test_engine_failures_are_wrapped(all_speech):
    model = FakeWhisperModel(error=RuntimeError("CTranslate2 internal error"))
    with pytest.raises(STTProviderError) as error:
        transcribe(FasterWhisperSTTAdapter(whisper_model_instance=model))
    assert error.value.code == "TRANSCRIPTION_FAILED"
    assert "faster-whisper transcription failed" in error.value.message
