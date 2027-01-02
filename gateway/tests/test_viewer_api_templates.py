"""Offline tests for the Templates routes of the viewer: the owner's templates.

Core is a ``httpx.MockTransport``. The tests cover each of the four routes for
an owner (the call to core, and the answer), the 403 of a member and of a guest
on every one of them, a cross-site write, a bad body, a missing or unreachable
core, and the sign-in.
"""

from __future__ import annotations

import json
import textwrap

import httpx
import pytest
from conftest import bad_cookie, core_stamp, signed_in
from joshua_gateway import viewer
from joshua_gateway.viewer_api import admin
from joshua_shared import config
from starlette.testclient import TestClient

SAM = signed_in("sam")
ALEX = signed_in("alex")
GUS = signed_in("gus")
BASE = "/api/v1/admin/templates"
CORE_BASE = "/admin/workspace-templates"

CONFIG = textwrap.dedent("""\
    name: Test
    timezone: America/New_York
    people:
      - id: sam
        name: Sam
        role: owner
      - id: alex
        name: Alex
      - id: gus
        name: Gus
        role: guest
    viewer:
      enabled: true
      users:
        sam: ${VIEWER_PW_SAM:-}
        alex: ${VIEWER_PW_ALEX:-}
        gus: ${VIEWER_PW_GUS:-}
    """)

TEMPLATE = {"name": "Code review", "servers": ["tasks"]}

# Every route, as a verb, a URL and a body. The read carries none.
ROUTES = (
    ("get", BASE, None),
    ("post", BASE, TEMPLATE),
    ("post", f"{BASE}/Code review", {"title": "Review"}),
    ("post", f"{BASE}/Code review/remove", None),
)


class Core:
    """Core's answer to each path the viewer calls here."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.answers: dict[str, httpx.Response] = {}
        self.unreachable = False

    def answer(self, path: str, response: httpx.Response) -> None:
        self.answers[path] = response

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.unreachable:
            raise httpx.ConnectError("no route")
        self.requests.append(request)
        path = request.url.path
        if path in self.answers:
            return self.answers[path]
        if path.endswith("/remove"):
            return httpx.Response(200, json={"removed": True, "name": "Code review"})
        if path == CORE_BASE and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "templates": [{**TEMPLATE, "workspaces": 2}],
                    "servers": [{"name": "tasks", "description": "Tasks", "usable": True}],
                    "agents": [],
                },
            )
        status = 201 if path == CORE_BASE else 200
        return httpx.Response(status, json={"template": TEMPLATE})


@pytest.fixture
def core() -> Core:
    return Core()


@pytest.fixture
def client(monkeypatch, tmp_path, core) -> TestClient:
    (tmp_path / "data/wiki").mkdir(parents=True)
    cfg = tmp_path / "joshua.yaml"
    cfg.write_text(CONFIG)
    monkeypatch.setenv(config.CONFIG_ENV_VAR, str(cfg))
    monkeypatch.setenv("JOSHUA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CORE_URL", "http://core.test")
    monkeypatch.setenv("JOSHUA_TOKEN_VIEWER", "viewer-token")
    core_stamp(monkeypatch)
    monkeypatch.setattr(config, "_cache", None)
    monkeypatch.setattr(config, "_cache_path", None)
    monkeypatch.setattr(config, "_cache_people_file_mtime", None)
    real = admin.FleetClient

    def fleet(base, token, timeout=15.0, **kw):
        return real(base, token, timeout, transport=httpx.MockTransport(core.handler))

    monkeypatch.setattr(admin, "FleetClient", fleet)
    return TestClient(viewer.build_app())


def _call(client: TestClient, verb: str, url: str, body, auth):
    kwargs = {"json": body} if body is not None else {}
    return client.request(verb.upper(), url, auth=auth, **kwargs)


def test_the_owner_reaches_core_on_every_route(client, core) -> None:
    """Each route calls core with its own method, path and body, and the fleet
    token of the viewer. The name of a template goes in the path, encoded."""
    calls = [
        ("get", BASE, None, ("GET", CORE_BASE, None)),
        ("post", BASE, TEMPLATE, ("POST", CORE_BASE, TEMPLATE)),
        (
            "post",
            f"{BASE}/Code review",
            {"title": "Review"},
            ("POST", f"{CORE_BASE}/Code%20review", {"title": "Review"}),
        ),
        (
            "post",
            f"{BASE}/Code review/remove",
            None,
            ("POST", f"{CORE_BASE}/Code%20review/remove", None),
        ),
    ]
    for verb, url, body, expected in calls:
        core.requests.clear()
        response = _call(client, verb, url, body, SAM)
        assert response.status_code in (200, 201), url
        assert response.headers["cache-control"] == "no-store"
        request = core.requests[-1]
        seen = (
            request.method,
            request.url.raw_path.decode(),
            json.loads(request.content) if request.content else None,
        )
        assert seen == expected, url
        assert request.headers["authorization"] == "Bearer viewer-token"


def test_the_list_carries_the_count_the_servers_and_the_agents(client, core) -> None:
    body = client.get(BASE, auth=SAM).json()
    assert body["templates"] == [{"name": "Code review", "servers": ["tasks"], "workspaces": 2}]
    assert body["servers"] == [{"name": "tasks", "description": "Tasks", "usable": True}]
    assert body["agents"] == []


def test_core_status_and_body_pass_through(client, core) -> None:
    core.answer(CORE_BASE, httpx.Response(409, json={"detail": "A template called X exists."}))
    response = client.post(BASE, json={"name": "X"}, auth=SAM)
    assert response.status_code == 409
    assert response.json() == {"detail": "A template called X exists."}
    core.answer(f"{CORE_BASE}/Nope/remove", httpx.Response(404, json={"error": "unknown"}))
    assert client.post(f"{BASE}/Nope/remove", auth=SAM).status_code == 404


def test_a_member_is_403_on_every_route_and_core_hears_nothing(client, core) -> None:
    for verb, url, body in ROUTES:
        response = _call(client, verb, url, body, ALEX)
        assert response.status_code == 403, url
        assert response.json()["error"] == admin.FORBIDDEN_TEMPLATES
    assert core.requests == []


def test_a_guest_is_403_on_every_route_and_core_hears_nothing(client, core) -> None:
    for verb, url, body in ROUTES:
        assert _call(client, verb, url, body, GUS).status_code == 403, url
    assert core.requests == []


def test_a_cross_site_write_is_403_but_a_read_is_not_checked(client, core) -> None:
    evil = {"Origin": "https://evil.example"}
    for verb, url, body in ROUTES[1:]:
        response = client.request(verb.upper(), url, json=body or {}, auth=SAM, headers=evil)
        assert response.status_code == 403, url
        assert response.json()["error"] == admin.CROSS_SITE
    assert core.requests == []
    assert client.get(BASE, auth=SAM, headers=evil).status_code == 200


def test_a_body_that_is_not_an_object_is_422(client, core) -> None:
    assert client.post(BASE, content=b"[1]", auth=SAM).status_code == 422
    assert client.post(f"{BASE}/Code review", content=b"nope", auth=SAM).status_code == 422
    assert core.requests == []


def test_an_unreachable_or_missing_core_is_503(client, core, monkeypatch) -> None:
    core.unreachable = True
    for verb, url, body in ROUTES:
        assert _call(client, verb, url, body, SAM).status_code == 503, url
    core.unreachable = False
    monkeypatch.delenv("CORE_URL")
    response = client.get(BASE, auth=SAM)
    assert response.status_code == 503
    assert response.json()["error"] == admin.NOT_CONFIGURED
    assert core.requests == []


def test_the_routes_need_the_sign_in(client, core) -> None:
    for verb, url, body in ROUTES:
        assert _call(client, verb, url, body, bad_cookie()).status_code == 401, url
    assert core.requests == []
