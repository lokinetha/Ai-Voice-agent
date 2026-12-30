"""API tests for prompts, compiled from real playbooks on real PostgreSQL."""

from __future__ import annotations

import asyncio
import uuid

import asyncpg
import pytest

from tests.api.test_playbook_api import code, create

PROMPTS = "/api/v1/prompts"


@pytest.fixture
def client(make_client):
    return make_client("playbook", "prompt")


@pytest.fixture
def tenant(make_tenant):
    return make_tenant()


def published_playbook(client, tenant, **fields) -> str:
    playbook_id = create(client, tenant, **fields).json()["id"]
    response = client.post(f"/api/v1/playbooks/{playbook_id}/publish", headers=tenant.headers)
    assert response.status_code == 200, response.text
    return playbook_id


def create_prompt(client, tenant, name="Sales prompt"):
    body = {"workspace_id": tenant.workspace_id, "name": name, "description": "d"}
    return client.post(PROMPTS, json=body, headers=tenant.headers)


def compile_prompt(client, tenant, prompt_id, playbook_id, **fields):
    return client.post(
        f"{PROMPTS}/{prompt_id}/compile",
        json={"playbook_id": playbook_id, **fields},
        headers=tenant.headers,
    )


def test_life_of_a_prompt(client, tenant):
    playbook_id = published_playbook(client, tenant)
    created = create_prompt(client, tenant)
    assert created.status_code == 201, created.text
    prompt_id = created.json()["id"]
    url = f"{PROMPTS}/{prompt_id}"

    compiled = compile_prompt(client, tenant, prompt_id, playbook_id)
    assert compiled.status_code == 200, compiled.text
    assert compiled.json()["status"] == "COMPILED"
    assert client.get(url, headers=tenant.headers).json() == compiled.json()
    assert len(compiled.json()["sections"]) == 7

    published = client.post(f"{url}/publish", json={"label": "v1"}, headers=tenant.headers)
    assert published.status_code == 200, published.text
    first = published.json()
    number = first["version_info"]["version_number"]

    renamed = client.put(url, json={"name": "Renamed"}, headers=tenant.headers)
    assert renamed.status_code == 200
    assert (renamed.json()["name"], renamed.json()["status"]) == ("Renamed", "PUBLISHED")

    client.put(
        f"/api/v1/playbooks/{playbook_id}",
        json={"name": "Sales", "goals": [{"name": "Brand new goal"}]},
        headers=tenant.headers,
    )
    client.post(f"/api/v1/playbooks/{playbook_id}/publish", headers=tenant.headers)
    recompiled = compile_prompt(client, tenant, prompt_id, playbook_id).json()
    assert "Brand new goal" in recompiled["compiled_prompt_text"]
    second = client.post(f"{url}/versions", headers=tenant.headers)
    assert second.status_code == 201, second.text
    assert client.get(f"{url}/versions/{number}", headers=tenant.headers).json() == first
    assert (
        client.get(f"{url}/versions/{number + 1}", headers=tenant.headers).json() == second.json()
    )

    listed = client.get(
        PROMPTS, params={"workspace_id": tenant.workspace_id}, headers=tenant.headers
    )
    assert [p["id"] for p in listed.json()] == [prompt_id]

    archived = client.post(f"{url}/archive", headers=tenant.headers)
    assert archived.json()["status"] == "ARCHIVED"
    assert code(compile_prompt(client, tenant, prompt_id, playbook_id)) == "INVALID_STATE"


def test_compiled_text_carries_the_whole_playbook_and_speaking_rules(client, tenant):
    playbook_id = published_playbook(client, tenant)
    prompt_id = create_prompt(client, tenant).json()["id"]
    text = compile_prompt(client, tenant, prompt_id, playbook_id).json()["compiled_prompt_text"]
    for expected in (
        "Identity: Asha",
        "Industry: Insurance",
        "Qualify - Budget?",
        "Goal: Get the name",
        "Continue with Discovery when customer replied",
        "IF unsure THEN say so",
        '"Too expensive"',
        'Say: "I understand."',
        "Assistant: Hello!",
        "1 to 3 short sentences",
        "Never use markdown, lists, headings, emoji",
        "in the language the customer is speaking",
    ):
        assert expected in text


def test_compiles_only_published_content(client, tenant):
    prompt_id = create_prompt(client, tenant).json()["id"]
    draft = create(client, tenant).json()["id"]
    assert compile_prompt(client, tenant, prompt_id, draft).status_code == 404

    playbook_id = published_playbook(client, tenant)
    client.put(
        f"/api/v1/playbooks/{playbook_id}",
        json={"name": "Unpublished edit"},
        headers=tenant.headers,
    )
    text = compile_prompt(client, tenant, prompt_id, playbook_id).json()["compiled_prompt_text"]
    assert "Unpublished edit" not in text

    client.post(f"/api/v1/playbooks/{playbook_id}/publish", headers=tenant.headers)
    old = compile_prompt(client, tenant, prompt_id, playbook_id, playbook_version=2).json()
    new = compile_prompt(client, tenant, prompt_id, playbook_id).json()
    assert "Unpublished edit" not in old["compiled_prompt_text"]
    assert "Unpublished edit" in new["compiled_prompt_text"]
    assert old["compilation_metadata"]["source_playbook_version"] == 2
    assert (
        compile_prompt(client, tenant, prompt_id, playbook_id, playbook_version=9).status_code
        == 404
    )


def test_uncompiled_prompt_cannot_be_published(client, tenant):
    prompt_id = create_prompt(client, tenant).json()["id"]
    response = client.post(f"{PROMPTS}/{prompt_id}/publish", headers=tenant.headers)
    assert response.status_code == 422


def test_bad_names_are_refused(client, tenant):
    assert create_prompt(client, tenant, name=" ").status_code == 400
    assert create_prompt(client, tenant, name="x" * 256).status_code == 422
    prompt_id = create_prompt(client, tenant).json()["id"]
    response = client.put(f"{PROMPTS}/{prompt_id}", json={"name": " "}, headers=tenant.headers)
    assert response.status_code == 400


def test_other_tenants_and_anonymous_callers_are_refused(client, tenant, make_tenant):
    stranger = make_tenant()
    playbook_id = published_playbook(client, tenant)
    prompt_id = create_prompt(client, tenant).json()["id"]
    url = f"{PROMPTS}/{prompt_id}"
    compile_prompt(client, tenant, prompt_id, playbook_id)
    client.post(f"{url}/publish", headers=tenant.headers)
    requests = [
        ("GET", url, None),
        ("PUT", url, {"name": "Stolen"}),
        ("POST", f"{url}/compile", {"playbook_id": playbook_id}),
        ("POST", f"{url}/publish", {}),
        ("POST", f"{url}/versions", {}),
        ("GET", f"{url}/versions/2", None),
        ("POST", f"{url}/archive", {}),
        ("GET", f"{PROMPTS}?workspace_id={tenant.workspace_id}", None),
        ("POST", PROMPTS, {"workspace_id": tenant.workspace_id, "name": "Planted"}),
    ]
    for method, path, body in requests:
        assert client.request(method, path, json=body).status_code == 401, (method, path)
        response = client.request(method, path, json=body, headers=stranger.headers)
        assert response.status_code == 404, (method, path)

    # Someone else's playbook cannot be read through an own prompt either.
    own = create_prompt(client, stranger).json()["id"]
    assert compile_prompt(client, stranger, own, playbook_id).status_code == 404


def test_playbook_must_be_in_the_same_workspace(client, tenant, database_url):
    other_workspace = str(uuid.uuid4())

    async def add_workspace() -> None:
        connection = await asyncpg.connect(database_url.replace("+asyncpg", ""))
        try:
            await connection.execute(
                "INSERT INTO workspaces (id, org_id, name, status, created_at)"
                " SELECT $1, org_id, 'Other', 'active', now() FROM workspaces WHERE id = $2",
                other_workspace, tenant.workspace_id,
            )
        finally:
            await connection.close()

    asyncio.run(add_workspace())
    foreign = published_playbook(client, tenant, workspace_id=other_workspace)
    prompt_id = create_prompt(client, tenant).json()["id"]
    assert compile_prompt(client, tenant, prompt_id, foreign).status_code == 404


def test_prompt_of_a_published_agent_cannot_be_archived(make_client, tenant):
    client = make_client("playbook", "prompt", "agent")
    playbook_id = published_playbook(client, tenant)
    prompt_id = create_prompt(client, tenant).json()["id"]
    compile_prompt(client, tenant, prompt_id, playbook_id)
    url = f"{PROMPTS}/{prompt_id}"
    client.post(f"{url}/publish", headers=tenant.headers)

    body = {"workspace_id": tenant.workspace_id, "name": "Reception"}
    agent_id = client.post("/api/v1/agents", json=body, headers=tenant.headers).json()["id"]
    agent = f"/api/v1/agents/{agent_id}"
    ids = {"playbook_id": playbook_id, "prompt_id": prompt_id}
    assert client.patch(agent, json=ids, headers=tenant.headers).status_code == 200
    assert client.post(f"{agent}/publish", headers=tenant.headers).status_code == 200

    refused = client.post(f"{url}/archive", headers=tenant.headers)
    assert (refused.status_code, code(refused)) == (409, "CONFLICT")
    assert "'Reception'" in refused.json()["detail"]["message"]
    assert client.get(url, headers=tenant.headers).json()["status"] == "PUBLISHED"

    assert client.post(f"{agent}/archive", headers=tenant.headers).status_code == 200
    archived = client.post(f"{url}/archive", headers=tenant.headers)
    assert archived.json()["status"] == "ARCHIVED"
