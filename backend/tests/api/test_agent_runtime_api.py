"""Agent runtime reading agents, prompts and history from a real PostgreSQL database."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable

import pytest
from agent.domain.factories.agent_factory import AgentFactory
from agent.domain.value_objects.agent_llm_config import AgentLLMConfig
from agent.domain.value_objects.agent_memory_config import AgentMemoryConfig
from agent.infrastructure.persistence.models import AgentModel
from agent.infrastructure.persistence.sqlalchemy_agent_repository import (
    SqlAlchemyAgentRepository,
)
from agent_runtime.application.ports.conversation_context_port import ConversationContextError
from agent_runtime.infrastructure.adapters.sql_agent_config_reader_adapter import (
    MAX_HISTORY_WINDOW,
    SqlAgentConfigReaderAdapter,
)
from agent_runtime.infrastructure.adapters.sql_conversation_context_adapter import (
    SqlConversationContextAdapter,
)
from agent_runtime.infrastructure.adapters.sql_published_prompt_reader_adapter import (
    SqlPublishedPromptReaderAdapter,
)
from app.database import Database
from app.runtime import Runtime
from prompt.domain.entities.prompt import Prompt
from prompt.domain.factories.prompt_factory import PromptFactory
from prompt.domain.value_objects.prompt_compilation_metadata import PromptCompilationMetadata
from prompt.infrastructure.persistence.sqlalchemy_prompt_repository import (
    SqlAlchemyPromptRepository,
)
from shared.config.settings import Settings
from shared.kernel.value_objects import PlaybookId, WorkspaceId
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

BASE = "/api/v1/conversations"


@pytest.fixture
def run(app_env) -> Callable[[Callable[[Runtime, AsyncSession], Awaitable[None]]], None]:
    """Run an async scenario against the runtime the application would build."""

    def runner(scenario: Callable[[Runtime, AsyncSession], Awaitable[None]]) -> None:
        async def main() -> None:
            settings = Settings()
            database = Database(settings.database_url, pooled=False)
            runtime = Runtime(settings, database)
            try:
                async with database.session() as session:
                    await scenario(runtime, session)
            finally:
                await runtime.close()
                await database.dispose()

        asyncio.run(main())

    return runner


def compile_prompt(prompt: Prompt, text: str) -> None:
    metadata = PromptCompilationMetadata.compute("playbook", 1, text)
    assert prompt.set_compilation_result(text, (), metadata).is_success


async def add_prompt(session: AsyncSession, workspace_id: str, publish: bool = True) -> Prompt:
    prompt = PromptFactory.create(WorkspaceId(workspace_id), f"Prompt {uuid.uuid4()}")
    compile_prompt(prompt, "You are Asha, a support agent.")
    if publish:
        assert prompt.publish().is_success
    await SqlAlchemyPromptRepository(session).save(prompt)
    await session.commit()
    return prompt


async def add_agent(
    session: AsyncSession, workspace_id: str, prompt: Prompt | None = None, window: int = 4
) -> str:
    """Store a published agent the way the Agent and Prompt contexts do."""
    prompt = prompt or await add_prompt(session, workspace_id)
    agent = AgentFactory.create(
        WorkspaceId(workspace_id),
        f"Agent {uuid.uuid4()}",
        llm_config=AgentLLMConfig(model="gemini-x", temperature=0.4, max_tokens=321),
    )
    agent.update_memory_config(AgentMemoryConfig(short_term_window_size=window))
    agent.set_playbook_id(PlaybookId())
    agent.set_prompt_id(prompt.id)
    assert agent.publish().is_success
    await SqlAlchemyAgentRepository(session).save(agent)
    await session.commit()
    return agent.id.value


async def set_status(session: AsyncSession, agent_id: str, status: str) -> None:
    await session.execute(
        update(AgentModel).where(AgentModel.id == agent_id).values(status=status)
    )
    await session.commit()


def start(client, tenant, agent_id: str) -> dict:
    response = client.post(
        BASE,
        json={
            "workspace_id": tenant.workspace_id,
            "agent_id": agent_id,
            "channel": "VOICE",
            "participant_name": "Ravi",
        },
        headers=tenant.headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_turns_through_real_storage(run, make_client, make_tenant):
    tenant = make_tenant()
    client = make_client("conversation")

    async def scenario(runtime: Runtime, session: AsyncSession) -> None:
        agent_id = await add_agent(session, tenant.workspace_id)
        conversation = await asyncio.to_thread(start, client, tenant, agent_id)
        ids = {
            "workspace_id": tenant.workspace_id,
            "agent_id": agent_id,
            "conversation_id": conversation["id"],
        }
        context = SqlConversationContextAdapter(session)
        await context.append_message(conversation["id"], "CUSTOMER", "hello")

        service = runtime.agent_runtime_service(session)
        result = await service.execute_turn(**ids, message_text="hello")
        assert result.is_success, result.error
        assert result.value.content == "Hello! How can I assist you today?"

        streamed = [d async for d in service.execute_turn_stream(**ids, message_text="price?")]
        assert "".join(streamed) == (
            "Our pricing is transparent and scalable for your workspace needs."
        )

        page = await asyncio.to_thread(
            client.get, f"{BASE}/{conversation['id']}/messages", headers=tenant.headers
        )
        speakers = {p["id"]: p["role"] for p in conversation["participants"]}
        # The streamed reply is left for the caller to store.
        assert [(speakers[m["participant_id"]], m["content"]) for m in page.json()] == [
            ("CUSTOMER", "hello"),
            ("AGENT", "Hello! How can I assist you today?"),
        ]

    run(scenario)


def test_history_is_the_latest_messages_in_order(run, make_client, make_tenant):
    tenant = make_tenant()
    client = make_client("conversation")

    async def scenario(runtime: Runtime, session: AsyncSession) -> None:
        agent_id = await add_agent(session, tenant.workspace_id)
        conversation = await asyncio.to_thread(start, client, tenant, agent_id)
        other = await asyncio.to_thread(start, client, tenant, agent_id)
        context = SqlConversationContextAdapter(session)
        for index in range(6):
            role = "AGENT" if index % 2 else "CUSTOMER"
            await context.append_message(conversation["id"], role, f"m{index}")
        await context.append_message(other["id"], "CUSTOMER", "someone else")

        latest = await context.get_conversation_history(conversation["id"], limit=3)
        assert [(t.role, t.content) for t in latest] == [
            ("AGENT", "m3"),
            ("CUSTOMER", "m4"),
            ("AGENT", "m5"),
        ]
        assert len(await context.get_conversation_history(conversation["id"])) == 6
        assert await context.get_conversation_history("missing") == []

        with pytest.raises(ConversationContextError) as failure:
            await context.append_message("missing", "AGENT", "hi")
        assert failure.value.code == "NOT_FOUND"

    run(scenario)


def test_agent_settings_reach_the_runtime(run, make_tenant):
    tenant, stranger = make_tenant(), make_tenant()

    async def scenario(runtime: Runtime, session: AsyncSession) -> None:
        reader = SqlAgentConfigReaderAdapter(session)
        agent_id = await add_agent(session, tenant.workspace_id)
        config = await reader.get_agent_config(tenant.workspace_id, agent_id)
        assert config.is_active
        assert (config.model_name, config.temperature, config.max_output_tokens) == (
            "gemini-x",
            0.4,
            321,
        )
        assert config.history_window == 4
        assert await reader.get_agent_config(stranger.workspace_id, agent_id) is None

        chatty = await add_agent(session, tenant.workspace_id, window=1_000_000)
        config = await reader.get_agent_config(tenant.workspace_id, chatty)
        assert config.history_window == MAX_HISTORY_WINDOW

    run(scenario)


@pytest.mark.parametrize("status", ["DRAFT", "TESTING", "PAUSED", "ARCHIVED"])
def test_only_published_agents_answer(run, make_tenant, status):
    tenant = make_tenant()

    async def scenario(runtime: Runtime, session: AsyncSession) -> None:
        agent_id = await add_agent(session, tenant.workspace_id)
        await set_status(session, agent_id, status)
        turn = {
            "workspace_id": tenant.workspace_id,
            "agent_id": agent_id,
            "conversation_id": "any",
            "message_text": "hi",
        }
        service = runtime.agent_runtime_service(session)
        assert (await service.execute_turn(**turn)).error.code == "AGENT_NOT_FOUND"
        await set_status(session, agent_id, "PUBLISHED")
        streamed = [d async for d in service.execute_turn_stream(**turn)]
        assert streamed

    run(scenario)


def test_only_the_published_version_of_the_prompt_is_used(run, make_tenant):
    tenant, stranger = make_tenant(), make_tenant()

    async def scenario(runtime: Runtime, session: AsyncSession) -> None:
        workspace_id = tenant.workspace_id
        reader = SqlPublishedPromptReaderAdapter(session)
        prompts = SqlAlchemyPromptRepository(session)
        prompt = await add_prompt(session, workspace_id)
        agent_id = await add_agent(session, workspace_id, prompt)
        published = await reader.get_published_prompt(workspace_id, agent_id)
        assert published.compiled_template == "You are Asha, a support agent."
        assert published.version == prompt.version_info.version_number
        assert await reader.get_published_prompt(stranger.workspace_id, agent_id) is None

        # Recompiling must neither take the agent offline nor leak unpublished text into calls.
        prompt = await prompts.get_by_id(prompt.id)
        compile_prompt(prompt, "You are Asha, version two.")
        await prompts.save(prompt)
        await session.commit()
        assert await reader.get_published_prompt(workspace_id, agent_id) == published

        prompt = await prompts.get_by_id(prompt.id)
        prompt.publish()
        await prompts.save(prompt)
        await session.commit()
        latest = await reader.get_published_prompt(workspace_id, agent_id)
        assert latest.compiled_template == "You are Asha, version two."

        for unusable in (
            await add_prompt(session, workspace_id, publish=False),
            await add_prompt(session, stranger.workspace_id),
        ):
            agent_id = await add_agent(session, workspace_id, unusable)
            assert await reader.get_published_prompt(workspace_id, agent_id) is None

    run(scenario)
