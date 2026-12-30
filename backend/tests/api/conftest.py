"""
Fixtures for API tests: a real PostgreSQL schema, fake speech/LLM providers.

Needs a PostgreSQL server the tests may create databases on. Defaults to the throwaway
container described in the README; override with TEST_DATABASE_URL.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import asyncpg
import pytest
from fastapi.testclient import TestClient

SERVER_URL = os.getenv("TEST_DATABASE_URL", "postgresql://postgres:dev@127.0.0.1:55432/postgres")
PASSWORD = "Correct-Horse-7-Battery"


async def _admin(sql: str) -> None:
    connection = await asyncpg.connect(SERVER_URL, timeout=5)
    try:
        await connection.execute(sql)
    finally:
        await connection.close()


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    """A fresh database with the full schema, dropped afterwards."""
    from app.database import Database

    name = f"vf_test_{uuid.uuid4().hex[:12]}"
    try:
        asyncio.run(_admin(f'CREATE DATABASE "{name}"'))
    except (OSError, TimeoutError, asyncpg.PostgresError) as exc:
        pytest.skip(f"PostgreSQL is not available at TEST_DATABASE_URL: {exc}")
    url = SERVER_URL.replace("postgresql://", "postgresql+asyncpg://").rsplit("/", 1)[0] + f"/{name}"

    async def create_schema() -> None:
        database = Database(url, pooled=False)
        await database.create_all()
        await database.dispose()

    asyncio.run(create_schema())
    yield url
    asyncio.run(_admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture
def app_env(
    database_url: str, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> pytest.MonkeyPatch:
    """Environment for the app under test: no real models, no network."""
    values = {
        "DATABASE_URL": database_url,
        "JWT_SECRET": "test-secret-" + "x" * 32,
        "SIGNUP_MODE": "open",
        "LLM_PROVIDER": "fake",
        "STT_PROVIDER": "fake",
        "TTS_PROVIDER": "fake",
        "EMBEDDING_PROVIDER": "fake",
        "QDRANT_URL": "",
        "STORAGE_DIR": str(tmp_path_factory.mktemp("storage")),
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    return monkeypatch


@pytest.fixture
def make_client(app_env: pytest.MonkeyPatch) -> Iterator[Callable[..., TestClient]]:
    """``make_client("agent", "playbook")`` starts an app with only those routers mounted."""
    from app.main import create_app

    clients: list[TestClient] = []

    def factory(*routers: str) -> TestClient:
        client = TestClient(create_app(routers or None), raise_server_exceptions=False)
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for client in clients:
        client.__exit__(None, None, None)


@dataclass(frozen=True)
class Tenant:
    """An organization with one workspace and one user, inserted straight into the database."""

    user_id: str
    tenant_id: str
    workspace_id: str
    email: str
    headers: dict[str, str]


@pytest.fixture
def make_tenant(database_url: str, app_env: pytest.MonkeyPatch) -> Callable[..., Tenant]:
    """``make_tenant(role="OWNER")`` creates an isolated tenant and returns auth headers."""

    def factory(role: str = "OWNER", tenant: Tenant | None = None) -> Tenant:
        """Pass ``tenant`` to add another user to an existing organization."""
        from identity.infrastructure.security.jwt_service import JwtService
        from identity.infrastructure.security.password_hasher import PBKDF2PasswordHasher
        from shared.kernel.value_objects import TenantId, UserId

        user_id = str(uuid.uuid4())
        tenant_id = tenant.tenant_id if tenant else str(uuid.uuid4())
        workspace_id = tenant.workspace_id if tenant else str(uuid.uuid4())
        email = f"user-{user_id[:8]}@example.com"

        async def insert() -> None:
            connection = await asyncpg.connect(database_url.replace("+asyncpg", ""))
            try:
                if tenant is None:
                    org_id = str(uuid.uuid4())
                    await connection.execute(
                        "INSERT INTO organizations (id, tenant_id, name, plan_tier, plan_max_agents,"
                        " plan_max_minutes_per_month, plan_max_kb_documents, plan_max_workspaces,"
                        " plan_price_cents, plan_currency, billing_email, default_language, region,"
                        " compliance_mode, retention_days, created_at)"
                        " VALUES ($1,$2,'Test Org','ENTERPRISE',100,10000,100,10,0,'USD',$3,"
                        "'en-US','us-east-1',false,90,now())",
                        org_id, tenant_id, email,
                    )
                    await connection.execute(
                        "INSERT INTO workspaces (id, org_id, name, status, created_at)"
                        " VALUES ($1,$2,'Main','active',now())",
                        workspace_id, org_id,
                    )
                await connection.execute(
                    "INSERT INTO users (id, org_id, email, password_hash, password_algorithm, role,"
                    " created_at) VALUES ($1,$2,$3,$4,'pbkdf2_sha256',$5,now())",
                    user_id, tenant_id, email, PBKDF2PasswordHasher().hash(PASSWORD), role,
                )
            finally:
                await connection.close()

        asyncio.run(insert())
        token = JwtService(secret_key=os.environ["JWT_SECRET"]).create_access_token(
            user_id=UserId(user_id), tenant_id=TenantId(tenant_id), role=role
        )
        return Tenant(user_id, tenant_id, workspace_id, email, {"Authorization": f"Bearer {token}"})

    return factory
