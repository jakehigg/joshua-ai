"""A subagent of a workspace thread: the servers of the workspace, as a ceiling.

A workspace thread fills its context with what it reads: files of a repository,
job logs, a pull request. The thread gives that reading to a subagent with the
servers it has itself, and keeps the conclusion. The servers of the workspace
are a ceiling on such a subagent and never a grant, so both checks are pinned
here: a server outside the workspace is refused, and a server of the workspace
that this person may not use is refused too.
"""

from __future__ import annotations

from typing import Any

from joshua_core.engine import subagent as subagents
from joshua_core.engine.subagent import SubagentResult, Subagents, plan_servers, workspace_servers
from joshua_core.engine.tools import ToolDeps
from joshua_core.engine.types import SubagentRun
from joshua_core.store.models import Channel, Conversation, Workspace
from joshua_core.store.usage_events import UsageEvent
from joshua_shared import config as config_module

CONFIG = """
name: Test House
timezone: America/New_York
people:
  - id: alex
    name: Alex
    role: member
  - id: sam
    name: Sam
    role: member
mcp:
  files:
    kind: builtin
    allow: all
  gitlab:
    type: stdio
    package: npm:@example/gitlab-mcp@1.0.0
    allow:
      - alex
  weather:
    type: stdio
    package: npm:@example/weather-mcp@1.0.0
    allow: all
"""

WORKSPACE_ID = "22222222-2222-2222-2222-222222222222"


def _settings() -> config_module.JoshuaConfig:
    return config_module.parse(CONFIG, env={}, source="<test>")


def _workspace(*servers: str) -> Workspace:
    return Workspace(
        id=WORKSPACE_ID,
        slug="the-build",
        title="The build",
        owner="alex",
        servers=tuple(servers),
    )


class StubModel:
    """A runner that stands in for one subagent session and records its call."""

    def __init__(self, text: str = "The pipeline fails on the migration step.") -> None:
        self.text = text
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> SubagentRun:
        self.calls.append(kwargs)
        return SubagentRun(text=self.text)


class WorkspaceRepo:
    """A repo with the one workspace call a subagent makes, plus usage."""

    def __init__(self, workspace: Workspace | None = None, *, fails: bool = False) -> None:
        self.workspace = workspace
        self.fails = fails
        self.usage: list[UsageEvent] = []
        self.asked: list[str] = []

    async def get_workspace(self, workspace_id: str) -> Workspace | None:
        self.asked.append(workspace_id)
        if self.fails:
            raise RuntimeError("the database is away")
        return self.workspace if self.workspace and self.workspace.id == workspace_id else None

    async def add_usage_event(self, event: UsageEvent) -> None:
        self.usage.append(event)


def _deps(repo: Any, *, person_id: str = "alex", workspace: bool = True) -> ToolDeps:
    channel = (
        Channel(id=f"workspace:{WORKSPACE_ID}", channel_type="workspace", session_mode="per_person")
        if workspace
        else Channel(id="telegram:1", channel_type="telegram", session_mode="per_person")
    )
    return ToolDeps(
        repo=repo,
        conversation=Conversation(
            id="11111111-1111-1111-1111-111111111111",
            channel_id=channel.id,
            person_id=person_id,
        ),
        channel=channel,
        tz="UTC",
        person_id=person_id,
        turn_id="t1",
    )


async def _run(model: StubModel, deps: ToolDeps, **kwargs: Any) -> SubagentResult:
    runner = Subagents(settings=_settings(), runner=model)
    return await runner.run(deps, brief="Read the pipeline and say why it fails.", **kwargs)


# ── the servers of the workspace ─────────────────────────────────────────────


async def test_a_subagent_of_a_workspace_holds_the_servers_of_that_workspace() -> None:
    model = StubModel()
    repo = WorkspaceRepo(_workspace("gitlab"))

    result = await _run(model, _deps(repo), tools=["gitlab"])

    assert result.status == subagents.OK
    assert sorted(model.calls[0]["mcp_servers"]) == ["gitlab", "scratch"]
    assert repo.asked == [WORKSPACE_ID]


async def test_a_subagent_of_a_workspace_inherits_its_servers_with_no_tools_named() -> None:
    """The thread holds the picks of the workspace, so its subagent holds them."""
    model = StubModel()
    repo = WorkspaceRepo(_workspace("gitlab", "weather"))

    result = await _run(model, _deps(repo))

    assert result.status == subagents.OK
    assert sorted(model.calls[0]["mcp_servers"]) == ["gitlab", "scratch", "weather"]


async def test_a_server_that_the_workspace_did_not_pick_is_still_refused() -> None:
    model = StubModel()

    result = await _run(model, _deps(WorkspaceRepo(_workspace("gitlab"))), tools=["weather"])

    assert result.status == subagents.REFUSED
    assert "weather is not a server" in result.error
    assert model.calls == []


async def test_a_workspace_server_the_person_may_not_use_is_refused() -> None:
    """The ceiling is not a grant: ``gitlab`` is open to alex alone."""
    model = StubModel()
    deps = _deps(WorkspaceRepo(_workspace("gitlab")), person_id="sam")

    result = await _run(model, deps, tools=["gitlab"])

    assert result.status == subagents.REFUSED
    assert "sam may not use the gitlab server" in result.error
    assert model.calls == []


async def test_another_chat_reads_no_workspace_row() -> None:
    """A plain chat holds what the person may use, and no workspace row is read."""
    model = StubModel()
    repo = WorkspaceRepo(_workspace("gitlab"))

    result = await _run(model, _deps(repo, workspace=False))

    assert result.status == subagents.OK
    assert sorted(model.calls[0]["mcp_servers"]) == ["files", "gitlab", "scratch", "weather"]
    assert repo.asked == []


async def test_a_server_of_a_workspace_is_no_grant_in_another_chat() -> None:
    """``gitlab`` is open to alex alone, so sam's subagent gets none anywhere."""
    model = StubModel()
    repo = WorkspaceRepo(_workspace("gitlab"))

    result = await _run(model, _deps(repo, person_id="sam", workspace=False), tools=["gitlab"])

    assert result.status == subagents.REFUSED
    assert "sam may not use the gitlab server" in result.error
    assert repo.asked == []


async def test_a_workspace_row_that_cannot_be_read_leaves_the_usual_servers() -> None:
    model = StubModel()

    result = await _run(model, _deps(WorkspaceRepo(fails=True)), tools=["files"])

    assert result.status == subagents.OK
    assert sorted(model.calls[0]["mcp_servers"]) == ["files", "scratch"]


# ── the two functions ────────────────────────────────────────────────────────


async def test_workspace_servers_reads_the_row_of_the_channel() -> None:
    repo = WorkspaceRepo(_workspace("gitlab", "tasks"))
    deps = _deps(repo)

    assert await workspace_servers(repo, deps.channel) == ("gitlab", "tasks")


async def test_workspace_servers_of_another_channel_is_empty() -> None:
    repo = WorkspaceRepo(_workspace("gitlab"))

    assert await workspace_servers(repo, _deps(repo, workspace=False).channel) == ()


async def test_workspace_servers_of_a_row_that_is_gone_is_empty() -> None:
    repo = WorkspaceRepo(None)

    assert await workspace_servers(repo, _deps(repo).channel) == ()


async def test_workspace_servers_of_a_failed_read_is_empty() -> None:
    repo = WorkspaceRepo(_workspace("gitlab"), fails=True)

    assert await workspace_servers(repo, _deps(repo).channel) == ()


def test_the_refusal_names_the_servers_the_session_holds() -> None:
    names, error = plan_servers(
        _settings(), "alex", ["weather"], subagents.Deliverable(), ("gitlab",)
    )

    assert names == []
    assert "This session holds: gitlab." in error


def test_a_workspace_adds_no_server_twice() -> None:
    names, error = plan_servers(
        _settings(), "alex", ["files"], subagents.Deliverable(), ("files", "gitlab")
    )

    assert (names, error) == (["files"], "")
