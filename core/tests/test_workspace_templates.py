"""Workspace templates: the access filter, the placeholder, and the admin gate.

The store is a fake here, so these tests are offline: the repo of the routes
holds the templates in a dict. ``test_workspaces_integration`` covers the same
routes against the real Postgres store, the create that applies a template, and
the refusal at the create.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from joshua_core.store.models import WorkspaceTemplate
from joshua_core.workspace_templates import (
    ADMIN_TEMPLATES_PATH,
    PERSON_PLACEHOLDER,
    build_templates_router,
    fill,
    for_person,
    may_use,
    reach_outside_admins,
    refuse_servers,
    repositories_of,
    template_json,
)
from joshua_shared import config as config_module
from starlette.testclient import TestClient

LAPTOP = "laptop-token"
VIEWER = "viewer-token"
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
  admin-only:
    type: http
    url: "http://a/mcp"
    allow:
      - robin
"""


def _settings(text: str = CONFIG):
    return config_module.parse(text, env={}, source="<test>")


def _template(**over: Any) -> WorkspaceTemplate:
    fields: dict[str, Any] = {
        "id": "11111111-1111-1111-1111-111111111111",
        "name": "Code review",
        "description": "One repository and the review rules.",
        "agent": "",
        "servers": ("tasks",),
        "repositories": (),
        "notes": "",
        "notify": None,
        "title": "",
    }
    fields.update(over)
    return WorkspaceTemplate(**fields)


class FakeRepo:
    """As much of the store as the admin routes read."""

    def __init__(self, templates: list[WorkspaceTemplate] | None = None) -> None:
        self.templates = {t.name: t for t in (templates or [])}
        self.counts: dict[str, int] = {}

    async def list_workspace_templates(self) -> list[WorkspaceTemplate]:
        return [self.templates[name] for name in sorted(self.templates)]

    async def workspaces_per_template(self) -> dict[str, int]:
        return dict(self.counts)

    async def get_workspace_template(self, name: str) -> WorkspaceTemplate | None:
        return self.templates.get(name)

    async def create_workspace_template(self, **fields: Any) -> WorkspaceTemplate:
        template = _template(**fields)
        self.templates[template.name] = template
        return template

    async def update_workspace_template(
        self, current: str, **fields: Any
    ) -> WorkspaceTemplate | None:
        found = self.templates.get(current)
        if found is None:
            return None
        del self.templates[current]
        changed = _template(**{**template_json(found), "id": found.id, **fields})
        self.templates[changed.name] = changed
        return changed

    async def delete_workspace_template(self, name: str) -> bool:
        return self.templates.pop(name, None) is not None


@pytest.fixture
def client(monkeypatch, tmp_path) -> TestClient:
    monkeypatch.setenv("JOSHUA_TOKEN_LAPTOP", LAPTOP)
    monkeypatch.setenv("JOSHUA_TOKEN_VIEWER", VIEWER)
    monkeypatch.setenv("JOSHUA_TOKEN_CHANNELS", CHANNELS)
    monkeypatch.setenv("JOSHUA_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("ADMIN_CALLERS", raising=False)
    repo = FakeRepo([_template()])
    repo.counts["Code review"] = 2
    app = FastAPI()
    app.state.ctx = SimpleNamespace(settings=_settings(), repo=repo)
    app.include_router(build_templates_router())
    tc = TestClient(app)
    tc.repo = repo  # type: ignore[attr-defined]
    return tc


def _h(token: str = LAPTOP) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# --- the access filter -------------------------------------------------------


def test_a_person_sees_only_the_templates_whose_servers_they_may_all_use() -> None:
    settings = _settings()
    open_one = _template(name="Open", servers=("tasks",))
    closed = _template(name="Closed", servers=("tasks", "private"))
    empty = _template(name="Empty", servers=())

    assert may_use(settings, "alex", open_one) is True
    assert may_use(settings, "alex", closed) is False
    assert may_use(settings, "mia", closed) is True
    # A template with no server is everybody's.
    assert may_use(settings, "alex", empty) is True

    mine = for_person(settings, "alex", [open_one, closed, empty])
    assert [t.name for t in mine] == ["Open", "Empty"]
    theirs = for_person(settings, "mia", [open_one, closed, empty])
    assert [t.name for t in theirs] == ["Open", "Closed", "Empty"]


def test_a_server_no_member_may_use_is_named_and_an_instance_of_admins_warns_of_none() -> None:
    reach = reach_outside_admins(_settings())
    assert reach is not None
    # `admin-only` is the owner's alone, so no member reaches it.
    assert "tasks" in reach and "private" in reach and "admin-only" not in reach
    # An instance whose only person is an admin has nobody to warn about.
    only_admin = CONFIG.split("  - id: alex")[0] + (
        "  - id: robin\n    name: Robin\n    role: owner\n"
    )
    assert reach_outside_admins(_settings(only_admin)) is None


def test_the_create_checks_the_servers_again_and_names_the_one_refused() -> None:
    settings = _settings()
    closed = _template(name="Closed", servers=("tasks", "private"))
    assert refuse_servers(settings, "mia", closed) is None
    refused = refuse_servers(settings, "alex", closed)
    assert refused is not None and refused.status_code == 422
    assert b"private" in refused.body
    assert b"Closed" in refused.body


# --- the placeholder ---------------------------------------------------------


def test_the_placeholder_becomes_the_person_in_a_repository_and_in_the_notes() -> None:
    assert PERSON_PLACEHOLDER == "{person}"
    notes = f"## Rules\n- the wiki of {PERSON_PLACEHOLDER}\n"
    assert fill(notes, "alex") == "## Rules\n- the wiki of alex\n"

    template = _template(
        repositories=(
            f"gitlab.example.net/{PERSON_PLACEHOLDER}/games",
            "https://github.com/Owner/Core.git",
        )
    )
    addresses, refusal = repositories_of(template, "alex")
    assert refusal == ""
    # Each address is stored in the one spelling a repository item holds.
    assert addresses == ["gitlab.example.net/alex/games", "github.com/owner/core"]


def test_a_repository_that_is_not_an_address_refuses_the_whole_workspace() -> None:
    template = _template(repositories=("   ",))
    addresses, refusal = repositories_of(template, "alex")
    assert addresses == [] and "is not an address" in refusal


# --- the admin routes --------------------------------------------------------


def test_the_admin_routes_refuse_a_caller_that_is_not_an_admin(client) -> None:
    calls = [
        ("get", ADMIN_TEMPLATES_PATH, None),
        ("post", ADMIN_TEMPLATES_PATH, {"name": "Another"}),
        ("post", f"{ADMIN_TEMPLATES_PATH}/Code%20review", {"title": "T"}),
        ("post", f"{ADMIN_TEMPLATES_PATH}/Code%20review/remove", None),
    ]
    for verb, path, body in calls:
        kwargs = {"json": body} if body is not None else {}
        # No bearer at all.
        assert getattr(client, verb)(path, **kwargs).status_code == 401, path
        # A fleet identity that is neither an admin caller nor an auth caller.
        refused = getattr(client, verb)(path, headers=_h(CHANNELS), **kwargs)
        assert refused.status_code == 403, path
    # Nothing was written or deleted.
    assert sorted(client.repo.templates) == ["Code review"]


def test_the_viewer_reaches_the_admin_routes_as_an_auth_caller(client) -> None:
    """The viewer serves the Templates page to the owner alone, so core admits
    it here as it admits it on the roster."""
    assert client.get(ADMIN_TEMPLATES_PATH, headers=_h(VIEWER)).status_code == 200


def test_the_list_gives_the_count_the_servers_and_the_agents(client) -> None:
    body = client.get(ADMIN_TEMPLATES_PATH, headers=_h()).json()
    assert [t["name"] for t in body["templates"]] == ["Code review"]
    assert body["templates"][0]["workspaces"] == 2
    assert body["templates"][0]["servers"] == ["tasks"]
    # Every configured server, each with whether a member may use it.
    assert body["servers"] == [
        {"name": "tasks", "description": "Tasks and projects", "usable": True},
        {"name": "private", "description": "private", "usable": True},
        {"name": "admin-only", "description": "admin-only", "usable": False},
    ]
    assert body["agents"] == []


def test_the_routes_make_change_and_delete_a_template(client) -> None:
    made = client.post(
        ADMIN_TEMPLATES_PATH,
        headers=_h(),
        json={
            "name": "Games",
            "description": "A game of my own.",
            "servers": ["tasks", "tasks"],
            "repositories": [f"gitlab.example.net/{PERSON_PLACEHOLDER}/games"],
            "notes": "## Rules",
            "notify": "questions",
            "title": "A new game",
        },
    )
    assert made.status_code == 201
    assert made.json()["template"]["servers"] == ["tasks"]
    assert made.json()["template"]["notify"] == "questions"

    changed = client.post(
        f"{ADMIN_TEMPLATES_PATH}/Games", headers=_h(), json={"description": "Another line."}
    )
    assert changed.status_code == 200
    assert changed.json()["template"]["description"] == "Another line."

    gone = client.post(f"{ADMIN_TEMPLATES_PATH}/Games/remove", headers=_h())
    assert gone.status_code == 200 and gone.json() == {"removed": True, "name": "Games"}
    assert sorted(client.repo.templates) == ["Code review"]


def test_an_unknown_template_is_404_and_a_bad_name_is_400(client) -> None:
    assert client.post(f"{ADMIN_TEMPLATES_PATH}/Nope", headers=_h(), json={}).status_code == 404
    assert client.post(f"{ADMIN_TEMPLATES_PATH}/Nope/remove", headers=_h()).status_code == 404
    bad = client.post(ADMIN_TEMPLATES_PATH, headers=_h(), json={"name": "no/slashes"})
    assert bad.status_code == 400
    assert client.post(ADMIN_TEMPLATES_PATH, headers=_h(), json={}).status_code == 400
    assert (
        client.post(
            ADMIN_TEMPLATES_PATH, headers=_h(), json={"name": "X", "notify": "always"}
        ).status_code
        == 400
    )
    assert (
        client.post(
            ADMIN_TEMPLATES_PATH, headers=_h(), json={"name": "X", "agent": "nobody"}
        ).status_code
        == 400
    )
    assert (
        client.post(
            ADMIN_TEMPLATES_PATH, headers=_h(), json={"name": "X", "unknown": 1}
        ).status_code
        == 400
    )
