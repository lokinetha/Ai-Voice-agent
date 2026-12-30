"""API tests for voice sessions against a real PostgreSQL database."""

from __future__ import annotations

import asyncio

import pytest
from shared.kernel.value_objects import EntityId
from sqlalchemy.orm.exc import StaleDataError

SESSIONS = "/api/v1/voice/sessions"


@pytest.fixture
def client(make_client):
    return make_client("agent", "quickstart", "conversation", "voice")


@pytest.fixture
def make_agent(client):
    def factory(tenant, name: str = "Asha") -> str:
        response = client.post(
            "/api/v1/agents/quickstart",
            json={"workspace_id": tenant.workspace_id, "name": name},
            headers=tenant.headers,
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    return factory


@pytest.fixture
def make_conversation(client):
    def factory(tenant, agent_id: str) -> str:
        response = client.post(
            "/api/v1/conversations",
            json={
                "workspace_id": tenant.workspace_id,
                "agent_id": agent_id,
                "channel": "VOICE",
                "participant_name": "Ravi",
            },
            headers=tenant.headers,
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    return factory


@pytest.fixture
def make_body(make_agent, make_conversation):
    def factory(tenant) -> dict:
        agent_id = make_agent(tenant)
        return {
            "workspace_id": tenant.workspace_id,
            "agent_id": agent_id,
            "conversation_id": make_conversation(tenant, agent_id),
        }

    return factory


@pytest.fixture
def start(client, make_body):
    def factory(tenant) -> dict:
        response = client.post(SESSIONS, json=make_body(tenant), headers=tenant.headers)
        assert response.status_code == 201, response.text
        return response.json()

    return factory


def test_session_round_trip(client, make_tenant, start):
    tenant = make_tenant()
    session = start(tenant)
    url = f"{SESSIONS}/{session['id']}"
    assert session["status"] == "ACTIVE"

    def post(action: str, **body) -> dict:
        response = client.post(f"{url}/{action}", json=body, headers=tenant.headers)
        assert response.status_code == 200, response.text
        stored = client.get(url, headers=tenant.headers)
        assert stored.status_code == 200, stored.text
        assert stored.json() == response.json(), "the response shows what was stored"
        return response.json()

    post("transcript", transcript="What does it cost?", confidence=0.8)
    post("transcript", transcript="And when?", confidence=0.9)
    answered = post("agent-response")
    assert answered["turns"][2]["agent_response_text"]
    spoken = post("synthesize")
    ended = post("end", reason="Done")

    turns = ended["turns"]
    assert [(t["speaker_role"], t["turn_number"], t["transcript"], t["confidence"]) for t in turns] == [
        ("USER", 1, "What does it cost?", 0.8),
        ("USER", 2, "And when?", 0.9),
        ("AGENT", 3, "", 1.0),
    ]
    assert all(t["is_completed"] for t in turns)
    assert turns[2]["audio_synthesized"] is True
    assert ended["status"] == "ENDED"
    assert session["version"] < answered["version"] < spoken["version"] < ended["version"]
    streams = {s["stream_type"]: s for s in ended["streams"]}
    assert streams["OUTBOUND"]["chunks_processed"] == 1
    assert streams["OUTBOUND"]["total_bytes_processed"] > 0
    assert not any(s["is_active"] for s in streams.values())
    assert {p["role"] for p in ended["participants"]} == {"USER", "AGENT"}

    metrics = client.get(f"{url}/metrics", headers=tenant.headers).json()
    assert metrics == ended["metrics"]
    assert metrics["total_turns"] == 3
    assert metrics["average_latency_ms"] > 0

    messages = client.get(
        f"/api/v1/conversations/{session['conversation_id']}/messages", headers=tenant.headers
    ).json()
    assert [(m["participant_role"], m["content"]) for m in messages] == [
        ("CUSTOMER", "What does it cost?"),
        ("CUSTOMER", "And when?"),
        ("AGENT", turns[2]["agent_response_text"]),
    ]


def test_ended_session_accepts_nothing_more(client, make_tenant, start):
    tenant = make_tenant()
    session = start(tenant)
    url = f"{SESSIONS}/{session['id']}"
    assert client.post(f"{url}/synthesize", json={}, headers=tenant.headers).status_code == 422
    assert client.post(f"{url}/end", json={}, headers=tenant.headers).status_code == 200
    for action, body in (
        ("transcript", {"transcript": "Hello?"}),
        ("agent-response", {"user_prompt": "Hello?"}),
        ("end", {}),
    ):
        response = client.post(f"{url}/{action}", json=body, headers=tenant.headers)
        assert response.status_code == 422, action
        assert response.json()["detail"]["code"] == "INVALID_STATE"
    messages = client.get(
        f"/api/v1/conversations/{session['conversation_id']}/messages", headers=tenant.headers
    )
    assert messages.json() == [], "a refused turn does not reach the conversation"


def test_other_tenants_see_nothing(client, make_tenant, start):
    session = start(make_tenant())
    url = f"{SESSIONS}/{session['id']}"
    stranger = make_tenant()
    requests = [
        ("GET", url, None),
        ("GET", f"{url}/metrics", None),
        ("POST", f"{url}/transcript", {"transcript": "Hi"}),
        ("POST", f"{url}/agent-response", {}),
        ("POST", f"{url}/synthesize", {}),
        ("POST", f"{url}/end", {}),
    ]
    for method, path, body in requests:
        assert client.request(method, path, json=body).status_code == 401, path
        response = client.request(method, path, json=body, headers=stranger.headers)
        assert response.status_code == 404, path


def test_session_references_must_belong_together(
    client, make_tenant, make_agent, make_conversation, make_body
):
    tenant, other = make_tenant(), make_tenant()
    body, foreign = make_body(tenant), make_body(other)
    second_agent = make_agent(tenant, "Second")
    for change in (
        {"workspace_id": foreign["workspace_id"]},
        {"agent_id": foreign["agent_id"]},
        {"conversation_id": foreign["conversation_id"]},
        {"conversation_id": make_conversation(tenant, second_agent)},
        {"conversation_id": "missing"},
    ):
        response = client.post(SESSIONS, json=body | change, headers=tenant.headers)
        assert response.status_code == 404, change
    assert client.post(SESSIONS, json=body).status_code == 401
    reader = make_tenant("READ_ONLY", tenant)
    assert client.post(SESSIONS, json=body, headers=reader.headers).status_code == 403


def test_bad_input_is_refused(client, make_tenant, start, make_body):
    tenant = make_tenant()
    body = make_body(tenant)
    for change in ({"channels": 5}, {"sample_rate": 0}, {"encoding": ""}, {"agent_id": "a\x00"}):
        response = client.post(SESSIONS, json=body | change, headers=tenant.headers)
        assert response.status_code == 422, change
    url = f"{SESSIONS}/{start(make_other := make_tenant())['id']}"
    for wrong in (
        {},
        {"transcript": ""},
        {"transcript": "a\x00b"},
        {"transcript": "Hi", "confidence": 1.5},
    ):
        response = client.post(f"{url}/transcript", json=wrong, headers=make_other.headers)
        assert response.status_code == 422, wrong
    blank = client.post(f"{url}/transcript", json={"transcript": "  "}, headers=make_other.headers)
    assert blank.status_code == 400


def test_concurrent_changes_do_not_overwrite_each_other(client, make_tenant, start):
    from voice.infrastructure.persistence.sqlalchemy_voice_session_repository import (
        SqlAlchemyVoiceSessionRepository,
    )

    session_id = EntityId(start(make_tenant())["id"])
    database = client.app.state.database

    async def race() -> None:
        async with database.session() as first, database.session() as second:
            repositories = [SqlAlchemyVoiceSessionRepository(s) for s in (first, second)]
            copies = [await repository.get_by_id(session_id) for repository in repositories]
            for copy in copies:
                copy.start_turn("USER")
            await repositories[0].save(copies[0])
            await first.commit()
            with pytest.raises(StaleDataError):
                await repositories[1].save(copies[1])

    client.portal.call(race)


def test_agent_failure_leaves_the_session_usable(client, make_tenant, start, monkeypatch):
    tenant = make_tenant()
    url = f"{SESSIONS}/{start(tenant)['id']}"

    class BrokenLLM:
        async def generate_response(self, **request):
            await asyncio.sleep(0)
            raise RuntimeError("secret detail")

    runtime = client.app.state.runtime
    with monkeypatch.context() as patch:
        patch.setitem(runtime.__dict__, "llm", BrokenLLM())
        failed = client.post(
            f"{url}/agent-response", json={"user_prompt": "Hi"}, headers=tenant.headers
        )
    assert failed.status_code == 502
    assert "secret" not in failed.text
    assert client.get(url, headers=tenant.headers).json()["turns"] == []
    again = client.post(f"{url}/agent-response", json={"user_prompt": "Hi"}, headers=tenant.headers)
    assert again.status_code == 200, again.text
