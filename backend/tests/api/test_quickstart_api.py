"""API tests for building a ready-to-talk agent in one step, on real PostgreSQL."""

from __future__ import annotations

import asyncio

import asyncpg
import pytest
from app.database import Database
from app.services.agent_assembly import AgentAssemblyService
from app.services.agent_blueprint import (
    AgentBlueprint,
    BlueprintExample,
    BlueprintGoal,
    BlueprintObjection,
    BlueprintRule,
    BlueprintStage,
)

from tests.api.test_playbook_api import code

QUICKSTART = "/api/v1/agents/quickstart"


@pytest.fixture
def client(make_client):
    return make_client("agent", "playbook", "prompt", "quickstart")


@pytest.fixture
def tenant(make_tenant):
    return make_tenant()


@pytest.fixture
def fetch(database_url):
    """Run one SQL statement directly and return its rows."""

    def runner(sql: str, *args) -> list[asyncpg.Record]:
        async def main() -> list[asyncpg.Record]:
            connection = await asyncpg.connect(database_url.replace("+asyncpg", ""))
            try:
                return await connection.fetch(sql, *args)
            finally:
                await connection.close()

        return asyncio.run(main())

    return runner


@pytest.fixture
def assemble(client, database_url):
    """Call the service directly, the way agent cloning does."""

    def runner(tenant, name: str, blueprint: AgentBlueprint, **options):
        async def main():
            database = Database(database_url, pooled=False)
            try:
                async with database.session() as session:
                    service = AgentAssemblyService(session, client.app.state.runtime)
                    return await service.assemble(tenant.workspace_id, name, blueprint, **options)
            finally:
                await database.dispose()

        return asyncio.run(main())

    return runner


def quickstart(client, tenant, name="Support Line", **fields):
    body = {"workspace_id": tenant.workspace_id, "name": name, **fields}
    return client.post(QUICKSTART, json=body, headers=tenant.headers)


def get(client, tenant, path):
    response = client.get(f"/api/v1/{path}", headers=tenant.headers)
    assert response.status_code == 200, response.text
    return response.json()


def count_rows(fetch, tenant) -> dict[str, int]:
    return {
        table: fetch(
            f"SELECT count(*) FROM {table} WHERE workspace_id = $1", tenant.workspace_id
        )[0][0]
        for table in ("agents", "playbooks", "prompts")
    }


def test_instructions_become_a_published_agent(client, tenant):
    response = quickstart(
        client, tenant, language="te-IN", instructions="We sell mangoes. Delivery takes 2 days."
    )
    assert response.status_code == 201, response.text
    agent = response.json()
    assert (agent["status"], agent["type"]) == ("PUBLISHED", "SUPPORT")
    assert agent["voice_config"]["language"] == "te-IN"
    assert get(client, tenant, f"agents/{agent['id']}") == agent

    playbook = get(client, tenant, f"playbooks/{agent['playbook_id']}")
    prompt = get(client, tenant, f"prompts/{agent['prompt_id']}")
    assert (playbook["status"], prompt["status"]) == ("PUBLISHED", "PUBLISHED")
    assert playbook["rules"][0]["action"] == "We sell mangoes. Delivery takes 2 days."
    assert playbook["rules"][0]["is_strict"]
    assert "We sell mangoes." in prompt["compiled_prompt_text"]
    assert "1 to 3 short sentences" in prompt["compiled_prompt_text"]


def test_works_without_instructions_and_with_a_blueprint(client, tenant):
    assert quickstart(client, tenant).status_code == 201
    response = quickstart(
        client,
        tenant,
        name="Booking",
        instructions="Closed on Sundays.",
        blueprint={"persona_name": "Ravi", "goals": [{"name": "Book a visit"}]},
    )
    assert response.status_code == 201, response.text
    playbook = get(client, tenant, f"playbooks/{response.json()['playbook_id']}")
    assert playbook["persona"]["name"] == "Ravi"
    assert [g["name"] for g in playbook["goals"]] == ["Book a visit"]
    assert [r["action"] for r in playbook["rules"]] == ["Closed on Sundays."]


def test_failure_leaves_nothing_behind(client, tenant, fetch):
    assert quickstart(client, tenant).status_code == 201
    before = count_rows(fetch, tenant)
    for fields, status in (
        ({}, 409),  # the name is taken
        ({"name": "  "}, 400),
        ({"name": "x" * 256}, 422),
        ({"name": "New", "language": "fr-FR"}, 422),
        ({"name": "New", "blueprint": {"tone": "SHOUTING"}}, 422),
        ({"name": "New", "instructions": "x" * 20_001}, 422),
    ):
        response = quickstart(client, tenant, **fields)
        assert response.status_code == status, response.text
    fetch(
        "UPDATE organizations SET plan_max_agents = 1 WHERE tenant_id = $1", tenant.tenant_id
    )
    response = quickstart(client, tenant, name="Over the limit")
    assert (response.status_code, code(response)) == (403, "PLAN_LIMIT_EXCEEDED")
    assert count_rows(fetch, tenant) == before


def test_access_is_checked(client, tenant, make_tenant):
    body = {"workspace_id": tenant.workspace_id, "name": "Planted"}
    assert client.post(QUICKSTART, json=body).status_code == 401
    assert client.post(QUICKSTART, json=body, headers=make_tenant().headers).status_code == 404
    analyst = make_tenant(role="ANALYST", tenant=tenant)
    assert client.post(QUICKSTART, json=body, headers=analyst.headers).status_code == 403


def test_messy_generated_blueprint_is_tolerated(client, tenant, assemble):
    long = "very long " * 200
    blueprint = AgentBlueprint(
        persona_name=" ",
        persona_role="",
        persona_description="Kind\x00 \ud800person",
        industry=long,
        goals=[
            BlueprintGoal(name=long),
            BlueprintGoal(name="", description="Only a description"),
            BlueprintGoal(name=" ", description=" "),
            BlueprintGoal(name="Twice"),
            BlueprintGoal(name="Twice"),
            BlueprintGoal(name="Twice", description="but different"),
        ],
        stages=[
            BlueprintStage(name="Greeting"),
            BlueprintStage(name="Greeting"),
            BlueprintStage(name=""),
            BlueprintStage(name="Closing"),
        ],
        rules=[
            BlueprintRule(name="", action="Always confirm the address"),
            BlueprintRule(name="Name only", action=" "),
            BlueprintRule(name=long, action=long),
            BlueprintRule(name="", action=""),
        ],
        objections=[
            BlueprintObjection(
                trigger_phrase="Too costly",
                category=long,
                response_strategy="",
                recommended_response="It lasts for years.",
            ),
            BlueprintObjection(trigger_phrase="", response_strategy="x"),
            BlueprintObjection(trigger_phrase="Not now", response_strategy=""),
        ],
        examples=[
            BlueprintExample(scenario="", user_input="Hi", ideal_response="Hello!"),
            BlueprintExample(scenario="Incomplete", user_input="", ideal_response="?"),
        ],
    )
    result = assemble(tenant, long, blueprint, agent_type="SALES")
    assert result.is_success
    agent = get(client, tenant, f"agents/{result.value.id}")
    assert agent["status"] == "PUBLISHED"
    assert len(agent["name"]) <= 255

    playbook = get(client, tenant, f"playbooks/{agent['playbook_id']}")
    assert playbook["persona"]["name"] == "Asha"
    assert playbook["persona"]["description"] == "Kind person"
    assert [g["name"][:20] for g in playbook["goals"]] == [
        "very long very long ", "Only a description", "Twice", "Twice",
    ]
    assert [(s["order"], s["name"]) for s in playbook["stages"]] == [
        (1, "Greeting"), (2, "Closing"),
    ]
    assert [r["action"][:26] for r in playbook["rules"]] == [
        "Always confirm the address", "Name only", ("very long " * 3)[:26],
    ]
    assert [o["response_strategy"] for o in playbook["objections"]] == ["It lasts for years."]
    assert len(playbook["objections"][0]["objection_category"]) <= 100
    assert [e["ideal_response"] for e in playbook["examples"]] == ["Hello!"]


def test_empty_blueprint_is_enough(client, tenant, assemble):
    result = assemble(tenant, "Minimal", AgentBlueprint())
    assert result.is_success
    assert get(client, tenant, f"agents/{result.value.id}")["status"] == "PUBLISHED"


def test_a_late_crash_leaves_nothing_behind(client, tenant, assemble, fetch, monkeypatch):
    from agent.application.commands.publish_agent import PublishAgentHandler

    async def crash(self, command):
        raise RuntimeError("database went away")

    monkeypatch.setattr(PublishAgentHandler, "handle", crash)
    with pytest.raises(RuntimeError):
        assemble(tenant, "Half built", AgentBlueprint())
    assert set(count_rows(fetch, tenant).values()) == {0}


def test_failure_keeps_the_callers_transaction(client, tenant, database_url):
    """Cloning records its own progress in the session it hands to the service."""

    async def main() -> str:
        from sqlalchemy import text

        database = Database(database_url, pooled=False)
        try:
            async with database.session() as session:
                await session.execute(
                    text("UPDATE workspaces SET name = 'Renamed' WHERE id = :id"),
                    {"id": tenant.workspace_id},
                )
                service = AgentAssemblyService(session, client.app.state.runtime)
                result = await service.assemble(
                    tenant.workspace_id, "Bot", AgentBlueprint(), language="fr-FR"
                )
                assert result.error.code == "UNSUPPORTED_LANGUAGE"
                await session.commit()
            async with database.session() as session:
                return await session.scalar(
                    text("SELECT name FROM workspaces WHERE id = :id"),
                    {"id": tenant.workspace_id},
                )
        finally:
            await database.dispose()

    assert asyncio.run(main()) == "Renamed"
