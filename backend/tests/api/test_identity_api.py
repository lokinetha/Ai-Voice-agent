"""API tests for signup, login, tokens and user administration on real PostgreSQL."""

from __future__ import annotations

import asyncio
import uuid
from concurrent.futures import ThreadPoolExecutor

import asyncpg
import pytest
from organization.infrastructure.persistence.sqlalchemy_organization_repository import (
    SqlAlchemyOrganizationRepository,
)

from tests.api.conftest import PASSWORD

AUTH = "/api/v1/auth"


@pytest.fixture
def client(make_client):
    return make_client("identity")


@pytest.fixture
def query(database_url):
    """Run SQL against the application's database, outside the application."""

    def run(sql: str, *args: object) -> list[asyncpg.Record]:
        async def fetch() -> list[asyncpg.Record]:
            connection = await asyncpg.connect(database_url.replace("+asyncpg", ""))
            try:
                return await connection.fetch(sql, *args)
            finally:
                await connection.close()

        return asyncio.run(fetch())

    return run


def new_email() -> str:
    return f"{uuid.uuid4().hex[:12]}@example.com"


def signup_body(**changes: object) -> dict[str, object]:
    body = {"email": new_email(), "password": PASSWORD, "organization_name": "Acme"}
    return {**body, **changes}


def login(client, email: str, password: str = PASSWORD):
    return client.post(f"{AUTH}/login", json={"email": email, "password": password})


def bearer(tokens: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


def error_code(response) -> str:
    return response.json()["detail"]["code"]


# ── Signup ────────────────────────────────────────────────────────────────────


def test_signup_creates_organization_workspace_and_owner(client, query):
    assert client.get(f"{AUTH}/signup-status").json() == {"signup_open": True}
    body = signup_body(email=f"Ann.{uuid.uuid4().hex[:8]}@Example.com", organization_name="  Acme  ")
    response = client.post(f"{AUTH}/signup", json=body)
    assert response.status_code == 201, response.text
    created = response.json()
    email = body["email"].lower()
    assert created["token_type"] == "bearer"
    assert created["expires_in_seconds"] == 3600
    assert created["user"]["email"] == email
    assert created["user"]["role"] == "OWNER"
    assert created["workspace"]["name"] == "Main"

    me = client.get(f"{AUTH}/me", headers=bearer(created))
    assert me.status_code == 200, me.text
    organization = me.json()["organization"]
    assert me.json() == {
        "user": created["user"],
        "organization": {"id": organization["id"], "name": "Acme", "plan": "FREE"},
        "workspaces": [created["workspace"]],
    }

    [user] = query("SELECT * FROM users WHERE email = $1", email)
    assert user["password_algorithm"] == "pbkdf2_sha256"
    assert user["password_hash"].startswith("pbkdf2_sha256$600000$")
    assert PASSWORD not in user["password_hash"]
    [stored] = query("SELECT tenant_id FROM organizations WHERE id = $1", organization["id"])
    assert stored["tenant_id"] == user["org_id"] == created["user"]["tenant_id"]


def test_signup_with_named_workspace(client):
    response = client.post(f"{AUTH}/signup", json=signup_body(workspace_name="Support"))
    assert response.json()["workspace"]["name"] == "Support"


def test_signup_with_registered_email_conflicts_in_any_letter_case(client):
    body = signup_body()
    assert client.post(f"{AUTH}/signup", json=body).status_code == 201
    again = client.post(f"{AUTH}/signup", json={**body, "email": body["email"].upper()})
    assert (again.status_code, error_code(again)) == (409, "CONFLICT")


def test_concurrent_signups_with_one_email_leave_one_organization(client, query):
    name = f"Race {uuid.uuid4().hex}"
    local = uuid.uuid4().hex[:12]
    spellings = [f"{local}@example.com", f"{local.upper()}@example.com"] * 2
    with ThreadPoolExecutor(4) as pool:
        responses = list(
            pool.map(
                lambda email: client.post(
                    f"{AUTH}/signup", json=signup_body(email=email, organization_name=name)
                ),
                spellings,
            )
        )
    assert sorted(r.status_code for r in responses) == [201, 409, 409, 409]
    assert len(query("SELECT 1 FROM organizations WHERE name = $1", name)) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"password": "too-short"},
        {"password": "x" * 129},
        {"email": "not-an-email"},
        {"email": f"{'x' * 300}@example.com"},
        {"organization_name": "   "},
        {"organization_name": "x" * 256},
        {"organization_name": "nul\x00byte"},
        {"organization_name": None},
        {"workspace_name": ""},
        {"workspace_name": "nul\x00byte"},
    ],
    ids=str,
)
def test_signup_rejects_bad_input(client, changes):
    assert client.post(f"{AUTH}/signup", json=signup_body(**changes)).status_code == 422


def test_closed_signup(app_env, make_client):
    app_env.setenv("SIGNUP_MODE", "closed")
    client = make_client("identity")
    assert client.get(f"{AUTH}/signup-status").json() == {"signup_open": False}
    response = client.post(f"{AUTH}/signup", json=signup_body())
    assert (response.status_code, error_code(response)) == (403, "FORBIDDEN")


def test_first_user_signup_admits_exactly_one_of_many_concurrent_callers(
    app_env, make_client, query
):
    save_organization = SqlAlchemyOrganizationRepository.save

    async def slow_save(self, organization):
        # Keep every transaction open long enough to overlap with the others.
        await asyncio.sleep(1)
        await save_organization(self, organization)

    app_env.setattr(SqlAlchemyOrganizationRepository, "save", slow_save)
    query("DELETE FROM users")
    app_env.setenv("SIGNUP_MODE", "first-user")
    client = make_client("identity")
    assert client.get(f"{AUTH}/signup-status").json() == {"signup_open": True}

    name = f"First {uuid.uuid4().hex}"
    with ThreadPoolExecutor(5) as pool:
        responses = list(
            pool.map(
                lambda _: client.post(f"{AUTH}/signup", json=signup_body(organization_name=name)),
                range(5),
            )
        )
    assert sorted(r.status_code for r in responses) == [201, 403, 403, 403, 403]
    assert len(query("SELECT 1 FROM users")) == 1
    assert len(query("SELECT 1 FROM organizations WHERE name = $1", name)) == 1
    assert client.get(f"{AUTH}/signup-status").json() == {"signup_open": False}


# ── Login ─────────────────────────────────────────────────────────────────────


def test_login_ignores_email_case_and_records_the_time(client, make_tenant):
    tenant = make_tenant()
    response = login(client, tenant.email.upper())
    assert response.status_code == 200, response.text
    assert response.json()["user"]["id"] == tenant.user_id

    me = client.get(f"{AUTH}/me", headers=bearer(response.json())).json()
    assert me["user"]["last_login"] == response.json()["user"]["last_login"] is not None
    assert me["workspaces"] == [{"id": tenant.workspace_id, "name": "Main"}]


def test_login_failures_do_not_reveal_whether_the_email_exists(client, make_tenant):
    wrong_password = login(client, make_tenant().email, "wrong-password")
    unknown_email = login(client, new_email())
    assert wrong_password.status_code == unknown_email.status_code == 401
    assert wrong_password.json() == unknown_email.json()
    assert error_code(unknown_email) == "INVALID_CREDENTIALS"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"email": "nope", "password": PASSWORD},
        {"email": "a@example.com", "password": ""},
        {"email": "a@example.com", "password": "x" * 129},
    ],
    ids=str,
)
def test_login_rejects_bad_input(client, body):
    assert client.post(f"{AUTH}/login", json=body).status_code == 422


def test_ten_failed_logins_block_the_client_even_with_the_right_password(client, make_tenant):
    tenant = make_tenant()
    assert login(client, tenant.email).status_code == 200  # a success does not count
    with ThreadPoolExecutor(5) as pool:
        codes = list(
            pool.map(lambda _: login(client, new_email(), "wrong-password").status_code, range(12))
        )
    assert sorted(codes) == [401] * 10 + [429] * 2

    blocked = login(client, tenant.email)
    assert (blocked.status_code, error_code(blocked)) == (429, "RATE_LIMITED")
    assert 0 < int(blocked.headers["Retry-After"]) <= 300


def test_failed_signups_are_rate_limited(app_env, make_client):
    app_env.setenv("SIGNUP_MODE", "closed")
    client = make_client("identity")
    codes = [client.post(f"{AUTH}/signup", json=signup_body()).status_code for _ in range(11)]
    assert codes == [403] * 10 + [429]


# ── Tokens ────────────────────────────────────────────────────────────────────


def refresh(client, token: str):
    return client.post(f"{AUTH}/refresh", json={"refresh_token": token})


def test_refresh_accepts_only_refresh_tokens(client, make_tenant):
    tokens = login(client, make_tenant().email).json()
    renewed = refresh(client, tokens["refresh_token"])
    assert renewed.status_code == 200, renewed.text
    assert client.get(f"{AUTH}/me", headers=bearer(renewed.json())).status_code == 200

    for bad in (tokens["access_token"], "", "junk", "a.b.c", tokens["refresh_token"] + "x"):
        response = refresh(client, bad)
        assert (response.status_code, error_code(response)) == (401, "UNAUTHORIZED")


def test_refresh_rechecks_the_user(client, make_tenant, query):
    tenant = make_tenant()
    token = login(client, tenant.email).json()["refresh_token"]

    query("UPDATE users SET role = 'MEMBER' WHERE id = $1", tenant.user_id)
    assert refresh(client, token).json()["user"]["role"] == "MEMBER"

    query("DELETE FROM users WHERE id = $1", tenant.user_id)
    assert refresh(client, token).status_code == 401


# ── Users ─────────────────────────────────────────────────────────────────────


def register(client, headers: dict[str, str], **changes: object):
    body = {"email": new_email(), "password": PASSWORD, **changes}
    return client.post(f"{AUTH}/register", json=body, headers=headers)


def test_admin_adds_a_colleague_to_their_own_organization_only(client, make_tenant):
    admin, stranger = make_tenant(), make_tenant()
    response = register(
        client, admin.headers, tenant_id=stranger.tenant_id, role="AGENT_DEVELOPER"
    )
    assert response.status_code == 201, response.text
    colleague = response.json()
    assert colleague["tenant_id"] == admin.tenant_id
    assert colleague["role"] == "AGENT_DEVELOPER"

    session = login(client, colleague["email"])
    assert session.status_code == 200
    me = client.get(f"{AUTH}/me", headers=bearer(session.json())).json()
    assert [w["id"] for w in me["workspaces"]] == [admin.workspace_id]


@pytest.mark.parametrize("role", ["MEMBER", "WORKSPACE_MANAGER", "READ_ONLY"])
def test_only_admins_add_colleagues(client, make_tenant, role):
    response = register(client, make_tenant(role=role).headers)
    assert (response.status_code, error_code(response)) == (403, "FORBIDDEN")


@pytest.mark.parametrize(
    ("caller", "granted", "status"),
    [
        ("OWNER", "OWNER", 201),
        ("OWNER", "SUPER_ADMIN", 403),
        ("SUPER_ADMIN", "SUPER_ADMIN", 403),
        ("ORG_ADMIN", "OWNER", 403),
        ("ADMIN", "ORG_ADMIN", 403),
        ("ADMIN", "ADMIN", 201),
        ("OWNER", "EMPEROR", 400),
    ],
)
def test_granting_roles(client, make_tenant, caller, granted, status):
    response = register(client, make_tenant(role=caller).headers, role=granted)
    assert response.status_code == status, response.text


def test_register_rejects_taken_email_and_bad_password(client, make_tenant):
    admin, other = make_tenant(), make_tenant()
    taken = register(client, admin.headers, email=other.email.upper())
    assert (taken.status_code, error_code(taken)) == (409, "CONFLICT")
    assert register(client, admin.headers, password="too-short").status_code == 422


def test_concurrent_registrations_of_one_email(client, make_tenant):
    admin, email = make_tenant(), new_email()
    with ThreadPoolExecutor(3) as pool:
        codes = list(
            pool.map(
                lambda _: register(client, admin.headers, email=email).status_code, range(3)
            )
        )
    assert sorted(codes) == [201, 409, 409]


def test_users_are_visible_within_their_organization_only(client, make_tenant):
    owner, stranger = make_tenant(), make_tenant()
    colleague = make_tenant(role="MEMBER", tenant=owner)
    url = f"{AUTH}/users/{owner.user_id}"
    assert client.get(url, headers=colleague.headers).json()["email"] == owner.email
    assert client.get(url, headers=stranger.headers).status_code == 404
    assert client.get(f"{AUTH}/users/{uuid.uuid4()}", headers=owner.headers).status_code == 404
    assert client.get(f"{AUTH}/users/%00", headers=owner.headers).status_code == 422


def test_protected_routes_need_a_token(client, make_tenant):
    tenant = make_tenant()
    assert client.get(f"{AUTH}/me").status_code == 401
    assert client.get(f"{AUTH}/users/{tenant.user_id}").status_code == 401
    assert register(client, {}).status_code == 401
