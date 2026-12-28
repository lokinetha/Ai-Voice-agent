"""Tests for the application shell: startup validation, health, authentication, tenancy."""

from __future__ import annotations

import json

import pytest
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient
from shared.presentation.http import (
    AccessControl,
    CurrentUser,
    Resource,
    get_access,
    get_current_user,
)


@pytest.fixture
def client(make_client):
    from app.main import create_app

    router = APIRouter()

    @router.get("/whoami")
    async def whoami(user: CurrentUser = Depends(get_current_user)):
        return {"user_id": user.user_id, "role": user.role}

    @router.post("/ws/{workspace_id}")
    async def touch(workspace_id: str, access: AccessControl = Depends(get_access)):
        return {"id": await access.require_workspace(workspace_id)}

    @router.get("/res/{kind}/{rid}")
    async def res(kind: str, rid: str, access: AccessControl = Depends(get_access)):
        return {"id": await access.require(Resource[kind], rid)}

    app = create_app(routers=[])
    app.include_router(router)
    # the static frontend is mounted at "/" last in create_app; move routes ahead of it
    app.router.routes.sort(key=lambda r: getattr(r, "name", "") == "frontend")
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def test_health_and_readiness(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    body = client.get("/readyz").json()
    assert body["database"] == "ok"


def test_startup_rejects_missing_or_weak_secret(app_env):
    from app.main import create_app

    app_env.setenv("JWT_SECRET", "short")
    with pytest.raises(RuntimeError, match="JWT_SECRET"), TestClient(create_app(routers=[])):
        pass


def test_authentication(client, make_tenant):
    tenant = make_tenant()
    assert client.get("/whoami").status_code == 401
    assert client.get("/whoami", headers={"Authorization": "Bearer junk"}).status_code == 401
    assert client.get("/whoami", headers=tenant.headers).json()["user_id"] == tenant.user_id


def test_refresh_token_is_not_an_access_token(client, make_tenant):
    import os

    from identity.infrastructure.security.jwt_service import JwtService

    tenant = make_tenant()
    _, refresh, _ = JwtService(secret_key=os.environ["JWT_SECRET"]).create_token_pair(
        tenant.user_id, tenant.tenant_id, "OWNER"
    )
    assert client.get("/whoami", headers={"Authorization": f"Bearer {refresh}"}).status_code == 401


def test_workspace_isolation_and_read_only_role(client, make_tenant):
    owner, stranger = make_tenant(), make_tenant()
    reader = make_tenant(role="READ_ONLY", tenant=owner)
    url = f"/ws/{owner.workspace_id}"
    assert client.post(url, headers=owner.headers).status_code == 200
    assert client.post(url, headers=stranger.headers).status_code == 404
    assert client.post(url, headers=reader.headers).status_code == 403


@pytest.mark.parametrize("kind", [r.name for r in Resource])
def test_unknown_resource_is_404_for_every_kind(client, make_tenant, kind):
    assert client.get(f"/res/{kind}/nope", headers=make_tenant().headers).status_code == 404


def test_validation_errors_never_echo_the_input(make_client):
    client = make_client("identity")
    response = client.post(
        "/api/v1/auth/login",
        content=b'{"email":"a@example.com","password":["hunter2-\\ud800"]}',
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert "hunter2" not in response.text


def test_nul_in_an_id_is_not_found(make_client, make_tenant):
    client, tenant = make_client("agent"), make_tenant()
    assert client.get("/api/v1/agents/a%00b", headers=tenant.headers).status_code == 404
    assert (
        client.get("/api/v1/agents/workspace/a%00b", headers=tenant.headers).status_code == 404
    )


def test_api_responses_are_not_cached(client):
    assert client.get("/healthz").headers["cache-control"] == "no-cache"
    assert client.get("/api/v1/nothing").headers["cache-control"] == "no-store"


def _chunks(megabytes):
    for _ in range(megabytes):
        yield b"x" * 2**20


def test_large_bodies_are_refused_before_they_are_read(make_client):
    client = make_client("identity", "live")
    url = "/api/v1/auth/login"
    response = client.post(url, content=_chunks(12), headers={"Content-Type": "application/json"})
    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "PAYLOAD_TOO_LARGE"
    assert response.headers["x-content-type-options"] == "nosniff"

    small = client.post(url, json={"email": "a@example.com", "password": "Wrong-Password-1"})
    assert small.status_code == 401

    # A form is received before authentication too, but holds audio.
    def voice_turn(megabytes):
        files = {"audio": ("a.wav", b"x" * megabytes * 2**20)}
        return client.post("/api/v1/voice/turn", data={"agent_id": "a"}, files=files).status_code

    assert voice_turn(12) == 401
    assert voice_turn(30) == 413


def test_uploads_are_limited_by_their_own_setting(app_env, make_client, make_tenant):
    app_env.setenv("MAX_UPLOAD_MB", "15")
    client, tenant = make_client("knowledge"), make_tenant()
    body = {"workspace_id": tenant.workspace_id, "name": "Large files"}
    kb = client.post("/api/v1/knowledge-bases", json=body, headers=tenant.headers).json()
    response = client.post(
        f"/api/v1/knowledge-bases/{kb['id']}/documents/upload",
        files={"file": ("a.pdf", b"%PDF-1.4 " + b"x" * 10 * 2**20)},
        headers=tenant.headers,
    )
    assert response.status_code == 201, response.text


def test_missing_vector_database_is_logged(app_env, caplog):
    from app.runtime import Runtime
    from shared.config.settings import Settings

    _ = Runtime(Settings(), None).vector_store
    assert "QDRANT_URL is not set" in caplog.text


def test_half_an_emoji_is_refused_and_leaves_the_list_readable(make_client, make_tenant):
    client, tenant = make_client("playbook"), make_tenant()
    url = "/api/v1/playbooks"

    def create(persona_name):
        body = {
            "workspace_id": tenant.workspace_id,
            "name": f"Playbook {len(persona_name)}",
            "persona_name": persona_name,
            "persona_role": "Advisor",
        }
        headers = tenant.headers | {"Content-Type": "application/json"}
        return client.post(url, content=json.dumps(body), headers=headers)

    # JavaScript's slice() produces this. It has no UTF-8 encoding, so no response could hold it.
    broken = create("Asha \ud83d")
    assert broken.status_code == 400, broken.text
    assert broken.json()["detail"]["code"] == "INVALID_INPUT"
    whole = create("\u0c06\u0c37 \U0001f600")
    assert whole.status_code == 201, whole.text
    listed = client.get(
        url, params={"workspace_id": tenant.workspace_id}, headers=tenant.headers
    )
    assert listed.status_code == 200
    assert [p["id"] for p in listed.json()] == [whole.json()["id"]]
