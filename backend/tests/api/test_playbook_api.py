"""API tests for playbooks on real PostgreSQL."""

from __future__ import annotations

import uuid

import pytest

PLAYBOOKS = "/api/v1/playbooks"

CONTENT = {
    "goals": [{"name": "Qualify", "description": "Budget?", "priority": 2, "is_mandatory": False}],
    "stages": [
        {
            "name": "Greeting",
            "order": 1,
            "description": "Say hello",
            "goals": [{"name": "Get the name"}],
        },
        {"name": "Discovery", "order": 2},
    ],
    "transitions": [
        {"from_stage": "Greeting", "to_stage": "Discovery", "condition": "customer replied"}
    ],
    "rules": [{"name": "Honesty", "condition": "unsure", "action": "say so"}],
    "objections": [
        {
            "trigger_phrase": "Too expensive",
            "objection_category": "PRICE",
            "response_strategy": "Show value",
            "recommended_response": "I understand.",
        }
    ],
    "examples": [{"scenario": "Opening", "user_input": "Hi", "ideal_response": "Hello!"}],
}


@pytest.fixture
def client(make_client):
    return make_client("playbook")


@pytest.fixture
def tenant(make_tenant):
    return make_tenant()


def create(client, tenant, **fields):
    body = {
        "workspace_id": tenant.workspace_id,
        "name": "Sales",
        "persona_name": "Asha",
        "persona_role": "Advisor",
        "persona_industry": "Insurance",
        "tone": "EMPATHETIC",
        **CONTENT,
        **fields,
    }
    return client.post(PLAYBOOKS, json=body, headers=tenant.headers)


def code(response) -> str:
    return response.json()["detail"]["code"]


def test_create_get_and_list_with_all_content(client, tenant):
    created = create(client, tenant, primary_metric="conversion", target_value=0.4)
    assert created.status_code == 201, created.text
    playbook = created.json()
    assert playbook["status"] == "DRAFT"
    assert playbook["persona"]["industry"] == "Insurance"
    assert playbook["communication_style"]["tone"] == "EMPATHETIC"
    assert playbook["success_criteria"]["target_value"] == 0.4
    assert playbook["stages"][0]["goals"][0]["name"] == "Get the name"
    assert playbook["objections"][0]["recommended_response"] == "I understand."
    stage_ids = {s["name"]: s["id"] for s in playbook["stages"]}
    assert playbook["transitions"][0]["from_stage_id"] == stage_ids["Greeting"]
    assert playbook["transitions"][0]["to_stage_id"] == stage_ids["Discovery"]

    fetched = client.get(f"{PLAYBOOKS}/{playbook['id']}", headers=tenant.headers)
    assert fetched.status_code == 200
    assert fetched.json() == playbook

    second = create(client, tenant, name="Second").json()
    listed = client.get(
        PLAYBOOKS, params={"workspace_id": tenant.workspace_id}, headers=tenant.headers
    )
    assert [p["id"] for p in listed.json()] == [playbook["id"], second["id"]]


def test_update_replaces_given_parts_and_keeps_the_rest(client, tenant):
    playbook = create(client, tenant, primary_metric="conversion", target_value=0.4).json()
    updated = client.put(
        f"{PLAYBOOKS}/{playbook['id']}",
        json={
            "name": "Sales 2",
            "description": "new",
            "pacing": "FAST",
            "target_value": 0.7,
            "goals": [{"name": "Close"}, {"name": "Follow up"}],
            "rules": [],
        },
        headers=tenant.headers,
    )
    assert updated.status_code == 200, updated.text
    body = client.get(f"{PLAYBOOKS}/{playbook['id']}", headers=tenant.headers).json()
    assert body == updated.json()
    assert (body["name"], body["description"]) == ("Sales 2", "new")
    assert body["communication_style"]["pacing"] == "FAST"
    assert body["communication_style"]["tone"] == "EMPATHETIC"
    assert body["success_criteria"]["primary_metric"] == "conversion"
    assert body["success_criteria"]["target_value"] == 0.7
    assert [g["name"] for g in body["goals"]] == ["Close", "Follow up"]
    assert body["rules"] == []
    for unchanged in ("persona", "stages", "transitions", "objections", "examples"):
        assert body[unchanged] == playbook[unchanged]


def test_success_criteria_can_be_added_later_but_need_a_metric(client, tenant):
    url = f"{PLAYBOOKS}/{create(client, tenant).json()['id']}"
    nameless = client.put(url, json={"name": "S", "target_value": 0.5}, headers=tenant.headers)
    assert (nameless.status_code, code(nameless)) == (400, "VALIDATION_ERROR")
    assert client.get(url, headers=tenant.headers).json()["success_criteria"] is None
    added = client.put(url, json={"name": "S", "primary_metric": "csat"}, headers=tenant.headers)
    assert added.json()["success_criteria"]["primary_metric"] == "csat"


def test_published_versions_are_immutable(client, tenant):
    playbook_id = create(client, tenant).json()["id"]
    url = f"{PLAYBOOKS}/{playbook_id}"
    published = client.post(
        f"{url}/publish", json={"label": "v1", "changelog": "first"}, headers=tenant.headers
    )
    assert published.status_code == 200, published.text
    first = published.json()
    number = first["version_info"]["version_number"]
    assert (first["status"], first["version_info"]["label"]) == ("PUBLISHED", "v1")

    edited = client.put(url, json={"name": "Edited", "goals": [{"name": "X"}]},
                        headers=tenant.headers).json()
    assert edited["status"] == "DRAFT"
    assert client.get(f"{url}/versions/{number}", headers=tenant.headers).json() == first

    explicit = client.post(f"{url}/versions", headers=tenant.headers)
    assert explicit.status_code == 201, explicit.text
    second = explicit.json()
    assert second["version_info"]["version_number"] == number + 1
    assert client.get(f"{url}/versions/{number}", headers=tenant.headers).json() == first
    assert client.get(f"{url}/versions/{number + 1}", headers=tenant.headers).json() == second
    assert client.get(f"{url}/versions/99", headers=tenant.headers).status_code == 404


def test_archive_and_state_rules(client, tenant):
    playbook_id = create(client, tenant).json()["id"]
    url = f"{PLAYBOOKS}/{playbook_id}"
    archived = client.post(f"{url}/archive", headers=tenant.headers)
    assert archived.status_code == 200
    assert archived.json()["status"] == "ARCHIVED"
    for response in (
        client.put(url, json={"name": "X"}, headers=tenant.headers),
        client.post(f"{url}/publish", headers=tenant.headers),
        client.post(f"{url}/archive", headers=tenant.headers),
    ):
        assert response.status_code == 422
        assert code(response) == "INVALID_STATE"


def test_publishing_says_what_is_missing(client, tenant):
    without_goal = create(client, tenant, goals=[]).json()["id"]
    response = client.post(f"{PLAYBOOKS}/{without_goal}/publish", headers=tenant.headers)
    assert response.status_code == 422
    assert "Goal" in response.json()["detail"]["message"]

    bare = {"workspace_id": tenant.workspace_id, "name": "No persona", "goals": [{"name": "G"}]}
    without_persona = client.post(PLAYBOOKS, json=bare, headers=tenant.headers).json()["id"]
    response = client.post(f"{PLAYBOOKS}/{without_persona}/publish", headers=tenant.headers)
    assert response.status_code == 422
    assert "Persona" in response.json()["detail"]["message"]


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        ({"name": "   "}, 400),
        ({"name": "x" * 256}, 422),
        ({"tone": "SHOUTING"}, 400),
        ({"persona_role": ""}, 400),
        ({"goals": [{"name": " "}]}, 400),
        ({"goals": [{"name": "G", "priority": 0}]}, 422),
        ({"rules": [{"name": "R", "action": ""}]}, 400),
        ({"transitions": [{"from_stage": "Greeting", "to_stage": "Nowhere"}]}, 400),
        ({"goals": [{"name": "G"}] * 101}, 422),
        ({"target_value": -1}, 422),
    ],
)
def test_bad_input_is_refused(client, tenant, fields, status):
    response = create(client, tenant, **fields)
    assert response.status_code == status, response.text


def test_other_tenants_and_anonymous_callers_are_refused(client, tenant, make_tenant):
    playbook_id = create(client, tenant).json()["id"]
    url = f"{PLAYBOOKS}/{playbook_id}"
    client.post(f"{url}/publish", headers=tenant.headers)
    stranger = make_tenant()
    requests = [
        ("GET", url, None),
        ("PUT", url, {"name": "Stolen"}),
        ("POST", f"{url}/publish", {}),
        ("POST", f"{url}/versions", {}),
        ("GET", f"{url}/versions/2", None),
        ("POST", f"{url}/archive", {}),
        ("GET", f"{PLAYBOOKS}?workspace_id={tenant.workspace_id}", None),
        ("POST", PLAYBOOKS, {"workspace_id": tenant.workspace_id, "name": "Planted"}),
    ]
    for method, path, body in requests:
        assert client.request(method, path, json=body).status_code == 401, (method, path)
        response = client.request(method, path, json=body, headers=stranger.headers)
        assert response.status_code == 404, (method, path)
    assert client.get(url, headers=tenant.headers).json()["name"] == "Sales"
    assert client.get(f"{PLAYBOOKS}/{uuid.uuid4()}", headers=tenant.headers).status_code == 404


def test_read_only_users_can_only_read(client, tenant, make_tenant):
    playbook_id = create(client, tenant).json()["id"]
    analyst = make_tenant(role="ANALYST", tenant=tenant)
    assert client.get(f"{PLAYBOOKS}/{playbook_id}", headers=analyst.headers).status_code == 200
    assert create(client, analyst).status_code == 403
