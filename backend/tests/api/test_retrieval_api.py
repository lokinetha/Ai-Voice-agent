"""Knowledge retrieval for live conversations, fed by documents uploaded over HTTP."""

from __future__ import annotations

import asyncio

import pytest
from agent_runtime.infrastructure.adapters.vector_knowledge_retrieval_adapter import (
    VectorKnowledgeRetrievalAdapter,
)


@pytest.fixture
def client(make_client):
    return make_client("knowledge")


@pytest.fixture
def retrieval(client):
    runtime = client.app.state.runtime
    return VectorKnowledgeRetrievalAdapter(runtime.embeddings, runtime.vector_store)


def upload(client, tenant, kb_name, file_name, text):
    kb = client.post(
        "/api/v1/knowledge-bases",
        json={"workspace_id": tenant.workspace_id, "name": kb_name},
        headers=tenant.headers,
    ).json()
    document = client.post(
        f"/api/v1/knowledge-bases/{kb['id']}/documents/upload",
        files={"file": (file_name, text.encode())},
        headers=tenant.headers,
    ).json()
    assert document["status"] == "INDEXED"
    return f"/api/v1/knowledge-bases/{kb['id']}/documents/{document['id']}"


def find(retrieval, tenant, query, **options):
    return asyncio.run(retrieval.retrieve_knowledge(tenant.workspace_id, query, **options))


def test_uploaded_documents_are_found_until_deleted(client, make_tenant, retrieval):
    tenant, stranger = make_tenant(), make_tenant()
    url = upload(client, tenant, "Refunds", "r.txt", "refund within seven days")
    upload(client, tenant, "Hours", "h.txt", "open on monday")
    upload(client, stranger, "Refunds", "r.txt", "refund never")

    assert find(retrieval, tenant, "refund within seven days?") == ["refund within seven days"]
    assert find(retrieval, tenant, "open on monday") == ["open on monday"]
    assert find(retrieval, tenant, "something else entirely") == []

    assert client.delete(url, headers=tenant.headers).status_code == 204
    assert find(retrieval, tenant, "refund within seven days") == []


def test_results_are_limited_and_sorted(client, make_tenant, retrieval):
    tenant = make_tenant()
    for number, text in enumerate(("fee is five", "fee is five now", "fee is five for now")):
        upload(client, tenant, f"KB {number}", "f.txt", text)
    assert find(retrieval, tenant, "fee is five", top_k=2) == ["fee is five", "fee is five now"]


def test_no_embedding_request_without_knowledge(client, make_tenant, retrieval, monkeypatch):
    async def forbidden(*args):
        raise AssertionError("must not be called")

    monkeypatch.setattr(client.app.state.runtime.embeddings, "embed_query", forbidden)
    tenant = make_tenant()
    assert find(retrieval, tenant, "refund") == []
    upload(client, tenant, "KB", "a.txt", "refund")
    assert find(retrieval, tenant, "  ") == []
