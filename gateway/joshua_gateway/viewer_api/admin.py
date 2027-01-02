"""The JSON routes of the Admin area: the roster and the settings of the instance.

Core owns the roster, every secret, and the settings, so each route here is a
call to core with ``CORE_URL`` and ``JOSHUA_TOKEN_VIEWER``. The viewer calls
core's ``/admin/people`` and ``/admin/settings`` routes with its own fleet
token, as the identity ``viewer``. Core admits it there because ``viewer`` is
in core's ``AUTH_CALLERS``, the callers of ``/auth/*``.

- ``GET /api/v1/admin/users`` — the roster of ``joshua.yaml``, with
  ``has_secret`` for each person from core's ``GET /auth/people``.
- ``POST /api/v1/admin/users`` — ``{id, name, handle?, role?, secret?}``: core's
  ``POST /admin/people`` adds the person, then ``POST /auth/secret/admin``
  gives them the secret they sign in with. ``secret_set`` says whether the
  second call happened and worked; a person added with no secret cannot sign
  in to the viewer, and the owner can set one later.
- ``POST /api/v1/admin/users/{id}/secret`` — ``{secret}``: set the secret of a
  person without their current one, for a first sign-in or a reset
  (``POST /auth/secret/admin``).
- ``POST /api/v1/admin/users/{id}/role`` — ``{role}``: core's
  ``POST /admin/people/{id}/role``.
- ``POST /api/v1/admin/users/{id}/remove`` — core's
  ``POST /admin/people/{id}/remove``.
- ``GET /api/v1/admin/settings?prefix=`` — the settings of the instance, by
  group, from core's ``GET /admin/settings``. A secret carries ``is_set`` and
  never a value.
- ``POST /api/v1/admin/settings`` — ``{key, value}``: core's
  ``POST /admin/settings``, with the signed-in person as the writer. Core
  knows which keys are secret, and answers 503 for a secret write with no
  ``JOSHUA_SETTINGS_KEY``.
- ``GET /api/v1/admin/templates`` — the workspace templates, each with the
  count of the workspaces made from it and the servers no person outside the
  admins may use, plus the MCP servers and the agents the editor offers, from
  core's ``GET /admin/workspace-templates``.
- ``POST /api/v1/admin/templates`` — make one template, core's
  ``POST /admin/workspace-templates``. A taken name is 409.
- ``POST /api/v1/admin/templates/{name}`` — change one template, core's
  ``POST /admin/workspace-templates/{name}``.
- ``POST /api/v1/admin/templates/{name}/remove`` — delete one template, core's
  ``POST /admin/workspace-templates/{name}/remove``. The workspaces made from
  it stay as they are.
- ``GET /api/v1/admin/update`` — the running release and the latest release,
  from core's ``GET /admin/update`` (``{current, latest, url, checked_at,
  error}``). Core keeps the answer for six hours, so a load of the page makes
  no call to GitHub. The route reports a newer release; it offers no upgrade.

Core refuses, with 409, a role change or a remove that leaves no owner.

Every route is the owner's: a person whose role is not ``owner`` gets 403, so
a member and a guest alike are refused before any call to core. A member role
is not enough here, because this is the roster. Every write checks the
``Origin`` header, as the other writes of the viewer do.

Core's status and JSON body go back as they are. With no ``CORE_URL`` or no
token the routes answer 503, and a core that cannot be reached is 503 too. No
answer and no log line carries a secret.
"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import quote

import httpx
from joshua_shared import config
from joshua_shared.config import Person
from joshua_shared.http import FleetClient
from joshua_shared.log import get_logger
from starlette.requests import Request
from starlette.responses import JSONResponse

from joshua_gateway.viewer_api.edit import _field, _fields, _origin_ok
from joshua_gateway.viewer_api.session import SECRET_MAX

logger = get_logger("viewer.admin")

CORE_URL_ENV = "CORE_URL"
VIEWER_TOKEN_ENV = "JOSHUA_TOKEN_VIEWER"
PEOPLE_PATH = "/admin/people"
AUTH_PEOPLE_PATH = "/auth/people"
SECRET_PATH = "/auth/secret/admin"
SETTINGS_PATH = "/admin/settings"
UPDATE_PATH = "/admin/update"
TEMPLATES_PATH = "/admin/workspace-templates"
TIMEOUT_S = 15.0

# The one role that manages the roster.
OWNER_ROLE = "owner"
# The role of a person the owner adds without naming one.
DEFAULT_ROLE = "member"

FORBIDDEN = "the roster is the owner's"
FORBIDDEN_SETTINGS = "the settings are the owner's"
FORBIDDEN_TEMPLATES = "the workspace templates are the owner's"
CROSS_SITE = "the request comes from another site"
NOT_CONFIGURED = "the roster is not configured on the Joshua side"
UNREACHABLE = "Joshua is unreachable"
BAD_BODY = "the body must be a JSON object"
NO_SECRET = "a secret is needed"
NO_KEY = "a setting key is needed"
SECRET_FAILED = "that person was added, and their secret was not set"


def _json(body: Any, status: int = 200) -> JSONResponse:
    from joshua_gateway import viewer  # ``viewer`` imports this package

    return JSONResponse(body, status_code=status, headers=viewer._NO_STORE)


def _error(message: str, status: int) -> JSONResponse:
    return _json({"error": message}, status)


def _guard(
    request: Request, person: Person, *, write: bool, refusal: str = FORBIDDEN
) -> JSONResponse | None:
    """The refusal of a request that is not the owner's, else None."""
    if person.role != OWNER_ROLE:
        return _error(refusal, 403)
    if write and not _origin_ok(request):
        return _error(CROSS_SITE, 403)
    return None


async def _call(method: str, path: str, body: Any = None) -> tuple[int, dict[str, Any]]:
    """One call to core: its status and its JSON object.

    A missing ``CORE_URL`` or token, a core that cannot be reached, and a body
    that is not a JSON object all give 503 with an ``error``, because the
    owner can do nothing here without core.
    """
    base, token = os.environ.get(CORE_URL_ENV), os.environ.get(VIEWER_TOKEN_ENV)
    if not base or not token:
        return 503, {"error": NOT_CONFIGURED}
    try:
        async with FleetClient(base, token, TIMEOUT_S) as client:
            response = await client.request(method, path, json=body)
    except httpx.HTTPError as exc:
        logger.warning({"message": "admin users: core unreachable", "error": type(exc).__name__})
        return 503, {"error": UNREACHABLE}
    try:
        answer: Any = response.json()
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        return 503, {"error": UNREACHABLE}
    return response.status_code, answer


def _target(request: Request) -> str:
    """The id of the person a route names in its path."""
    return request.path_params["id"]


async def users(request: Request, person: Person) -> JSONResponse:
    """The roster, and who of it can sign in.

    The names and the roles come from ``joshua.yaml``, which the viewer reads
    itself; core says which of those people hold a secret. An answer from core
    that does not hold the list of people is 503, so the page never says
    "nobody can sign in" because core said nothing.
    """
    denied = _guard(request, person, write=False)
    if denied is not None:
        return denied
    status, answer = await _call("GET", AUTH_PEOPLE_PATH)
    if status != 200:
        return _json(answer, status)
    people = answer.get("people")
    if not isinstance(people, list):
        logger.warning({"message": "admin users: core answered an unknown shape"})
        return _error(UNREACHABLE, 503)
    with_secret = {person_id for person_id in people if isinstance(person_id, str)}
    return _json(
        {
            "users": [
                {
                    "id": each.id,
                    "name": each.name,
                    "role": each.role,
                    "has_secret": each.id in with_secret,
                }
                for each in config.load().people
            ]
        }
    )


async def add(request: Request, person: Person) -> JSONResponse:
    """Add a person to the roster, and give them their secret.

    The two calls are core's: ``POST /admin/people`` and then
    ``POST /auth/secret/admin``. A refusal of the first one passes through and
    no secret is set. A refusal of the second one passes through too, with the
    person core already added, so the owner can set the secret again.
    """
    denied = _guard(request, person, write=True)
    if denied is not None:
        return denied
    fields = await _fields(request)
    if fields is None:
        return _error(BAD_BODY, 422)
    person_id = _field(fields, "id").strip()
    secret = _field(fields, "secret")[:SECRET_MAX]
    status, answer = await _call(
        "POST",
        PEOPLE_PATH,
        {
            "id": person_id,
            "name": _field(fields, "name").strip(),
            "handle": _field(fields, "handle").strip(),
            "role": _field(fields, "role").strip() or DEFAULT_ROLE,
        },
    )
    if status != 201:
        return _json(answer, status)
    logger.info({"message": "admin users: person added", "person": person_id})
    if not secret:
        return _json({**answer, "secret_set": False}, status)
    secret_status, secret_answer = await _call(
        "POST", SECRET_PATH, {"person": person_id, "new_secret": secret}
    )
    if secret_status != 200:
        logger.warning(
            {
                "message": "admin users: the secret of a new person was refused",
                "person": person_id,
                "status": secret_status,
            }
        )
        return _json({**answer, "secret_set": False, "error": SECRET_FAILED}, secret_status)
    return _json({**answer, "secret_set": True}, status)


async def set_secret(request: Request, person: Person) -> JSONResponse:
    """Set the secret of one person, without their current one.

    This is the first sign-in of a person the owner just added, and the reset
    of a person who lost theirs (core's ``POST /auth/secret/admin``).
    """
    denied = _guard(request, person, write=True)
    if denied is not None:
        return denied
    fields = await _fields(request)
    if fields is None:
        return _error(BAD_BODY, 422)
    secret = _field(fields, "secret")[:SECRET_MAX]
    if not secret:
        return _error(NO_SECRET, 400)
    target = _target(request)
    status, answer = await _call("POST", SECRET_PATH, {"person": target, "new_secret": secret})
    logger.info({"message": "admin users: secret set", "person": target, "status": status})
    return _json(answer, status)


async def set_role(request: Request, person: Person) -> JSONResponse:
    """Change the role of one person. Only the role changes."""
    denied = _guard(request, person, write=True)
    if denied is not None:
        return denied
    fields = await _fields(request)
    if fields is None:
        return _error(BAD_BODY, 422)
    target = _target(request)
    role = _field(fields, "role").strip()
    status, answer = await _call("POST", f"{PEOPLE_PATH}/{target}/role", {"role": role})
    logger.info(
        {"message": "admin users: role set", "person": target, "role": role, "status": status}
    )
    return _json(answer, status)


async def settings(request: Request, person: Person) -> JSONResponse:
    """The settings of the instance, by group, as core answers them.

    ``prefix`` names one group; with none, every group comes back. A secret
    carries ``is_set`` and never its value, so nothing of it reaches the
    browser.
    """
    denied = _guard(request, person, write=False, refusal=FORBIDDEN_SETTINGS)
    if denied is not None:
        return denied
    prefix = request.query_params.get("prefix", "").strip()
    path = f"{SETTINGS_PATH}?prefix={quote(prefix)}" if prefix else SETTINGS_PATH
    status, answer = await _call("GET", path)
    return _json(answer, status)


async def update(request: Request, person: Person) -> JSONResponse:
    """The running release and the latest release, as core answers them.

    Core reads the latest release of ``admin.update_repo`` from GitHub and
    keeps the answer for six hours, so a load of the page makes no call to
    GitHub. A check that did not reach GitHub carries an ``error`` line and
    the time of the last good check; the page says so in one line and retries
    nothing.
    """
    denied = _guard(request, person, write=False, refusal=FORBIDDEN_SETTINGS)
    if denied is not None:
        return denied
    status, answer = await _call("GET", UPDATE_PATH)
    return _json(answer, status)


async def save_setting(request: Request, person: Person) -> JSONResponse:
    """Write one setting, as the person who signed in.

    Core knows which keys exist and which of them are secret, so the body
    carries the key and the value alone. Core's status passes through: 400 for
    a key it does not know, and 503 for a secret write with no
    ``JOSHUA_SETTINGS_KEY``.
    """
    denied = _guard(request, person, write=True, refusal=FORBIDDEN_SETTINGS)
    if denied is not None:
        return denied
    fields = await _fields(request)
    if fields is None:
        return _error(BAD_BODY, 422)
    key = _field(fields, "key").strip()
    if not key:
        return _error(NO_KEY, 400)
    status, answer = await _call(
        "POST",
        SETTINGS_PATH,
        {"key": key, "value": _field(fields, "value"), "person": person.id},
    )
    logger.info({"message": "admin settings: setting written", "key": key, "status": status})
    return _json(answer, status)


def _template_name(request: Request) -> str:
    """The name of the template a route names in its path, for core's path."""
    return quote(request.path_params["name"], safe="")


async def templates(request: Request, person: Person) -> JSONResponse:
    """The workspace templates, as core answers them.

    Each template carries the count of the workspaces made from it and
    ``unusable``, the servers of it that no person outside the admins may use.
    The answer also holds the MCP servers and the agents the editor offers.
    """
    denied = _guard(request, person, write=False, refusal=FORBIDDEN_TEMPLATES)
    if denied is not None:
        return denied
    status, answer = await _call("GET", TEMPLATES_PATH)
    return _json(answer, status)


async def add_template(request: Request, person: Person) -> JSONResponse:
    """Make one workspace template. Core checks the name and the fields."""
    denied = _guard(request, person, write=True, refusal=FORBIDDEN_TEMPLATES)
    if denied is not None:
        return denied
    fields = await _fields(request)
    if fields is None:
        return _error(BAD_BODY, 422)
    status, answer = await _call("POST", TEMPLATES_PATH, fields)
    logger.info({"message": "admin templates: template written", "status": status})
    return _json(answer, status)


async def change_template(request: Request, person: Person) -> JSONResponse:
    """Change one workspace template. A workspace made from it stays as it is."""
    denied = _guard(request, person, write=True, refusal=FORBIDDEN_TEMPLATES)
    if denied is not None:
        return denied
    fields = await _fields(request)
    if fields is None:
        return _error(BAD_BODY, 422)
    path = f"{TEMPLATES_PATH}/{_template_name(request)}"
    status, answer = await _call("POST", path, fields)
    logger.info({"message": "admin templates: template changed", "status": status})
    return _json(answer, status)


async def remove_template(request: Request, person: Person) -> JSONResponse:
    """Delete one workspace template. The route takes no body."""
    denied = _guard(request, person, write=True, refusal=FORBIDDEN_TEMPLATES)
    if denied is not None:
        return denied
    path = f"{TEMPLATES_PATH}/{_template_name(request)}/remove"
    status, answer = await _call("POST", path)
    logger.info({"message": "admin templates: template deleted", "status": status})
    return _json(answer, status)


async def remove(request: Request, person: Person) -> JSONResponse:
    """Take one person off the roster: core drops their handles and secret.

    The route takes no body: the person is the one the path names.
    """
    denied = _guard(request, person, write=True)
    if denied is not None:
        return denied
    target = _target(request)
    status, answer = await _call("POST", f"{PEOPLE_PATH}/{target}/remove")
    logger.info({"message": "admin users: person removed", "person": target, "status": status})
    return _json(answer, status)
