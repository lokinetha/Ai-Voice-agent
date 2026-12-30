"""Unit tests for GeminiStructuredLLM with a fake Gemini client."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from google.genai import errors
from pydantic import BaseModel
from shared.infrastructure import structured_llm
from shared.infrastructure.structured_llm import (
    FakeStructuredLLM,
    GeminiStructuredLLM,
    StructuredLLMError,
)


class Answer(BaseModel):
    value: int


@pytest.fixture
def ask(monkeypatch):
    """Run one generation in which every attempt gives ``outcomes`` in turn."""

    async def no_wait(seconds):
        pass

    monkeypatch.setattr(structured_llm.asyncio, "sleep", no_wait)

    def run(*outcomes) -> tuple[Answer | StructuredLLMError, int]:
        left = list(outcomes)

        async def generate_content(**kwargs):
            outcome = left.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return SimpleNamespace(text=outcome)

        models = SimpleNamespace(generate_content=generate_content)
        client = SimpleNamespace(aio=SimpleNamespace(models=models))
        llm = GeminiStructuredLLM("KEY", "model", client=client)
        try:
            result = asyncio.run(llm.generate("prompt", Answer))
        except StructuredLLMError as exc:
            result = exc
        return result, len(outcomes) - len(left)

    return run


def api_error(code: int) -> errors.APIError:
    return errors.APIError(code, {"error": {"message": "bad KEY", "status": "X"}})


@pytest.mark.parametrize(
    "problem",
    [
        api_error(429),
        api_error(500),
        api_error(503),
        TimeoutError(),
        httpx.ConnectError("no network"),
        "not json",
        None,
    ],
    ids=["429", "500", "503", "timeout", "network", "malformed", "empty"],
)
def test_temporary_problems_are_retried_and_marked_retryable(ask, problem):
    assert ask(problem, '{"value": 3}') == (Answer(value=3), 2)
    error, attempts = ask(problem, problem, problem)
    assert attempts == 3
    assert error.retryable is True


@pytest.mark.parametrize(
    "problem",
    [api_error(400), api_error(403), api_error(404), ValueError("Missing key")],
    ids=["400", "403", "404", "configuration"],
)
def test_permanent_errors_are_not_retried(ask, problem):
    error, attempts = ask(problem, problem, problem)
    assert attempts == 1
    assert error.retryable is False
    assert "KEY" not in str(error)


def test_missing_llm_is_permanent():
    with pytest.raises(StructuredLLMError) as caught:
        asyncio.run(FakeStructuredLLM().generate("prompt", Answer))
    assert caught.value.retryable is False
