"""Workspaces in the engine, offline: the session build, the block, the cap,
RAG exclude, the delivery gate, the profile, and the builtin tools.

A fake repo stands in for Postgres and a fake SDK client for the model.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from engine_fakes import (
    BASE_CONFIG,
    FakeComposer,
    FakeRepo,
    FakeSDKClient,
    install_fake_sdk,
    make_settings,
    resolved,
)
from joshua_core import workspace_jobs
from joshua_core.delivery import workspace_delivery_target
from joshua_core.engine import workspace as ws
from joshua_core.engine.injection import kb_context
from joshua_core.engine.manager import UNSET, ConversationManager, TurnCtx, acting_person_of
from joshua_core.engine.profiles import derive_profile
from joshua_core.engine.tools import ToolDeps
from joshua_core.engine.tools import workspace as ws_tools
from joshua_core.engine.types import HANDOFF_PROMPT
from joshua_core.memory import embed as embed_module
from joshua_core.memory.models import KbChunk
from joshua_core.push import SendReport
from joshua_core.store.models import (
    Channel,
    Conversation,
    Person,
    Workspace,
    WorkspaceItem,
    WorkspaceJob,
)
from joshua_core.store.notify import NotifyPref, default_mode
from joshua_core.workspace_notes import read_notes, write_notes
from joshua_shared import config as config_module
from joshua_shared.inference import MODEL_TIER_KEYS, TOOL_SEARCH_KEY, TOOL_SEARCH_ON
from joshua_shared.layout import agent_path

MCP = """
mcp:
  files:
    kind: builtin
    allow: all
  tasks:
    type: http
    url: "http://tasks/mcp"
  github:
    type: http
    url: "http://gh/mcp"
  gitlab:
    type: http
    url: "http://gl/mcp"
  secret:
    type: http
    url: "http://s/mcp"
    allow:
      - mia
workspaces:
  context_cap: 5000
  tool_search_max_servers: 2
  models:
    - model-a
    - model-b
  viewer_url: https://joshua.example.org/
"""

WS_ID = "11111111-1111-1111-1111-111111111111"


def _ws(**fields: Any) -> Workspace:
    base = dict(id=WS_ID, slug="solar", title="Solar install", owner="alex", goal="Go solar")
    base.update(fields)
    return Workspace(**base)


def _item(kind="document", ref="quote", title="Quote", **fields: Any) -> WorkspaceItem:
    base = dict(id=f"i-{ref}", workspace_id=WS_ID, kind=kind, ref=ref, title=title)
    base.update(fields)
    return WorkspaceItem(**base)


def _write_agent(data_dir, slug: str, *, kind: str, tools: str = "[]", body: str = "") -> None:
    """One agent file in the library, under the wiki of this data dir."""
    path = agent_path(slug, data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\nname: {slug}\ndescription: A test agent.\nkind: {kind}\ntools: {tools}\n---\n\n"
        f"{body}\n"
    )


def _channel(channel_type="workspace") -> Channel:
    return Channel(
        id=f"{channel_type}:{WS_ID}", channel_type=channel_type, default_person_id="alex"
    )


def _shared_channel() -> Channel:
    """The channel of a shared workspace: one thread, several writers."""
    return Channel(
        id=f"workspace:{WS_ID}",
        channel_type="workspace",
        default_person_id="alex",
        session_mode="shared",
    )


class FakeNotifyPrefs:
    """``repo.notify_prefs`` in a dict, keyed by (person, workspace)."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], NotifyPref] = {}

    async def get(self, person_id: str, workspace_id: str) -> NotifyPref | None:
        return self.rows.get((person_id, workspace_id))

    async def list_for(self, workspace_id: str) -> list[NotifyPref]:
        return [row for row in self.rows.values() if row.workspace_id == workspace_id]

    async def set_mode(self, person_id: str, workspace_id: str, mode: str) -> NotifyPref:
        row = NotifyPref(person_id=person_id, workspace_id=workspace_id, mode=mode)
        self.rows[(person_id, workspace_id)] = row
        return row

    async def mark_sent(
        self, person_id: str, workspace_id: str, *, mode: str = "decide", at=None
    ) -> NotifyPref:
        row = NotifyPref(
            person_id=person_id,
            workspace_id=workspace_id,
            mode=mode,
            last_notified_at=at or datetime.now(UTC),
        )
        self.rows[(person_id, workspace_id)] = row
        return row


class FakePushSubscriptions:
    """``repo.push_subscriptions``: the endpoints of each person."""

    def __init__(self) -> None:
        self.rows: dict[str, list[Any]] = {}

    async def list_for(self, person_id: str) -> list[Any]:
        return list(self.rows.get(person_id, []))


class WsRepo(FakeRepo):
    """The fake repo with the workspace calls the engine makes."""

    def __init__(self, workspace: Workspace | None = None, items=None) -> None:
        super().__init__()
        self.notify_prefs = FakeNotifyPrefs()
        self.push_subscriptions = FakePushSubscriptions()
        # The rows of each thread that a person has not read, by person.
        self.unread: dict[str, int] = {}
        self.workspace = workspace
        self.items: list[WorkspaceItem] = list(items or [])
        self.tail: list[dict[str, Any]] = []
        self.cleared: list[str] = []
        self.handoffs: dict[str, str | None] = {}
        # Each handoff written, in order. The cap clears the stored one first.
        self.handoff_log: list[str] = []
        self.seen: list[str] = []
        self.added: list[dict[str, Any]] = []
        self.main: Conversation | None = None
        self.mains: list[str] = []
        self.others: list[Workspace] = []
        self.chat_rows: list[dict[str, Any]] = []
        # The long jobs of the workspace, behind the running charm of its chat.
        self.jobs: list[WorkspaceJob] = []
        # (conversation, text) of each notification written into a chat.
        self.notification_rows: list[tuple[str, str]] = []
        self.conversations: list[tuple[str, str | None]] = []

    async def get_workspace(self, workspace_id: str):
        return self.workspace if self.workspace and self.workspace.id == workspace_id else None

    async def find_workspace(self, owner: str, ref: str):
        for w in [self.workspace, *self.others]:
            if w and w.owner == owner and ref in (w.slug, w.id):
                return w
        return None

    async def list_workspaces(self, person_id: str, status: str | None = None):
        """The workspaces the person reaches, as ``Repo.list_workspaces``: their
        own and the shared ones they are in."""
        return [
            w
            for w in [self.workspace, *self.others]
            if w
            and (w.owner == person_id or (w.shared and person_id in w.members))
            and (status is None or w.status == status)
        ]

    async def list_workspace_items(self, workspace_id: str, *, unseen_only: bool = False):
        return list(self.items)

    async def transcript_tail(self, conversation_id: str, limit: int = 40):
        return self.tail[-limit:]

    async def mark_items_seen(self, ids):
        self.seen.extend(ids)

    async def clear_sdk_session(self, conversation_id: str):
        self.cleared.append(conversation_id)

    async def set_handoff(self, conversation_id: str, text: str | None):
        self.handoffs[conversation_id] = text
        if text is not None:
            self.handoff_log.append(text)

    async def conversation_handoff(self, conversation_id: str):
        return self.handoffs.get(conversation_id)

    async def add_workspace_item(self, workspace_id, kind, ref, title, **kw):
        self.added.append({"workspace_id": workspace_id, "kind": kind, "ref": ref, **kw})

    async def main_conversation(self, person_id: str):
        self.mains.append(person_id)
        return self.main

    async def unread_counts(self, person_id: str, conversation_ids):
        """Every thread holds the same count for one person: the fakes have
        one thread. A person with no entry has one row unread, as a person who
        is not reading the thread does."""
        count = self.unread.get(person_id, 1)
        return {str(i): count for i in conversation_ids} if count else {}

    async def unseen_chat_rows(self, conversation_id: str):
        return [r for r in self.chat_rows if not r.get("seen")]

    async def mark_chat_rows_seen(self, row_ids):
        for row in self.chat_rows:
            if row["id"] in row_ids:
                row["seen"] = True

    async def get_or_create_conversation(self, channel_id, person_id=None):
        self.conversations.append((channel_id, person_id))
        return Conversation(id="c-ws", channel_id=channel_id, person_id=person_id)

    async def workspace_conversation(self, workspace: Workspace):
        return await self.get_or_create_conversation(
            workspace.channel_id, None if workspace.shared else workspace.owner
        )

    async def add_chat_row(self, conversation_id, text):
        self.chat_rows.append({"id": len(self.chat_rows) + 1, "content": text, "seen": False})
        return len(self.chat_rows)

    async def start_workspace_job(self, workspace_id, kind, *, ref="", label=""):
        if ref:
            for job in self.jobs:
                if job.running and job.ref == ref:
                    return job
        job = WorkspaceJob(
            id=f"j-{len(self.jobs) + 1}",
            workspace_id=workspace_id,
            kind=kind,
            ref=ref,
            label=label,
            started_at=datetime(2026, 1, 1, 10, 0, tzinfo=UTC) + timedelta(minutes=len(self.jobs)),
        )
        self.jobs.append(job)
        return job

    async def end_workspace_jobs(self, workspace_id, *, kind="", ref="", outcome="done", detail=""):
        ended = []
        for place, job in enumerate(self.jobs):
            if not job.running:
                continue
            if ref:
                if job.ref != ref:
                    continue
            elif kind and job.kind != kind:
                continue
            self.jobs[place] = replace(
                job,
                ended_at=datetime(2026, 1, 1, 11, 0, tzinfo=UTC),
                outcome=outcome,
                detail=detail,
            )
            ended.append(self.jobs[place])
        return ended

    async def running_workspace_jobs(self, workspace_id):
        return [job for job in self.jobs if job.workspace_id == workspace_id and job.running]

    async def add_notification_row(self, conversation_id, text):
        self.notification_rows.append((conversation_id, text))
        return len(self.notification_rows)


def _derive(person, channel):
    return derive_profile(person, channel)


def make_manager(repo, tmp_path, settings=None) -> ConversationManager:
    return ConversationManager(
        repo=repo,
        settings=settings or make_settings(mcp=MCP),
        composer=FakeComposer(),
        derive_profile=_derive,
        gateway_url="http://gw:8000",
        gateway_token="tok",
        agent_backend="sdk",
        data_dir=tmp_path,
    )


def _conversation(sdk: str | None = None) -> Conversation:
    return Conversation(
        id="c-ws", channel_id=f"workspace:{WS_ID}", person_id="alex", sdk_session_id=sdk
    )


def _shared_conversation() -> Conversation:
    """The thread of a shared workspace belongs to nobody."""
    return Conversation(id="c-ws", channel_id=f"workspace:{WS_ID}", person_id=None)


# --- the profile --------------------------------------------------------------


def test_workspace_channel_adds_the_prompt_file_to_the_dm_profile() -> None:
    person = Person(id="alex", display_name="Alex")
    plain = derive_profile(person, Channel(id="cli:alex", channel_type="cli"))
    profile = derive_profile(person, _channel())
    assert profile.name == "dm"
    assert profile.prompt_files == (*plain.prompt_files, "workspace.md")
    assert "workspace.md" not in plain.prompt_files


def test_a_shared_workspace_takes_the_group_profile_and_the_shared_file() -> None:
    profile = derive_profile(None, _shared_channel())
    assert profile.name == "group"
    assert profile.prompt_files == (
        "base.md",
        "people.md",
        "chat.md",
        "group.md",
        "registration.md",
        "speech.md",
        "workspace.md",
        "workspace_shared.md",
    )


# --- the session build ----------------------------------------------------------


async def test_session_build_uses_the_model_servers_and_tool_search(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    workspace = _ws(model="model-b", servers=("tasks", "github", "secret", "nope"))
    manager = make_manager(WsRepo(workspace), tmp_path)

    built = await manager._build_session(_channel(), _conversation(), resume=None)

    options = built.session._options
    # The workspace picks tasks and github; mia-only `secret` and the unknown
    # name are dropped, and files (not picked) is out. No builtin is registered.
    assert list(options.mcp_servers) == ["tasks", "github"]
    # Each gateway server of a workspace session names the workspace.
    for server in options.mcp_servers.values():
        assert server["headers"]["X-Joshua-Workspace"] == WS_ID
    assert options.model == "model-b"
    assert built.inference.model == "model-b"
    # Two picked servers, limit two: tool search is off.
    assert options.tools == []
    assert options.env[TOOL_SEARCH_KEY] == ""
    assert built.workspace_sig == ("model-b", ("tasks", "github", "secret", "nope"), "")


async def test_more_servers_than_the_limit_turn_tool_search_on(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    workspace = _ws(servers=("tasks", "github", "gitlab"))
    manager = make_manager(WsRepo(workspace), tmp_path)

    built = await manager._build_session(_channel(), _conversation(), resume=None)

    options = built.session._options
    assert options.tools == ["ToolSearch"]
    assert options.env[TOOL_SEARCH_KEY] == TOOL_SEARCH_ON
    assert built.inference.tool_search is True
    # No model picked: the model of the chat job stays.
    assert built.inference.model == make_settings(mcp=MCP).core.model


async def test_a_shared_workspace_session_takes_the_servers_of_the_row(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    # `secret` is mia's alone, and the thread belongs to nobody, so the filter
    # by person would drop it. The create route stored what both people may use.
    workspace = _ws(shared=True, members=("mia",), servers=("tasks", "secret"))
    manager = make_manager(WsRepo(workspace), tmp_path)

    built = await manager._build_session(_shared_channel(), _shared_conversation(), resume=None)

    options = built.session._options
    assert list(options.mcp_servers) == ["tasks", "secret"]
    for server in options.mcp_servers.values():
        headers = server["headers"]
        # With no acting person given, the owner acts.
        assert headers["X-Joshua-Person"] == "alex"
        assert headers["X-Joshua-Role"] == "member"
        assert headers["X-Joshua-Workspace"] == WS_ID
        assert headers["X-Joshua-Workspace-People"] == "alex,mia"
        assert "X-Joshua-Group" not in headers


async def test_a_shared_workspace_session_names_the_acting_person(tmp_path, monkeypatch):
    """A server with a bearer for each person routes by the person header, so
    a shared session names the person who acts: the owner by default, the
    person given, or nobody."""
    install_fake_sdk(monkeypatch)
    workspace = _ws(shared=True, members=("mia",), servers=("tasks",))
    manager = make_manager(WsRepo(workspace), tmp_path)
    channel, conversation = _shared_channel(), _shared_conversation()

    for given, header in ((UNSET, "alex"), ("mia", "mia"), (None, "unknown")):
        built = await manager._build_session(channel, conversation, None, given)
        headers = built.session._options.mcp_servers["tasks"]["headers"]
        assert headers["X-Joshua-Person"] == header, given
        assert built.acting_person == (None if given is None else header)


async def test_a_personal_workspace_session_ignores_the_acting_person(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    manager = make_manager(WsRepo(_ws(servers=("tasks",))), tmp_path)
    built = await manager._build_session(_channel(), _conversation(), None, "mia")
    assert built.session._options.mcp_servers["tasks"]["headers"]["X-Joshua-Person"] == "alex"
    assert built.acting_person is None


def test_the_acting_person_of_a_shared_workspace() -> None:
    workspace = _ws(shared=True, members=("mia",))
    assert acting_person_of(workspace, "mia") == "mia"
    assert acting_person_of(workspace, "alex") == "alex"
    # A scheduled or an event turn has no person: the owner acts.
    assert acting_person_of(workspace, None) == "alex"
    # A person outside the workspace acts as nobody, never as the owner.
    assert acting_person_of(workspace, "gus") is None


async def test_another_writer_rebuilds_a_shared_session_before_the_turn(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    headers_per_query: list[str] = []

    class Client(FakeSDKClient):
        async def query(self, prompt):
            server = self.options.mcp_servers["tasks"]
            headers_per_query.append(server["headers"]["X-Joshua-Person"])

    from joshua_core.engine import agent

    monkeypatch.setattr(agent, "ClaudeSDKClient", Client)
    workspace = _ws(shared=True, members=("mia",), servers=("tasks",))
    manager = make_manager(WsRepo(workspace), tmp_path)
    channel, conversation = _shared_channel(), _shared_conversation()

    await manager.run_turn(channel, conversation, "one", person_id="alex", speaker="Alex")
    first = manager._pool[conversation.id].session
    await manager.run_turn(channel, conversation, "two", person_id="alex", speaker="Alex")
    # The same writer keeps the session.
    assert manager._pool[conversation.id].session is first
    await manager.run_turn(channel, conversation, "three", person_id="mia", speaker="Mia")
    mc = manager._pool[conversation.id]
    assert mc.session is not first
    assert mc.acting_person == "mia"
    # A turn with no person (scheduled, an event) acts as the owner.
    await manager.run_turn(channel, conversation, "four")
    assert headers_per_query == ["alex", "alex", "mia", "alex"]


def test_a_shared_workspace_is_a_guest_thread_when_one_person_is_not_a_member(tmp_path) -> None:
    manager = make_manager(WsRepo(), tmp_path)
    both_write = _ws(shared=True, members=("mia",))
    stranger = _ws(shared=True, members=("mia", "ghost"))
    channel, conversation = _shared_channel(), _shared_conversation()
    assert manager._conversation_role(channel, conversation, both_write) == "member"
    assert manager._conversation_role(channel, conversation, stranger) == "guest"
    # A shared workspace is no group chat, so no group header goes out.
    assert manager._conversation_group(channel, conversation) is None


async def test_a_normal_chat_session_is_unchanged(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    repo = WsRepo(_ws(servers=("tasks",)))
    manager = make_manager(repo, tmp_path)
    channel = Channel(id="cli:alex", channel_type="cli")

    built = await manager._build_session(channel, _conversation(), resume=None)

    assert set(built.session._options.mcp_servers) == {"files", "tasks", "github", "gitlab"}
    assert built.workspace_sig is None
    for server in built.session._options.mcp_servers.values():
        assert "X-Joshua-Workspace" not in server["headers"]


async def test_a_missing_workspace_row_builds_a_normal_session(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    manager = make_manager(WsRepo(None), tmp_path)
    built = await manager._build_session(_channel(), _conversation(), resume=None)
    assert "files" in built.session._options.mcp_servers
    assert built.workspace_sig is None


def test_the_signature_holds_the_model_the_servers_and_the_agent() -> None:
    assert ws.signature(_ws(model="model-b", servers=("tasks",))) == (
        "model-b",
        ("tasks",),
        "",
    )
    assert ws.signature(_ws(agent="ste")) != ws.signature(_ws(agent="coach"))


def test_with_workspace_rewrites_the_model_tiers_on_another_server() -> None:
    env = {key: "old" for key in MODEL_TIER_KEYS}
    base = resolved(model="old", env=env)
    out = ws.with_workspace(base, _ws(model="new"), tool_search=False)
    assert out.model == "new"
    assert all(out.env[key] == "new" for key in MODEL_TIER_KEYS)
    # On the subscription the tiers are empty and stay empty.
    plain = ws.with_workspace(resolved(model="old"), _ws(model="new"), tool_search=True)
    assert plain.env["ANTHROPIC_DEFAULT_OPUS_MODEL"] == ""
    assert plain.env[TOOL_SEARCH_KEY] == TOOL_SEARCH_ON


async def test_a_changed_workspace_rebuilds_the_session(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    repo = WsRepo(_ws(servers=("tasks",)))
    manager = make_manager(repo, tmp_path)
    mc = await manager._get_or_create(_channel(), _conversation())
    first = mc.session

    again = await manager._get_or_create(_channel(), _conversation())
    assert again.session is first  # same servers and model: kept

    repo.workspace = replace(repo.workspace, servers=("tasks", "github"))
    changed = await manager._get_or_create(_channel(), _conversation())
    assert changed.session is not first
    assert list(changed.session._options.mcp_servers) == ["tasks", "github"]


async def test_the_agent_of_a_workspace_follows_the_chat_agent_in_the_prompt(tmp_path, monkeypatch):
    """The body of the chat agent, then the body of the workspace agent. A
    workspace with no agent gets the chat agent alone."""
    install_fake_sdk(monkeypatch)
    _write_agent(tmp_path, "chat", kind="chat", body="The base.")
    _write_agent(tmp_path, "coach", kind="workspace", body="Ask what they want.")

    manager = make_manager(WsRepo(_ws()), tmp_path)
    plain = await manager._build_session(_channel(), _conversation(), resume=None)
    assert manager._composer.agents[-1] == ["The base."]
    assert plain.workspace_sig[2] == ""

    manager = make_manager(WsRepo(_ws(agent="coach")), tmp_path)
    built = await manager._build_session(_channel(), _conversation(), resume=None)
    assert manager._composer.agents[-1] == ["The base.", "Ask what they want."]
    assert built.workspace_sig[2] == "coach"


async def test_the_tools_of_an_agent_narrow_the_servers_of_the_session(tmp_path, monkeypatch):
    """``tools`` is a ceiling: it drops a picked server that the agent does not
    name, and it never adds a server the person may not use."""
    install_fake_sdk(monkeypatch)
    _write_agent(tmp_path, "chat", kind="chat", body="The base.")
    _write_agent(tmp_path, "pm", kind="workspace", tools="[github, secret]", body="Ship it.")

    workspace = _ws(agent="pm", servers=("tasks", "github", "gitlab"))
    built = await make_manager(WsRepo(workspace), tmp_path)._build_session(
        _channel(), _conversation(), resume=None
    )
    # ``github`` is named and allowed; ``secret`` is named and allows mia only.
    assert list(built.session._options.mcp_servers) == ["github"]


async def test_a_changed_agent_rebuilds_the_session(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    repo = WsRepo(_ws(servers=("tasks",)))
    manager = make_manager(repo, tmp_path)
    first = (await manager._get_or_create(_channel(), _conversation())).session

    _write_agent(tmp_path, "ste", kind="workspace", body="Short sentences.")
    repo.workspace = replace(repo.workspace, agent="ste")
    changed = await manager._get_or_create(_channel(), _conversation())
    assert changed.session is not first
    assert changed.workspace_sig[2] == "ste"


def test_the_tools_of_an_agent_never_widen_a_shared_workspace() -> None:
    """A shared workspace reaches the servers every person of it may use. An
    agent that names more is still kept to them."""
    settings = make_settings(mcp=MCP)
    shared = _ws(shared=True, members=("mia",), servers=("tasks",))
    agent = SimpleNamespace(tools=("tasks", "github", "secret"), kind="workspace")

    assert ws.people_servers(settings, shared.people) == ["files", "tasks", "github", "gitlab"]
    # `secret` allows mia alone, so it is not a server of this workspace.
    assert ws.session_servers(settings, [], shared, agent) == ["tasks", "github"]
    # An agent that names no tool keeps the servers the workspace picked.
    quiet = SimpleNamespace(tools=(), kind="workspace")
    assert ws.session_servers(settings, [], shared, quiet) == ["tasks"]
    assert ws.session_servers(settings, [], shared, None) == ["tasks"]


# --- the block ---------------------------------------------------------------------


def test_the_block_lists_pinned_first_then_newest_and_caps_at_thirty() -> None:
    items = [_item(ref="pin", title="Pinned plan", kind="plan", pinned=True)] + [
        _item(ref=f"d{i}", title=f"Doc {i}") for i in range(40)
    ]
    text = ws.render_block(_ws(), items, notes="Lauren is vegetarian")
    lines = text.splitlines()
    assert lines[0] == "[Workspace: Solar install (solar)]"
    assert "Goal: Go solar" in lines
    assert "Notify: none" in lines
    assert "Notes:" in lines and "Lauren is vegetarian" in lines
    assert "Items (30 of 41):" in lines
    listed = [line for line in lines if line.startswith("- ")]
    assert listed[0] == "- [pinned] plan: Pinned plan (pin)"
    assert listed[1].startswith("- document: Doc 0")
    assert len(listed) == 30


def test_the_block_shows_unseen_items_and_recent_rows_after_the_items() -> None:
    new = _item(ref="recipe", title="Turkey recipe", kind="link")
    text = ws.render_block(
        _ws(), [_item()], unseen=[new], recent=["- alex: hello"], extra=["Next steps: none"]
    )
    order = [
        text.index("Items ("),
        text.index("New since your last turn"),
        text.index("Next steps: none"),
        text.index("The last rows"),
    ]
    assert order == sorted(order)
    assert "- link: Turkey recipe (recipe)" in text


def test_the_block_of_a_shared_workspace_names_its_people_after_the_goal() -> None:
    lines = ws.render_block(_ws(shared=True, members=("mia",)), []).splitlines()
    assert lines[lines.index("Goal: Go solar") + 1] == "People: alex (owner), mia"
    # A personal workspace has one person, and the block says nothing about it.
    assert "People:" not in ws.render_block(_ws(), [])


def test_the_block_without_items() -> None:
    assert "Items: none yet." in ws.render_block(_ws(), [])


def test_the_block_lists_the_repositories_under_their_own_heading() -> None:
    items = [
        _item(kind="repo", ref="github.com/owner/core", title="core", state="live"),
        _item(kind="repo", ref="github.com/owner/infra", title="cluster config", state="retired"),
        _item(kind="repo", ref="github.com/owner/plain", title="github.com/owner/plain"),
        _item(),
    ]
    lines = ws.render_block(_ws(), items).splitlines()
    head = lines.index(ws.REPOS_HEAD)
    assert lines[head + 1 : head + 4] == [
        "- github.com/owner/core — core — live",
        "- github.com/owner/infra — cluster config — retired",
        "- github.com/owner/plain — live",
    ]
    # A repository is in that section and in no other.
    assert "Items (1 of 1):" in lines
    assert lines[lines.index("Items (1 of 1):") + 1] == "- document: Quote (quote)"


def test_the_block_of_a_workspace_with_no_repository_has_no_heading() -> None:
    assert ws.REPOS_HEAD not in ws.render_block(_ws(), [_item()])


def test_recent_lines_skip_failed_blank_and_silent_rows_and_cut_long_text() -> None:
    rows = [
        {"direction": "in", "content": "hi", "status": "ok"},
        {"direction": "out", "content": "[error] boom", "status": "failed"},
        {"direction": "out", "content": "[IGNORE]", "status": "ok"},
        {"direction": "in", "content": "  ", "status": "ok"},
        {"direction": "out", "content": "x" * 1000, "status": "ok"},
    ]
    lines = ws.recent_lines(rows, "alex")
    assert lines[0] == "- alex: hi"
    assert len(lines) == 2
    assert lines[1].startswith("- you: xxx") and lines[1].endswith("...")
    assert len(lines[1]) < 320


def test_recent_lines_label_a_row_with_its_speaker() -> None:
    rows = [
        {"direction": "in", "content": "my turn", "status": "ok", "meta": {"speaker": "Mia"}},
        {"direction": "in", "content": "and mine", "status": "ok"},
    ]
    assert ws.recent_lines(rows, "alex") == ["- Mia: my turn", "- alex: and mine"]


def _ctx(channel: Channel, *, fresh: bool = False) -> TurnCtx:
    return TurnCtx(
        channel=channel,
        conversation=_conversation(),
        text="hello",
        person_id="alex",
        turn_id="t1",
        fresh_session=fresh,
    )


async def test_the_provider_ignores_every_other_channel() -> None:
    block = ws.WorkspaceBlock(WsRepo(_ws()))
    assert await block(_ctx(Channel(id="cli:alex", channel_type="cli"))) is None


async def test_the_provider_marks_unseen_items_after_the_turn() -> None:
    repo = WsRepo(_ws(), [_item(ref="a", seen=False), _item(ref="b")])
    block = ws.WorkspaceBlock(repo)
    ctx = _ctx(_channel())

    text = await block(ctx)

    assert "New since your last turn" in text
    assert repo.seen == []  # not yet: the turn has not run
    for settle in ctx.after_turn:
        await settle()
    assert repo.seen == ["i-a"]


async def test_the_provider_adds_the_last_rows_only_for_a_fresh_session() -> None:
    repo = WsRepo(_ws())
    repo.tail = [{"direction": "in", "content": "earlier talk", "status": "ok"}]
    block = ws.WorkspaceBlock(repo)

    assert "earlier talk" not in await block(_ctx(_channel(), fresh=False))
    assert "alex: earlier talk" in await block(_ctx(_channel(), fresh=True))


async def test_a_section_adds_text_and_a_failing_section_is_skipped() -> None:
    block = ws.WorkspaceBlock(WsRepo(_ws()))

    async def steps(_workspace):
        return "Next steps: write the permit"

    async def broken(_workspace):
        raise RuntimeError("down")

    block.add_section(steps)
    block.add_section(broken)
    assert "Next steps: write the permit" in await block(_ctx(_channel()))


async def test_a_turn_gets_the_block_and_a_fresh_flag(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    prompts: list[str] = []

    class Client(FakeSDKClient):
        async def query(self, prompt):
            prompts.append(prompt)

    from joshua_core.engine import agent

    monkeypatch.setattr(agent, "ClaudeSDKClient", Client)
    repo = WsRepo(_ws(goal="Go solar"))
    repo.tail = [{"direction": "in", "content": "before the cap", "status": "ok"}]
    manager = make_manager(repo, tmp_path)
    manager.add_context_provider(ws.WorkspaceBlock(repo))

    await manager.run_turn(_channel(), _conversation(), "next step?")
    await manager.run_turn(_channel(), _conversation("sess-9"), "and then?")

    assert "[Workspace: Solar install (solar)]" in prompts[0]
    assert "before the cap" in prompts[0]  # a first turn has no history
    assert "[Workspace: Solar install (solar)]" in prompts[1]
    assert "before the cap" not in prompts[1]  # the session holds it now


# --- the context cap -------------------------------------------------------------------


class _Assistant:
    parent_tool_use_id = None
    error = None
    content: list = []

    def __init__(self, usage):
        self.usage = usage


_Assistant.__name__ = "AssistantMessage"


def _client_with_context(tokens: int):
    class Client(FakeSDKClient):
        async def receive_response(self):
            yield _Assistant(
                {"input_tokens": 10, "cache_read_input_tokens": tokens, "output_tokens": 5}
            )
            async for msg in super().receive_response():
                yield msg

    return Client


async def test_a_turn_over_the_cap_clears_the_sdk_session(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    from joshua_core.engine import agent

    monkeypatch.setattr(agent, "ClaudeSDKClient", _client_with_context(6000))
    repo = WsRepo(_ws())
    manager = make_manager(repo, tmp_path)

    await manager.run_turn(_channel(), _conversation(), "big turn")

    assert repo.cleared == ["c-ws"]
    mc = manager._pool["c-ws"]
    assert mc.replace_pending and mc.conversation.sdk_session_id is None


async def test_a_turn_under_the_cap_keeps_the_session(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    from joshua_core.engine import agent

    monkeypatch.setattr(agent, "ClaudeSDKClient", _client_with_context(100))
    repo = WsRepo(_ws())
    await make_manager(repo, tmp_path).run_turn(_channel(), _conversation(), "small turn")
    assert repo.cleared == []


async def test_the_out_row_keeps_the_context_size_of_the_turn(tmp_path, monkeypatch):
    """The size the cap reads stays in the meta of the row, so the turns
    between two resets of a thread are countable afterwards with
    ``scripts/measure_workspace_context.py``. No chat client sees it: it is not
    a safe meta key."""
    from joshua_core.transcript_api import SAFE_META_KEYS

    install_fake_sdk(monkeypatch)
    from joshua_core.engine import agent

    monkeypatch.setattr(agent, "ClaudeSDKClient", _client_with_context(4000))
    repo = WsRepo(_ws())
    await make_manager(repo, tmp_path).run_turn(_channel(), _conversation(), "a turn")

    out = [row for row in repo.transcripts if row["direction"] == "out"][-1]
    assert out["meta"]["context_tokens"] == 4010
    assert "context_tokens" not in SAFE_META_KEYS


def _general_manager(repo, tmp_path, cap: int | None = None):
    settings = make_settings(mcp=MCP)
    if cap is not None:
        settings.core.context_cap = cap
    return make_manager(repo, tmp_path, settings)


_CLI = Channel(id="cli:alex", channel_type="cli")


async def test_a_general_chat_over_the_cap_resets(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    from joshua_core.engine import agent

    monkeypatch.setattr(agent, "ClaudeSDKClient", _client_with_context(900_000))
    repo = WsRepo(_ws())
    manager = _general_manager(repo, tmp_path)
    await manager.run_turn(_CLI, _conversation(), "big turn")
    assert repo.cleared == ["c-ws"]
    mc = manager._pool["c-ws"]
    assert mc.replace_pending and mc.replace_reason == "context cap"
    assert mc.conversation.sdk_session_id is None


async def test_a_general_chat_under_the_cap_keeps_the_session(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    from joshua_core.engine import agent

    monkeypatch.setattr(agent, "ClaudeSDKClient", _client_with_context(100_000))
    repo = WsRepo(_ws())
    manager = _general_manager(repo, tmp_path)
    await manager.run_turn(_CLI, _conversation(), "small turn")
    assert repo.cleared == []
    assert not manager._pool["c-ws"].replace_pending


async def test_a_disabled_cap_never_resets(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    from joshua_core.engine import agent

    monkeypatch.setattr(agent, "ClaudeSDKClient", _client_with_context(900_000))
    repo = WsRepo(_ws())
    await _general_manager(repo, tmp_path, cap=0).run_turn(_CLI, _conversation(), "big turn")
    assert repo.cleared == []


async def test_an_unknown_context_size_keeps_the_session(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    repo = WsRepo(_ws())
    manager = _general_manager(repo, tmp_path)
    result = SimpleNamespace(context_tokens=None)
    await manager.run_turn(_CLI, _conversation(), "turn")
    await manager._apply_context_cap(manager._pool["c-ws"], _CLI, result)
    assert repo.cleared == []


async def test_the_workspace_cap_ignores_the_general_cap(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    from joshua_core.engine import agent

    monkeypatch.setattr(agent, "ClaudeSDKClient", _client_with_context(6000))
    repo = WsRepo(_ws())
    manager = _general_manager(repo, tmp_path, cap=0)
    await manager.run_turn(_channel(), _conversation(), "big turn")
    assert repo.cleared == ["c-ws"]
    assert manager._pool["c-ws"].replace_reason == "workspace context cap"


async def test_the_fresh_session_gets_the_last_rows(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    prompts: list[str] = []

    class Client(_client_with_context(900_000)):
        async def query(self, prompt):
            prompts.append(prompt)

    from joshua_core.engine import agent

    monkeypatch.setattr(agent, "ClaudeSDKClient", Client)
    repo = WsRepo(_ws())
    repo.tail = [
        {"direction": "in", "content": "the garden plan", "status": "ok"},
        {"direction": "out", "content": "ok, noted", "status": "ok"},
    ]
    manager = _general_manager(repo, tmp_path)
    await manager.run_turn(_CLI, _conversation(), "big turn")
    assert "The last rows of this thread" not in prompts[0]
    assert manager._pool["c-ws"].carry_recent
    await manager.run_turn(_CLI, _conversation(), "next")
    # The old session wrote the handoff before the fresh session started.
    assert prompts[1] == HANDOFF_PROMPT
    handoff = repo.handoff_log[0]
    fresh = prompts[2]
    assert "The handoff that the last session wrote before it ended:" in fresh
    assert handoff in fresh
    assert "The last rows of this thread" in fresh
    assert "- alex: the garden plan" in fresh
    assert "- you: ok, noted" in fresh
    assert ws.HISTORY_HINT in fresh
    # The handoff is not a row of the thread: two turns, four rows.
    assert [t["direction"] for t in repo.transcripts] == ["in", "out", "in", "out"]


async def test_a_failed_handoff_leaves_the_last_rows(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    prompts: list[str] = []

    class Client(_client_with_context(900_000)):
        async def query(self, prompt):
            prompts.append(prompt)
            if prompt == HANDOFF_PROMPT:
                raise RuntimeError("the session is gone")

    from joshua_core.engine import agent

    monkeypatch.setattr(agent, "ClaudeSDKClient", Client)
    repo = WsRepo(_ws())
    repo.tail = [{"direction": "in", "content": "the garden plan", "status": "ok"}]
    manager = _general_manager(repo, tmp_path)
    await manager.run_turn(_CLI, _conversation(), "big turn")
    await manager.run_turn(_CLI, _conversation(), "next")
    assert repo.handoff_log == []
    assert not any(repo.handoffs.values())
    fresh = prompts[-1]
    assert "The handoff that" not in fresh
    assert "- alex: the garden plan" in fresh
    assert ws.HISTORY_HINT in fresh


def test_the_fresh_block_holds_the_handoff_rows_and_history_hint() -> None:
    long_ask = "please " * 200
    rows = [
        {"direction": "in", "content": long_ask, "status": "ok"},
        {"direction": "out", "content": "a" * 1000, "status": "ok"},
    ]
    recent = ws.recent_lines(rows, "alex")
    text = ws.render_block(_ws(), [], recent=recent, handoff="Open questions: which repo?")
    assert "Open questions: which repo?" in text
    # The person's words stay whole; Joshua's own rows are cut short.
    assert " ".join(long_ask.split()) in text
    assert "a" * 1000 not in text
    assert text.rstrip().endswith(ws.HISTORY_HINT)


def test_a_block_with_no_fresh_rows_has_no_history_hint() -> None:
    assert ws.HISTORY_HINT not in ws.render_block(_ws(), [])


def test_turns_group_a_message_with_the_reply_to_it() -> None:
    rows = [
        {"direction": "out", "content": "a reminder", "status": "ok"},
        {"direction": "in", "content": "one", "status": "ok"},
        {"direction": "out", "content": "first", "status": "ok"},
        {"direction": "out", "content": "and more", "status": "ok"},
        {"direction": "in", "content": "two", "status": "ok"},
    ]
    assert [[r["content"] for r in turn] for turn in ws.split_turns(rows)] == [
        ["a reminder"],
        ["one", "first", "and more"],
        ["two"],
    ]


async def test_the_fresh_block_carries_the_last_three_turns_whole() -> None:
    long_reply = "a" * 1000
    repo = WsRepo(_ws())
    for n in range(1, 6):
        repo.tail.append({"direction": "in", "content": f"ask {n}", "status": "ok"})
        repo.tail.append({"direction": "out", "content": f"{long_reply} {n}", "status": "ok"})
    block = ws.WorkspaceBlock(repo)

    text = await block(_ctx(_channel(), fresh=True))

    # The last three turns stand whole, both sides of each, under their own
    # heading, and the newest one is last.
    assert ws.RECENT_TURNS_HEAD in text
    for n in (3, 4, 5):
        assert f"alex: ask {n}" in text
        assert f"you: {long_reply} {n}" in text
    assert text.index("ask 3") < text.index("ask 5")
    # The turns before them are short lines above that heading.
    assert "- alex: ask 1" in text and "- alex: ask 2" in text
    assert f"- you: {long_reply} 1" not in text
    assert text.index("- alex: ask 1") < text.index(ws.RECENT_TURNS_HEAD)


async def test_the_carried_turns_say_the_new_message_comes_after_them() -> None:
    """Core builds the block before it writes the incoming message, so the
    newest carried turn is the last exchange, already answered. The heading
    must not call it the message to answer."""
    repo = WsRepo(_ws())
    repo.tail = [
        {"direction": "in", "content": "the old ask", "status": "ok"},
        {"direction": "out", "content": "the old answer", "status": "ok"},
    ]
    block = ws.WorkspaceBlock(repo)

    text = await block(_ctx(_channel(), fresh=True))

    assert "already answered" in ws.RECENT_TURNS_HEAD
    assert "newest turn is the message you are answering" not in text
    assert text.index(ws.RECENT_TURNS_HEAD) < text.index("alex: the old ask")


async def test_a_rollover_after_a_reply_still_carries_the_turns() -> None:
    """The cap ends a session after any turn, so the newest row of the thread
    may be a reply. The carried turns hold both sides all the same."""
    repo = WsRepo(_ws())
    repo.tail = [
        {"direction": "in", "content": "which roof?", "status": "ok"},
        {"direction": "out", "content": "the south one", "status": "ok"},
    ]

    text = await ws.WorkspaceBlock(repo)(_ctx(_channel(), fresh=True))

    assert "alex: which roof?" in text and "you: the south one" in text


def test_a_carried_message_past_the_cap_is_cut_and_says_so() -> None:
    rows = [{"direction": "in", "content": "x" * (ws.CARRIED_MESSAGE_CHARS + 500), "status": "ok"}]
    carried, older = ws.carried_turns(rows)
    lines = ws.turn_lines(carried, "alex")
    assert older == []
    assert lines[0].startswith("alex: xxx") and lines[0].endswith(ws.CUT_NOTE)
    assert len(lines[0]) < ws.CARRIED_MESSAGE_CHARS + len(ws.CUT_NOTE) + 20


# --- RAG ---------------------------------------------------------------------------------


def test_exclude_paths_map_documents_and_wiki_pages() -> None:
    items = [
        _item(kind="document", ref="solar-quote"),
        _item(kind="document", ref="documents/alex/plan-b.md", title="B"),
        _item(kind="document", ref="x", url="https://v.example/documents/alex/from-url?v=1"),
        _item(kind="wiki", ref="notes/solar.md"),
        _item(kind="wiki", ref="wiki/garden"),
        _item(kind="link", ref="https://example.org/a"),
    ]
    assert ws.exclude_paths(_ws(), items) == {
        "documents/alex/solar-quote.md",
        "documents/alex/plan-b.md",
        "documents/alex/x.md",
        "documents/alex/from-url.md",
        "wiki/notes/solar.md",
        "wiki/garden.md",
    }


def test_exclude_paths_of_a_shared_workspace_are_shared_documents() -> None:
    items = [_item(kind="document", ref="solar-quote"), _item(kind="wiki", ref="notes/solar.md")]
    assert ws.exclude_paths(_ws(shared=True, members=("mia",)), items) == {
        "documents/shared/solar-quote.md",
        "wiki/notes/solar.md",
    }


def _chunk(path: str) -> KbChunk:
    return KbChunk(
        person_id="alex",
        source="files",
        kind="wiki",
        path=path,
        title=path,
        heading="",
        text=f"text of {path}",
        similarity=0.95,
    )


class _Store:
    def __init__(self, rows):
        self.rows = rows

    async def kb_search(self, *a, **k):
        return list(self.rows)


class _AuditRepo:
    def __init__(self):
        self.events = []

    async def add_kb_event(self, **kw):
        self.events.append(kw)


async def test_kb_context_skips_the_excluded_paths(monkeypatch) -> None:
    monkeypatch.setattr(embed_module, "embed", lambda text, model: [0.1] * 384)
    store = _Store([_chunk("wiki/in-workspace.md"), _chunk("wiki/elsewhere.md")])
    ctx = SimpleNamespace(
        text="what is the plan for the roof",
        person_id="alex",
        turn_id="t",
        conversation=SimpleNamespace(id="c", person_id="alex"),
        role="member",
    )
    kwargs = dict(
        store=store,
        repo=_AuditRepo(),
        embed_model="m",
        full_sim=0.7,
        hint_sim=0.5,
        top_k=3,
        max_chars=500,
        recency_bonus=0.0,
        recency_half_life_days=30,
        per_doc_cap=2,
    )
    plain = await kb_context(ctx, **kwargs)
    skipped = await kb_context(ctx, exclude_paths={"wiki/in-workspace.md"}, **kwargs)
    assert "in-workspace" in plain and "elsewhere" in plain
    assert "in-workspace" not in skipped and "elsewhere" in skipped


async def test_rag_exclude_paths_reads_only_a_workspace_channel() -> None:
    repo = WsRepo(_ws(), [_item(kind="wiki", ref="solar")])
    on = await ws.rag_exclude_paths(repo, _ctx(_channel()))
    off = await ws.rag_exclude_paths(repo, _ctx(Channel(id="cli:alex", channel_type="cli")))
    assert on == {"wiki/solar.md"} and off == set()
    assert await ws.rag_exclude_paths(repo, SimpleNamespace()) == set()


# --- the delivery gate ----------------------------------------------------------------------


def test_the_delivery_gate_drops_a_workspace_target_only() -> None:
    assert workspace_delivery_target(channel_type="workspace", target=f"workspace:{WS_ID}") is None
    assert workspace_delivery_target(channel_type="telegram", target="telegram:1") == "telegram:1"
    assert workspace_delivery_target(channel_type="cli", target="cli:alex") == "cli:alex"


# --- the builtin tools ---------------------------------------------------------------------------


def _deps(repo: WsRepo, channel: Channel | None = None, person_id: str | None = "alex") -> ToolDeps:
    """``person_id`` is the person of the turn. None is an event turn: a job or
    a scheduled task wrote it, and nobody spoke."""
    return ToolDeps(
        repo=repo,
        conversation=_conversation(),
        channel=channel or _channel(),
        tz="UTC",
        person_id=person_id,
    )


def _text(reply: dict) -> str:
    return reply["content"][0]["text"]


def _names(server: dict) -> set[str]:
    return {t.name for t in server["tools"]}


@pytest.fixture
def listed_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the builder return its tools, so a test reads their names."""
    monkeypatch.setattr(
        ws_tools, "create_sdk_mcp_server", lambda *, name, version, tools: {"tools": tools}
    )


async def test_add_in_a_workspace_defaults_to_the_current_one() -> None:
    repo = WsRepo(_ws())
    reply = await ws_tools.do_add_to_workspace(
        _deps(repo), kind="link", ref="https://example.org", title="Quote site"
    )
    assert "Added link" in _text(reply)
    assert repo.added[0]["workspace_id"] == WS_ID
    assert repo.added[0]["seen"] is True


async def test_add_in_normal_chat_needs_a_workspace_and_marks_the_item_unseen() -> None:
    repo = WsRepo(_ws(), None)
    repo.others = [
        _ws(id="22222222-2222-2222-2222-222222222222", slug="turkey", title="Thanksgiving plans")
    ]
    normal = Channel(id="cli:alex", channel_type="cli")

    missing = await ws_tools.do_add_to_workspace(
        _deps(repo, normal), kind="link", ref="r", title="Recipe"
    )
    assert "Name the workspace" in _text(missing)
    assert repo.added == []

    by_title = await ws_tools.do_add_to_workspace(
        _deps(repo, normal), kind="link", ref="r", title="Recipe", workspace="thanksgiving PLANS"
    )
    assert "Thanksgiving plans" in _text(by_title)
    assert repo.added[0]["workspace_id"].startswith("2222")
    assert repo.added[0]["seen"] is False

    unknown = await ws_tools.do_add_to_workspace(
        _deps(repo, normal), kind="link", ref="r", title="R", workspace="nowhere"
    )
    assert "No such workspace" in _text(unknown) and "solar" in _text(unknown)


async def test_add_refuses_a_bad_kind_and_an_empty_ref() -> None:
    repo = WsRepo(_ws())
    assert "Unknown kind" in _text(
        await ws_tools.do_add_to_workspace(_deps(repo), kind="photo", ref="r", title="t")
    )
    assert "Give a ref" in _text(
        await ws_tools.do_add_to_workspace(_deps(repo), kind="link", ref=" ", title="t")
    )
    assert repo.added == []


async def test_update_notes_replaces_them_in_a_workspace_only(tmp_path) -> None:
    repo = WsRepo(_ws())
    assert "Notes updated" in _text(
        await ws_tools.do_update_workspace_notes(_deps(repo), notes=" a ", data_dir=tmp_path)
    )
    assert read_notes(_ws(), tmp_path) == "a"
    normal = Channel(id="cli:alex", channel_type="cli")
    assert "not a workspace" in _text(
        await ws_tools.do_update_workspace_notes(_deps(repo, normal), notes="x", data_dir=tmp_path)
    )
    assert "Notes updated" in _text(
        await ws_tools.do_update_workspace_notes(_deps(repo), notes="b" * 5000, data_dir=tmp_path)
    )
    too_long = await ws_tools.do_update_workspace_notes(
        _deps(repo), notes="x" * 20_000, data_dir=tmp_path
    )
    assert "Keep them under" in _text(too_long)
    assert read_notes(_ws(), tmp_path) == "b" * 5000


async def test_send_to_normal_chat_goes_to_the_main_conversation_with_a_link() -> None:
    repo = WsRepo(_ws())
    repo.main = Conversation(
        id="m", channel_id="telegram:1", person_id="alex", last_channel_id="imessage:+1"
    )
    sent: list[tuple[str, str]] = []

    async def deliver(target: str, text: str) -> bool:
        sent.append((target, text))
        return True

    settings = make_settings(mcp=MCP)
    reply = await ws_tools.do_send_to_normal_chat(
        _deps(repo), text="Done", settings=settings, deliver=deliver
    )
    assert "Sent" in _text(reply)
    assert sent == [
        ("imessage:+1", "Done\n\nSolar install: https://joshua.example.org/chat/w/alex/solar")
    ]


async def test_send_to_normal_chat_falls_back_to_the_path_and_reports_failures() -> None:
    repo = WsRepo(_ws())
    settings = make_settings()  # no viewer_url
    assert ws_tools.chat_link(settings, _ws()) == "/chat/w/alex/solar"
    # A shared workspace stands in the `shared` namespace, not under its owner.
    shared = _ws(shared=True, members=("mia",))
    assert ws_tools.chat_link(settings, shared) == "/chat/w/shared/solar"

    async def no(target: str, text: str) -> bool:
        return False

    async def yes(target: str, text: str) -> bool:
        return True

    kwargs = dict(text="Done", settings=settings)
    assert "no normal chat" in _text(
        await ws_tools.do_send_to_normal_chat(_deps(repo), deliver=yes, **kwargs)
    )
    repo.main = Conversation(id="m", channel_id="telegram:1", person_id="alex")
    assert "not delivered" in _text(
        await ws_tools.do_send_to_normal_chat(_deps(repo), deliver=no, **kwargs)
    )
    assert "not available" in _text(
        await ws_tools.do_send_to_normal_chat(_deps(repo), deliver=None, **kwargs)
    )
    assert "Give the text" in _text(
        await ws_tools.do_send_to_normal_chat(_deps(repo), text=" ", settings=settings, deliver=yes)
    )
    normal = Channel(id="cli:alex", channel_type="cli")
    assert "not a workspace" in _text(
        await ws_tools.do_send_to_normal_chat(_deps(repo, normal), deliver=yes, **kwargs)
    )


def _shared_ws() -> Workspace:
    return _ws(shared=True, members=("mia",))


async def _sent_to_normal_chat(repo: WsRepo, person_id: str | None) -> list[tuple[str, str]]:
    sent: list[tuple[str, str]] = []

    async def deliver(target: str, text: str) -> bool:
        sent.append((target, text))
        return True

    reply = await ws_tools.do_send_to_normal_chat(
        _deps(repo, _shared_channel(), person_id=person_id),
        text="Done",
        settings=make_settings(),
        deliver=deliver,
    )
    assert "Sent" in _text(reply)
    return sent


async def test_send_to_normal_chat_of_a_shared_workspace_reaches_the_speaker_alone() -> None:
    """One recipient, the person of the turn. Nobody else in the workspace
    hears it: the agent writes in the thread to tell everybody."""
    repo = WsRepo(_shared_ws())
    repo.main = Conversation(id="m", channel_id="telegram:2", person_id="mia")

    sent = await _sent_to_normal_chat(repo, "mia")

    assert repo.mains == ["mia"]
    assert sent == [("telegram:2", "Done\n\nSolar install: /chat/w/shared/solar")]


async def test_send_to_normal_chat_of_an_event_turn_reaches_the_owner() -> None:
    """A job event or a scheduled task has no speaker, so the owner gets it."""
    repo = WsRepo(_shared_ws())
    repo.main = Conversation(id="m", channel_id="telegram:1", person_id="alex")

    sent = await _sent_to_normal_chat(repo, None)

    assert repo.mains == ["alex"]
    assert sent == [("telegram:1", "Done\n\nSolar install: /chat/w/shared/solar")]


async def test_the_tools_of_a_shared_workspace_act_for_each_of_its_people(tmp_path) -> None:
    repo = WsRepo(_shared_ws())
    shared = _shared_channel()
    for person in ("alex", "mia", None):
        added = await ws_tools.do_add_to_workspace(
            _deps(repo, shared, person_id=person), kind="link", ref="r", title="Spec"
        )
        assert "Added link" in _text(added)
        assert "Notes updated" in _text(
            await ws_tools.do_update_workspace_notes(
                _deps(repo, shared, person_id=person), notes="n", data_dir=tmp_path
            )
        )
    assert [a["workspace_id"] for a in repo.added] == [WS_ID] * 3
    # A person who is not in the workspace reaches nothing in its thread.
    outsider = _deps(repo, shared, person_id="sam")
    assert "No such workspace" in _text(
        await ws_tools.do_add_to_workspace(outsider, kind="link", ref="r", title="Spec")
    )
    assert "not found" in _text(
        await ws_tools.do_update_workspace_notes(outsider, notes="x", data_dir=tmp_path)
    )
    assert len(repo.added) == 3
    assert read_notes(_shared_ws(), tmp_path) == "n"


# --- the running charm of the chat ----------------------------------------------------------------


async def test_job_started_lights_one_charm_and_job_ended_takes_it_off() -> None:
    repo = WsRepo(_ws())
    started = await ws_tools.do_job_started(
        _deps(repo), label="Waiting on the developer run", kind="developer", ref="task-7"
    )
    assert "still working" in _text(started)
    assert await workspace_jobs.running_charm(repo, _ws()) == {
        "label": "Waiting on the developer run",
        "since": datetime(2026, 1, 1, 10, 0, tzinfo=UTC).isoformat(),
    }
    ended = await ws_tools.do_job_ended(_deps(repo), kind="developer", ref="task-7")
    assert "off" in _text(ended)
    assert await workspace_jobs.running_charm(repo, _ws()) is None
    # Nothing runs any more, so a second end says so and writes nothing.
    assert "No job" in _text(await ws_tools.do_job_ended(_deps(repo)))


async def test_the_pair_of_tools_acts_on_one_row_whatever_the_kind() -> None:
    """The ref is the key of the pair: a start that gives a kind the row cannot
    carry still writes the row the end of that ref finds, and the start names
    the ref to end it with."""
    repo = WsRepo(_ws())
    started = await ws_tools.do_job_started(
        _deps(repo), label="The developer run", kind="Not A Kind!", ref="task-7"
    )
    assert "task-7" in _text(started)
    assert [(job.kind, job.ref) for job in repo.jobs] == [(ws_tools.AGENT_JOB_KIND, "task-7")]
    ended = await ws_tools.do_job_ended(_deps(repo), kind="developer", ref="task-7")
    assert "off" in _text(ended)
    assert await workspace_jobs.running_charm(repo, _ws()) is None


async def test_two_jobs_of_a_workspace_are_one_charm() -> None:
    repo = WsRepo(_ws())
    await ws_tools.do_job_started(_deps(repo), label="The developer run", kind="developer")
    await ws_tools.do_job_started(_deps(repo), label="The reading subagent", kind="subagent")
    assert len(await repo.running_workspace_jobs(WS_ID)) == 2
    charm = await workspace_jobs.running_charm(repo, _ws())
    assert charm is not None and charm["label"] == "The developer run"
    # The end of both is one end, and the charm goes with the last of them.
    assert "2 job(s)" in _text(await ws_tools.do_job_ended(_deps(repo)))
    assert await workspace_jobs.running_charm(repo, _ws()) is None


async def test_a_failed_job_leaves_a_line_in_the_thread() -> None:
    repo = WsRepo(_ws())
    await ws_tools.do_job_started(_deps(repo), label="The developer run", kind="developer")
    await ws_tools.do_job_ended(_deps(repo), outcome="failed", detail="the branch did not build")
    assert [(row["direction"], row["content"]) for row in repo.transcripts] == [
        ("inject", "A job of this workspace failed: the branch did not build")
    ]
    assert await workspace_jobs.running_charm(repo, _ws()) is None


async def test_a_job_that_names_no_kind_is_a_job_of_the_agent() -> None:
    repo = WsRepo(_ws())
    await ws_tools.do_job_started(_deps(repo), label="Reading the logs")
    await ws_tools.do_job_started(_deps(repo), label="Reading the logs", kind="Not A Kind!")
    assert [job.kind for job in repo.jobs] == [ws_tools.AGENT_JOB_KIND] * 2


async def test_only_a_workspace_chat_has_a_running_indicator() -> None:
    repo = WsRepo(_ws())
    normal = Channel(id="cli:alex", channel_type="cli")
    assert "Only a workspace chat" in _text(
        await ws_tools.do_job_started(_deps(repo, normal), label="Reading the logs")
    )
    assert "Only a workspace chat" in _text(await ws_tools.do_job_ended(_deps(repo, normal)))
    assert repo.jobs == []


# --- notify_user ---------------------------------------------------------------------------------

# The clock of the notify tests: every one of them passes `now`, so the
# ten-minute guard is tested with no wait.
MOMENT = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)


class Notifier:
    """``push.send_to_person`` in a list: one report for one notification."""

    def __init__(self, sent: int = 1) -> None:
        self.sent = sent
        self.calls: list[tuple[str, Any]] = []

    async def __call__(self, person_id: str, notification: Any) -> SendReport:
        self.calls.append((person_id, notification))
        return SendReport(sent=self.sent)


async def _notify(
    repo: WsRepo,
    *,
    person: str = "alex",
    text: str = "Which quote do we take?",
    url: str | None = None,
    person_id: str | None = "mia",
    now: datetime | None = MOMENT,
    notify: Notifier | None = None,
    deliver: Any = None,
    channel: Channel | None = None,
    settings: Any = None,
) -> dict:
    """``notify_user`` as the agent calls it: mia writes the turn and alex is
    the person it asks about."""
    return await ws_tools.do_notify_user(
        _deps(repo, channel or _shared_channel(), person_id=person_id),
        person=person,
        text=text,
        url=url,
        settings=settings or make_settings(),
        deliver=deliver,
        notify=notify,
        now=now,
    )


def _decisions(caplog: pytest.LogCaptureFixture) -> list[dict]:
    """The decision lines of ``notify_user``, in order."""
    return [
        r.msg
        for r in caplog.records
        if isinstance(r.msg, dict) and r.msg.get("message") == "notify decision"
    ]


def _with_a_device() -> WsRepo:
    repo = WsRepo(_shared_ws())
    repo.push_subscriptions.rows["alex"] = [SimpleNamespace(endpoint="https://push/1")]
    return repo


async def test_notify_user_reaches_the_person_once_and_a_later_line_folds() -> None:
    """One question to alex notifies them once. A line a minute later folds
    into the notification they have, and one eleven minutes later is new."""
    repo = _with_a_device()
    notifier = Notifier()

    first = await _notify(repo, notify=notifier)
    assert "Notified alex on their phone" in _text(first)
    person, notification = notifier.calls[0]
    assert person == "alex"
    assert notification.title == "Solar install"
    assert notification.body == "Which quote do we take?"
    assert notification.url == "/chat/w/shared/solar"
    # The tag of the workspace: the browser replaces the older line with this one.
    assert notification.tag == "solar"
    assert repo.notify_prefs.rows[("alex", WS_ID)].last_notified_at == MOMENT

    folded = await _notify(
        repo, text="And the roof?", notify=notifier, now=MOMENT + timedelta(minutes=1)
    )
    assert "folds into that notification" in _text(folded)
    assert len(notifier.calls) == 1

    later = await _notify(
        repo, text="The installer called", notify=notifier, now=MOMENT + timedelta(minutes=11)
    )
    assert "Notified alex" in _text(later)
    assert [n.tag for _, n in notifier.calls] == ["solar", "solar"]
    assert repo.notify_prefs.rows[("alex", WS_ID)].last_notified_at == MOMENT + timedelta(
        minutes=11
    )


async def test_notify_user_falls_back_to_the_normal_chat_of_a_person_with_no_device() -> None:
    repo = WsRepo(_shared_ws())
    repo.main = Conversation(id="m", channel_id="telegram:1", person_id="alex")
    notifier = Notifier()
    sent: list[tuple[str, str]] = []

    async def deliver(target: str, text: str) -> bool:
        sent.append((target, text))
        return True

    reply = await _notify(repo, notify=notifier, deliver=deliver)

    assert "Notified alex in their normal chat" in _text(reply)
    assert notifier.calls == []
    assert repo.mains == ["alex"]
    assert sent == [
        ("telegram:1", "Which quote do we take?\n\nSolar install: /chat/w/shared/solar")
    ]


async def test_notify_user_says_so_when_nothing_reached_the_person() -> None:
    """A person with no device and no normal chat keeps no send stamp, so the
    next line tries again."""
    repo = WsRepo(_shared_ws())

    async def deliver(target: str, text: str) -> bool:
        return False

    assert "did not reach alex" in _text(await _notify(repo, deliver=deliver))
    assert "did not reach alex" in _text(await _notify(repo, deliver=None))
    assert repo.notify_prefs.rows == {}


async def test_notify_user_never_notifies_the_person_who_wrote_the_turn() -> None:
    repo = _with_a_device()
    notifier = Notifier()

    reply = await _notify(repo, person="alex", person_id="alex", notify=notifier)

    assert "alex wrote this turn" in _text(reply)
    assert notifier.calls == [] and repo.notify_prefs.rows == {}


async def test_notify_user_is_silent_for_a_person_who_is_reading_the_thread() -> None:
    """Their ``last_read_turn_id`` is the newest turn, so they have it in front
    of them."""
    repo = _with_a_device()
    repo.unread["alex"] = 0
    notifier = Notifier()

    reply = await _notify(repo, notify=notifier)

    assert "read this thread to its newest row" in _text(reply)
    assert notifier.calls == [] and repo.notify_prefs.rows == {}


async def test_notify_user_takes_a_roster_name_and_refuses_anybody_else() -> None:
    repo = _with_a_device()
    notifier = Notifier()

    assert "Notified alex" in _text(await _notify(repo, person="ALEX", notify=notifier))

    outside = await _notify(repo, person="sam", notify=notifier)
    assert "'sam' is not in this workspace" in _text(outside)
    assert "alex, mia" in _text(outside)
    assert len(notifier.calls) == 1


async def test_notify_user_is_not_for_a_personal_workspace() -> None:
    """The builder withholds the tool there; the handler says so as well."""
    repo = _with_a_device()
    assert default_mode(False) == "off"
    reply = await _notify(repo, person="alex", person_id=None, channel=_channel())
    assert "for a shared workspace" in _text(reply)


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("off", "Notifications are off for alex"),
        ("decide", "Notified alex"),
        ("all", "Notified alex"),
    ],
)
async def test_notify_user_follows_the_mode_of_the_person(mode: str, expected: str) -> None:
    repo = _with_a_device()
    notifier = Notifier()
    await repo.notify_prefs.set_mode("alex", WS_ID, mode)

    reply = await _notify(repo, notify=notifier)

    assert expected in _text(reply)
    assert len(notifier.calls) == (0 if mode == "off" else 1)
    # A send keeps the mode of the person: only the control changes it.
    assert repo.notify_prefs.rows[("alex", WS_ID)].mode == mode


async def test_notify_user_needs_text_and_a_workspace_row() -> None:
    repo = _with_a_device()
    assert "Give the text" in _text(await _notify(repo, text="  "))
    assert "was not found" in _text(await _notify(WsRepo(None)))


async def test_notify_user_opens_the_url_it_is_given_and_the_thread_by_default() -> None:
    """Lauren settles the meal plan and asks Joshua to check it with Alex: the
    tap lands on the document, not on the thread."""
    repo = _with_a_device()
    repo.main = Conversation(id="m", channel_id="telegram:1", person_id="alex")
    notifier = Notifier()
    sent: list[tuple[str, str]] = []

    async def deliver(target: str, text: str) -> bool:
        sent.append((target, text))
        return True

    await _notify(
        repo,
        text="The meal plan is settled. Does it work for you?",
        url="/documents/shared/meal-plan",
        notify=notifier,
        deliver=deliver,
    )
    _, notification = notifier.calls[0]
    assert notification.url == "/documents/shared/meal-plan"
    # The tag and the title stay the workspace's, so the lines of one
    # workspace still collapse into the newest.
    assert notification.title == "Solar install" and notification.tag == "solar"

    # A person with no device gets the same path in their normal chat.
    plain = WsRepo(_shared_ws())
    plain.main = Conversation(id="m", channel_id="telegram:1", person_id="alex")
    await _notify(plain, text="Does it work for you?", url="/wiki/recipes.md", deliver=deliver)
    assert sent == [("telegram:1", "Does it work for you?\n\nSolar install: /wiki/recipes.md")]

    # With no url the notification opens this thread.
    await _notify(_with_a_device(), notify=notifier)
    assert notifier.calls[1][1].url == "/chat/w/shared/solar"


async def test_notify_user_pushes_the_path_and_writes_the_address_in_a_chat() -> None:
    """With ``viewer_url`` set the payload still carries the path, because the
    service worker follows a path and throws an absolute address away. The
    message of a normal chat carries the whole address, which a person clicks.
    """
    settings = make_settings(mcp=MCP)  # viewer_url is set
    notifier = Notifier()
    sent: list[tuple[str, str]] = []

    async def deliver(target: str, text: str) -> bool:
        sent.append((target, text))
        return True

    await _notify(_with_a_device(), url="/wiki/recipes/x", notify=notifier, settings=settings)
    assert notifier.calls[0][1].url == "/wiki/recipes/x"

    # With no url the path is this thread, and it is a path in the payload too.
    await _notify(_with_a_device(), notify=notifier, settings=settings)
    assert notifier.calls[1][1].url == "/chat/w/shared/solar"

    plain = WsRepo(_shared_ws())
    plain.main = Conversation(id="m", channel_id="telegram:1", person_id="alex")
    await _notify(
        plain, text="Does it work?", url="/wiki/recipes/x", deliver=deliver, settings=settings
    )
    assert sent == [
        (
            "telegram:1",
            "Does it work?\n\nSolar install: https://joshua.example.org/wiki/recipes/x",
        )
    ]


@pytest.mark.parametrize(
    "url", ["https://elsewhere.example/page", "//elsewhere.example", "chat", "mailto:mia@x.test"]
)
async def test_notify_user_refuses_a_url_that_is_not_a_path_in_the_app(url: str) -> None:
    """The one validator of both notify tools: the tap opens Joshua, as the
    service worker's ``notificationclick`` allows nothing else."""
    notifier = Notifier()
    reply = await _notify(_with_a_device(), url=url, notify=notifier)
    assert "must be a path inside Joshua" in _text(reply)
    assert notifier.calls == []


async def test_notify_user_logs_the_decision_and_the_guard_that_stopped_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One line per call: the person, the workspace, whether a notification
    went, and the guard that held it."""
    repo = _with_a_device()
    notifier = Notifier()
    with caplog.at_level("INFO"):
        await _notify(repo, notify=notifier)
        await _notify(repo, notify=notifier, now=MOMENT + timedelta(minutes=1))
        await _notify(repo, person="alex", person_id="alex", notify=notifier)

    assert [(d["person"], d["workspace"], d["sent"], d["guard"]) for d in _decisions(caplog)] == [
        ("alex", WS_ID, True, None),
        ("alex", WS_ID, False, ws_tools.GUARD_FOLD),
        ("alex", WS_ID, False, ws_tools.GUARD_WRITER),
    ]


async def test_the_decision_line_names_the_mode_the_read_state_and_a_send_that_reached_nobody(
    caplog: pytest.LogCaptureFixture,
) -> None:
    off = _with_a_device()
    await off.notify_prefs.set_mode("alex", WS_ID, "off")
    reading = _with_a_device()
    reading.unread["alex"] = 0

    with caplog.at_level("INFO"):
        await _notify(off, notify=Notifier())
        await _notify(reading, notify=Notifier())
        # No device and no normal chat: the send reached nobody.
        await _notify(WsRepo(_shared_ws()))

    decisions = _decisions(caplog)
    assert [d["guard"] for d in decisions] == [
        ws_tools.GUARD_OFF,
        ws_tools.GUARD_READING,
        ws_tools.GUARD_UNREACHED,
    ]
    assert [d["sent"] for d in decisions] == [False, False, False]


def test_a_shared_workspace_adds_notify_user_to_the_tools_of_a_workspace(
    listed_tools: None,
) -> None:
    """The builder declines a shared chat that is not a workspace, not a shared
    workspace, and a shared workspace is the one place ``notify_user`` is in."""
    deps = _deps(WsRepo(_shared_ws()), _shared_channel(), person_id="mia")
    server = ws_tools.build_workspace_server(deps, make_settings())
    assert _names(server) == {
        "add_to_workspace",
        "update_workspace_notes",
        "update_workspace_notes_section",
        "send_to_normal_chat",
        "job_started",
        "job_ended",
        "notify_user",
        "notify_person",
    }


def test_the_server_has_seven_tools_in_a_workspace_and_six_in_normal_chat(
    listed_tools: None,
) -> None:
    settings = make_settings()
    repo = WsRepo(_ws())
    in_ws = ws_tools.build_workspace_server(_deps(repo), settings)
    normal = ws_tools.build_workspace_server(
        _deps(repo, Channel(id="cli:alex", channel_type="cli")), settings
    )
    assert _names(in_ws) == {
        "add_to_workspace",
        "update_workspace_notes",
        "update_workspace_notes_section",
        "send_to_normal_chat",
        "job_started",
        "job_ended",
        "notify_person",
    }
    assert _names(normal) == {
        "add_to_workspace",
        "notify_person",
        "send_to_workspace",
        "tell_workspace",
        "list_workspaces",
        "workspace_status",
    }


# --- notify_person -------------------------------------------------------------------------------

ROSTER = BASE_CONFIG + "  - id: sam\n    name: Sam\n    role: guest\n"

# The public address of this instance, for the tests that read a link.
VIEWER_URL = "workspaces:\n  viewer_url: https://joshua.example.org/\n"


def _roster(extra: str = "") -> Any:
    """The settings of these tests: alex and mia are members, sam is a guest."""
    return config_module.parse(ROSTER + extra, env={}, source="<test>")


@pytest.fixture
def no_notified() -> Any:
    """``notify_person`` holds its ten minutes in a module-level map, so a test
    starts with nobody notified."""
    ws_tools.clear_notified()
    yield
    ws_tools.clear_notified()


async def _notify_person(
    repo: WsRepo,
    *,
    person: str = "mia",
    text: str = "The installer called about tomorrow",
    url: str | None = None,
    person_id: str | None = "alex",
    channel: Channel | None = None,
    settings: Any = None,
    now: datetime | None = MOMENT,
    notify: Notifier | None = None,
    deliver: Any = None,
) -> dict:
    """``notify_person`` as the agent calls it: alex writes the turn in a normal
    chat and mia is the person it names."""
    return await ws_tools.do_notify_person(
        _deps(repo, channel or Channel(id="cli:alex", channel_type="cli"), person_id=person_id),
        person=person,
        text=text,
        url=url,
        settings=settings or _roster(),
        deliver=deliver,
        notify=notify,
        now=now,
    )


def _mia_has_a_device() -> WsRepo:
    repo = WsRepo(None)
    repo.push_subscriptions.rows["mia"] = [SimpleNamespace(endpoint="https://push/1")]
    return repo


async def test_notify_person_reaches_a_phone_from_a_normal_chat(no_notified: None) -> None:
    repo = _mia_has_a_device()
    notifier = Notifier()

    reply = await _notify_person(repo, notify=notifier, url="/wiki/recipes.md")

    assert "Notified mia on their phone" in _text(reply)
    person, notification = notifier.calls[0]
    assert person == "mia"
    assert notification.title == "Joshua"
    assert notification.body == "The installer called about tomorrow"
    assert notification.url == "/wiki/recipes.md"
    assert notification.tag == ws_tools.NOTIFY_TAG


async def test_notify_person_falls_back_to_the_normal_chat_of_a_person_with_no_device(
    no_notified: None,
) -> None:
    repo = WsRepo(None)
    repo.main = Conversation(id="m", channel_id="telegram:2", person_id="mia")
    notifier = Notifier()
    sent: list[tuple[str, str]] = []

    async def deliver(target: str, text: str) -> bool:
        sent.append((target, text))
        return True

    reply = await _notify_person(repo, notify=notifier, deliver=deliver)

    assert "Notified mia in their normal chat" in _text(reply)
    assert notifier.calls == []
    assert repo.mains == ["mia"]
    # The path is their own chat, where the text is, so the message is the line
    # and nothing else.
    assert sent == [("telegram:2", "The installer called about tomorrow")]


async def test_notify_person_puts_a_path_in_the_message_of_a_normal_chat(
    no_notified: None,
) -> None:
    repo = WsRepo(None)
    repo.main = Conversation(id="m", channel_id="telegram:2", person_id="mia")
    sent: list[tuple[str, str]] = []

    async def deliver(target: str, text: str) -> bool:
        sent.append((target, text))
        return True

    await _notify_person(repo, url="/chat", deliver=deliver, text="Look at the recipe")

    assert sent == [("telegram:2", "Look at the recipe\n\n/chat")]


async def test_notify_person_pushes_the_path_and_writes_the_address_in_a_chat(
    no_notified: None,
) -> None:
    """Alex asks for the recipe: with ``viewer_url`` set the payload carries the
    path, because the service worker throws an absolute address away, and the
    tap lands on the page. The message of a normal chat carries the whole
    address, which a person clicks."""
    settings = _roster(VIEWER_URL)
    recipe = "/wiki/recipes/thanksgiving-turkey-kevin-belton"
    notifier = Notifier()
    sent: list[tuple[str, str]] = []

    async def deliver(target: str, text: str) -> bool:
        sent.append((target, text))
        return True

    await _notify_person(_mia_has_a_device(), url=recipe, notify=notifier, settings=settings)
    assert notifier.calls[0][1].url == recipe

    plain = WsRepo(None)
    plain.main = Conversation(id="m", channel_id="telegram:2", person_id="mia")
    # Eleven minutes later, so the per-person guard holds nothing back.
    await _notify_person(
        plain,
        text="The turkey recipe",
        url=recipe,
        deliver=deliver,
        settings=settings,
        now=MOMENT + timedelta(minutes=11),
    )
    assert sent == [
        ("telegram:2", f"The turkey recipe\n\nhttps://joshua.example.org{recipe}"),
    ]


async def test_notify_person_sends_one_notification_per_person_in_ten_minutes(
    no_notified: None,
) -> None:
    repo = _mia_has_a_device()
    repo.push_subscriptions.rows["alex"] = [SimpleNamespace(endpoint="https://push/2")]
    notifier = Notifier()

    assert "Notified mia" in _text(await _notify_person(repo, notify=notifier))

    held = await _notify_person(
        repo, notify=notifier, text="And the roof?", now=MOMENT + timedelta(minutes=1)
    )
    assert "notified 1 minute(s) ago" in _text(held)
    assert len(notifier.calls) == 1
    # The limit is that person's own: another person is notified in the same
    # minute.
    assert "Notified alex" in _text(
        await _notify_person(repo, person="alex", person_id="mia", notify=notifier)
    )
    later = await _notify_person(repo, notify=notifier, now=MOMENT + timedelta(minutes=11))
    assert "Notified mia" in _text(later)
    assert [p for p, _ in notifier.calls] == ["mia", "alex", "mia"]


async def test_notify_person_takes_an_id_or_a_name_and_refuses_anybody_else(
    no_notified: None,
) -> None:
    repo = _mia_has_a_device()
    notifier = Notifier()

    assert "Notified mia" in _text(await _notify_person(repo, person="MIA", notify=notifier))
    ws_tools.clear_notified()
    assert "Notified mia" in _text(await _notify_person(repo, person=" Mia ", notify=notifier))

    nobody = await _notify_person(repo, person="lauren", notify=notifier)
    assert "'lauren' is nobody here" in _text(nobody)
    assert "Give the text" in _text(await _notify_person(repo, text="  "))
    assert len(notifier.calls) == 2


async def test_notify_person_refuses_an_ambiguous_name_and_names_the_candidates(
    no_notified: None,
) -> None:
    """Two people called Lauren: the tool asks for an id rather than guessing."""
    settings = _roster(
        "  - id: lauren-k\n    name: Lauren\n    role: member\n"
        "  - id: lauren-s\n    name: Lauren\n    role: member\n"
    )
    notifier = Notifier()
    repo = WsRepo(None)
    repo.push_subscriptions.rows["lauren-k"] = [SimpleNamespace(endpoint="https://push/3")]

    reply = await _notify_person(repo, person="Lauren", settings=settings, notify=notifier)

    assert "More than one person is called 'Lauren'" in _text(reply)
    assert "Lauren (lauren-k), Lauren (lauren-s)" in _text(reply)
    assert notifier.calls == []
    # The id of one of them still reaches that one.
    assert "Notified lauren-k" in _text(
        await _notify_person(repo, person="lauren-k", settings=settings, notify=notifier)
    )


@pytest.mark.parametrize(
    "url", ["https://elsewhere.example/page", "//elsewhere.example", "chat", "mailto:mia@x.test"]
)
async def test_notify_person_refuses_a_url_that_is_not_a_path_in_the_app(
    no_notified: None, url: str
) -> None:
    notifier = Notifier()
    reply = await _notify_person(_mia_has_a_device(), url=url, notify=notifier)
    assert "must be a path inside Joshua" in _text(reply)
    assert notifier.calls == []


async def test_notify_person_says_so_when_nothing_reached_the_person(no_notified: None) -> None:
    """Nothing reached them, so no stamp is kept and the next line tries again."""
    repo = WsRepo(None)
    assert "did not reach mia" in _text(await _notify_person(repo, deliver=None))
    assert ws_tools._NOTIFIED == {}


def test_notify_person_is_in_every_chat_of_a_member_and_in_none_of_a_guest(
    listed_tools: None,
) -> None:
    settings = _roster()
    normal = Channel(id="cli:alex", channel_type="cli")
    for channel in (normal, _channel(), _shared_channel()):
        deps = _deps(WsRepo(_shared_ws()), channel, person_id="alex")
        assert "notify_person" in _names(ws_tools.build_workspace_server(deps, settings))
    guest = _deps(WsRepo(_ws(owner="sam")), normal, person_id="sam")
    assert "notify_person" not in _names(ws_tools.build_workspace_server(guest, settings))
    # An event turn has no person, so it has nobody to send as.
    nobody = _deps(WsRepo(_ws()), _channel(), person_id=None)
    assert "notify_person" not in _names(ws_tools.build_workspace_server(nobody, settings))


# --- the text of a notification, in the chat it comes from ---------------------------------------

# A line longer than the body of a notification, so the short body and the
# whole text are two different strings.
LONG = (
    "The installer called: they take Tuesday morning or Thursday afternoon, and the "
    "Thursday slot keeps the scaffolding up one more day, which the neighbour agreed "
    "to last week. Which one do we take?"
)


async def test_a_workspace_notification_writes_its_whole_text_in_the_thread() -> None:
    """The notification carries one short line and goes away on a tap, so the
    thread it comes from holds the whole text, and the tap opens that thread."""
    repo = _with_a_device()
    notifier = Notifier()

    reply = await _notify(repo, text=LONG, notify=notifier)

    assert "Notified alex on their phone" in _text(reply)
    _, notification = notifier.calls[0]
    assert notification.body.endswith("...") and len(notification.body) == 160
    assert notification.url == "/chat/w/shared/solar"
    assert repo.notification_rows == [
        ("c-ws", f"{LONG}\n\nSolar install: /chat/w/shared/solar"),
    ]


async def test_a_person_notification_writes_its_whole_text_in_their_normal_chat(
    no_notified: None,
) -> None:
    """With no url the tap opens the person's own chat, which is where the text
    is, so the message is the text and nothing else."""
    repo = _mia_has_a_device()
    repo.main = Conversation(id="m", channel_id="telegram:2", person_id="mia")
    notifier = Notifier()

    reply = await _notify_person(repo, text=LONG, notify=notifier)

    assert "Notified mia on their phone" in _text(reply)
    assert notifier.calls[0][1].url == "/chat/mia"
    assert repo.notification_rows == [("m", LONG)]


async def test_a_person_notification_with_a_path_writes_the_address_too(
    no_notified: None,
) -> None:
    repo = _mia_has_a_device()
    repo.main = Conversation(id="m", channel_id="telegram:2", person_id="mia")
    notifier = Notifier()

    await _notify_person(
        repo,
        text="Look at the recipe",
        url="/wiki/recipes.md",
        notify=notifier,
        settings=_roster(VIEWER_URL),
    )

    assert repo.notification_rows == [
        ("m", "Look at the recipe\n\nhttps://joshua.example.org/wiki/recipes.md"),
    ]


async def test_a_notification_the_push_service_refuses_still_writes_the_text() -> None:
    """The browser took nothing, so the text is in the thread and the person's
    normal chat carries it as well."""
    repo = _with_a_device()
    repo.main = Conversation(id="m", channel_id="telegram:1", person_id="alex")
    sent: list[tuple[str, str]] = []

    async def deliver(target: str, text: str) -> bool:
        sent.append((target, text))
        return True

    reply = await _notify(repo, text=LONG, notify=Notifier(sent=0), deliver=deliver)

    assert "Notified alex in their normal chat" in _text(reply)
    assert repo.notification_rows == [
        ("c-ws", f"{LONG}\n\nSolar install: /chat/w/shared/solar"),
    ]
    assert len(sent) == 1


async def test_a_person_with_no_device_gets_one_message_and_no_row(no_notified: None) -> None:
    """No notification went, so the message of the normal chat is the one
    message of the send."""
    repo = WsRepo(_shared_ws())
    repo.main = Conversation(id="m", channel_id="telegram:1", person_id="alex")
    sent: list[tuple[str, str]] = []

    async def deliver(target: str, text: str) -> bool:
        sent.append((target, text))
        return True

    await _notify(repo, notify=Notifier(), deliver=deliver)
    plain = WsRepo(None)
    plain.main = Conversation(id="m", channel_id="telegram:2", person_id="mia")
    await _notify_person(plain, notify=Notifier(), deliver=deliver)

    assert len(sent) == 2
    assert repo.notification_rows == [] and plain.notification_rows == []


def test_register_wires_the_builtin_for_every_job() -> None:
    manager = SimpleNamespace(registered={})
    manager.register_builtin = lambda name, factory, **kw: manager.registered.update({name: kw})
    ws_tools.register(manager, make_settings(), None)
    assert manager.registered == {"workspace": {}}


# --- the phase 1 review fixes -----------------------------------------------------------


async def test_a_provider_that_raises_does_not_fail_the_turn(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    prompts: list[str] = []

    class Client(FakeSDKClient):
        async def query(self, prompt):
            prompts.append(prompt)

    from joshua_core.engine import agent

    monkeypatch.setattr(agent, "ClaudeSDKClient", Client)
    manager = make_manager(WsRepo(_ws()), tmp_path)

    async def broken(ctx):
        raise RuntimeError("db down")

    async def good(ctx):
        return "NOTE-FROM-GOOD"

    manager.add_context_provider(broken)
    manager.add_context_provider(good)
    result = await manager.run_turn(_channel(), _conversation(), "hello")

    assert not result.is_error
    assert "NOTE-FROM-GOOD" in prompts[0]


async def test_rag_exclusions_fall_back_to_none_on_an_error() -> None:
    class Broken(WsRepo):
        async def list_workspace_items(self, workspace_id, *, unseen_only=False):
            raise RuntimeError("db down")

    assert await ws.rag_exclude_paths(Broken(_ws()), _ctx(_channel())) == set()


async def test_without_the_context_size_the_session_is_kept(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    from joshua_core.engine import agent

    # Summed over calls, this would be over the cap: it counts cache reads again.
    monkeypatch.setattr(agent, "ClaudeSDKClient", _client_with_context(6000))
    monkeypatch.setattr(agent, "_context_tokens", lambda usage: None)
    repo = WsRepo(_ws())
    await make_manager(repo, tmp_path).run_turn(_channel(), _conversation(), "big turn")
    assert repo.cleared == []


def _group_channel() -> Channel:
    return Channel(id="telegram:-100", channel_type="telegram", session_mode="shared")


def test_a_group_chat_gets_no_workspace_server(listed_tools: None) -> None:
    deps = ToolDeps(
        repo=WsRepo(_ws()),
        conversation=Conversation(id="g", channel_id="telegram:-100", person_id=None),
        channel=_group_channel(),
        tz="UTC",
        person_id="alex",
    )
    assert ws_tools.build_workspace_server(deps, make_settings()) is None


async def test_a_group_chat_error_names_no_workspace() -> None:
    repo = WsRepo(_ws())
    deps = ToolDeps(
        repo=repo,
        conversation=Conversation(id="g", channel_id="telegram:-100", person_id=None),
        channel=_group_channel(),
        tz="UTC",
        person_id="alex",
    )
    reply = await ws_tools.do_add_to_workspace(
        deps, kind="link", ref="r", title="R", workspace="nowhere"
    )
    assert _text(reply) == "No such workspace."


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "data:text/html,x",
        "//evil.example/a",
        "file:///etc/passwd",
        "ftp://x/y",
        "http://",
    ],
)
async def test_add_refuses_an_unsafe_url(url: str) -> None:
    repo = WsRepo(_ws())
    reply = await ws_tools.do_add_to_workspace(
        _deps(repo), kind="link", ref="r", title="t", url=url
    )
    assert "url was not added" in _text(reply)
    assert repo.added == []


async def test_add_accepts_http_https_and_a_relative_path() -> None:
    repo = WsRepo(_ws())
    for url in ("https://example.org/a", "http://example.org", "/documents/alex/x"):
        await ws_tools.do_add_to_workspace(_deps(repo), kind="link", ref=url, title="t", url=url)
    assert [a["url"] for a in repo.added] == [
        "https://example.org/a",
        "http://example.org",
        "/documents/alex/x",
    ]


async def test_a_scheduled_or_event_turn_in_a_workspace_gets_the_unattended_note(
    tmp_path, monkeypatch
):
    install_fake_sdk(monkeypatch)
    prompts: list[str] = []

    class Client(FakeSDKClient):
        async def query(self, prompt):
            prompts.append(prompt)

    from joshua_core.engine import agent

    monkeypatch.setattr(agent, "ClaudeSDKClient", Client)
    manager = make_manager(WsRepo(_ws()), tmp_path)
    await manager.run_turn(_channel(), _conversation(), "water the plants", direction="task")
    await manager.run_turn(_channel(), _conversation(), "build done", direction="inject")
    await manager.run_turn(_channel(), _conversation(), "hi")
    for prompt in prompts[:2]:
        assert "Nothing you write here reaches the person" in prompt
        assert "send_to_normal_chat" in prompt
    assert "Nothing you write here reaches" not in prompts[2]


async def test_the_scheduling_tool_notes_the_workspace_rule(monkeypatch) -> None:
    from joshua_core.engine.tools import scheduling

    seen: list[str] = []
    monkeypatch.setattr(
        scheduling,
        "tool",
        lambda name, desc, schema: (
            (seen.append(desc) or (lambda f: f)) if name == "schedule_task" else (lambda f: f)
        ),
    )
    monkeypatch.setattr(scheduling, "create_sdk_mcp_server", lambda **kw: None)
    scheduling.build_scheduling_server(_deps(WsRepo(_ws())))
    scheduling.build_scheduling_server(
        _deps(WsRepo(_ws()), Channel(id="cli:alex", channel_type="cli"))
    )
    assert "send_to_normal_chat" in seen[0]
    assert "send_to_normal_chat" not in seen[1]


# --- staying on track over a long workspace -----------------------------------------------


def test_a_notes_section_is_replaced_and_the_rest_kept() -> None:
    notes = "## Rules\n\n- one\n\n## Repositories\n\n- old repo\n\n## What I can do\n\n- merge"
    new, what = ws_tools.replace_notes_section(notes, "repositories", "- new repo")
    assert what == "replaced"
    assert "- new repo" in new and "- old repo" not in new
    assert new.index("## Rules") < new.index("## Repositories") < new.index("## What I can do")
    assert "- one" in new and "- merge" in new


def test_a_missing_notes_section_is_added_and_an_empty_one_removed() -> None:
    added, what = ws_tools.replace_notes_section("## Rules\n\n- one", "## Repositories", "- a")
    assert what == "added"
    assert added.endswith("## Repositories\n\n- a")
    removed, what = ws_tools.replace_notes_section(added, "Rules", "")
    assert what == "removed"
    assert "## Rules" not in removed and "## Repositories" in removed
    same, what = ws_tools.replace_notes_section("x", "Nothing here", "")
    assert (same, what) == ("x", "removed")


async def test_the_notes_section_tool_keeps_the_limit(tmp_path) -> None:
    repo = WsRepo(_ws())
    write_notes(_ws(), "## Rules\n\n- one", tmp_path)
    ok = await ws_tools.do_update_workspace_notes_section(
        _deps(repo), heading="Repositories", text="- a", limit=1000, data_dir=tmp_path
    )
    assert "Section added" in _text(ok)
    assert read_notes(_ws(), tmp_path).endswith("## Repositories\n\n- a")
    big = await ws_tools.do_update_workspace_notes_section(
        _deps(repo), heading="Repositories", text="x" * 2000, limit=1000, data_dir=tmp_path
    )
    assert "Keep them under 1000" in _text(big)
    assert "Name the heading" in _text(
        await ws_tools.do_update_workspace_notes_section(
            _deps(repo), heading=" ## ", text="a", data_dir=tmp_path
        )
    )


def _ws_wrap_manager(tmp_path, auto_continue_max: int = 3):
    settings = make_settings(mcp=MCP)
    settings.workspaces.auto_continue_max = auto_continue_max
    return make_manager(WsRepo(_ws()), tmp_path, settings)


async def test_a_workspace_wrap_up_that_asks_to_go_on_starts_one_more_turn(tmp_path) -> None:
    from joshua_core.engine.types import (
        CONTINUE_MARKER,
        MAX_TURNS_ERROR,
        WORKSPACE_WRAP_UP_PROMPT,
        TurnResult,
    )

    manager = _ws_wrap_manager(tmp_path)
    mc = SimpleNamespace(conversation=_conversation(), auto_continues=0)
    asked: list[str] = []

    async def session(_mc, prompt, on_delta):
        asked.append(prompt)
        await on_delta(f"Merged 12. Next: dispatch 13.\n{CONTINUE_MARKER}")
        return TurnResult(text=f"Merged 12. Next: dispatch 13.\n{CONTINUE_MARKER}")

    manager._run_session = session
    deltas: list[str] = []

    async def on_delta(chunk: str) -> None:
        deltas.append(chunk)

    first = TurnResult(text="", is_error=True, error=MAX_TURNS_ERROR)
    result, go_on = await manager._wrap_up_workspace(mc, first, on_delta)

    assert asked == [WORKSPACE_WRAP_UP_PROMPT]
    assert go_on
    assert CONTINUE_MARKER not in result.text
    # The person sees the reply once, without the marker.
    assert deltas == ["Merged 12. Next: dispatch 13."]

    mc.auto_continues = 3
    _, go_on = await manager._wrap_up_workspace(mc, first, on_delta)
    assert not go_on


async def test_a_workspace_wrap_up_with_no_marker_stops(tmp_path) -> None:
    from joshua_core.engine.types import MAX_TURNS_ERROR, TurnResult

    manager = _ws_wrap_manager(tmp_path)
    mc = SimpleNamespace(conversation=_conversation(), auto_continues=0)

    async def session(_mc, prompt, on_delta):
        return TurnResult(text="Which repository is it in?")

    manager._run_session = session

    async def on_delta(chunk: str) -> None:
        return None

    first = TurnResult(text="", is_error=True, error=MAX_TURNS_ERROR)
    result, go_on = await manager._wrap_up_workspace(mc, first, on_delta)
    assert not go_on
    assert result.text == "Which repository is it in?"


async def test_continue_later_runs_one_event_turn(tmp_path) -> None:
    import asyncio

    from joshua_core.engine.types import CONTINUE_TEXT

    manager = _ws_wrap_manager(tmp_path)
    mc = SimpleNamespace(conversation=_conversation(), auto_continues=0)
    calls: list[tuple[str, str]] = []

    async def run_turn(channel, conversation, text, **kw):
        calls.append((text, kw.get("direction"), kw.get("person_id")))

    manager.run_turn = run_turn
    # In a shared workspace the person who asked to go on acts again.
    manager._continue_later(_channel(), _conversation(), mc, "blake")
    await asyncio.gather(*list(manager._background))

    assert calls == [(CONTINUE_TEXT, "inject", "blake")]
    assert mc.auto_continues == 1


async def test_a_workspace_event_turn_gets_the_keep_going_line(tmp_path, monkeypatch) -> None:
    from joshua_core.engine.manager import WORKSPACE_KEEP_GOING

    install_fake_sdk(monkeypatch)
    prompts: list[str] = []

    class Client(FakeSDKClient):
        async def query(self, prompt):
            prompts.append(prompt)

    from joshua_core.engine import agent

    monkeypatch.setattr(agent, "ClaudeSDKClient", Client)
    manager = make_manager(WsRepo(_ws()), tmp_path)
    await manager.run_turn(
        _channel(), _conversation(), "task 12 ended", direction="inject", framing="EVENT"
    )
    await manager.run_turn(_channel(), _conversation(), "hello")

    assert WORKSPACE_KEEP_GOING in prompts[0]
    assert prompts[0].index("EVENT") < prompts[0].index(WORKSPACE_KEEP_GOING)
    assert WORKSPACE_KEEP_GOING not in prompts[1]


async def test_a_turn_that_waited_behind_a_reset_starts_on_the_new_session(
    tmp_path, monkeypatch, caplog
) -> None:
    import asyncio

    install_fake_sdk(monkeypatch)
    prompts: list[str] = []

    class Client(FakeSDKClient):
        async def query(self, prompt):
            prompts.append(prompt)

    from joshua_core.engine import agent

    monkeypatch.setattr(agent, "ClaudeSDKClient", Client)
    repo = WsRepo(_ws())
    manager = make_manager(repo, tmp_path)
    await manager.run_turn(_channel(), _conversation(), "first")
    mc = manager._pool["c-ws"]
    old = mc.session

    # Another turn holds the lock and ends its session, as the context cap
    # does; this turn waits behind it.
    await mc.lock.acquire()
    waiting = asyncio.create_task(manager.run_turn(_channel(), _conversation(), "second"))
    await asyncio.sleep(0.05)
    mc.replace_pending = True
    mc.replace_reason = "workspace context cap"
    mc.lock.release()
    with caplog.at_level("INFO"):
        await waiting

    assert "turn restarted on the new session" in caplog.text
    assert mc.session is not old
    assert not mc.replace_pending
    assert "second" in prompts[-1]


async def test_a_failed_turn_over_the_cap_still_resets(tmp_path, monkeypatch) -> None:
    from joshua_core.engine.types import TurnResult

    install_fake_sdk(monkeypatch)
    repo = WsRepo(_ws())
    repo.handoffs["c-ws"] = "an old handoff"
    manager = make_manager(repo, tmp_path)
    await manager.run_turn(_channel(), _conversation(), "first")
    mc = manager._pool["c-ws"]

    async def no_handoff(_mc):
        return None

    manager._write_handoff = no_handoff
    failed = TurnResult(text="", is_error=True, error="http_500", context_tokens=900_000)
    await manager._apply_context_cap(mc, _channel(), failed)

    assert repo.cleared == ["c-ws"]
    assert mc.replace_pending
    # An earlier handoff never reaches the next session.
    assert repo.handoffs["c-ws"] is None


def test_the_continue_marker_is_taken_out_in_the_forms_a_model_writes() -> None:
    from joshua_core.engine.manager import strip_continue_marker

    assert strip_continue_marker("Done.\n[[continue]]") == ("Done.", True)
    assert strip_continue_marker("Done.\n`[[continue]]`.") == ("Done.", True)
    assert strip_continue_marker("Done.\n**[[continue]]**") == ("Done.", True)
    assert strip_continue_marker("Done.") == ("Done.", False)
    # A marker in the middle of the text is a word, not a request.
    text = "I wrote [[continue]] in the notes, and the rest of the reply goes on here."
    assert strip_continue_marker(text) == (text, False)
