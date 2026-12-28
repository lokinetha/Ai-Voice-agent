"""API tests for conversations against a real PostgreSQL database."""

from __future__ import annotations

import asyncio
import uuid
from concurrent.futures import ThreadPoolExecutor

import asyncpg
import pytest

BASE = "/api/v1/conversations"


@pytest.fixture
def client(make_client):
    return make_client("conversation")


@pytest.fixture
def make_agent(database_url):
    """Insert a bare agent row; the conversation context only needs it to exist."""

    def factory(tenant) -> str:
        agent_id = str(uuid.uuid4())

        async def insert() -> None:
            connection = await asyncpg.connect(database_url.replace("+asyncpg", ""))
            try:
                await connection.execute(
                    "INSERT INTO agents (id, workspace_id, name, type, status, version, created_at)"
                    " VALUES ($1, $2, $3, 'SUPPORT', 'PUBLISHED', 1, now())",
                    agent_id, tenant.workspace_id, f"Agent {agent_id}",
                )
            finally:
                await connection.close()

        asyncio.run(insert())
        return agent_id

    return factory


@pytest.fixture
def start(client, make_agent):
    def factory(tenant, agent_id: str | None = None, **overrides) -> dict:
        body = {
            "workspace_id": tenant.workspace_id,
            "agent_id": agent_id or make_agent(tenant),
            "channel": "WEBCHAT",
            "participant_name": "Ravi",
            "customer_external_id": "crm-7",
            "language": "te-IN",
        } | overrides
        response = client.post(BASE, json=body, headers=tenant.headers)
        assert response.status_code == 201, response.text
        return response.json()

    return factory


def participant(conversation: dict, role: str) -> str:
    return next(p["id"] for p in conversation["participants"] if p["role"] == role)


def say(client, tenant, conversation: dict, role: str, content: str, **extra):
    return client.post(
        f"{BASE}/{conversation['id']}/messages",
        json={"participant_id": participant(conversation, role), "role": role, "content": content}
        | extra,
        headers=tenant.headers,
    )


def test_full_lifecycle_round_trip(client, make_tenant, start):
    tenant = make_tenant()
    conversation = start(tenant)
    url = f"{BASE}/{conversation['id']}"
    assert conversation["status"] == "ACTIVE"
    assert {p["role"] for p in conversation["participants"]} == {"AGENT", "CUSTOMER"}

    first = say(client, tenant, conversation, "CUSTOMER", "హలో", metadata={"stt_ms": 120})
    assert first.status_code == 201
    assert [m["content"] for m in first.json()["messages"]] == ["హలో"]
    assert say(client, tenant, conversation, "AGENT", "నమస్కారం").json()["message_count"] == 2

    body = client.get(url, headers=tenant.headers).json()
    assert [(m["sequence_number"], m["participant_role"], m["content"]) for m in body["messages"]] == [
        (0, "CUSTOMER", "హలో"),
        (1, "AGENT", "నమస్కారం"),
    ]
    assert body["messages"][0]["metadata"] == {"stt_ms": 120}
    assert body["messages"][0]["participant_id"] == participant(conversation, "CUSTOMER")
    assert body["participants"] == conversation["participants"]
    assert body["metrics"]["customer_messages"] == body["metrics"]["agent_messages"] == 1

    paused = client.post(f"{url}/pause", json={"reason": "hold"}, headers=tenant.headers)
    assert paused.json()["status"] == "PAUSED"
    assert client.post(f"{url}/pause", headers=tenant.headers).status_code == 422
    assert client.post(f"{url}/resume", headers=tenant.headers).json()["status"] == "ACTIVE"

    summary = {
        "summary_text": "Asked about price",
        "key_topics": ["price"],
        "sentiment": "positive",
        "action_items": ["send brochure"],
    }
    assert client.post(f"{url}/summarize", json=summary, headers=tenant.headers).status_code == 422
    assert client.post(f"{url}/end", headers=tenant.headers).json()["status"] == "ENDED"
    assert client.post(f"{url}/end", headers=tenant.headers).status_code == 422
    assert say(client, tenant, conversation, "CUSTOMER", "late").status_code == 422
    assert client.post(f"{url}/summarize", json=summary, headers=tenant.headers).status_code == 200

    body = client.get(url, headers=tenant.headers).json()
    assert body["status"] == "ENDED"
    assert body["message_count"] == 2
    assert body["metrics"]["duration_seconds"] > 0
    assert body["summary"] == {
        "text": "Asked about price",
        "key_topics": ["price"],
        "sentiment": "positive",
        "action_items": ["send brochure"],
    }


def test_messages_are_paginated(client, make_tenant, start):
    tenant = make_tenant()
    conversation = start(tenant)
    for index in range(7):
        assert say(client, tenant, conversation, "CUSTOMER", f"m{index}").status_code == 201
    url = f"{BASE}/{conversation['id']}/messages"

    pages, after = [], None
    while True:
        params = {"limit": 3} | ({} if after is None else {"after_sequence": after})
        page = client.get(url, params=params, headers=tenant.headers).json()
        pages.append([m["content"] for m in page])
        if len(page) < 3:
            break
        after = page[-1]["sequence_number"]
    assert pages == [["m0", "m1", "m2"], ["m3", "m4", "m5"], ["m6"]]
    assert len(client.get(url, headers=tenant.headers).json()) == 7
    past_the_end = client.get(url, params={"after_sequence": 6}, headers=tenant.headers)
    assert (past_the_end.status_code, past_the_end.json()) == (200, [])
    empty = f"{BASE}/{start(tenant)['id']}/messages"
    assert client.get(empty, headers=tenant.headers).json() == []
    for bad in ({"limit": 0}, {"limit": 501}, {"after_sequence": 2**40}):
        assert client.get(url, params=bad, headers=tenant.headers).status_code == 422


def test_parallel_messages_are_all_kept(client, make_tenant, start):
    tenant = make_tenant()
    conversation = start(tenant)
    with ThreadPoolExecutor(8) as pool:
        responses = list(
            pool.map(lambda i: say(client, tenant, conversation, "CUSTOMER", f"m{i}"), range(24))
        )
    assert {r.status_code for r in responses} == {201}
    messages = client.get(
        f"{BASE}/{conversation['id']}/messages", headers=tenant.headers
    ).json()
    assert [m["sequence_number"] for m in messages] == list(range(24))
    assert {m["content"] for m in messages} == {f"m{i}" for i in range(24)}


def test_list_and_search(client, make_tenant, make_agent, start):
    tenant = make_tenant()
    agents = [make_agent(tenant), make_agent(tenant)]
    first = start(tenant, agents[0])
    second = start(tenant, agents[1], participant_name="Sita")
    start(make_tenant())
    client.post(f"{BASE}/{first['id']}/end", headers=tenant.headers)

    def listed(**params) -> list[str]:
        response = client.get(
            BASE, params={"workspace_id": tenant.workspace_id} | params, headers=tenant.headers
        )
        assert response.status_code == 200
        return [c["id"] for c in response.json()]

    assert listed() == [second["id"], first["id"]]
    assert listed(limit=1) == [second["id"]]
    assert listed(limit=1, offset=1) == [first["id"]]

    def search(**body):
        return client.post(f"{BASE}/search", json=body, headers=tenant.headers)

    def found(**body) -> list[str]:
        return [c["id"] for c in search(**body).json()]

    workspace = {"workspace_id": tenant.workspace_id}
    assert found(**workspace, status="ended") == [first["id"]]
    assert found(**workspace, status="ACTIVE") == [second["id"]]
    assert found(agent_id=agents[0]) == [first["id"]]
    assert found(agent_id=agents[0], status="ACTIVE") == []
    assert search(status="ACTIVE").status_code == 400
    assert search(**workspace).status_code == 400
    assert search(**workspace, status="nope").status_code == 400
    reader = make_tenant(role="READ_ONLY", tenant=tenant)
    assert client.post(
        f"{BASE}/search", json=workspace | {"status": "ACTIVE"}, headers=reader.headers
    ).status_code == 200


ROUTES = [
    ("GET", "", None),
    ("GET", "/messages", None),
    ("POST", "/messages", {"participant_id": "p", "role": "CUSTOMER", "content": "x"}),
    ("POST", "/pause", {}),
    ("POST", "/resume", None),
    ("POST", "/end", {}),
    ("POST", "/summarize", {"summary_text": "x"}),
]


@pytest.mark.parametrize(("method", "path", "body"), ROUTES)
def test_other_tenants_and_anonymous_callers_are_refused(
    client, make_tenant, start, method, path, body
):
    owner, stranger = make_tenant(), make_tenant()
    conversation = start(owner)
    say(client, owner, conversation, "CUSTOMER", "secret")
    url = f"{BASE}/{conversation['id']}{path}"
    refused = client.request(method, url, json=body, headers=stranger.headers)
    missing = client.request(
        method, f"{BASE}/{uuid.uuid4()}{path}", json=body, headers=owner.headers
    )
    assert refused.status_code == missing.status_code == 404
    assert "secret" not in refused.text
    assert client.request(method, url, json=body).status_code == 401
    if method == "POST":
        reader = make_tenant(role="READ_ONLY", tenant=owner)
        assert client.request(method, url, json=body, headers=reader.headers).status_code == 403
    unchanged = client.get(f"{BASE}/{conversation['id']}", headers=owner.headers).json()
    assert (unchanged["status"], unchanged["message_count"]) == ("ACTIVE", 1)


def test_starting_requires_own_workspace_and_its_agent(client, make_tenant, make_agent):
    owner, stranger = make_tenant(), make_tenant()
    own_agent, foreign_agent = make_agent(owner), make_agent(stranger)

    def attempt(workspace_id: str, agent_id: str, headers: dict) -> int:
        body = {
            "workspace_id": workspace_id,
            "agent_id": agent_id,
            "channel": "VOICE",
            "participant_name": "Ravi",
        }
        return client.post(BASE, json=body, headers=headers).status_code

    assert attempt(owner.workspace_id, own_agent, owner.headers) == 201
    assert attempt(owner.workspace_id, foreign_agent, owner.headers) == 404
    assert attempt(stranger.workspace_id, foreign_agent, owner.headers) == 404
    assert attempt(owner.workspace_id, str(uuid.uuid4()), owner.headers) == 404
    assert attempt(owner.workspace_id, own_agent, {}) == 401
    params = {"workspace_id": owner.workspace_id}
    assert client.get(BASE, params=params, headers=stranger.headers).status_code == 404
    assert client.get(BASE, params=params).status_code == 401
    for body in (params | {"status": "ACTIVE"}, {"agent_id": own_agent}):
        search = client.post(f"{BASE}/search", json=body, headers=stranger.headers)
        assert search.status_code == 404
        assert client.post(f"{BASE}/search", json=body).status_code == 401


@pytest.mark.parametrize(
    "overrides",
    [
        {"channel": "PIGEON"},
        {"language": "telugu"},
        {"participant_name": "  "},
        {"participant_name": "x" * 256},
        {"participant_name": "a\x00b"},
    ],
)
def test_invalid_start_requests(client, make_tenant, make_agent, overrides):
    tenant = make_tenant()
    body = {
        "workspace_id": tenant.workspace_id,
        "agent_id": make_agent(tenant),
        "channel": "VOICE",
        "participant_name": "Ravi",
    } | overrides
    response = client.post(BASE, json=body, headers=tenant.headers)
    assert response.status_code in (400, 422)


def test_invalid_messages_and_summaries(client, make_tenant, start):
    tenant = make_tenant()
    conversation = start(tenant)
    url = f"{BASE}/{conversation['id']}"
    customer = participant(conversation, "CUSTOMER")

    def post(**overrides) -> int:
        body = {"participant_id": customer, "role": "CUSTOMER", "content": "hi"} | overrides
        return client.post(f"{url}/messages", json=body, headers=tenant.headers).status_code

    assert post(content="") == 400
    assert post(content="   ") == 400
    assert post(content="a\x00b") == 422
    assert post(content="x" * 20_001) == 422
    assert post(role="ROBOT") == 400
    assert post(role="AGENT") == 422  # the customer cannot speak as the agent
    assert post(participant_id="someone-else") == 422
    assert post(participant_id=" ") == 400
    client.post(f"{url}/end", headers=tenant.headers)
    bad = {"summary_text": "x", "sentiment": "furious"}
    assert client.post(f"{url}/summarize", json=bad, headers=tenant.headers).status_code == 400
    assert client.get(url, headers=tenant.headers).json()["message_count"] == 0
