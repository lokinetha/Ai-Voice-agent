"""
Unit tests for the login/signup rate limiter.
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from identity.presentation.api.rate_limit import FailedAttemptLimiter


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def limiter(clock: Clock) -> FailedAttemptLimiter:
    return FailedAttemptLimiter(max_failures=3, window_seconds=60, clock=clock)


def assert_blocked(limiter: FailedAttemptLimiter, *keys: str) -> HTTPException:
    with pytest.raises(HTTPException) as caught:
        limiter.begin(*keys)
    assert caught.value.status_code == 429
    assert caught.value.detail["code"] == "RATE_LIMITED"
    return caught.value


def test_blocks_after_max_failures_on_any_key(limiter: FailedAttemptLimiter) -> None:
    for n in range(3):
        limiter.begin("ip", f"email-{n}")
    assert_blocked(limiter, "ip", "fresh")
    limiter.begin("other-ip", "email-0")


def test_unfinished_attempts_count_so_parallel_guesses_cannot_outrun_the_limit(
    limiter: FailedAttemptLimiter,
) -> None:
    attempts = [limiter.begin("ip") for _ in range(3)]
    assert_blocked(limiter, "ip")
    attempts[1].succeeded()
    limiter.begin("ip")
    assert_blocked(limiter, "ip")


def test_successes_never_block(limiter: FailedAttemptLimiter) -> None:
    for _ in range(20):
        limiter.begin("ip").succeeded()


def test_failures_expire_and_blocked_calls_do_not_extend_the_window(
    limiter: FailedAttemptLimiter, clock: Clock
) -> None:
    limiter.begin("ip")
    clock.now += 30
    limiter.begin("ip")
    limiter.begin("ip")
    assert assert_blocked(limiter, "ip").headers == {"Retry-After": "30"}
    clock.now += 30
    limiter.begin("ip")
    assert_blocked(limiter, "ip")


def test_idle_keys_are_forgotten(limiter: FailedAttemptLimiter, clock: Clock) -> None:
    for n in range(100):
        limiter.begin(f"email-{n}")
    clock.now += 61
    limiter.begin("ip")
    assert list(limiter._attempts) == ["ip"]
