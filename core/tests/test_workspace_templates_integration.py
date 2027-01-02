"""Workspace templates against the real Postgres store and the real routes.

It covers the store of a template, the list a person reads (filtered by the
servers they may use), the create that applies a template, the check of the
servers at the create, the placeholder in a repository and in the notes, and
the rule that a change or a delete of a template leaves the workspaces made
from it as they are.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from joshua_core.workspace_notes import read_notes
from joshua_core.workspace_templates import ADMIN_TEMPLATES_PATH, build_templates_router
from joshua_core.workspaces_api import build_workspaces_router
from joshua_shared import config as config_module
from joshua_shared.layout import agent_path

pytestmark = pytest.mark.integration

VIEWER = "viewer-token"
LAPTOP = "laptop-token"
CHANNELS = "channels-token"

CONFIG = """
name: Test House
timezone: America/New_York
people:
  - id: alex
    name: Alex
    role: member
  - id: mia
    name: Mia
    role: member
  - id: robin
    name: Robin
    role: owner
mcp:
  tasks:
    type: http
    url: "http://tasks/mcp"
    description: Tasks and projects
  private:
    type: http
    url: "http://p/mcp"
    allow:
      - mia
"""


@pytest.fixture(autouse=True)
def _tokens(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("JOSHUA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("JOSHUA_TOKEN_VIEWER", VIEWER)
    monkeypatch.setenv("JOSHUA_TOKEN_LAPTOP", LAPTOP)
    monkeypatch.setenv("JOSHUA_TOKEN_CHANNELS", CHANNELS)
    monkeypatch.delenv("ADMIN_CALLERS", raising=False)
    # One agent of the library, so a template may name it.
    path = agent_path("reviewer", tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\nname: Reviewer\ndescription: Reads a diff.\n"
        "kind: workspace\ntools: []\n---\n\nRead.\n"
    )


@pytest.fixture
async def seeded(repo):
    await repo.upsert_person("alex", "Alex", "member")
    await repo.upsert_person("mia", "Mia", "member")
    yield repo
    async with repo._db.pool.connection() as conn:
        await conn.execute("TRUNCATE people, channels, workspace_templates CASCADE")


@pytest.fixture
async def client(seeded):
    settings = config_module.parse(CONFIG, env={}, source="<test>")
    app = FastAPI()
    app.state.ctx = SimpleNamespace(
        settings=settings,
        repo=seeded,
        manager=SimpleNamespace(workspace_block=None, pending_for=lambda conversation_id: None),
    )
    app.include_router(build_workspaces_router())
    app.include_router(build_templates_router())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://core"
    ) as c:
        yield c


def _h(token: str = VIEWER) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _write(client, **body: Any) -> dict[str, Any]:
    body.setdefault("name", "Code review")
    resp = await client.post(ADMIN_TEMPLATES_PATH, headers=_h(LAPTOP), json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()["template"]


async def _templates(client, person: str = "alex") -> list[dict[str, Any]]:
    resp = await client.get("/v1/workspaces/templates", params={"person": person}, headers=_h())
    assert resp.status_code == 200, resp.text
    return resp.json()["templates"]


# --- the store ---------------------------------------------------------------


async def test_the_store_writes_reads_changes_and_deletes_a_template(seeded) -> None:
    made = await seeded.create_workspace_template(
        "Code review",
        description="One repository.",
        agent="reviewer",
        servers=["tasks"],
        repositories=["gitlab.example.net/{person}/games"],
        notes="## Rules",
        notify="questions",
        title="Review",
    )
    assert made.servers == ("tasks",) and made.notify == "questions"
    assert (await seeded.get_workspace_template("Code review")) == made
    assert [t.name for t in await seeded.list_workspace_templates()] == ["Code review"]

    changed = await seeded.update_workspace_template("Code review", servers=["tasks", "private"])
    assert changed.servers == ("tasks", "private")
    # A name another template holds is refused by the unique index.
    import psycopg

    await seeded.create_workspace_template("Meal plan")
    with pytest.raises(psycopg.errors.UniqueViolation):
        await seeded.update_workspace_template("Meal plan", name="Code review")
    with pytest.raises(ValueError):
        await seeded.update_workspace_template("Code review", nothing=1)

    assert await seeded.delete_workspace_template("Code review") is True
    assert await seeded.delete_workspace_template("Code review") is False
    assert await seeded.get_workspace_template("Code review") is None


async def test_the_schema_refuses_a_notify_and_an_agent_it_does_not_know(seeded) -> None:
    import psycopg

    with pytest.raises(psycopg.errors.CheckViolation):
        await seeded.create_workspace_template("Bad notify", notify="always")
    with pytest.raises(psycopg.errors.CheckViolation):
        await seeded.create_workspace_template("Bad agent", agent="Not a slug")


# --- the list of a person ----------------------------------------------------


async def test_a_person_sees_only_the_templates_whose_servers_they_may_use(client) -> None:
    await _write(client, name="Open", servers=["tasks"])
    await _write(client, name="Closed", servers=["tasks", "private"])

    # `private` is mia's alone, so alex does not see the template that holds it.
    assert [t["name"] for t in await _templates(client, "alex")] == ["Open"]
    assert [t["name"] for t in await _templates(client, "mia")] == ["Closed", "Open"]


async def test_the_admin_list_counts_the_workspaces_made_from_each_template(client) -> None:
    await _write(client, name="Open", servers=["tasks"])
    await _write(client, name="Meal plan")
    for title in ("First", "Second"):
        resp = await client.post(
            "/v1/workspaces",
            params={"person": "alex"},
            headers=_h(),
            json={"title": title, "template": "Open"},
        )
        assert resp.status_code == 201, resp.text

    body = (await client.get(ADMIN_TEMPLATES_PATH, headers=_h(LAPTOP))).json()
    counts = {t["name"]: t["workspaces"] for t in body["templates"]}
    assert counts == {"Meal plan": 0, "Open": 2}


# --- the create --------------------------------------------------------------


async def test_a_create_from_a_template_fills_every_field_and_the_placeholder(
    client, seeded
) -> None:
    await _write(
        client,
        name="Games",
        agent="reviewer",
        servers=["tasks"],
        repositories=["gitlab.example.net/{person}/games", "https://github.com/Owner/Core.git"],
        notes="## Rules\n- the wiki of {person}",
        notify="questions",
        title="A new game",
    )

    resp = await client.post(
        "/v1/workspaces", params={"person": "alex"}, headers=_h(), json={"template": "Games"}
    )
    assert resp.status_code == 201, resp.text
    made = resp.json()
    # The title of the template, its agent, its servers and its notify setting.
    assert made["title"] == "A new game" and made["slug"] == "a-new-game"
    assert made["agent"] == "reviewer" and made["servers"] == ["tasks"]
    assert made["notify"] == "questions"
    # The workspace records the name of its template.
    assert made["template"] == "Games"

    workspace = await seeded.get_workspace(made["id"])
    assert read_notes(workspace) == "## Rules\n- the wiki of alex"
    repos = [i for i in await seeded.list_workspace_items(made["id"]) if i.kind == "repo"]
    assert sorted(i.ref for i in repos) == [
        "github.com/owner/core",
        "gitlab.example.net/alex/games",
    ]
    assert all(i.state == "live" and i.added_by == "person" for i in repos)
    # Another person fills another id in.
    second = await client.post(
        "/v1/workspaces", params={"person": "mia"}, headers=_h(), json={"template": "Games"}
    )
    mine = await seeded.get_workspace(second.json()["id"])
    assert read_notes(mine) == "## Rules\n- the wiki of mia"
    refs = [i.ref for i in await seeded.list_workspace_items(mine.id) if i.kind == "repo"]
    assert "gitlab.example.net/mia/games" in refs


async def test_a_field_the_body_sends_wins_over_the_one_of_the_template(client) -> None:
    """The person changes a filled field in the dialog before they create."""
    await _write(client, name="Games", agent="reviewer", servers=["tasks"], title="A new game")

    resp = await client.post(
        "/v1/workspaces",
        params={"person": "alex"},
        headers=_h(),
        json={"template": "Games", "title": "Mine", "agent": "", "servers": []},
    )
    assert resp.status_code == 201
    made = resp.json()
    assert made["title"] == "Mine" and made["agent"] == "" and made["servers"] == []
    assert made["template"] == "Games"


async def test_a_create_checks_the_servers_again_and_names_the_one_refused(client) -> None:
    """The allow lists can change between the dialog and the create, so the
    server checks them again and refuses the whole workspace."""
    await _write(client, name="Closed", servers=["tasks", "private"])

    refused = await client.post(
        "/v1/workspaces",
        params={"person": "alex"},
        headers=_h(),
        json={"title": "T", "template": "Closed"},
    )
    assert refused.status_code == 422
    assert "private" in refused.json()["detail"]
    # Nothing was made with fewer servers.
    listing = (await client.get("/v1/workspaces", params={"person": "alex"}, headers=_h())).json()
    assert listing["workspaces"] == []
    # The person who may use it gets the workspace.
    allowed = await client.post(
        "/v1/workspaces",
        params={"person": "mia"},
        headers=_h(),
        json={"title": "T", "template": "Closed"},
    )
    assert allowed.status_code == 201
    assert allowed.json()["servers"] == ["tasks", "private"]


async def test_a_create_refuses_an_unknown_template_and_a_bad_repository(client) -> None:
    unknown = await client.post(
        "/v1/workspaces",
        params={"person": "alex"},
        headers=_h(),
        json={"title": "T", "template": "Nope"},
    )
    assert unknown.status_code == 422 and "unknown template" in unknown.json()["detail"]

    await _write(client, name="Broken", repositories=["/"])
    bad = await client.post(
        "/v1/workspaces",
        params={"person": "alex"},
        headers=_h(),
        json={"title": "T", "template": "Broken"},
    )
    assert bad.status_code == 422 and "Broken" in bad.json()["detail"]
    listing = (await client.get("/v1/workspaces", params={"person": "alex"}, headers=_h())).json()
    assert listing["workspaces"] == []


async def test_a_create_with_no_template_is_the_workspace_of_today(client) -> None:
    resp = await client.post(
        "/v1/workspaces", params={"person": "alex"}, headers=_h(), json={"title": "By hand"}
    )
    assert resp.status_code == 201 and resp.json()["template"] == ""
    # A title is still required.
    assert (
        await client.post(
            "/v1/workspaces", params={"person": "alex"}, headers=_h(), json={"title": " "}
        )
    ).status_code == 422


# --- a change and a delete of a template -------------------------------------


async def test_a_change_or_a_delete_of_a_template_leaves_a_workspace_as_it_is(
    client, seeded
) -> None:
    await _write(client, name="Games", servers=["tasks"], notes="## Rules", title="A new game")
    made = (
        await client.post(
            "/v1/workspaces", params={"person": "alex"}, headers=_h(), json={"template": "Games"}
        )
    ).json()

    changed = await client.post(
        f"{ADMIN_TEMPLATES_PATH}/Games",
        headers=_h(LAPTOP),
        json={"servers": [], "notes": "## Other", "title": "Another game"},
    )
    assert changed.status_code == 200
    gone = await client.post(f"{ADMIN_TEMPLATES_PATH}/Games/remove", headers=_h(LAPTOP))
    assert gone.status_code == 200

    still = await client.get(
        f"/v1/workspaces/{made['id']}", params={"person": "alex"}, headers=_h()
    )
    assert still.status_code == 200
    body = still.json()
    assert body["servers"] == ["tasks"] and body["title"] == "A new game"
    assert body["template"] == "Games"
    workspace = await seeded.get_workspace(made["id"])
    assert read_notes(workspace) == "## Rules"


async def test_a_caller_that_is_not_an_admin_is_refused_on_every_admin_route(client) -> None:
    await _write(client, name="Games")
    calls = [
        ("GET", ADMIN_TEMPLATES_PATH, None),
        ("POST", ADMIN_TEMPLATES_PATH, {"name": "Another"}),
        ("POST", f"{ADMIN_TEMPLATES_PATH}/Games", {"title": "T"}),
        ("POST", f"{ADMIN_TEMPLATES_PATH}/Games/remove", None),
    ]
    for method, path, body in calls:
        kwargs = {"json": body} if body is not None else {}
        nobody = await client.request(method, path, **kwargs)
        assert nobody.status_code == 401, path
        refused = await client.request(method, path, headers=_h(CHANNELS), **kwargs)
        assert refused.status_code == 403, path
    assert [t["name"] for t in await _templates(client)] == ["Games"]
