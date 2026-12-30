"""
Persistence tests for agents against a real PostgreSQL database.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable

import pytest
from agent.application.mappers.agent_mapper import AgentMapper
from agent.domain.entities.agent_policy import AgentPolicy
from agent.domain.entities.agent_tool import AgentTool
from agent.domain.factories.agent_factory import AgentFactory
from agent.domain.value_objects.agent_llm_config import AgentLLMConfig
from agent.domain.value_objects.agent_memory_config import AgentMemoryConfig
from agent.domain.value_objects.agent_runtime_config import AgentRuntimeConfig
from agent.domain.value_objects.agent_voice_config import AgentVoiceConfig
from agent.infrastructure.adapters.sql_agent_quota_adapter import SqlAgentQuotaAdapter
from agent.infrastructure.persistence.sqlalchemy_agent_repository import (
    SqlAlchemyAgentRepository,
)
from app.database import Database
from shared.kernel.value_objects import EntityId, Language, PlaybookId, PromptId, WorkspaceId
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError


@pytest.fixture
def run(database_url: str) -> Callable[[Callable[[Database], Awaitable[None]]], None]:
    """Run an async scenario with its own engine."""

    def runner(scenario: Callable[[Database], Awaitable[None]]) -> None:
        async def main() -> None:
            database = Database(database_url, pooled=False)
            try:
                await scenario(database)
            finally:
                await database.dispose()

        asyncio.run(main())

    return runner


def tool(name: str) -> AgentTool:
    return AgentTool(
        id=EntityId(), name=name, tool_type="http", schema={"type": "object"}, config={"url": name}
    )


def policy(rule: str) -> AgentPolicy:
    return AgentPolicy(id=EntityId(), policy_type="COMPLIANCE", rule=rule, priority=3)


async def save(database: Database, agent) -> None:
    async with database.session() as session:
        await SqlAlchemyAgentRepository(session).save(agent)
        await session.commit()


async def load(database: Database, agent_id):
    async with database.session() as session:
        return await SqlAlchemyAgentRepository(session).get_by_id(agent_id)


def test_every_part_survives_insert_and_update(run):
    async def scenario(database: Database) -> None:
        agent = AgentFactory.create(workspace_id=WorkspaceId(), name="Whole")
        first, second, third = tool("first"), tool("second"), tool("third")
        agent.add_tool(first)
        agent.add_tool(second)
        agent.add_policy(policy("Never promise refunds"))
        await save(database, agent)
        stored = await load(database, agent.id)
        assert AgentMapper.to_dto(stored) == AgentMapper.to_dto(agent)

        stored.update_name("Whole 2")
        stored.set_playbook_id(PlaybookId())
        stored.set_prompt_id(PromptId())
        stored.update_voice_config(
            AgentVoiceConfig("piper", "te-voice", 1.2, 0.9, Language("te-IN"))
        )
        stored.update_llm_config(AgentLLMConfig("gemini", "gemini-x", 0.1, 123, 4567))
        stored.update_runtime_config(AgentRuntimeConfig(3, 77, 555, False))
        stored.update_memory_config(AgentMemoryConfig(4, False, "none"))
        stored.remove_tool(first.id)
        stored.add_tool(third)
        stored.add_policy(policy("Stay polite"))
        await save(database, stored)

        final = AgentMapper.to_dto(await load(database, agent.id))
        assert final == AgentMapper.to_dto(stored)
        assert [t.name for t in final.tools] == ["second", "third"]
        # The factory gives every agent a hand-over policy first.
        assert [p.rule for p in final.policies][1:] == ["Never promise refunds", "Stay polite"]
        assert final.runtime_config.session_timeout_seconds == 77
        assert final.memory_config.short_term_window_size == 4

        async with database.session() as session:
            orphans = await session.scalar(
                text("SELECT count(*) FROM agent_tools WHERE agent_id = :id"),
                {"id": str(agent.id.value)},
            )
        assert orphans == 2

    run(scenario)


def test_a_concurrent_change_is_not_overwritten(run):
    async def scenario(database: Database) -> None:
        agent = AgentFactory.create(workspace_id=WorkspaceId(), name="Shared")
        await save(database, agent)

        async with database.session() as mine, database.session() as theirs:
            my_repo, their_repo = SqlAlchemyAgentRepository(mine), SqlAlchemyAgentRepository(theirs)
            my_copy = await my_repo.get_by_id(agent.id)
            their_copy = await their_repo.get_by_id(agent.id)
            their_copy.update_name("Theirs")
            await their_repo.save(their_copy)
            await theirs.commit()

            my_copy.update_name("Mine")
            with pytest.raises(StaleDataError):
                await my_repo.save(my_copy)

        assert (await load(database, agent.id)).name == "Theirs"

    run(scenario)


def test_active_names_are_unique_and_archiving_frees_the_name(run):
    async def scenario(database: Database) -> None:
        workspace = WorkspaceId()
        old = AgentFactory.create(workspace_id=workspace, name="Front desk")
        await save(database, old)
        with pytest.raises(IntegrityError):
            await save(database, AgentFactory.create(workspace_id=workspace, name="Front desk"))

        old = await load(database, old.id)
        old.archive()
        await save(database, old)
        new = AgentFactory.create(workspace_id=workspace, name="Front desk")
        await save(database, new)

        async with database.session() as session:
            found = await SqlAlchemyAgentRepository(session).get_by_workspace_and_name(
                workspace, " Front desk "
            )
            everything = await SqlAlchemyAgentRepository(session).find_by_workspace(workspace)
        assert found.id == new.id
        assert [a.id for a in everything] == [old.id, new.id]

    run(scenario)


def test_quota_holds_under_concurrency(run):
    async def scenario(database: Database) -> None:
        workspace = WorkspaceId()
        org_id = str(uuid.uuid4())
        async with database.session() as session:
            await session.execute(
                text(
                    "INSERT INTO organizations (id, tenant_id, name, plan_tier, plan_max_agents,"
                    " plan_max_minutes_per_month, plan_max_kb_documents, plan_max_workspaces,"
                    " plan_price_cents, plan_currency, billing_email, default_language, region,"
                    " compliance_mode, retention_days, created_at)"
                    " VALUES (:org, :tenant, 'Org', 'FREE', 2, 1, 1, 1, 0, 'USD', 'a@example.com',"
                    " 'en-US', 'x', false, 1, now())"
                ),
                {"org": org_id, "tenant": str(uuid.uuid4())},
            )
            await session.execute(
                text(
                    "INSERT INTO workspaces (id, org_id, name, status, created_at)"
                    " VALUES (:id, :org, 'W', 'active', now())"
                ),
                {"id": str(workspace.value), "org": org_id},
            )
            await session.commit()

        async def create(index: int) -> bool:
            async with database.session() as session:
                if (await SqlAgentQuotaAdapter(session).reserve(workspace)).is_failure:
                    return False
                await asyncio.sleep(0.02)
                await SqlAlchemyAgentRepository(session).save(
                    AgentFactory.create(workspace_id=workspace, name=f"Agent {index}")
                )
                await session.commit()
                return True

        created = await asyncio.gather(*(create(i) for i in range(6)))
        assert created.count(True) == 2

    run(scenario)
