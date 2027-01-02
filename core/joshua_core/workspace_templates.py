"""Workspace templates: the whole setup of a new workspace, in one name.

A template holds the agent, the MCP servers, the repositories, the start notes,
the notify setting and the default title of a new workspace. A person picks one
in the new workspace dialog and the workspace starts with that setup, so nobody
ticks servers or adds repositories by hand (``docs/workspaces.md``).

- An admin writes a template. An admin is a person with the ``owner`` role:
  the role that opens Admin in the viewer. The admin routes are
  ``GET``/``POST /admin/workspace-templates``,
  ``POST /admin/workspace-templates/{name}`` and
  ``POST /admin/workspace-templates/{name}/remove``. The guard is
  ``authorize_templates``: an admin caller, or one of ``AUTH_CALLERS``, which
  is how the viewer serves the roster and the settings to the owner alone.
- A person reads ``GET /v1/workspaces/templates`` (``workspaces_api``), which
  lists the templates whose servers they may all use. A template they cannot
  use is not in their list.
- ``POST /v1/workspaces`` takes the ``name`` of a template. The server applies
  it: it checks the servers against the allow lists again, fills the
  placeholder, and writes the repositories and the notes.

``{person}`` is the one placeholder. It stands in a repository address and in
the notes, and it becomes the id of the person who makes the workspace, so
``gitlab.example.net/{person}/games`` becomes ``gitlab.example.net/alex/games``
for ``alex``.

A workspace keeps a copy of the setup and the name of its template, so a later
change of the template leaves it as it is, and a delete of the template leaves
every workspace made from it.

The routes log the caller and the name of a template, never the notes.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from typing import Any, Literal

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from joshua_shared.config import is_member
from joshua_shared.gateway_mcp import allowed_gateway_servers
from joshua_shared.log import get_logger
from joshua_shared.repo_address import normalize_repo_address
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from joshua_core.admin import authorize_templates
from joshua_core.agents import AGENT_SLUG_RE, KIND_WORKSPACE, list_agents, workspace_agent
from joshua_core.store.models import WORKSPACE_NOTIFY, WorkspaceTemplate

logger = get_logger("workspace_templates")

# The admin routes. The viewer proxies them under /api/v1/admin/templates.
ADMIN_TEMPLATES_PATH = "/admin/workspace-templates"
# The route a person reads, under /v1/workspaces (``workspaces_api``).
TEMPLATES_ROUTE = "templates"

# The placeholder a repository and the notes may hold: the id of the person who
# makes the workspace.
PERSON_PLACEHOLDER = "{person}"

# The role of an admin: the one role that opens Admin in the viewer, and the
# one role that writes a template.
ADMIN_ROLE = "owner"

# What a name may be: a short line a person reads in the dialog. It holds no
# slash, so it names the template in the path of an admin route.
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,59}$")
NAME_MAX = 60
DESCRIPTION_MAX = 400
TITLE_MAX = 200
NOTES_MAX = 16_000
REPOSITORY_MAX = 1000
MAX_SERVERS = 100
MAX_REPOSITORIES = 50

Notify = Literal["none", "questions", "questions+finishes"]
assert Notify.__args__ == WORKSPACE_NOTIFY  # type: ignore[attr-defined]

# What the admin routes say when they refuse.
BAD_NAME = (
    "A name starts with a letter or a digit and holds letters, digits, spaces,"
    " dots, dashes and underscores."
)


class TemplateBody(BaseModel):
    """One template, as an admin writes it. The same body makes and changes
    one: a change sends the fields it changes and nothing else."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=NAME_MAX)
    description: str | None = Field(default=None, max_length=DESCRIPTION_MAX)
    # The slug of an agent of kind ``workspace``, or "" for none.
    agent: str | None = Field(default=None, max_length=64)
    servers: list[str] | None = Field(default=None, max_length=MAX_SERVERS)
    repositories: list[str] | None = Field(default=None, max_length=MAX_REPOSITORIES)
    notes: str | None = Field(default=None, max_length=NOTES_MAX)
    # None is the default of the instance.
    notify: Notify | None = None
    title: str | None = Field(default=None, max_length=TITLE_MAX)


def _dedupe(names: Collection[str]) -> list[str]:
    """The names in order, trimmed, with no empty one and no duplicate."""
    return list(dict.fromkeys(name.strip() for name in names if name.strip()))


def fill(text: str, person_id: str) -> str:
    """``text`` with ``{person}`` filled in with the id of the person."""
    return text.replace(PERSON_PLACEHOLDER, person_id)


def may_use(settings: Any, person_id: str, template: WorkspaceTemplate) -> bool:
    """Whether this person may use every server of this template.

    The check is the allow list of each server, the one the gateway applies
    (``joshua_shared.gateway_mcp``), with the identity of that person. A
    template with no server is everybody's.
    """
    reach = set(allowed_gateway_servers(settings, person_id))
    return all(server in reach for server in template.servers)


def for_person(
    settings: Any, person_id: str, templates: Collection[WorkspaceTemplate]
) -> list[WorkspaceTemplate]:
    """The templates this person may use, in the order they came."""
    return [t for t in templates if may_use(settings, person_id, t)]


def reach_outside_admins(settings: Any) -> set[str] | None:
    """The servers that at least one person outside the admins may use.

    The editor of the Templates page warns about every other server: a
    template that holds one is a template a member never sees. None says that
    the instance has no person outside the admins, so there is nothing to warn
    about.
    """
    people = [p for p in settings.people if is_member(p.role) and p.role != ADMIN_ROLE]
    if not people:
        return None
    reach: set[str] = set()
    for person in people:
        reach |= set(allowed_gateway_servers(settings, person.id))
    return reach


def template_json(template: WorkspaceTemplate) -> dict[str, Any]:
    """One template as the viewer reads it."""
    return {
        "name": template.name,
        "description": template.description,
        "agent": template.agent,
        "servers": list(template.servers),
        "repositories": list(template.repositories),
        "notes": template.notes,
        "notify": template.notify,
        "title": template.title,
    }


def refuse_servers(
    settings: Any, person_id: str, template: WorkspaceTemplate
) -> JSONResponse | None:
    """422 when this person may not use a server of this template, else None.

    The create checks this again, whatever the dialog showed: an allow list
    can change between the open of the dialog and the create. The whole
    workspace is refused and the ``detail`` names the server, because a
    workspace with fewer servers is not the setup the person picked.
    """
    reach = set(allowed_gateway_servers(settings, person_id))
    lacking = [server for server in template.servers if server not in reach]
    if not lacking:
        return None
    names = ", ".join(lacking)
    word = "server" if len(lacking) == 1 else "servers"
    return JSONResponse(
        {
            "error": "invalid request",
            "detail": (
                f"The template {template.name} uses the {word} {names},"
                " which you cannot use. Pick another template."
            ),
        },
        status_code=422,
    )


def repositories_of(template: WorkspaceTemplate, person_id: str) -> tuple[list[str], str]:
    """``(addresses, refusal)`` of the repositories of a template.

    Each address takes the placeholder and then the check a repository of a
    person goes through (``joshua_shared.repo_address``), so a template adds no
    repository that a person could not add by hand. The refusal is the
    ``detail`` of a 422 and names the repository that failed; the whole
    workspace is refused then, and no repository is written.
    """
    addresses: list[str] = []
    for raw in template.repositories:
        filled = fill(raw, person_id).strip()
        address = normalize_repo_address(filled)
        if not address:
            return [], f"The repository {raw} of the template {template.name} is not an address."
        if address not in addresses:
            addresses.append(address)
    return addresses, ""


def check_agent(agent: str) -> str:
    """The refusal of an ``agent`` that is not an agent of the library of kind
    ``workspace``, or ``""``. An empty slug is no agent."""
    if not agent:
        return ""
    if not AGENT_SLUG_RE.match(agent) or workspace_agent(agent) is None:
        return f"unknown agent: {agent}"
    return ""


def _invalid(exc: ValidationError) -> JSONResponse:
    detail = exc.errors(include_url=False, include_input=False, include_context=False)
    return JSONResponse({"error": "invalid request", "detail": detail}, status_code=400)


def _error(detail: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": "invalid request", "detail": detail}, status_code=status)


async def _body(request: Request) -> tuple[JSONResponse | None, TemplateBody | None]:
    try:
        body = TemplateBody.model_validate_json(await request.body())
    except ValidationError as exc:
        return _invalid(exc), None
    if body.name is not None and not NAME_RE.match(body.name.strip()):
        return _error(BAD_NAME), None
    if body.agent is not None and (refusal := check_agent(body.agent.strip())):
        return _error(refusal), None
    return None, body


def _fields(body: TemplateBody) -> dict[str, Any]:
    """The fields of the body that were sent, ready for the store."""
    fields = body.model_dump(exclude_unset=True)
    for key in ("name", "description", "agent", "notes", "title"):
        if key in fields:
            fields[key] = (fields[key] or "").strip()
    for key in ("servers", "repositories"):
        if key in fields:
            fields[key] = _dedupe(fields[key] or [])
    return fields


def build_templates_router() -> APIRouter:
    """The admin routes of the templates. A person who is not an admin never
    reaches them: the viewer serves them to the owner alone, and the guard
    refuses every other fleet identity."""
    router = APIRouter()

    @router.get(ADMIN_TEMPLATES_PATH)
    async def list_templates(request: Request):  # type: ignore[no-untyped-def]
        """Every template, with the count of the workspaces made from it, the
        MCP servers of the instance, and the agents a template may pick.

        Each server says whether a person outside the admins may ``use`` it.
        The editor warns about a server of a template that none of them may
        use, and saves it all the same.
        """
        denied = authorize_templates(request)
        if denied is not None:
            return denied
        ctx = request.app.state.ctx
        settings = ctx.settings
        rows = await ctx.repo.list_workspace_templates()
        counts = await ctx.repo.workspaces_per_template()
        reach = reach_outside_admins(settings)
        return JSONResponse(
            {
                "templates": [
                    {**template_json(row), "workspaces": counts.get(row.name, 0)} for row in rows
                ],
                "servers": [
                    {
                        "name": name,
                        "description": (server.description or "").strip() or name,
                        "usable": reach is None or name in reach,
                    }
                    for name, server in settings.mcp.items()
                ],
                "agents": [
                    {"slug": agent.slug, "name": agent.name, "description": agent.description}
                    for agent in list_agents(KIND_WORKSPACE)
                ],
            }
        )

    @router.post(ADMIN_TEMPLATES_PATH)
    async def add_template(request: Request):  # type: ignore[no-untyped-def]
        """Make one template. A name another template holds is 409."""
        denied = authorize_templates(request)
        if denied is not None:
            return denied
        refused, body = await _body(request)
        if refused is not None:
            return refused
        assert body is not None
        fields = _fields(body)
        if not fields.get("name"):
            return _error("A template needs a name.")
        try:
            template = await request.app.state.ctx.repo.create_workspace_template(**fields)
        except psycopg.errors.UniqueViolation:
            return JSONResponse(
                {
                    "error": "invalid request",
                    "detail": f"A template called {fields['name']} exists.",
                },
                status_code=409,
            )
        logger.info({"message": "template written", "template": template.name})
        return JSONResponse({"template": template_json(template)}, status_code=201)

    @router.post(ADMIN_TEMPLATES_PATH + "/{name}")
    async def change_template(name: str, request: Request):  # type: ignore[no-untyped-def]
        """Change one template. A workspace made from it does not change."""
        denied = authorize_templates(request)
        if denied is not None:
            return denied
        refused, body = await _body(request)
        if refused is not None:
            return refused
        assert body is not None
        fields = _fields(body)
        if "name" in fields and not fields["name"]:
            return _error("A template needs a name.")
        try:
            template = await request.app.state.ctx.repo.update_workspace_template(name, **fields)
        except psycopg.errors.UniqueViolation:
            return JSONResponse(
                {
                    "error": "invalid request",
                    "detail": f"A template called {fields.get('name', name)} exists.",
                },
                status_code=409,
            )
        if template is None:
            return JSONResponse({"error": f"unknown template {name}"}, status_code=404)
        logger.info({"message": "template changed", "template": template.name})
        return JSONResponse({"template": template_json(template)})

    @router.post(ADMIN_TEMPLATES_PATH + "/{name}/remove")
    async def remove_template(name: str, request: Request):  # type: ignore[no-untyped-def]
        """Delete one template. Every workspace made from it stays as it is."""
        denied = authorize_templates(request)
        if denied is not None:
            return denied
        removed = await request.app.state.ctx.repo.delete_workspace_template(name)
        if not removed:
            return JSONResponse({"error": f"unknown template {name}"}, status_code=404)
        logger.info({"message": "template deleted", "template": name})
        return JSONResponse({"removed": True, "name": name})

    return router
