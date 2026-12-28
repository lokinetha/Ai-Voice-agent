"""
Rate limiting of login and signup, kept in the memory of this process.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Request
from shared.presentation.http import http_error


@dataclass(eq=False)
class Attempt:
    """One login or signup attempt; counts as failed until it is known to have succeeded."""

    started_at: float
    failed: bool = True

    def succeeded(self) -> None:
        self.failed = False


class FailedAttemptLimiter:
    """Allows ``max_failures`` failed attempts per key within a sliding window."""

    def __init__(
        self,
        max_failures: int = 10,
        window_seconds: float = 300,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_failures = max_failures
        self._window = window_seconds
        self._clock = clock
        self._attempts: dict[str, list[Attempt]] = {}
        self._next_sweep = clock() + window_seconds

    def begin(self, *keys: str) -> Attempt:
        """Record an attempt under every key, or raise 429 if one of them is exhausted.

        Attempts are recorded before their outcome is known, so that parallel guesses
        cannot outrun the limit.
        """
        now = self._clock()
        self._sweep(now)
        for key in keys:
            failures = self._recent_failures(key, now)
            if len(failures) >= self._max_failures:
                error = http_error("RATE_LIMITED", "Too many failed attempts. Try again later")
                retry_after = math.ceil(failures[0].started_at + self._window - now)
                error.headers = {"Retry-After": str(retry_after)}
                raise error

        attempt = Attempt(started_at=now)
        for key in keys:
            self._attempts[key] = [*self._recent_failures(key, now), attempt]
        return attempt

    def _recent_failures(self, key: str, now: float) -> list[Attempt]:
        return [
            attempt
            for attempt in self._attempts.get(key, ())
            if attempt.failed and attempt.started_at > now - self._window
        ]

    def _sweep(self, now: float) -> None:
        """Forget idle keys once per window so memory use stays bounded."""
        if now < self._next_sweep:
            return
        self._attempts = {
            key: failures
            for key in self._attempts
            if (failures := self._recent_failures(key, now))
        }
        self._next_sweep = now + self._window


def begin_attempt(request: Request, action: str, email: str) -> Attempt:
    """Start a rate-limited ``action`` for this client address and this email."""
    limiter: FailedAttemptLimiter = request.app.state.failed_attempts
    client_ip = request.client.host if request.client else "unknown"
    return limiter.begin(f"{action}:ip:{client_ip}", f"{action}:email:{email.lower()}")
