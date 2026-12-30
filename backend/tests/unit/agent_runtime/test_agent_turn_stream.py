"""
Unit tests for the request AgentRuntimeService prepares for the LLM and for streamed turns.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import Any

import pytest
from agent_runtime.application.dto.agent_runtime_dto import (
    AgentConfigDTO,
    ConversationTurnDTO,
    PublishedPromptDTO,
)
from agent_runtime.application.ports.conversation_context_port import ConversationContextError
from agent_runtime.application.services.agent_runtime_service import (
    AgentRuntimeService,
    AgentTurnError,
)
from agent_runtime.infrastructure.adapters.fake_agent_config_reader_adapter import (
    FakeAgentConfigReaderAdapter,
)
from agent_runtime.infrastructure.adapters.fake_conversation_context_adapter import (
    FakeConversationContextAdapter,
)
from agent_runtime.infrastructure.adapters.fake_knowledge_retrieval_adapter import (
    FakeKnowledgeRetrievalAdapter,
)
from agent_runtime.infrastructure.adapters.fake_published_prompt_reader_adapter import (
    FakePublishedPromptReaderAdapter,
)
from voice.domain.ports.llm_runtime_port import LLMRuntimePort
from voice.infrastructure.adapters.gemini_llm_adapter import LLMTimeoutError

TURN = {"workspace_id": "ws", "agent_id": "ag", "conversation_id": "conv"}


class RecordingLLM(LLMRuntimePort):
    """Replays ``script`` (deltas, or exceptions to raise) and records its request."""

    def __init__(self, *script: str | Exception) -> None:
        self.script = script
        self.request: dict[str, Any] = {}
        self.closed = False

    async def generate_response(self, **request: Any) -> str:
        return "".join([delta async for delta in self.generate_response_stream(**request)])

    async def generate_response_stream(self, **request: Any) -> AsyncGenerator[str]:
        self.request = request
        try:
            for step in self.script:
                if isinstance(step, Exception):
                    raise step
                yield step
        finally:
            self.closed = True


def build(
    llm: LLMRuntimePort,
    history: list[tuple[str, str]] = (),
    window: int = 20,
    published: bool = True,
    knowledge_fails: bool = False,
) -> tuple[AgentRuntimeService, FakeConversationContextAdapter]:
    conversations = FakeConversationContextAdapter()
    conversations.seed_history(
        "conv", [ConversationTurnDTO(str(i), role, text) for i, (role, text) in enumerate(history)]
    )
    prompt = PublishedPromptDTO("pr", "ag", "ws", 1, "You are Asha.", is_published=published)
    service = AgentRuntimeService(
        agent_config_port=FakeAgentConfigReaderAdapter(
            [AgentConfigDTO("ag", "ws", "Asha", model_name="m", history_window=window)]
        ),
        published_prompt_port=FakePublishedPromptReaderAdapter([prompt]),
        conversation_context_port=conversations,
        knowledge_retrieval_port=FakeKnowledgeRetrievalAdapter(
            ["Price is 10."], should_fail=knowledge_fails
        ),
        llm_runtime_port=llm,
    )
    return service, conversations


def stream(service: AgentRuntimeService, text: str = "Hi", **kwargs: Any) -> list[str]:
    async def collect() -> list[str]:
        turn = service.execute_turn_stream(**(TURN | {"message_text": text} | kwargs))
        return [delta async for delta in turn]

    return asyncio.run(collect())


def test_stream_yields_deltas_and_records_nothing() -> None:
    service, conversations = build(RecordingLLM("Hel", "", "lo", " there"))
    assert stream(service) == ["Hel", "lo", " there"]
    assert conversations.conversations["conv"] == []


def test_stream_and_plain_turn_send_the_same_request() -> None:
    history = [("CUSTOMER", "Hello"), ("AGENT", "Hi, I am Asha"), ("CUSTOMER", "Price? ")]
    plain, streamed = RecordingLLM("10"), RecordingLLM("10")
    asyncio.run(
        build(plain, history)[0].execute_turn(**TURN, message_text="Price?", language="te-IN")
    )
    stream(build(streamed, history)[0], "Price?", language="te-IN")

    assert streamed.request == plain.request
    assert plain.request["prompt_text"] == "Price?"
    # The current message is already recorded; it must not be repeated. Roles follow the port.
    assert plain.request["conversation_context"] == [
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": "Hi, I am Asha"},
    ]
    assert plain.request["compiled_prompt"].startswith("You are Asha.")
    assert "ONLY in Telugu" in plain.request["compiled_prompt"]
    assert plain.request["knowledge_context"] == ["Price is 10."]
    assert plain.request["runtime_config"]["model_name"] == "m"


@pytest.mark.parametrize("already_recorded", [True, False])
def test_history_is_limited_to_the_window(already_recorded: bool) -> None:
    history = [("CUSTOMER" if i % 2 else "AGENT", f"m{i}") for i in range(10)]
    if already_recorded:
        history.append(("CUSTOMER", "now"))
    llm = RecordingLLM("ok")
    stream(build(llm, history, window=3)[0], "now")
    assert [t["content"] for t in llm.request["conversation_context"]] == ["m7", "m8", "m9"]


def test_auto_language_adds_no_instruction() -> None:
    llm = RecordingLLM("ok")
    stream(build(llm)[0], language="auto")
    assert llm.request["compiled_prompt"] == "You are Asha."


def test_knowledge_failure_does_not_stop_the_stream() -> None:
    llm = RecordingLLM("ok")
    assert stream(build(llm, knowledge_fails=True)[0]) == ["ok"]
    assert llm.request["knowledge_context"] == []


@pytest.mark.parametrize(
    ("overrides", "published", "code"),
    [
        ({"agent_id": "other"}, True, "AGENT_NOT_FOUND"),
        ({}, False, "PROMPT_NOT_PUBLISHED"),
        ({"message_text": "  "}, True, "VALIDATION_ERROR"),
        ({"conversation_id": ""}, True, "VALIDATION_ERROR"),
    ],
)
def test_a_turn_that_cannot_start_raises_before_calling_the_llm(overrides, published, code) -> None:
    llm = RecordingLLM("never")
    with pytest.raises(AgentTurnError) as failure:
        stream(build(llm, published=published)[0], **overrides)
    assert failure.value.code == code
    assert llm.request == {}


@pytest.mark.parametrize(
    ("script", "code"),
    [
        ([LLMTimeoutError("too slow")], "LLM_TIMEOUT"),
        ([RuntimeError("key=secret")], "LLM_PROVIDER_ERROR"),
        ([], "LLM_PROVIDER_ERROR"),
        (["", " "], "LLM_PROVIDER_ERROR"),
        (["partial", RuntimeError("key=secret")], "LLM_PROVIDER_ERROR"),
    ],
)
def test_llm_failures_are_mapped_the_same_way_for_both_kinds_of_turn(script, code) -> None:
    service, conversations = build(RecordingLLM(*script))
    with pytest.raises(AgentTurnError) as failure:
        stream(service)
    result = asyncio.run(service.execute_turn(**TURN, message_text="Hi"))
    assert failure.value.code == result.error.code == code
    assert "secret" not in failure.value.message + result.error.message
    assert conversations.conversations["conv"] == []


def test_abandoning_the_stream_closes_the_llm_stream() -> None:
    llm = RecordingLLM("one", "two", "three")
    service, _ = build(llm)

    async def interrupt() -> None:
        turn = service.execute_turn_stream(**TURN, message_text="Hi")
        assert await anext(turn) == "one"
        assert not llm.closed
        await turn.aclose()
        assert llm.closed

    asyncio.run(interrupt())


def test_plain_turn_reports_that_the_reply_was_not_recorded() -> None:
    service, conversations = build(RecordingLLM("ok"))

    async def refuse(*args: object, **kwargs: object) -> str:
        raise ConversationContextError("INVALID_STATE", "Conversation has ended")

    conversations.append_message = refuse  # type: ignore[method-assign]
    result = asyncio.run(service.execute_turn(**TURN, message_text="Hi"))
    assert result.error.code == "INVALID_STATE"
