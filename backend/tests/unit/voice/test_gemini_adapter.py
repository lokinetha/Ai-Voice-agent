"""
Unit tests for GeminiLLMAdapter with a simulated google-genai client.

Verifies responses, streaming, conversation roles, use of the agent's configuration, retries,
timeouts, model fallback, handling of blocked answers and secret masking.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import httpx
import pytest
from google.genai import errors, types
from voice.infrastructure.adapters.gemini_llm_adapter import (
    GeminiLLMAdapter,
    LLMProviderError,
    LLMTimeoutError,
)

KEY = "AIzaSyTESTSECRETKEY999"


def answer(*texts: str, finish_reason: str | None = "STOP", thought: str = "") -> object:
    """Build a response the way the SDK does."""
    parts = [types.Part(text=thought, thought=True)] if thought else []
    parts += [types.Part(text=text) for text in texts]
    return types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(role="model", parts=parts), finish_reason=finish_reason
            )
        ],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=15, candidates_token_count=25, total_token_count=40
        ),
    )


def refusal() -> object:
    return types.GenerateContentResponse(
        prompt_feedback=types.GenerateContentResponsePromptFeedback(block_reason="SAFETY")
    )


def api_error(code: int, message: str = "failed") -> errors.APIError:
    kind = errors.ServerError if code >= 500 else errors.ClientError
    return kind(code, {"error": {"code": code, "message": message, "status": "X"}})


class FakeGemini:
    """Answers each request with the next outcome: an error, a response or a list of chunks.

    Numbers among the chunks are pauses in seconds.
    """

    def __init__(self, *outcomes) -> None:
        self.outcomes = list(outcomes)
        self.requests: list[SimpleNamespace] = []
        self.streams_closed = 0
        self.aio = SimpleNamespace(models=self)

    async def _next(self, request: dict):
        self.requests.append(SimpleNamespace(**request))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, float):
            await asyncio.sleep(outcome)
        return outcome

    async def generate_content(self, **request):
        return await self._next(request)

    async def generate_content_stream(self, **request):
        return self._stream(await self._next(request))

    async def _stream(self, chunks):
        try:
            for chunk in chunks:
                if isinstance(chunk, Exception):
                    raise chunk
                if isinstance(chunk, float):
                    await asyncio.sleep(chunk)
                else:
                    yield chunk
        finally:
            self.streams_closed += 1


def adapter_for(client: FakeGemini, **options) -> GeminiLLMAdapter:
    return GeminiLLMAdapter(
        **{
            "api_key": KEY,
            "model_name": "gemini-default",
            "client": client,
            "retry_delay_seconds": 0.001,
        }
        | options
    )


def generate(adapter: GeminiLLMAdapter, prompt: str = "Hi", **options):
    return asyncio.run(adapter.generate_response("ws-1", "ag-1", "conv-1", prompt, **options))


def stream(adapter: GeminiLLMAdapter, **options) -> list[str]:
    async def collect() -> list[str]:
        deltas = adapter.generate_response_stream("ws-1", "ag-1", "conv-1", "Hi", **options)
        return [delta async for delta in deltas]

    return asyncio.run(collect())


# ── Answers ───────────────────────────────────────────────────────────────────


def test_response_with_metadata():
    client = FakeGemini(answer("It starts ", "at $10.", thought="Let me see"))
    response = generate(
        adapter_for(client),
        "What is your pricing?",
        compiled_prompt="You are a helpful sales AI agent.",
        knowledge_context=["Pricing starts at $10/mo."],
    )
    assert response.content == str(response) == "It starts at $10."
    assert (response.model, response.finish_reason) == ("gemini-default", "STOP")
    assert (response.prompt_tokens, response.candidate_tokens, response.total_tokens) == (15, 25, 40)
    assert response.correlation_id == "ws-1:conv-1"
    instruction = client.requests[0].config.system_instruction
    assert "helpful sales AI agent" in instruction
    assert "- Pricing starts at $10/mo." in instruction


def test_streamed_response():
    client = FakeGemini([answer("Hello "), answer("", thought="hm"), answer("from "), answer("Gemini!")])
    assert stream(adapter_for(client)) == ["Hello ", "from ", "Gemini!"]
    assert client.streams_closed == 1


def test_abandoned_stream_is_closed():
    client = FakeGemini([answer("Hello "), answer("again")])

    async def run() -> None:
        deltas = adapter_for(client).generate_response_stream("ws-1", "ag-1", "conv-1", "Hi")
        assert await anext(deltas) == "Hello "
        await deltas.aclose()

    asyncio.run(run())
    assert client.streams_closed == 1


# ── Requests ──────────────────────────────────────────────────────────────────


def test_roles_are_mapped_and_consecutive_turns_merged():
    client = FakeGemini(answer("Ok"))
    generate(
        adapter_for(client),
        "Tomorrow?",
        conversation_context=[
            {"role": "CUSTOMER", "content": "Hello"},
            {"role": "AGENT", "content": "Hi, I am Asha."},
            {"role": "assistant", "content": "How can I help?"},
            {"role": "SUPERVISOR", "content": "  "},
            {"role": "user", "content": "When do you open?"},
        ],
    )
    turns = [(turn["role"], turn["parts"][0]["text"]) for turn in client.requests[0].contents]
    assert turns == [
        ("user", "Hello"),
        ("model", "Hi, I am Asha.\nHow can I help?"),
        ("user", "When do you open?\nTomorrow?"),
    ]


@pytest.mark.parametrize("streaming", [False, True])
def test_configuration_of_the_agent_is_used(streaming):
    client = FakeGemini([answer("Ok")] if streaming else answer("Ok"))
    call = stream if streaming else generate
    call(
        adapter_for(client),
        runtime_config={
            "model_name": "gemini-chosen",
            "temperature": 0.0,
            "max_output_tokens": 300,
        },
    )
    request = client.requests[0]
    assert request.model == "gemini-chosen"
    assert (request.config.temperature, request.config.max_output_tokens) == (0.0, 300)


def test_thinking_is_kept_to_a_minimum():
    adapter = adapter_for(FakeGemini())
    thinking = {
        model: adapter._build_config(model, "", {}).thinking_config
        for model in ("gemini-2.0-flash", "gemini-2.5-flash", "gemini-3-flash")
    }
    assert thinking["gemini-2.0-flash"] is None
    assert thinking["gemini-2.5-flash"].thinking_budget == 0
    assert thinking["gemini-3-flash"].thinking_level == types.ThinkingLevel.MINIMAL


def test_model_that_cannot_skip_thinking():
    client = FakeGemini(
        api_error(400, "Thinking level MINIMAL is not supported"), answer("Ok"), answer("Ok")
    )
    adapter = adapter_for(client)
    for _ in range(2):
        assert generate(adapter, runtime_config={"max_output_tokens": 300}).content == "Ok"
    first, second, third = (request.config for request in client.requests)
    assert first.thinking_config is not None
    assert second.thinking_config is third.thinking_config is None
    # Thoughts count towards the limit, so the answer would otherwise be cut off.
    assert second.max_output_tokens == third.max_output_tokens == 300 + 2048


# ── Failures ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize(
    "problem", [api_error(503), api_error(429), httpx.ConnectError("no route"), ConnectionError()]
)
def test_transient_failures_are_retried(streaming, problem):
    client = FakeGemini(problem, problem, [answer("Back")] if streaming else answer("Back"))
    if streaming:
        assert stream(adapter_for(client)) == ["Back"]
    else:
        assert generate(adapter_for(client)).content == "Back"
    assert len(client.requests) == 3


def test_retries_are_limited():
    client = FakeGemini(*[api_error(429)] * 9)
    with pytest.raises(LLMProviderError, match="busy"):
        generate(adapter_for(client, max_retries=2))
    assert len(client.requests) == 3


@pytest.mark.parametrize(
    ("problem", "message"),
    [
        (api_error(400, "bad field"), "rejected the request"),
        (api_error(400, "API_KEY_INVALID"), "rejected the API key"),
        (api_error(403), "rejected the API key"),
        (api_error(404), "does not exist"),
    ],
)
def test_permanent_failures_are_not_retried(problem, message):
    client = FakeGemini(problem)
    with pytest.raises(LLMProviderError, match=message):
        generate(adapter_for(client))
    assert len(client.requests) == 1


def test_stream_is_retried_only_before_the_first_word():
    client = FakeGemini([api_error(503)], [answer("Hel"), api_error(503)], [answer("never")])

    async def run() -> list[str]:
        received = []
        deltas = adapter_for(client).generate_response_stream("ws-1", "ag-1", "conv-1", "Hi")
        with pytest.raises(LLMProviderError, match="temporarily unavailable"):
            async for delta in deltas:
                received.append(delta)
        return received

    assert asyncio.run(run()) == ["Hel"]
    assert len(client.requests) == 2
    assert client.streams_closed == 2


def test_unavailable_model_is_replaced_by_the_configured_one(caplog):
    client = FakeGemini(api_error(404), answer("One"), answer("Two"))
    adapter = adapter_for(client)
    for text in ("One", "Two"):
        response = generate(adapter, runtime_config={"model_name": "gemini-retired"})
        assert (response.content, response.model) == (text, "gemini-default")
    assert [r.model for r in client.requests] == ["gemini-retired", "gemini-default", "gemini-default"]
    assert "gemini-retired" in caplog.text


def test_timeouts():
    with pytest.raises(LLMTimeoutError):
        generate(adapter_for(FakeGemini(0.5), timeout_seconds=0.05, max_retries=0))
    with pytest.raises(LLMTimeoutError):  # opened, but nothing arrives
        stream(adapter_for(FakeGemini(*[[0.5]] * 5), stream_timeout_seconds=0.02, max_retries=1))

    client = FakeGemini([answer("Hel"), 0.5, answer("lo")])
    with pytest.raises(LLMTimeoutError, match="stopped responding"):
        stream(adapter_for(client, stream_timeout_seconds=0.05))
    assert client.streams_closed == 1


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize(
    ("response", "message"),
    [
        (answer(finish_reason="SAFETY"), r"declined to answer \(SAFETY\)"),
        (refusal(), r"declined to answer \(SAFETY\)"),
        (answer("  "[:0]), "empty response"),
        (answer(thought="Hmm", finish_reason="MAX_TOKENS"), r"empty response \(MAX_TOKENS\)"),
    ],
)
def test_missing_answers_are_errors(streaming, response, message):
    client = FakeGemini([response] if streaming else response)
    with pytest.raises(LLMProviderError, match=message):
        (stream if streaming else generate)(adapter_for(client))
    assert len(client.requests) == 1


def test_api_key_is_never_shown(caplog):
    client = FakeGemini(api_error(400, f"API key not valid: {KEY}"))
    with caplog.at_level(logging.DEBUG), pytest.raises(LLMProviderError) as error:
        generate(adapter_for(client))
    assert KEY not in str(error.value)
    assert KEY not in caplog.text
    assert "***" in caplog.text


def test_missing_api_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "")
    with pytest.raises(LLMProviderError, match="is required"):
        generate(GeminiLLMAdapter())
