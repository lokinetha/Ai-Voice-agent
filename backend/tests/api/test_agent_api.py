"""API tests for agents on real PostgreSQL."""

from __future__ import annotations

import asyncio
import uuid

import asyncpg
import pytest

from tests.api.test_playbook_api import code
from tests.api.test_prompt_api import compile_prompt, create_prompt, published_playbook

AGENTS = "/api/v1/agents"


@pytest.fixture
def client(make_client):
    return make_client("agent", "playbook", "prompt")


@pytest.fixture
def tenant(make_tenant):
    return make_tenant()


@pytest.fixture
def execute(database_url):
    """Run one SQL statement directly."""

    def runner(sql: str, *args) -> None:
        async def main() -> None:
            connection = await asyncpg.connect(database_url.replace("+asyncpg", ""))
            try:
                await connection.execute(sql, *args)
            finally:
                await connection.close()

        asyncio.run(main())

    return runner


def create_agent(client, tenant, name="Front desk", **fields):
    body = {"workspace_id": tenant.workspace_id, "name": name, **fields}
    return client.post(AGENTS, json=body, headers=tenant.headers)


def published_prompt(client, tenant, playbook_id) -> str:
    prompt_id = create_prompt(client, tenant).json()["id"]
    compile_prompt(client, tenant, prompt_id, playbook_id)
    response = client.post(f"/api/v1/prompts/{prompt_id}/publish", headers=tenant.headers)
    assert response.status_code == 200, response.text
    return prompt_id


def limit_agents(execute, tenant, limit: int) -> None:
    execute(
        "UPDATE organizations SET plan_max_agents = $1 WHERE tenant_id = $2",
        limit, tenant.tenant_id,
    )


def test_create_get_list_and_defaults(client, tenant):
    created = create_agent(client, tenant)
    assert created.status_code == 201, created.text
    agent = created.json()
    assert agent["status"] == "DRAFT"
    assert agent["voice_config"]["tts_provider"] == "piper"
    assert agent["llm_config"]["provider"] == "gemini"
    assert agent["llm_config"]["model"].startswith("gemini-")
    assert agent["llm_config"]["max_tokens"] <= 500

    telugu = create_agent(client, tenant, name="Telugu", language="te-IN", agent_type="SUPPORT")
    assert telugu.json()["voice_config"]["language"] == "te-IN"
    assert telugu.json()["type"] == "SUPPORT"

    assert client.get(f"{AGENTS}/{agent['id']}", headers=tenant.headers).json() == agent
    listed = client.get(f"{AGENTS}/workspace/{tenant.workspace_id}", headers=tenant.headers)
    assert [a["id"] for a in listed.json()] == [agent["id"], telugu.json()["id"]]


def test_life_of_an_agent(client, tenant):
    agent_id = create_agent(client, tenant).json()["id"]
    url = f"{AGENTS}/{agent_id}"
    unfinished = client.post(f"{url}/publish", headers=tenant.headers)
    assert (unfinished.status_code, code(unfinished)) == (412, "PRECONDITION_FAILED")

    playbook_id = published_playbook(client, tenant)
    prompt_id = published_prompt(client, tenant, playbook_id)
    updated = client.patch(
        url,
        json={
            "name": "Reception",
            "playbook_id": playbook_id,
            "prompt_id": prompt_id,
            "voice_id": "custom",
            "language": "te-IN",
            "llm_model": "gemini-2.5-pro",
            "temperature": 0.0,
        },
        headers=tenant.headers,
    )
    assert updated.status_code == 200, updated.text
    stored = client.get(url, headers=tenant.headers).json()
    assert stored == updated.json()
    assert (stored["name"], stored["playbook_id"], stored["prompt_id"]) == (
        "Reception", playbook_id, prompt_id,
    )
    assert stored["voice_config"]["voice_id"] == "custom"
    assert stored["voice_config"]["language"] == "te-IN"
    assert stored["llm_config"]["model"] == "gemini-2.5-pro"
    assert stored["llm_config"]["temperature"] == 0.0

    published = client.post(f"{url}/publish", headers=tenant.headers)
    assert published.status_code == 200, published.text
    assert client.get(url, headers=tenant.headers).json()["status"] == "PUBLISHED"

    clone = client.post(f"{url}/clone", json={"new_name": "Copy"}, headers=tenant.headers)
    assert clone.status_code == 201, clone.text
    copy = client.get(f"{AGENTS}/{clone.json()['id']}", headers=tenant.headers).json()
    assert copy == clone.json()
    assert (copy["name"], copy["status"]) == ("Copy", "DRAFT")
    for part in ("voice_config", "llm_config", "runtime_config", "memory_config"):
        assert copy[part] == stored[part]
    assert [p["rule"] for p in copy["policies"]] == [p["rule"] for p in stored["policies"]]
    assert {p["id"] for p in copy["policies"]}.isdisjoint(p["id"] for p in stored["policies"])

    archived = client.post(f"{url}/archive", headers=tenant.headers)
    assert archived.json()["status"] == "ARCHIVED"
    late = client.patch(url, json={"name": "Zombie"}, headers=tenant.headers)
    assert (late.status_code, code(late)) == (422, "INVALID_STATE")


def test_publishing_needs_published_references(client, tenant):
    playbook_id = published_playbook(client, tenant)
    draft_prompt = create_prompt(client, tenant).json()["id"]
    agent_id = create_agent(client, tenant).json()["id"]
    url = f"{AGENTS}/{agent_id}"
    ids = {"playbook_id": playbook_id, "prompt_id": draft_prompt}
    assert client.patch(url, json=ids, headers=tenant.headers).status_code == 200
    response = client.post(f"{url}/publish", headers=tenant.headers)
    assert (response.status_code, code(response)) == (412, "PRECONDITION_FAILED")

    prompt_id = published_prompt(client, tenant, playbook_id)
    client.patch(url, json={"prompt_id": prompt_id}, headers=tenant.headers)
    client.post(f"/api/v1/playbooks/{playbook_id}/archive", headers=tenant.headers)
    response = client.post(f"{url}/publish", headers=tenant.headers)
    assert (response.status_code, code(response)) == (412, "PRECONDITION_FAILED")


def test_a_live_agent_cannot_be_pointed_at_a_draft(client, tenant):
    playbook_id = published_playbook(client, tenant)
    prompt_id = published_prompt(client, tenant, playbook_id)
    agent_id = create_agent(client, tenant).json()["id"]
    url = f"{AGENTS}/{agent_id}"
    ids = {"playbook_id": playbook_id, "prompt_id": prompt_id}
    client.patch(url, json=ids, headers=tenant.headers)
    client.post(f"{url}/publish", headers=tenant.headers)

    draft = create_prompt(client, tenant, name="Draft").json()["id"]
    response = client.patch(url, json={"prompt_id": draft}, headers=tenant.headers)
    assert response.status_code == 412
    assert client.get(url, headers=tenant.headers).json()["prompt_id"] == prompt_id


def test_names_are_unique_per_workspace_until_archived(client, tenant):
    first = create_agent(client, tenant).json()["id"]
    assert create_agent(client, tenant).status_code == 409
    second = create_agent(client, tenant, name="Second").json()["id"]
    rename = client.patch(
        f"{AGENTS}/{second}", json={"name": "Front desk"}, headers=tenant.headers
    )
    clone = client.post(
        f"{AGENTS}/{second}/clone", json={"new_name": "Front desk"}, headers=tenant.headers
    )
    assert (rename.status_code, clone.status_code) == (409, 409)
    client.post(f"{AGENTS}/{first}/archive", headers=tenant.headers)
    assert create_agent(client, tenant).status_code == 201


def test_plan_limit_on_create_and_clone(client, tenant, execute):
    limit_agents(execute, tenant, 2)
    first = create_agent(client, tenant, name="1").json()["id"]
    assert create_agent(client, tenant, name="2").status_code == 201
    third = create_agent(client, tenant, name="3")
    clone = client.post(
        f"{AGENTS}/{first}/clone", json={"new_name": "4"}, headers=tenant.headers
    )
    for response in (third, clone):
        assert (response.status_code, code(response)) == (403, "PLAN_LIMIT_EXCEEDED")
    client.post(f"{AGENTS}/{first}/archive", headers=tenant.headers)
    assert create_agent(client, tenant, name="3").status_code == 201


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        ({"name": "  "}, 400),
        ({"name": "x" * 256}, 422),
        ({"agent_type": "PIRATE"}, 400),
        ({"language": "fr-FR"}, 422),
        ({"language": "not a language"}, 400),
    ],
)
def test_bad_creation_input_is_refused(client, tenant, fields, status):
    assert create_agent(client, tenant, **fields).status_code == status


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        ({"name": " "}, 400),
        ({"language": "zz"}, 422),
        ({"language": "???"}, 400),
        ({"tts_provider": "elevenlabs"}, 422),
        ({"llm_provider": "openai"}, 422),
        ({"llm_model": "gpt-4"}, 422),
        ({"temperature": 3}, 422),
        ({"playbook_id": ""}, 422),
        ({"playbook_id": str(uuid.uuid4())}, 404),
    ],
)
def test_bad_update_input_is_refused(client, tenant, fields, status):
    agent = create_agent(client, tenant).json()
    url = f"{AGENTS}/{agent['id']}"
    response = client.patch(url, json=fields, headers=tenant.headers)
    assert response.status_code == status, response.text
    assert client.get(url, headers=tenant.headers).json() == agent


def test_other_tenants_and_anonymous_callers_are_refused(client, tenant, make_tenant):
    stranger = make_tenant()
    agent_id = create_agent(client, tenant).json()["id"]
    url = f"{AGENTS}/{agent_id}"
    requests = [
        ("GET", url, None),
        ("PATCH", url, {"name": "Stolen"}),
        ("POST", f"{url}/publish", None),
        ("POST", f"{url}/archive", None),
        ("POST", f"{url}/clone", {"new_name": "Stolen"}),
        ("GET", f"{AGENTS}/workspace/{tenant.workspace_id}", None),
        ("POST", AGENTS, {"workspace_id": tenant.workspace_id, "name": "Planted"}),
    ]
    for method, path, body in requests:
        assert client.request(method, path, json=body).status_code == 401, (method, path)
        response = client.request(method, path, json=body, headers=stranger.headers)
        assert response.status_code == 404, (method, path)

    playbook_id = published_playbook(client, tenant)
    own = create_agent(client, stranger).json()["id"]
    response = client.patch(
        f"{AGENTS}/{own}", json={"playbook_id": playbook_id}, headers=stranger.headers
    )
    assert response.status_code == 404


def test_read_only_users_can_only_read(client, tenant, make_tenant):
    agent_id = create_agent(client, tenant).json()["id"]
    analyst = make_tenant(role="ANALYST", tenant=tenant)
    assert client.get(f"{AGENTS}/{agent_id}", headers=analyst.headers).status_code == 200
    assert client.post(f"{AGENTS}/{agent_id}/archive", headers=analyst.headers).status_code == 403
