"""Knowledge API over HTTP on real PostgreSQL, with fake embeddings and an in-memory index."""

from __future__ import annotations

import asyncio
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import asyncpg
import pytest
from processing.domain.errors import EmbeddingProviderError, VectorStoreError

from tests.integration.processing.sample_files import picture_of, text_pdf, word_document

REFUNDS = "Refund policy. Customers get a full refund within seven days of purchase."
HOURS = "Opening hours. The office is open from Monday to Saturday."


@pytest.fixture
def client(make_client):
    return make_client("knowledge")


@pytest.fixture
def tenant(make_tenant):
    return make_tenant()


@pytest.fixture
def sql(database_url):
    def run(query, *args):
        async def fetch():
            connection = await asyncpg.connect(database_url.replace("+asyncpg", ""))
            try:
                return await connection.fetch(query, *args)
            finally:
                await connection.close()

        return asyncio.run(fetch())

    return run


def create_kb(client, tenant, name="Policies", **fields):
    # Word-overlap scores of the fake embeddings are lower than those of a real model.
    body = {"workspace_id": tenant.workspace_id, "name": name, "similarity_threshold": 0.1, **fields}
    response = client.post("/api/v1/knowledge-bases", json=body, headers=tenant.headers)
    assert response.status_code == 201, response.text
    return response.json()


def upload(client, tenant, kb_id, name, content):
    return client.post(
        f"/api/v1/knowledge-bases/{kb_id}/documents/upload",
        files={"file": (name, content)},
        headers=tenant.headers,
    )


def query(client, tenant, kb_id, text, **fields):
    response = client.post(
        f"/api/v1/knowledge-bases/{kb_id}/query",
        json={"query": text, **fields},
        headers=tenant.headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


def stored_files():
    return [p for p in Path(os.environ["STORAGE_DIR"]).rglob("*") if p.is_file()]


def test_create_get_and_list_knowledge_bases(client, tenant):
    created = create_kb(client, tenant, "FAQ", description="Common questions", top_k=7)
    assert created["status"] == "ACTIVE"
    assert created["retrieval_policy"]["top_k"] == 7

    fetched = client.get(f"/api/v1/knowledge-bases/{created['id']}", headers=tenant.headers).json()
    assert fetched == created

    create_kb(client, tenant, "Second")
    listed = client.get(
        f"/api/v1/knowledge-bases/workspace/{tenant.workspace_id}", headers=tenant.headers
    ).json()
    assert [kb["name"] for kb in listed] == ["FAQ", "Second"]


def test_default_similarity_threshold_fits_the_embedding_model(client, tenant):
    body = {"workspace_id": tenant.workspace_id, "name": "Defaults"}
    created = client.post("/api/v1/knowledge-bases", json=body, headers=tenant.headers).json()
    assert created["retrieval_policy"]["similarity_threshold"] == 0.6


def test_create_rejects_duplicates_and_bad_input(client, tenant):
    create_kb(client, tenant, "FAQ")
    body = {"workspace_id": tenant.workspace_id, "name": "FAQ"}

    def post(**changes):
        response = client.post(
            "/api/v1/knowledge-bases", json=body | changes, headers=tenant.headers
        )
        return response.status_code

    assert post() == 409
    assert post(name="  ") == 400
    assert post(name="x" * 256) == 422
    assert post(name="nul\x00") == 422
    assert post(description="nul\x00") == 422
    assert post(name="A", strategy="magic") == 400
    assert post(name="A", similarity_threshold=2) == 422


def test_concurrent_creation_of_the_same_name_creates_one(client, tenant):
    body = {"workspace_id": tenant.workspace_id, "name": "Race"}
    with ThreadPoolExecutor(6) as pool:
        codes = list(
            pool.map(
                lambda _: client.post(
                    "/api/v1/knowledge-bases", json=body, headers=tenant.headers
                ).status_code,
                range(6),
            )
        )
    assert sorted(codes) == [201] + [409] * 5


@pytest.mark.parametrize(
    ("name", "content", "file_type", "mime_type"),
    [
        ("policy.txt", REFUNDS.encode(), "txt", "text/plain"),
        ("policy.md", REFUNDS.encode("utf-16"), "md", "text/markdown"),
        ("Policy.PDF", text_pdf(REFUNDS), "pdf", "application/pdf"),
        (
            "policy.docx",
            word_document([REFUNDS]),
            "docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
    ],
    ids=["txt", "md", "pdf", "docx"],
)
def test_upload_makes_a_document_searchable(client, tenant, name, content, file_type, mime_type):
    kb = create_kb(client, tenant)
    response = upload(client, tenant, kb["id"], name, content)
    assert response.status_code == 201, response.text
    document = response.json()
    assert document["status"] == "INDEXED"
    assert document["error_message"] == ""
    assert document["file_name"] == name
    assert document["chunk_count"] == 1
    assert document["metadata"]["file_type"] == file_type
    assert document["metadata"]["mime_type"] == mime_type
    assert document["metadata"]["size_bytes"] == len(content)

    [hit] = query(client, tenant, kb["id"], "refund within seven days")
    assert hit["text"] == REFUNDS
    assert hit["document_id"] == document["id"]
    assert hit["file_name"] == name
    assert 0.1 < hit["score"] <= 1.0


def test_document_state_survives_a_restart(make_client, tenant):
    first = make_client("knowledge")
    kb = create_kb(first, tenant)
    long_text = "\n\n".join(f"Section {i}. " + "Useful words here. " * 20 for i in range(5))
    document = upload(first, tenant, kb["id"], "manual.txt", long_text.encode()).json()
    assert document["chunk_count"] > 4

    second = make_client("knowledge")
    base = f"/api/v1/knowledge-bases/{kb['id']}"
    stored = second.get(base, headers=tenant.headers).json()
    assert stored["document_count"] == 1
    assert stored["total_chunks"] == document["chunk_count"]
    assert stored["documents"] == [document]
    assert second.get(f"{base}/documents", headers=tenant.headers).json() == [document]

    detail = second.get(f"{base}/documents/{document['id']}", headers=tenant.headers).json()
    assert [c["sequence_index"] for c in detail["chunks"]] == list(range(document["chunk_count"]))
    assert detail["chunks"][0]["text_content"].startswith("Section 0.")
    assert all(c["embedding_id"] for c in detail["chunks"])


def test_interrupted_processing_is_reported_after_a_restart(
    make_client, tenant, monkeypatch, sql
):
    first = make_client("knowledge")
    kb, done = create_kb(first, tenant), create_kb(first, tenant, "Done")
    finished = upload(first, tenant, done["id"], "hours.txt", HOURS.encode()).json()
    metadata = {"file_name": "later.pdf", "file_type": "pdf", "size_bytes": 1}
    first.post(
        f"/api/v1/knowledge-bases/{done['id']}/documents", json=metadata, headers=tenant.headers
    )

    async def killed(*args):
        raise asyncio.CancelledError

    monkeypatch.setattr(first.app.state.runtime.embeddings, "generate_embeddings", killed)
    upload(first, tenant, kb["id"], "refunds.txt", REFUNDS.encode())
    [row] = sql("SELECT status FROM knowledge_documents WHERE kb_id = $1", kb["id"])
    assert row["status"] == "PROCESSING"
    sql("UPDATE knowledge_bases SET status = 'INDEXING' WHERE id = $1", kb["id"])

    second = make_client("knowledge")
    base = f"/api/v1/knowledge-bases/{kb['id']}"
    state = second.get(base, headers=tenant.headers).json()
    assert state["status"] == "DEGRADED"
    [document] = state["documents"]
    assert document["status"] == "FAILED"
    assert document["error_message"] == (
        "Processing was interrupted. Delete the file and upload it again."
    )

    # The advice works.
    url = f"{base}/documents/{document['id']}"
    assert second.delete(url, headers=tenant.headers).status_code == 204
    again = upload(second, tenant, kb["id"], "refunds.txt", REFUNDS.encode()).json()
    assert again["status"] == "INDEXED"
    assert [h["document_id"] for h in query(second, tenant, kb["id"], "refund")] == [again["id"]]
    assert {f.name for f in stored_files()} == {finished["id"], again["id"]}

    # Whatever was not being processed is left alone.
    untouched = second.get(
        f"/api/v1/knowledge-bases/{done['id']}", headers=tenant.headers
    ).json()
    assert untouched["status"] == "ACTIVE"
    assert [d["status"] for d in untouched["documents"]] == ["INDEXED", "PENDING"]


def test_query_ranks_filters_and_limits(client, tenant):
    kb, other = create_kb(client, tenant), create_kb(client, tenant, "Other")
    upload(client, tenant, kb["id"], "refunds.txt", REFUNDS.encode())
    upload(client, tenant, kb["id"], "hours.txt", HOURS.encode())
    upload(client, tenant, other["id"], "elsewhere.txt", b"Refund refund refund.")

    hits = query(client, tenant, kb["id"], "when is the office open")
    assert hits[0]["file_name"] == "hours.txt"
    assert [h["score"] for h in hits] == sorted((h["score"] for h in hits), reverse=True)
    assert "elsewhere.txt" not in {h["file_name"] for h in query(client, tenant, kb["id"], "refund")}
    assert len(query(client, tenant, kb["id"], "the", top_k=1)) == 1
    assert query(client, tenant, kb["id"], "zebra") == []


def test_query_input_is_validated(client, tenant):
    kb = create_kb(client, tenant)
    url = f"/api/v1/knowledge-bases/{kb['id']}/query"
    for body, expected in (
        ({}, 422),
        ({"query": ""}, 422),
        ({"query": "   "}, 400),
        ({"query": "x", "top_k": 0}, 422),
    ):
        assert client.post(url, json=body, headers=tenant.headers).status_code == expected


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("tool.exe", b"MZ\x90\x00"),
        ("no_extension", b"text"),
        ("fake.pdf", b"just text"),
        ("fake.docx", b"PK\x03\x04broken"),
        ("binary.txt", b"\x00\x01\x02"),
        ("renamed.pdf", picture_of("x")),
    ],
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_upload_refuses_unsupported_or_mislabelled_files(client, tenant, sql, name, content):
    kb = create_kb(client, tenant)
    response = upload(client, tenant, kb["id"], name, content)
    assert response.status_code == 415
    assert response.json()["detail"]["code"] == "UNSUPPORTED_MEDIA_TYPE"
    assert not sql("SELECT 1 FROM knowledge_documents WHERE kb_id = $1", kb["id"])


def test_upload_enforces_the_size_limit(app_env, make_client, tenant):
    app_env.setenv("MAX_UPLOAD_MB", "1")
    client = make_client("knowledge")
    kb = create_kb(client, tenant)
    limit = 1024 * 1024
    assert upload(client, tenant, kb["id"], "ok.txt", b"word " * 1000).status_code == 201
    just_over = upload(client, tenant, kb["id"], "over.txt", b"a" * (limit + 1))
    assert just_over.status_code == 413
    assert upload(client, tenant, kb["id"], "huge.txt", b"a" * (3 * limit)).status_code == 413


def test_malformed_uploads_are_client_errors(client, tenant):
    kb = create_kb(client, tenant)
    url = f"/api/v1/knowledge-bases/{kb['id']}/documents/upload"

    def post(**kwargs):
        headers = tenant.headers | kwargs.pop("headers", {})
        return client.post(url, headers=headers, **kwargs).status_code

    multipart = {"Content-Type": "multipart/form-data; boundary=b"}
    assert post(json={}) == 415
    assert post(files={"other": ("a.txt", b"text")}) == 400
    assert post(files={"file": ("a.txt", b"")}) == 400
    assert post(files=[("file", ("a.txt", b"x")), ("file", ("b.txt", b"y"))]) == 400
    assert post(content=b"garbage", headers=multipart) == 400
    assert post(content=b"", headers=multipart) == 400
    assert post(content=b"x", headers={"Content-Type": "multipart/form-data"}) == 400


def test_file_names_are_reduced_to_a_safe_display_name(client, tenant):
    kb = create_kb(client, tenant)
    # Sent raw, because HTTP clients escape control characters themselves.
    response = client.post(
        f"/api/v1/knowledge-bases/{kb['id']}/documents/upload",
        content=(
            b'--b\r\nContent-Disposition: form-data; name="file"; '
            b'filename="../../etc/pass\x01wd.txt"\r\n\r\nSome text\r\n--b--\r\n'
        ),
        headers=tenant.headers | {"Content-Type": "multipart/form-data; boundary=b"},
    )
    assert response.status_code == 201, response.text
    assert response.json()["file_name"] == "passwd.txt"
    long = upload(client, tenant, kb["id"], "x" * 400 + ".txt", b"Some text").json()
    assert len(long["file_name"]) == 255
    assert long["file_name"].endswith(".txt")
    [stored] = {p.parent.name for p in stored_files()}
    assert stored == kb["id"]


def test_unreadable_file_is_reported_as_failed_with_a_reason(client, tenant):
    kb = create_kb(client, tenant)
    broken = upload(client, tenant, kb["id"], "broken.pdf", b"%PDF-1.4\nnot really").json()
    assert broken["status"] == "FAILED"
    assert broken["error_message"] == "The PDF is damaged and could not be read"
    blank = upload(client, tenant, kb["id"], "blank.txt", b" \n\n ").json()
    assert blank["status"] == "FAILED"
    assert blank["error_message"] == "No readable text was found in the file"
    assert query(client, tenant, kb["id"], "anything") == []


def test_provider_outage_is_reported_and_recovered_by_reindexing(client, tenant, monkeypatch):
    kb = create_kb(client, tenant)
    embeddings = client.app.state.runtime.embeddings
    working = embeddings.generate_embeddings

    async def broken(texts, strategy):
        raise EmbeddingProviderError("The embedding service is not available right now")

    monkeypatch.setattr(embeddings, "generate_embeddings", broken)
    document = upload(client, tenant, kb["id"], "refunds.txt", REFUNDS.encode()).json()
    assert document["status"] == "FAILED"
    assert document["error_message"] == "The embedding service is not available right now"

    base = f"/api/v1/knowledge-bases/{kb['id']}"
    client.post(f"{base}/reindex", headers=tenant.headers)
    assert client.get(base, headers=tenant.headers).json()["status"] == "DEGRADED"

    monkeypatch.setattr(embeddings, "generate_embeddings", working)
    client.post(f"{base}/reindex", headers=tenant.headers)
    state = client.get(base, headers=tenant.headers).json()
    assert state["status"] == "ACTIVE"
    assert state["documents"][0]["status"] == "INDEXED"
    assert state["documents"][0]["error_message"] == ""
    assert query(client, tenant, kb["id"], "refund")


def test_unexpected_errors_are_not_shown_to_users(client, tenant, monkeypatch):
    kb = create_kb(client, tenant)

    async def broken(*args):
        raise RuntimeError("secret internal path C:/x")

    monkeypatch.setattr(client.app.state.runtime.embeddings, "generate_embeddings", broken)
    document = upload(client, tenant, kb["id"], "a.txt", b"Some text").json()
    assert document["status"] == "FAILED"
    assert "secret" not in document["error_message"]


def test_failed_reindex_keeps_the_previous_version(client, tenant, monkeypatch):
    kb = create_kb(client, tenant)
    upload(client, tenant, kb["id"], "refunds.txt", REFUNDS.encode())

    async def broken(*args):
        raise EmbeddingProviderError("No quota")

    monkeypatch.setattr(client.app.state.runtime.embeddings, "generate_embeddings", broken)
    base = f"/api/v1/knowledge-bases/{kb['id']}"
    client.post(f"{base}/reindex", headers=tenant.headers)
    [document] = client.get(f"{base}/documents", headers=tenant.headers).json()
    assert document["status"] == "FAILED"
    assert document["error_message"] == (
        "No quota. The previously indexed version is still in use."
    )
    assert query(client, tenant, kb["id"], "refund")


def test_reindex_embeds_again_and_replaces_vectors(client, tenant, monkeypatch):
    kb = create_kb(client, tenant)
    upload(client, tenant, kb["id"], "refunds.txt", REFUNDS.encode())
    embeddings = client.app.state.runtime.embeddings
    original, embedded = embeddings.generate_embeddings, []

    async def recording(texts, strategy):
        embedded.extend(texts)
        return await original(texts, strategy)

    monkeypatch.setattr(embeddings, "generate_embeddings", recording)
    base = f"/api/v1/knowledge-bases/{kb['id']}"
    response = client.post(f"{base}/reindex", headers=tenant.headers)
    assert response.status_code == 200
    assert response.json()["status"] == "INDEXING"
    assert response.json()["version"] == kb["version"] + 1
    assert embedded == [REFUNDS]
    assert client.get(base, headers=tenant.headers).json()["status"] == "ACTIVE"
    assert len(query(client, tenant, kb["id"], "refund")) == 1


def test_delete_document_removes_row_chunks_vectors_and_file(client, tenant, sql):
    kb = create_kb(client, tenant)
    keep = upload(client, tenant, kb["id"], "hours.txt", HOURS.encode()).json()
    gone = upload(client, tenant, kb["id"], "refunds.txt", REFUNDS.encode()).json()
    assert len(stored_files()) == 2

    url = f"/api/v1/knowledge-bases/{kb['id']}/documents"
    assert client.delete(f"{url}/{gone['id']}", headers=tenant.headers).status_code == 204
    assert [d["id"] for d in client.get(url, headers=tenant.headers).json()] == [keep["id"]]
    assert not sql("SELECT 1 FROM knowledge_chunks WHERE document_id = $1", gone["id"])
    assert [f.name for f in stored_files()] == [keep["id"]]
    assert query(client, tenant, kb["id"], "refund") == []
    assert query(client, tenant, kb["id"], "office")
    assert client.delete(f"{url}/{gone['id']}", headers=tenant.headers).status_code == 404


def test_document_stays_listed_when_its_vectors_cannot_be_deleted(client, tenant, monkeypatch):
    kb = create_kb(client, tenant)
    document = upload(client, tenant, kb["id"], "a.txt", REFUNDS.encode()).json()

    async def broken(*args):
        raise VectorStoreError("The vector database is not available right now")

    url = f"/api/v1/knowledge-bases/{kb['id']}/documents"
    with monkeypatch.context() as patch:
        patch.setattr(client.app.state.runtime.vector_store, "delete", broken)
        response = client.delete(f"{url}/{document['id']}", headers=tenant.headers)
        assert response.status_code >= 500
        assert response.json()["detail"]["code"] == "VECTOR_STORE_UNAVAILABLE"
    assert len(client.get(url, headers=tenant.headers).json()) == 1
    assert client.delete(f"{url}/{document['id']}", headers=tenant.headers).status_code == 204


def test_document_deleted_during_processing_leaves_nothing_behind(client, tenant, monkeypatch, sql):
    kb = create_kb(client, tenant)
    embeddings = client.app.state.runtime.embeddings
    original = embeddings.generate_embeddings

    async def delete_meanwhile(texts, strategy):
        await asyncio.to_thread(sql, "DELETE FROM knowledge_documents WHERE kb_id = $1", kb["id"])
        return await original(texts, strategy)

    monkeypatch.setattr(embeddings, "generate_embeddings", delete_meanwhile)
    response = upload(client, tenant, kb["id"], "a.txt", REFUNDS.encode())
    assert response.status_code == 404
    assert stored_files() == []
    assert query(client, tenant, kb["id"], "refund") == []


def test_parallel_uploads_to_one_knowledge_base_all_survive(client, tenant):
    kb = create_kb(client, tenant)
    with ThreadPoolExecutor(6) as pool:
        documents = list(
            pool.map(
                lambda i: upload(
                    client, tenant, kb["id"], f"{i}.txt", f"Topic number{i} text".encode()
                ).json(),
                range(8),
            )
        )
    assert {d["status"] for d in documents} == {"INDEXED"}
    state = client.get(f"/api/v1/knowledge-bases/{kb['id']}", headers=tenant.headers).json()
    assert {d["id"] for d in state["documents"]} == {d["id"] for d in documents}
    assert all(d["status"] == "INDEXED" and d["chunk_count"] == 1 for d in state["documents"])


def test_plan_document_limit_holds_across_workspaces_and_parallel_uploads(client, tenant, sql):
    sql("UPDATE organizations SET plan_max_kb_documents = 3 WHERE tenant_id = $1", tenant.tenant_id)
    second_workspace = str(uuid.uuid4())
    sql(
        "INSERT INTO workspaces (id, org_id, name, status, created_at)"
        " SELECT $1, id, 'Second', 'active', now() FROM organizations WHERE tenant_id = $2",
        second_workspace, tenant.tenant_id,
    )
    first = create_kb(client, tenant)
    second = create_kb(client, tenant, workspace_id=second_workspace)
    assert upload(client, tenant, second["id"], "one.txt", b"One").status_code == 201

    with ThreadPoolExecutor(6) as pool:
        responses = list(
            pool.map(
                lambda i: upload(client, tenant, first["id"], f"{i}.txt", b"Text"), range(6)
            )
        )
    assert sorted(r.status_code for r in responses) == [201, 201, 403, 403, 403, 403]
    refused = next(r for r in responses if r.status_code == 403).json()["detail"]
    assert refused["code"] == "PLAN_LIMIT_EXCEEDED"
    assert len(stored_files()) == 3

    metadata = {"file_name": "b.pdf", "file_type": "pdf", "size_bytes": 1}
    response = client.post(
        f"/api/v1/knowledge-bases/{first['id']}/documents", json=metadata, headers=tenant.headers
    )
    assert response.status_code == 403


def test_registered_metadata_can_be_searched_but_not_processed(client, tenant):
    kb = create_kb(client, tenant)
    base = f"/api/v1/knowledge-bases/{kb['id']}"
    body = {
        "file_name": "guide.pdf",
        "file_type": "PDF",
        "size_bytes": 5,
        "source_url": "https://example.com/guide.pdf",
        "tags": {"team": "sales"},
    }
    registered = client.post(f"{base}/documents", json=body, headers=tenant.headers)
    assert registered.status_code == 201
    assert registered.json()["status"] == "PENDING"

    def search(**filters):
        response = client.post(f"{base}/search", json=filters, headers=tenant.headers)
        assert response.status_code == 200
        return [d["id"] for d in response.json()]

    assert search(tag_key="team", tag_value="sales") == [registered.json()["id"]]
    assert search(tag_key="team", tag_value="hr") == []
    assert search(file_type="pdf") == [registered.json()["id"]]

    client.post(f"{base}/reindex", headers=tenant.headers)
    [document] = client.get(f"{base}/documents", headers=tenant.headers).json()
    assert document["status"] == "FAILED"
    assert document["error_message"] == "No file was uploaded for this document"
    assert document["metadata"]["tags"] == {"team": "sales"}
    assert document["metadata"]["source_url"] == body["source_url"]

    for bad in ({"size_bytes": -1}, {"size_bytes": 2**40}, {"file_name": ""}, {"file_type": " "}):
        response = client.post(f"{base}/documents", json=body | bad, headers=tenant.headers)
        assert response.status_code in (400, 422), bad


def requests_for(kb_id, document_id, workspace_id):
    base = f"/api/v1/knowledge-bases/{kb_id}"
    metadata = {"file_name": "a.pdf", "file_type": "pdf", "size_bytes": 1}
    return [
        ("POST", "/api/v1/knowledge-bases", {"json": {"workspace_id": workspace_id, "name": "X"}}),
        ("GET", f"/api/v1/knowledge-bases/workspace/{workspace_id}", {}),
        ("GET", base, {}),
        ("GET", f"{base}/documents", {}),
        ("GET", f"{base}/documents/{document_id}", {}),
        ("POST", f"{base}/documents", {"json": metadata}),
        ("POST", f"{base}/documents/upload", {"files": {"file": ("a.txt", b"text")}}),
        ("POST", f"{base}/reindex", {}),
        ("POST", f"{base}/search", {"json": {}}),
        ("POST", f"{base}/query", {"json": {"query": "refund"}}),
        ("DELETE", f"{base}/documents/{document_id}", {}),
    ]


def test_every_route_requires_authentication_and_the_owning_tenant(client, tenant, make_tenant):
    kb = create_kb(client, tenant)
    document = upload(client, tenant, kb["id"], "a.txt", REFUNDS.encode()).json()
    stranger = make_tenant()
    for method, url, kwargs in requests_for(kb["id"], document["id"], tenant.workspace_id):
        assert client.request(method, url, **kwargs).status_code == 401, (method, url)
        response = client.request(method, url, headers=stranger.headers, **kwargs)
        assert response.status_code == 404, (method, url)
    assert query(client, tenant, kb["id"], "refund")


def test_a_document_is_only_reachable_through_its_own_knowledge_base(client, tenant, make_tenant):
    victim_kb = create_kb(client, tenant)
    document = upload(client, tenant, victim_kb["id"], "a.txt", REFUNDS.encode()).json()
    stranger = make_tenant()
    own_kb = create_kb(client, stranger)
    url = f"/api/v1/knowledge-bases/{own_kb['id']}/documents/{document['id']}"
    assert client.get(url, headers=stranger.headers).status_code == 404
    assert client.delete(url, headers=stranger.headers).status_code == 404
    assert query(client, tenant, victim_kb["id"], "refund")
    assert len(stored_files()) == 1


def test_read_only_role_can_read_and_query_but_not_change(client, tenant, make_tenant):
    kb = create_kb(client, tenant)
    document = upload(client, tenant, kb["id"], "a.txt", REFUNDS.encode()).json()
    reader = make_tenant(role="READ_ONLY", tenant=tenant)
    for method, url, kwargs in requests_for(kb["id"], document["id"], tenant.workspace_id):
        allowed = method == "GET" or url.endswith(("/search", "/query"))
        response = client.request(method, url, headers=reader.headers, **kwargs)
        assert response.status_code == (200 if allowed else 403), (method, url)
