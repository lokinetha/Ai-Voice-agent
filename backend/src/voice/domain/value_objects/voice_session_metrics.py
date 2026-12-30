"""
VoiceSessionMetrics Value Object.

Tracks quantitative operational metrics for a VoiceSession.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from shared.kernel.value_object import ValueObject


@dataclass(frozen=True)
class VoiceSessionMetrics(ValueObject):
    """Immutable voice session metrics container.

    Attributes:
        total_turns: Number of voice turns completed.
        audio_duration_seconds: Total duration of processed audio.
        average_latency_ms: Average time customers waited for the agent's answer.
        stt_latency_ms: Average STT processing latency.
        tts_latency_ms: Average TTS processing latency.
        latency_samples: Number of measurements behind ``average_latency_ms``.
        stt_samples: Number of measurements behind ``stt_latency_ms``.
        tts_samples: Number of measurements behind ``tts_latency_ms``.
    """

    total_turns: int = 0
    audio_duration_seconds: float = 0.0
    average_latency_ms: float = 0.0
    stt_latency_ms: float = 0.0
    tts_latency_ms: float = 0.0
    latency_samples: int = 0
    stt_samples: int = 0
    tts_samples: int = 0

    def _validate(self) -> None:
        if self.total_turns < 0:
            raise ValueError("total_turns cannot be negative")
        if self.audio_duration_seconds < 0.0:
            raise ValueError("audio_duration_seconds cannot be negative")
        if self.average_latency_ms < 0.0:
            raise ValueError("average_latency_ms cannot be negative")

    def measured(
        self,
        *,
        latency_ms: float | None = None,
        stt_ms: float | None = None,
        tts_ms: float | None = None,
        audio_seconds: float = 0.0,
    ) -> VoiceSessionMetrics:
        """Return the metrics with new measurements included in the averages."""

        def average(mean: float, samples: int, value: float | None) -> tuple[float, int]:
            if value is None:
                return mean, samples
            return round((mean * samples + value) / (samples + 1), 2), samples + 1

        latency, latency_samples = average(
            self.average_latency_ms, self.latency_samples, latency_ms
        )
        stt, stt_samples = average(self.stt_latency_ms, self.stt_samples, stt_ms)
        tts, tts_samples = average(self.tts_latency_ms, self.tts_samples, tts_ms)
        return replace(
            self,
            audio_duration_seconds=round(self.audio_duration_seconds + audio_seconds, 2),
            average_latency_ms=latency,
            stt_latency_ms=stt,
            tts_latency_ms=tts,
            latency_samples=latency_samples,
            stt_samples=stt_samples,
            tts_samples=tts_samples,
        )
