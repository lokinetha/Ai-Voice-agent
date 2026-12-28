"""Processing API over HTTP on real PostgreSQL, with fake embeddings and keyword analysis."""

from __future__ import annotations

import pytest

TRANSCRIPT = [
    ("CUSTOMER", "What is the price of this course?"),
    ("AGENT", "I understand your concern, let me explain the options."),
    ("CUSTOMER", "It is too expensive for my budget."),
]


@pytest.fixture
def client(make_client):
    return make_client("knowledge", "processing", "agent", "conversation")


@pytest.fixture
def tenant(make_tenant):
    return make_tenant()


def post(client, tenant, path, body, expected=200):
    response = client.post(f"/api/v1{path}", json=body, headers=tenant.headers)
    assert response.status_code == expected, response.text
    return response.json()


def get(client, tenant, path, expected=200, **params):
    response = client.get(f"/api/v1{path}", params=params, headers=tenant.headers)
    assert response.status_code == expected, response.text
    return response.json()


def upload(client, tenant, content=b"First sentence here. Second sentence here.", name="a.txt"):
    kb = post(
        client, tenant, "/knowledge-bases",
        {"workspace_id": tenant.workspace_id, "name": f"KB {name}"}, 201,
    )
    response = client.post(
        f"/api/v1/knowledge-bases/{kb['id']}/documents/upload",
        files={"file": (name, content)},
        headers=tenant.headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


def start_conversation(client, tenant, messages=TRANSCRIPT, end=True):
    agent = post(
        client, tenant, "/agents",
        {"workspace_id": tenant.workspace_id, "name": f"Agent {len(messages)} {end}"}, 201,
    )
    conversation = post(
        client, tenant, "/conversations",
        {
            "workspace_id": tenant.workspace_id,
            "agent_id": agent["id"],
            "channel": "WEBCHAT",
            "participant_name": "Ravi",
        },
        201,
    )
    participants = {p["role"]: p["id"] for p in conversation["participants"]}
    for role, content in messages:
        client.post(
            f"/api/v1/conversations/{conversation['id']}/messages",
            json={"participant_id": participants[role], "role": role, "content": content},
            headers=tenant.headers,
        ).raise_for_status()
    if end:
        client.post(
            f"/api/v1/conversations/{conversation['id']}/end", json={}, headers=tenant.headers
        ).raise_for_status()
    return conversation["id"]


def analyze(client, tenant, conversation_id, expected=None):
    response = client.post(
        "/api/v1/processing/analyze-conversation",
        json={"workspace_id": tenant.workspace_id, "conversation_id": conversation_id},
        headers=tenant.headers,
    )
    if expected is None:
        assert response.is_success, response.text
    else:
        assert response.status_code == expected, response.text
    return response.json()


# ── Documents ─────────────────────────────────────────────────────────────


def test_jobs_record_every_processing_run(client, tenant):
    document = upload(client, tenant)
    [job] = get(client, tenant, "/processing/jobs", workspace_id=tenant.workspace_id)
    assert job["status"] == "COMPLETED"
    assert job["document_id"] == document["id"]
    assert [(t["task_type"], t["status"]) for t in job["tasks"]] == [
        ("PARSING", "COMPLETED"),
        ("CHUNKING", "COMPLETED"),
        ("EMBEDDING", "COMPLETED"),
        ("INDEXING", "COMPLETED"),
    ]
    assert len(job["chunk_references"]) == len(job["vector_references"]) == 1
    assert get(client, tenant, f"/processing/jobs/{job['id']}") == job

    response = client.post(
        "/api/v1/processing/process",
        json={
            "workspace_id": tenant.workspace_id,
            "document_id": document["id"],
            "chunk_size": 50,
            "chunk_overlap": 0,
        },
        headers=tenant.headers,
    )
    assert response.is_success, response.text
    again = response.json()
    assert again["status"] == "COMPLETED"
    jobs = get(client, tenant, "/processing/jobs", workspace_id=tenant.workspace_id)
    assert [j["id"] for j in jobs] == [again["id"], job["id"]]


def test_failed_run_reports_the_reason_and_the_failing_step(client, tenant):
    upload(client, tenant, b"%PDF-1.4 broken", "broken.pdf")
    [job] = get(client, tenant, "/processing/jobs", workspace_id=tenant.workspace_id)
    assert job["status"] == "FAILED"
    assert job["error_message"] == "The PDF is damaged and could not be read"
    assert [t["status"] for t in job["tasks"]] == ["FAILED", "PENDING", "PENDING", "PENDING"]


def test_process_accepts_no_storage_location_from_the_client(client, tenant, make_tenant):
    document = upload(client, tenant, b"Tenant secret")
    stranger = make_tenant()
    own = upload(client, stranger, b"Own text")
    kb_id = document["kb_id"] if "kb_id" in document else "kb"
    response = client.post(
        "/api/v1/processing/process",
        json={
            "workspace_id": stranger.workspace_id,
            "document_id": own["id"],
            "storage_bucket": f"workspace-{tenant.workspace_id}",
            "storage_key": f"{kb_id}/{document['id']}",
        },
        headers=stranger.headers,
    )
    assert response.is_success
    kb = get(client, stranger, f"/knowledge-bases/workspace/{stranger.workspace_id}")[0]
    detail = get(client, stranger, f"/knowledge-bases/{kb['id']}/documents/{own['id']}")
    assert [c["text_content"] for c in detail["chunks"]] == ["Own text"]


def test_process_validation(client, tenant):
    document = upload(client, tenant)
    body = {"workspace_id": tenant.workspace_id, "document_id": document["id"]}
    for bad in ({"chunk_size": 0}, {"chunk_size": 9999}, {"chunk_overlap": -1}, {"chunk_overlap": 400}):
        post(client, tenant, "/processing/process", body | bad, 422)
    post(client, tenant, "/processing/process", body | {"document_id": "missing"}, 404)
    post(client, tenant, "/processing/process", body | {"document_id": "nul\x00"}, 422)


def test_chunk_and_embed(client, tenant):
    text = "One sentence is here to be read. Another sentence follows after it."
    result = post(client, tenant, "/processing/chunk", {"text": text, "chunk_size": 50, "chunk_overlap": 0})
    assert result["chunks"] == [
        "One sentence is here to be read.",
        "Another sentence follows after it.",
    ]
    post(client, tenant, "/processing/chunk", {"text": text, "chunk_overlap": 499}, 422)

    from shared.config.settings import settings

    result = post(client, tenant, "/processing/embed", {"texts": ["one", "two"]})
    assert [len(v) for v in result["vectors"]] == [settings.embedding_dimension] * 2
    for texts in ([""], ["x"] * 101, ["x" * 2001]):
        post(client, tenant, "/processing/embed", {"texts": texts}, 422)


# ── Conversations ─────────────────────────────────────────────────────────


def test_analysis_is_stored_with_traceable_findings(client, tenant):
    conversation_id = start_conversation(client, tenant)
    analysis = analyze(client, tenant, conversation_id)
    assert analysis["status"] == "COMPLETED"
    assert analysis["conversation_id"] == conversation_id
    assert analysis["result"]["signals_count"] == len(analysis["signals"]) > 0

    messages = get(client, tenant, f"/conversations/{conversation_id}/messages")
    contents = {m["id"]: m["content"] for m in messages}
    for signal in analysis["signals"]:
        assert signal["evidence_text"] in contents[signal["source_message_id"]]
    signal_ids = {s["id"] for s in analysis["signals"]}
    for pattern in analysis["patterns"]:
        assert set(pattern["sample_signal_ids"]) <= signal_ids

    assert get(client, tenant, f"/processing/analyses/{analysis['id']}") == analysis


def test_patterns_are_listed_and_aggregated(client, tenant):
    analyses = [
        analyze(client, tenant, start_conversation(client, tenant, TRANSCRIPT * n)) for n in (1, 2)
    ]
    workspace = {"workspace_id": tenant.workspace_id}
    listed = get(client, tenant, "/processing/patterns", **workspace)
    assert {p["id"] for p in listed} == {p["id"] for a in analyses for p in a["patterns"]}

    response = client.post(
        "/api/v1/processing/aggregate-patterns", params=workspace, headers=tenant.headers
    )
    assert response.status_code == 200, response.text
    merged = response.json()
    assert len(merged) == len({p["pattern_name"] for p in listed}) < len(listed)
    assert sum(p["frequency"] for p in merged) == sum(p["frequency"] for p in listed)
    assert all(len(p["conversation_references"]) == 2 for p in merged)


def test_only_finished_conversations_with_messages_are_analyzed(client, tenant):
    active = analyze(client, tenant, start_conversation(client, tenant, end=False), 422)
    assert active["detail"]["message"] == "End the conversation before analyzing it"
    analyze(client, tenant, start_conversation(client, tenant, []), 422)
    analyze(client, tenant, "missing", 404)


def test_detect_patterns(client, tenant):
    messages = [{"role": role, "content": content} for role, content in TRANSCRIPT]
    found = post(client, tenant, "/processing/detect-patterns", {"messages": messages})
    assert "OBJECTION_HANDLING" in {p["category"] for p in found}
    for bad in ([{"role": "CUSTOMER"}], ["text"], [{"role": "CUSTOMER", "content": 5}]):
        post(client, tenant, "/processing/detect-patterns", {"messages": bad}, 422)


# ── Access ────────────────────────────────────────────────────────────────


def test_every_route_requires_authentication_and_the_owning_tenant(client, tenant, make_tenant):
    document = upload(client, tenant)
    conversation_id = start_conversation(client, tenant)
    analysis = analyze(client, tenant, conversation_id)
    [job] = get(client, tenant, "/processing/jobs", workspace_id=tenant.workspace_id)
    workspace = {"workspace_id": tenant.workspace_id}
    message = {"role": "CUSTOMER", "content": "x"}
    owned = [
        ("POST", "/process", {"json": workspace | {"document_id": document["id"]}}),
        ("GET", f"/jobs/{job['id']}", {}),
        ("GET", "/jobs", {"params": workspace}),
        ("POST", "/analyze-conversation", {"json": workspace | {"conversation_id": conversation_id}}),
        ("POST", "/detect-patterns",
         {"json": {"messages": [message], "conversation_id": conversation_id}}),
        ("POST", "/aggregate-patterns", {"params": workspace}),
        ("GET", f"/analyses/{analysis['id']}", {}),
        ("GET", "/patterns", {"params": workspace}),
    ]
    unowned = [
        ("POST", "/chunk", {"json": {"text": "x"}}),
        ("POST", "/embed", {"json": {"texts": ["x"]}}),
    ]
    stranger = make_tenant()
    for method, path, kwargs in owned + unowned:
        url = f"/api/v1/processing{path}"
        assert client.request(method, url, **kwargs).status_code == 401, path
        response = client.request(method, url, headers=stranger.headers, **kwargs)
        assert response.status_code == (404 if (method, path, kwargs) in owned else 200), path

    reader = make_tenant(role="READ_ONLY", tenant=tenant)
    readable = {"/aggregate-patterns", "/chunk"}
    for method, path, kwargs in owned + unowned:
        response = client.request(
            method, f"/api/v1/processing{path}", headers=reader.headers, **kwargs
        )
        assert response.status_code == (200 if method == "GET" or path in readable else 403), path


def test_ids_of_another_tenant_cannot_be_combined_with_the_own_workspace(
    client, tenant, make_tenant
):
    document = upload(client, tenant)
    conversation_id = start_conversation(client, tenant)
    stranger = make_tenant()
    own = {"workspace_id": stranger.workspace_id}
    post(client, stranger, "/processing/process", own | {"document_id": document["id"]}, 404)
    analyze(client, stranger, conversation_id, 404)
    assert get(client, stranger, "/processing/patterns", **own) == []
    assert get(client, stranger, "/processing/jobs", **own) == []


def test_conversation_and_workspace_must_match_within_one_organization(
    client, tenant, make_tenant, database_url
):
    import asyncio
    import uuid

    import asyncpg

    other_workspace = str(uuid.uuid4())

    async def insert():
        connection = await asyncpg.connect(database_url.replace("+asyncpg", ""))
        await connection.execute(
            "INSERT INTO workspaces (id, org_id, name, status, created_at)"
            " SELECT $1, id, 'Second', 'active', now() FROM organizations WHERE tenant_id = $2",
            other_workspace, tenant.tenant_id,
        )
        await connection.close()

    asyncio.run(insert())
    conversation_id = start_conversation(client, tenant)
    document = upload(client, tenant)
    body = {"workspace_id": other_workspace}
    post(
        client, tenant, "/processing/analyze-conversation",
        body | {"conversation_id": conversation_id}, 404,
    )
    post(client, tenant, "/processing/process", body | {"document_id": document["id"]}, 404)
