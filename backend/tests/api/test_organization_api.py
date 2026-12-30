"""API tests for organizations, workspaces and plans on real PostgreSQL."""

from __future__ import annotations

import uuid

import pytest

from tests.api.conftest import PASSWORD

ORG = "/api/v1/org"


@pytest.fixture
def client(make_client):
    return make_client("identity", "organization")


@pytest.fixture
def new_owner(client):
    """Headers of a user who just signed up, on the default plan."""
    body = {
        "email": f"{uuid.uuid4().hex[:12]}@example.com",
        "password": PASSWORD,
        "organization_name": "Fresh Org",
    }
    tokens = client.post("/api/v1/auth/signup", json=body).json()
    return {"Authorization": f"Bearer {tokens['access_token']}"}


def create_workspace(client, headers, name="Sales"):
    return client.post(f"{ORG}/workspaces", json={"workspace_name": name}, headers=headers)


def change_plan(client, headers, tier):
    return client.post(f"{ORG}/plan", json={"target_plan_tier": tier}, headers=headers)


def error_code(response) -> str:
    return response.json()["detail"]["code"]


def test_organization_comes_from_the_token_not_from_a_header(client, make_tenant):
    mine, other = make_tenant(), make_tenant()
    headers = {**mine.headers, "X-Tenant-ID": other.tenant_id}
    organization = client.get(f"{ORG}/me", headers=headers).json()
    assert organization["tenant_id"] == mine.tenant_id
    assert [w["id"] for w in organization["workspaces"]] == [mine.workspace_id]

    listed = client.get(f"{ORG}/workspaces", headers=headers).json()
    assert [(w["id"], w["name"], w["status"]) for w in listed] == [
        (mine.workspace_id, "Main", "active")
    ]

    assert create_workspace(client, headers).status_code == 201
    assert len(client.get(f"{ORG}/workspaces", headers=mine.headers).json()) == 2
    assert len(client.get(f"{ORG}/workspaces", headers=other.headers).json()) == 1


def test_plan_limits_and_changes(client, new_owner):
    refused = create_workspace(client, new_owner)
    assert (refused.status_code, error_code(refused)) == (403, "PLAN_LIMIT_EXCEEDED")

    upgraded = change_plan(client, new_owner, "pro")
    assert upgraded.status_code == 200, upgraded.text
    assert upgraded.json()["plan"]["tier"] == "PRO"
    assert upgraded.json()["plan"]["max_workspaces"] == 5

    created = [create_workspace(client, new_owner, f"Team {n}") for n in range(5)]
    assert [r.status_code for r in created] == [201] * 4 + [403]
    organization = client.get(f"{ORG}/me", headers=new_owner).json()
    assert organization["plan"] == upgraded.json()["plan"]
    names = [w["name"] for w in organization["workspaces"]]
    assert names == ["Main", "Team 0", "Team 1", "Team 2", "Team 3"]

    downgrade = change_plan(client, new_owner, "FREE")
    assert (downgrade.status_code, error_code(downgrade)) == (422, "INVARIANT_VIOLATION")
    assert client.get(f"{ORG}/me", headers=new_owner).json()["plan"]["tier"] == "PRO"


@pytest.mark.parametrize("role", ["MEMBER", "WORKSPACE_MANAGER", "ANALYST", "READ_ONLY"])
def test_changes_need_an_administrator_but_reads_do_not(client, make_tenant, role):
    member = make_tenant(role=role)
    assert create_workspace(client, member.headers).status_code == 403
    assert change_plan(client, member.headers, "PRO").status_code == 403
    assert client.get(f"{ORG}/me", headers=member.headers).status_code == 200
    assert client.get(f"{ORG}/workspaces", headers=member.headers).status_code == 200


@pytest.mark.parametrize("name", ["", "   ", "x" * 256, "nul\x00byte", None])
def test_bad_workspace_names(client, make_tenant, name):
    assert create_workspace(client, make_tenant().headers, name).status_code == 422


def test_unknown_plan(client, make_tenant):
    response = change_plan(client, make_tenant().headers, "PLATINUM")
    assert (response.status_code, error_code(response)) == (400, "VALIDATION_ERROR")


def test_every_route_needs_a_token(client):
    assert client.get(f"{ORG}/me").status_code == 401
    assert client.get(f"{ORG}/workspaces").status_code == 401
    assert create_workspace(client, {}).status_code == 401
    assert change_plan(client, {}, "PRO").status_code == 401


def test_organizations_are_created_by_signup_only(client, make_tenant):
    body = {"name": "Second", "billing_email": "b@example.com", "tenant_id": str(uuid.uuid4())}
    assert client.post(ORG, json=body, headers=make_tenant().headers).status_code in (404, 405)
