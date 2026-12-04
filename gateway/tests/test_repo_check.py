"""The repository map of a workspace, checked before a developer tool runs.

The upstream is the ``developer_server.py`` fixture over stdio, under the name
the developer addon has in ``mcp:``. Core answers the map through a mock
transport, so the test sees the three answers of the check: a refusal, a
warning, and nothing.
"""

from __future__ import annotations

import json
import sys
import textwrap
from pathlib import Path

import httpx
import pytest
from conftest import gateway_session
from joshua_gateway import repo_check
from joshua_gateway.main import lifespan

FIXTURE = Path(__file__).parent / "fixtures" / "developer_server.py"

WORKSPACE = "22222222-2222-4222-8222-222222222222"
STAMPED = {
    "X-Joshua-Person": "alex",
    "X-Joshua-Role": "member",
    "X-Joshua-Workspace": WORKSPACE,
}
PLAIN = {"X-Joshua-Person": "alex", "X-Joshua-Role": "member"}

LIVE = "github.com/owner/core"
RETIRED = "github.com/owner/old"
UNKNOWN = "github.com/owner/other"

MAP = [
    {"address": LIVE, "role": "core", "state": "live"},
    {"address": RETIRED, "role": "the one before", "state": "retired"},
]

DEVELOPER = textwrap.dedent(f"""\
    developer:
      type: stdio
      command: {sys.executable}
      args:
        - {FIXTURE}
      allow: all
      tools:
        allow:
          - develop
          - rework
    """)


@pytest.fixture
def served():
    """Core answers the repository map, and the list of what it was asked."""
    asked: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(200, json={"repos": MAP})

    repo_check.set_transport(httpx.MockTransport(handler))
    yield asked
    repo_check.set_transport(None)


@pytest.fixture
def app(gateway):
    return gateway(DEVELOPER)


async def _call(app, tool: str, repo: str, headers: dict[str, str] | None = None):
    async with lifespan(app):
        async with gateway_session(app, "/developer", "core", headers or STAMPED) as session:
            return await session.call_tool(tool, {"repo": repo})


def _texts(result) -> list[str]:
    return [b.text for b in result.content if b.type == "text"]


async def test_a_retired_repository_is_refused(app, served):
    result = await _call(app, "develop", RETIRED)
    reply = json.loads(_texts(result)[0])
    assert reply["status"] == "rejected"
    assert reply["reason"] == repo_check.REFUSAL_REASON
    assert RETIRED in reply["message"] and "retired" in reply["message"]
    # The call did not reach the addon, so there is no task.
    assert "task_id" not in reply
    assert [r.url.path for r in served] == [f"/v1/workspaces/by-id/{WORKSPACE}/repos"]


async def test_rework_is_checked_too(app, served):
    result = await _call(app, "rework", RETIRED)
    assert json.loads(_texts(result)[0])["reason"] == repo_check.REFUSAL_REASON


async def test_a_repository_the_map_does_not_name_runs_and_warns(app, served):
    result = await _call(app, "develop", UNKNOWN)
    texts = _texts(result)
    assert json.loads(texts[0])["task_id"] == "t1"
    assert texts[1:] == [repo_check.WARNING.format(address=UNKNOWN)]


async def test_a_live_repository_of_the_map_runs_clean(app, served):
    result = await _call(app, "develop", LIVE)
    texts = _texts(result)
    assert json.loads(texts[0])["repo"] == LIVE
    assert len(texts) == 1


async def test_a_url_and_the_short_form_are_one_repository(app, served):
    result = await _call(app, "develop", f"https://{RETIRED}.git")
    assert json.loads(_texts(result)[0])["reason"] == repo_check.REFUSAL_REASON


async def test_a_call_from_outside_a_workspace_is_not_checked(app, served):
    result = await _call(app, "develop", RETIRED, PLAIN)
    assert json.loads(_texts(result)[0])["task_id"] == "t1"
    assert served == []


async def test_the_check_is_off_with_repo_check_false(gateway, served):
    app = gateway(DEVELOPER, extra="workspaces:\n  repo_check: false\n")
    result = await _call(app, "develop", RETIRED)
    assert json.loads(_texts(result)[0])["task_id"] == "t1"
    assert served == []


async def test_a_core_that_does_not_answer_never_fails_the_call(app):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    repo_check.set_transport(httpx.MockTransport(handler))
    try:
        result = await _call(app, "develop", RETIRED)
    finally:
        repo_check.set_transport(None)
    texts = _texts(result)
    assert json.loads(texts[0])["task_id"] == "t1"
    assert len(texts) == 1


def test_the_map_decides_each_of_the_three_answers():
    repos = {LIVE: "live", RETIRED: "retired"}
    assert repo_check.decide(LIVE, repos) == repo_check.NO_CHECK
    assert repo_check.decide(RETIRED, repos).refusal is not None
    assert repo_check.decide(UNKNOWN, repos).warning == repo_check.WARNING.format(address=UNKNOWN)
