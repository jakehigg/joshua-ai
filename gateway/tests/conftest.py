"""Shared fixtures for the gateway tests.

The upstream is the stdio ``echo_server.py`` fixture. Each test builds a fresh app
from a joshua.yaml written into a temp dir, with fleet tokens set in the
environment. The catalog comes from the ``mcp:`` section of that file.

``signed_in`` is the sign-in of the viewer tests: the viewer reads one signed
cookie now, so a test carries a cookie this process signed.
"""

from __future__ import annotations

import contextlib
import logging
import sys
import textwrap
from pathlib import Path

import httpx2
import pytest
from joshua_gateway import viewer_session
from joshua_gateway.main import build_app
from joshua_shared import config
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

FIXTURE = Path(__file__).parent / "fixtures" / "echo_server.py"

# identity -> token, the fleet. `core`, `assignments`, and `developer` are the
# MCP route callers (`gateway.person_header_callers`); `laptop`/`ci` are
# admins; `channels`, `gateway`, and `viewer` reach neither the MCP routes nor
# the admin routes on the gateway.
TOKENS = {
    "core": "core-token",
    "assignments": "assignments-token",
    "developer": "developer-token",
    "channels": "channels-token",
    "gateway": "gateway-token",
    "laptop": "laptop-token",
    "ci": "ci-token",
    "viewer": "viewer-token",
}


def bearer(identity: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKENS[identity]}"}


# The stamp a test cookie carries: core gives the viewer the ``updated_at`` of
# the person's ``auth_secret`` row. A viewer with no ``CORE_URL`` has nothing
# to check it against, so an offline test never needs core to agree.
VIEWER_STAMP = "2026-11-01T09:00:00+00:00"


class ViewerSession:
    """One viewer session cookie, as the ``auth=`` of a request.

    The viewer signs in with the ``joshua_session`` cookie and has no HTTP
    basic path, so a test signs in by carrying a cookie. It goes on the
    request as ``auth=``, so one client can be two people in one test, and it
    is a callable, which every httpx version takes as an auth.
    """

    def __init__(self, person: str, token: str) -> None:
        self.person = person
        self.token = token

    def __call__(self, request):
        request.headers["Cookie"] = f"{viewer_session.COOKIE_NAME}={self.token}"
        return request


def signed_in(person_id: str, *, remember: bool = False) -> ViewerSession:
    """The cookie of a person who signed in."""
    return ViewerSession(
        person_id, viewer_session.issue(person_id, VIEWER_STAMP, remember=remember)
    )


def bad_cookie() -> ViewerSession:
    """A cookie no viewer signed: the shape of one, and no signature of ours."""
    return ViewerSession("alex", "eyJwIjoiYWxleCJ9.not-a-signature")


def core_stamp(monkeypatch) -> None:
    """Answer the one core call a cookie costs, for a test that sets ``CORE_URL``.

    With ``CORE_URL`` set, ``viewer_session`` asks core for the stamp of the
    person's secret (``GET /auth/people/<id>``) and refuses the cookie when
    core does not answer. A test that sets the variable for another route
    calls this, so every person's stamp is ``VIEWER_STAMP``, the one a
    ``signed_in`` cookie carries. ``test_viewer_session.py`` uses the real
    call.
    """

    async def stamp(core: object, person_id: str) -> str:
        return VIEWER_STAMP

    monkeypatch.setattr(viewer_session, "current_stamp", stamp)


def echo_mcp(allow: str = "all", tools_allow: str = "echo") -> str:
    """An ``mcp:`` block with the echo fixture as a single stdio upstream."""
    return textwrap.dedent(f"""\
        echo:
          type: stdio
          command: {sys.executable}
          args:
            - {FIXTURE}
          allow: {allow}
          tools:
            allow:
              - {tools_allow}
        """)


def joshua_yaml(mcp_block: str, *, wiki_git: bool | None = None, extra: str = "") -> str:
    """A minimal, valid joshua.yaml carrying ``mcp_block`` under ``mcp:``.

    ``wiki_git`` adds a ``wiki: {git: ...}`` section when set; omitted, the
    config keeps its default (``true``). ``extra`` is another top-level block,
    such as a ``workspaces:`` section, written as it is.
    """
    wiki_block = f"wiki:\n  git: {str(wiki_git).lower()}\n" if wiki_git is not None else ""
    return (
        textwrap.dedent("""\
            name: Test
            timezone: America/New_York
            people:
              - id: alex
                name: Alex
              - id: mia
                name: Mia
            """)
        + wiki_block
        + extra
        + "mcp:\n"
        + textwrap.indent(mcp_block, "  ")
    )


@contextlib.asynccontextmanager
async def gateway_session(
    app, path: str, identity: str, extra_headers: dict[str, str] | None = None
):
    """Open an MCP session to ``path`` through the gateway ``app`` as ``identity``.

    ``extra_headers`` are sent on every request, e.g. ``X-Joshua-Person``. Drives
    the app in-process over an ASGI transport, so the app lifespan must already be
    entered by the caller.
    """
    headers = {**bearer(identity), **(extra_headers or {})}
    transport = httpx2.ASGITransport(app=app)
    client = httpx2.AsyncClient(
        transport=transport, base_url="http://testserver", headers=headers, timeout=30
    )
    try:
        async with streamable_http_client(f"http://testserver{path}", http_client=client) as (
            read,
            write,
        ):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session
    finally:
        await client.aclose()


@pytest.fixture(autouse=True)
def keep_root_logging():
    """Put the root logger back after a test that configures logging.

    ``joshua_shared.log.configure`` clears the root handlers, which is right for
    a process and wrong for a test session: it would drop pytest's own capture
    handler for every test that follows.
    """
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


@pytest.fixture
def config_path(monkeypatch, tmp_path) -> Path:
    """Point the config loader at a temp joshua.yaml and clear its cache."""
    path = tmp_path / "joshua.yaml"
    monkeypatch.setenv(config.CONFIG_ENV_VAR, str(path))
    monkeypatch.setattr(config, "_cache", None)
    monkeypatch.setattr(config, "_cache_path", None)
    return path


@pytest.fixture
def gateway(monkeypatch, config_path):
    """Return a builder for a gateway app backed by a temp joshua.yaml.

    Call it with no arguments for the default single ``echo`` upstream, or pass a
    custom ``mcp`` block (the YAML under ``mcp:``). ``extra`` adds another
    top-level block to the file.
    """

    def _make(mcp: str | None = None, *, wiki_git: bool | None = None, extra: str = ""):
        block = mcp if mcp is not None else echo_mcp()
        config_path.write_text(joshua_yaml(block, wiki_git=wiki_git, extra=extra))
        monkeypatch.setattr(config, "_cache", None)
        for identity, token in TOKENS.items():
            monkeypatch.setenv(f"JOSHUA_TOKEN_{identity.upper()}", token)
        monkeypatch.delenv("ADMIN_CALLERS", raising=False)
        return build_app()

    return _make
