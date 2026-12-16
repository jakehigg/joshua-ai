"""Offline tests for the ``history`` builtin: the scope, the limits, the pages.

``FakeTranscriptRepo`` is the in-memory equivalent of ``Repo.search_transcript``,
``Repo.read_transcript``, ``Repo.person_conversation_ids`` and
``Repo.conversation_sources``. It uses the same readability rule and page rule
(``store.transcript``), and it records the conversation ids of each call. The
SQL of the same rules is in ``test_history_integration.py``.

The privacy rule of a place (``engine.tools.history_scope``) is tested here:
a private place reaches every private conversation of the person, a shared
place reaches its own rows alone, and neither reaches the other.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from joshua_core.delivery import IGNORE_MARKER
from joshua_core.engine.tools import ToolDeps, history
from joshua_core.engine.tools.history_scope import SHARED_REFUSAL, SHARED_WORKSPACE_REFUSAL
from joshua_core.store.models import Channel, Conversation, Workspace
from joshua_core.store.transcript import (
    SILENT_REPLY,
    SUB_DIRECTION,
    TranscriptHit,
    TranscriptPage,
    TranscriptRow,
    decode_cursor,
    is_readable,
    is_visible,
    page_rows,
)

T0 = datetime(2026, 3, 10, 14, 0, tzinfo=UTC)
TZ = "America/New_York"
# Alex talks on Telegram and on the viewer, works in a workspace of their own,
# and sits in a group chat and in a shared workspace. Mia is somebody else.
MINE = "11111111-1111-1111-1111-111111111111"
VIEWER = "33333333-3333-3333-3333-333333333333"
MY_WORKSPACE = "44444444-4444-4444-4444-444444444444"
GROUP = "55555555-5555-5555-5555-555555555555"
SHARED_WORKSPACE = "66666666-6666-6666-6666-666666666666"
OTHER = "22222222-2222-2222-2222-222222222222"


class FakeTranscriptRepo:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.search_ids: list[list[str]] = []
        self.read_ids: list[list[str]] = []
        # conversation id -> the name of its place, as ``source_label`` builds it
        self.sources: dict[str, str] = {}
        # person id -> their own conversations, never a shared thread
        self.person_conversations: dict[str, list[str]] = {}
        self.workspaces: dict[tuple[str, str], Workspace] = {}
        self.conversations: dict[tuple[str, str | None], str] = {}

    def add(
        self,
        conversation_id: str,
        direction: str,
        content: str,
        *,
        at: datetime,
        status: str = "ok",
        speaker: str | None = None,
        handle: str | None = None,
        role: str | None = None,
    ) -> None:
        self.rows.append(
            {
                "id": len(self.rows) + 1,
                "conversation_id": conversation_id,
                "direction": direction,
                "content": content,
                "status": status,
                "speaker": speaker,
                "handle": handle,
                "role": role,
                "created_at": at,
            }
        )

    def _visible(self, ids: Collection[str], sessions: bool = False) -> list[dict[str, Any]]:
        return [
            r
            for r in self.rows
            if r["conversation_id"] in ids
            and is_readable(r["direction"], r["status"], r["content"], sessions=sessions)
        ]

    async def search_transcript(
        self,
        conversation_ids: Collection[str],
        query: str,
        *,
        limit: int,
        sessions: bool = False,
    ) -> list[TranscriptHit]:
        self.search_ids.append(list(conversation_ids))
        words = [w.lower() for w in query.split()]
        found = [
            r
            for r in self._visible(conversation_ids, sessions)
            if all(w in r["content"].lower() for w in words)
        ]
        found.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
        return [
            TranscriptHit(
                id=r["id"],
                conversation_id=r["conversation_id"],
                direction=r["direction"],
                speaker=r["speaker"],
                created_at=r["created_at"],
                snippet=r["content"],
                handle=r["handle"],
                role=r["role"],
            )
            for r in found[:limit]
        ]

    async def read_transcript(
        self,
        conversation_ids: Collection[str],
        start: datetime,
        end: datetime,
        *,
        cursor: str | None = None,
        max_rows: int,
        max_chars: int,
        sessions: bool = False,
    ) -> TranscriptPage:
        self.read_ids.append(list(conversation_ids))
        after = decode_cursor(cursor)
        rows = sorted(
            (
                r
                for r in self._visible(conversation_ids, sessions)
                if start <= r["created_at"] < end
            ),
            key=lambda r: (r["created_at"], r["id"]),
        )
        if after is not None:
            mark = next(
                (r for r in self._visible(conversation_ids, sessions) if r["id"] == after), None
            )
            if mark is None:
                return TranscriptPage(rows=[], cursor=None)
            key = (mark["created_at"], mark["id"])
            rows = [r for r in rows if (r["created_at"], r["id"]) > key]
        found = [
            TranscriptRow(
                id=r["id"],
                conversation_id=r["conversation_id"],
                direction=r["direction"],
                speaker=r["speaker"],
                created_at=r["created_at"],
                content=r["content"],
                handle=r["handle"],
                role=r["role"],
            )
            for r in rows[: max_rows + 1]
        ]
        return page_rows(found, max_rows=max_rows, max_chars=max_chars)

    # --- the scope of a read -------------------------------------------------

    async def person_conversation_ids(self, person_id: str) -> list[str]:
        return list(self.person_conversations.get(person_id, []))

    async def conversation_sources(self, conversation_ids: Collection[str]) -> dict[str, str]:
        wanted = {str(i) for i in conversation_ids}
        return {k: v for k, v in self.sources.items() if k in wanted}

    async def find_workspace_for(self, person_id: str, ref: str) -> Workspace | None:
        return self.workspaces.get((person_id, ref))

    async def find_conversation(
        self, channel_id: str, person_id: str | None
    ) -> Conversation | None:
        found = self.conversations.get((channel_id, person_id))
        if found is None:
            return None
        return Conversation(id=found, channel_id=channel_id, person_id=person_id)


# The places Alex talks in. A group chat and a shared workspace are shared
# places (``session_mode`` 'shared'); the rest are Alex's own.
DM = Channel(id="telegram:1", channel_type="telegram", display_name="Telegram")
VIEWER_CHANNEL = Channel(id="viewer:alex", channel_type="viewer", display_name="the viewer")
GROUP_CHANNEL = Channel(
    id="telegram:group",
    channel_type="telegram",
    display_name="the book group",
    session_mode="shared",
)
MY_WS = Workspace(id="ws-mine", slug="kitchen", title="Kitchen", owner="alex")
SHARED_WS = Workspace(
    id="ws-shared", slug="trip", title="Trip", owner="mia", shared=True, members=("alex",)
)
MY_WS_CHANNEL = Channel(id=MY_WS.channel_id, channel_type="workspace")
SHARED_WS_CHANNEL = Channel(
    id=SHARED_WS.channel_id, channel_type="workspace", session_mode="shared"
)


def _deps(
    repo: FakeTranscriptRepo,
    conversation_id: str = MINE,
    *,
    channel: Channel = DM,
    person_id: str | None = "alex",
) -> ToolDeps:
    return ToolDeps(
        repo=repo,  # type: ignore[arg-type]
        conversation=Conversation(id=conversation_id, channel_id=channel.id, person_id=person_id),
        channel=channel,
        tz=TZ,
        person_id=person_id,
    )


def _seed() -> FakeTranscriptRepo:
    """Alex on Telegram, and Mia in a chat of her own."""
    repo = FakeTranscriptRepo()
    repo.sources = {MINE: "Telegram", OTHER: "Telegram"}
    repo.person_conversations = {"alex": [MINE], "mia": [OTHER]}
    repo.add(MINE, "in", "What paint did we pick for the kitchen?", at=T0)
    repo.add(MINE, "out", "You picked a pale green paint.", at=T0 + timedelta(minutes=1))
    repo.add(OTHER, "in", "kitchen paint kitchen paint kitchen paint", at=T0 + timedelta(hours=1))
    repo.add(OTHER, "out", "Secret of the other chat: kitchen.", at=T0 + timedelta(hours=1))
    return repo


def _seed_places() -> FakeTranscriptRepo:
    """Every place Alex talks in, one message each, plus Mia's own chat."""
    repo = FakeTranscriptRepo()
    repo.sources = {
        MINE: "Telegram",
        VIEWER: "the viewer",
        MY_WORKSPACE: "workspace Kitchen",
        GROUP: "the book group",
        SHARED_WORKSPACE: "workspace Trip",
        OTHER: "Telegram",
    }
    # A shared place is in nobody's own conversations, as the store builds them.
    repo.person_conversations = {"alex": [MINE, VIEWER, MY_WORKSPACE], "mia": [OTHER]}
    repo.workspaces = {("alex", "kitchen"): MY_WS, ("alex", "trip"): SHARED_WS}
    repo.conversations = {
        (MY_WS.channel_id, "alex"): MY_WORKSPACE,
        (SHARED_WS.channel_id, None): SHARED_WORKSPACE,
    }
    repo.add(MINE, "in", "The kitchen paint is pale green.", at=T0)
    repo.add(VIEWER, "in", "The kitchen floor is oak.", at=T0 + timedelta(minutes=1))
    repo.add(MY_WORKSPACE, "in", "The kitchen plan is in the notes.", at=T0 + timedelta(minutes=2))
    repo.add(GROUP, "in", "Whose kitchen are we meeting in?", at=T0 + timedelta(minutes=3))
    repo.add(SHARED_WORKSPACE, "in", "The kitchen of the rental.", at=T0 + timedelta(minutes=4))
    repo.add(OTHER, "in", "Mia's own kitchen secret.", at=T0 + timedelta(minutes=5))
    return repo


# ── the scope ───────────────────────────────────────────────────────────────


async def test_search_names_the_time_and_the_place_of_each_hit() -> None:
    repo = _seed()
    text = await history.do_search_history(_deps(repo), query="paint")
    assert "pale green" in text
    # 14:01 UTC is 10:01 in New York.
    assert "[2026-03-10 10:01, Telegram] you:" in text
    assert "alex:" in text
    assert f"every conversation of alex. Times are in {TZ}" in text


async def test_search_reaches_every_private_place_of_the_person() -> None:
    """The viewer, Telegram and a personal workspace, each named as its source."""
    repo = _seed_places()
    text = await history.do_search_history(_deps(repo), query="kitchen", limit=50)
    assert "pale green" in text
    assert "oak" in text
    assert "in the notes" in text
    assert "the viewer]" in text
    assert "workspace Kitchen]" in text
    assert repo.search_ids == [[MINE, VIEWER, MY_WORKSPACE]]


async def test_a_private_place_never_reaches_a_shared_place() -> None:
    repo = _seed_places()
    text = await history.do_search_history(_deps(repo), query="kitchen", limit=50)
    assert "meeting in" not in text
    assert "rental" not in text
    assert GROUP not in repo.search_ids[0]
    assert SHARED_WORKSPACE not in repo.search_ids[0]


async def test_another_person_never_sees_the_rows_of_this_one() -> None:
    repo = _seed_places()
    text = await history.do_search_history(
        _deps(repo, OTHER, person_id="mia"), query="kitchen", limit=50
    )
    assert "pale green" not in text
    assert "own kitchen secret" in text
    assert repo.search_ids == [[OTHER]]


async def test_a_group_channel_reads_its_own_rows_only() -> None:
    repo = _seed_places()
    text = await history.do_search_history(
        _deps(repo, GROUP, channel=GROUP_CHANNEL, person_id="alex"), query="kitchen", limit=50
    )
    assert "meeting in" in text
    assert "pale green" not in text
    assert "this shared conversation" in text
    assert repo.search_ids == [[GROUP]]


async def test_a_shared_workspace_reads_its_own_rows_only() -> None:
    repo = _seed_places()
    text = await history.do_read_history(
        _deps(repo, SHARED_WORKSPACE, channel=SHARED_WS_CHANNEL, person_id="alex"),
        start="2026-03-10",
        end="2026-03-11",
    )
    assert "rental" in text
    assert "pale green" not in text
    assert repo.read_ids == [[SHARED_WORKSPACE]]


async def test_a_shared_place_refuses_a_wider_scope() -> None:
    repo = _seed_places()
    deps = _deps(repo, GROUP, channel=GROUP_CHANNEL)
    assert await history.do_search_history(deps, query="kitchen", scope="kitchen") == SHARED_REFUSAL
    assert (
        await history.do_read_history(deps, start="2026-03-10", end="2026-03-11", scope="kitchen")
        == SHARED_REFUSAL
    )
    assert repo.search_ids == []
    assert repo.read_ids == []


async def test_a_shared_place_still_reads_here() -> None:
    repo = _seed_places()
    text = await history.do_search_history(
        _deps(repo, GROUP, channel=GROUP_CHANNEL), query="kitchen", scope="here"
    )
    assert "meeting in" in text
    assert repo.search_ids == [[GROUP]]


async def test_scope_here_narrows_to_this_conversation() -> None:
    repo = _seed_places()
    text = await history.do_search_history(_deps(repo), query="kitchen", limit=50, scope="here")
    assert "pale green" in text
    assert "oak" not in text
    assert "this conversation" in text
    assert repo.search_ids == [[MINE]]


async def test_scope_names_one_personal_workspace() -> None:
    repo = _seed_places()
    text = await history.do_search_history(
        _deps(repo, VIEWER, channel=VIEWER_CHANNEL), query="kitchen", scope="kitchen"
    )
    assert "in the notes" in text
    assert "oak" not in text
    assert "workspace kitchen" in text
    assert repo.search_ids == [[MY_WORKSPACE]]


async def test_a_private_place_cannot_scope_to_a_shared_workspace() -> None:
    repo = _seed_places()
    text = await history.do_search_history(_deps(repo), query="kitchen", scope="trip")
    assert text == SHARED_WORKSPACE_REFUSAL
    assert repo.search_ids == []


async def test_an_unknown_workspace_says_so() -> None:
    repo = _seed_places()
    text = await history.do_search_history(_deps(repo), query="kitchen", scope="attic")
    assert text == 'I found no workspace "attic".'
    assert repo.search_ids == []


async def test_a_turn_with_no_verified_person_reads_its_own_conversation() -> None:
    repo = _seed_places()
    text = await history.do_search_history(
        _deps(repo, MINE, person_id=None), query="kitchen", limit=50
    )
    assert "pale green" in text
    assert "oak" not in text
    assert repo.search_ids == [[MINE]]


async def test_read_reaches_every_private_place_of_the_person() -> None:
    repo = _seed_places()
    text = await history.do_read_history(
        _deps(repo), start="2026-03-10T00:00", end="2026-03-11T00:00"
    )
    assert "pale green" in text
    assert "oak" in text
    assert "meeting in" not in text
    assert "own kitchen secret" not in text
    assert repo.read_ids == [[MINE, VIEWER, MY_WORKSPACE]]


async def test_a_cursor_from_another_person_gives_nothing() -> None:
    repo = _seed()
    other_row = next(r["id"] for r in repo.rows if r["conversation_id"] == OTHER)
    text = await history.do_read_history(
        _deps(repo),
        start="2026-03-01",
        end="2026-03-20",
        cursor=str(other_row),
    )
    assert "Secret" not in text
    assert "No message" in text


def _tools(monkeypatch: pytest.MonkeyPatch, deps: ToolDeps) -> dict[str, Any]:
    captured: dict[str, Any] = {}

    def fake_server(*, name: str, version: str, tools: list[Any]) -> dict[str, Any]:
        captured.update({t.name: t for t in tools})
        return {"type": "sdk", "name": name}

    monkeypatch.setattr(history, "create_sdk_mcp_server", fake_server)
    server = history.build_history_server(deps)
    assert server["name"] == "history"
    return captured


def test_no_tool_takes_a_conversation_channel_or_person(monkeypatch: pytest.MonkeyPatch) -> None:
    tools = _tools(monkeypatch, _deps(FakeTranscriptRepo()))
    assert set(tools) == {"search_history", "read_history"}
    assert set(tools["search_history"].input_schema["properties"]) == {"query", "limit", "scope"}
    assert set(tools["read_history"].input_schema["properties"]) == {
        "start",
        "end",
        "cursor",
        "scope",
    }
    for t in tools.values():
        assert "Narrow it with 'scope'." in t.description


async def test_a_conversation_or_a_person_in_the_arguments_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A model that names another person's conversation still reads Alex's."""
    repo = _seed()
    tools = _tools(monkeypatch, _deps(repo))
    sneaky = {"conversation_id": OTHER, "channel": "telegram:2", "person": "mia"}
    found = await tools["search_history"].handler({"query": "kitchen", **sneaky})
    read = await tools["read_history"].handler(
        {"start": "2026-03-10", "end": "2026-03-11", **sneaky}
    )
    for reply in (found, read):
        text = reply["content"][0]["text"]
        assert "Secret" not in text
    assert repo.search_ids == [[MINE]]
    assert repo.read_ids == [[MINE]]


# ── which rows a reader sees ────────────────────────────────────────────────


def test_only_delivered_messages_are_visible() -> None:
    assert is_visible("in", "ok", "hello")
    assert is_visible("out", "ok", "hello")
    assert not is_visible("out", "failed", "[error] boom")
    assert not is_visible("task", "ok", "remind alex")
    assert not is_visible("inject", "ok", "the door opened")
    assert not is_visible("out", "ok", "  [IGNORE] \n")
    assert not is_visible("out", "ok", "  ")
    assert SILENT_REPLY == IGNORE_MARKER


def test_a_session_row_reaches_only_a_reader_that_asked_for_the_sessions() -> None:
    assert not is_readable(SUB_DIRECTION, "ok", "Brief (answer): find out X.")
    assert is_readable(SUB_DIRECTION, "ok", "Brief (answer): find out X.", sessions=True)
    assert not is_readable(SUB_DIRECTION, "ok", "  ", sessions=True)
    # A message of the conversation comes back either way.
    assert is_readable("in", "ok", "hello", sessions=True)


async def test_the_agent_of_the_conversation_finds_the_session_of_its_subagent() -> None:
    repo = FakeTranscriptRepo()
    repo.sources = {MINE: "Telegram"}
    repo.person_conversations = {"alex": [MINE, VIEWER]}
    repo.add(
        MINE,
        SUB_DIRECTION,
        "Brief (answer): compare the two kettles.",
        at=T0,
        handle="sub-1a2b3c4d",
        role="brief",
    )

    found = await history.do_search_history(_deps(repo), query="kettles", scope="sessions")

    assert "sub-1a2b3c4d brief: Brief (answer): compare the two kettles." in found
    assert repo.search_ids == [[MINE]]


async def test_no_other_read_returns_a_session_row() -> None:
    """The default scope reads the messages, so a session row is in no answer."""
    repo = FakeTranscriptRepo()
    repo.person_conversations = {"alex": [MINE, VIEWER]}
    repo.add(MINE, SUB_DIRECTION, "Brief (answer): compare the kettles.", at=T0, role="brief")

    found = await history.do_search_history(_deps(repo), query="kettles")
    read = await history.do_read_history(
        _deps(repo), start="2026-03-10", end="2026-03-11", scope="here"
    )

    assert found == "No message in every conversation of alex matches."
    assert read == "No message in this conversation in this window."


async def test_another_conversation_never_reads_the_sessions_of_this_one() -> None:
    """The scope of a session read is one conversation: the thread that sent it."""
    repo = FakeTranscriptRepo()
    repo.person_conversations = {"alex": [MINE, VIEWER]}
    repo.add(MINE, SUB_DIRECTION, "Brief (answer): compare the kettles.", at=T0, role="brief")

    other_chat = await history.do_search_history(
        _deps(repo, VIEWER, channel=VIEWER_CHANNEL), query="kettles", scope="sessions"
    )
    group = await history.do_search_history(
        _deps(repo, GROUP, channel=GROUP_CHANNEL), query="kettles", scope="sessions"
    )

    assert "No message" in other_chat
    assert "No message" in group
    assert repo.search_ids == [[VIEWER], [GROUP]]


async def test_failed_task_and_silent_rows_are_not_returned() -> None:
    repo = FakeTranscriptRepo()
    repo.add(MINE, "out", "[error] kitchen boom", at=T0, status="failed")
    repo.add(MINE, "task", "kitchen reminder prompt", at=T0)
    repo.add(MINE, "inject", "kitchen sensor event", at=T0)
    repo.add(MINE, "out", IGNORE_MARKER, at=T0)
    text = await history.do_search_history(_deps(repo), query="kitchen")
    assert text == "No message in every conversation of alex matches."


# ── the limits and the pages ────────────────────────────────────────────────


async def test_search_limit_is_bounded() -> None:
    repo = FakeTranscriptRepo()
    for i in range(80):
        repo.add(MINE, "in", f"note {i}", at=T0 + timedelta(minutes=i))
    text = await history.do_search_history(_deps(repo), query="note", limit=500)
    assert text.count("\n[") == history.SEARCH_MAX_LIMIT
    text = await history.do_search_history(_deps(repo), query="note")
    assert text.count("\n[") == history.SEARCH_DEFAULT_LIMIT
    assert text.splitlines()[1].endswith("note 79")  # newest first
    text = await history.do_search_history(_deps(repo), query="note", limit="x")
    assert text.count("\n[") == history.SEARCH_DEFAULT_LIMIT


async def test_a_long_snippet_is_cut() -> None:
    repo = FakeTranscriptRepo()
    repo.add(MINE, "in", "word " * 200, at=T0)
    text = await history.do_search_history(_deps(repo), query="word")
    line = text.splitlines()[1]
    assert line.endswith("...")
    assert len(line) < history.SNIPPET_CHARS + 40


async def test_an_empty_query_searches_nothing() -> None:
    repo = _seed()
    assert "Give words" in await history.do_search_history(_deps(repo), query="  ")
    assert repo.search_ids == []


async def test_read_pages_by_rows_and_says_when_more_remains() -> None:
    repo = FakeTranscriptRepo()
    total = history.READ_MAX_ROWS * 2 + 5
    for i in range(total):
        repo.add(MINE, "in", f"m{i}", at=T0 + timedelta(seconds=i))
    deps = _deps(repo)
    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        text = await history.do_read_history(
            deps, start="2026-03-10", end="2026-03-11", cursor=cursor
        )
        pages += 1
        lines = [ln for ln in text.splitlines() if ln.startswith("[2026")]
        assert len(lines) <= history.READ_MAX_ROWS
        seen += [ln.rsplit(": ", 1)[1] for ln in lines]
        if "[End of this window.]" in text:
            break
        assert "call read_history again with cursor" in text
        cursor = text.rsplit('cursor "', 1)[1].split('"', 1)[0]
    assert pages == 3
    assert seen == [f"m{i}" for i in range(total)]


async def test_read_pages_by_characters() -> None:
    repo = FakeTranscriptRepo()
    body = "x" * 5_000
    for i in range(5):
        repo.add(MINE, "in", body, at=T0 + timedelta(seconds=i))
    text = await history.do_read_history(_deps(repo), start="2026-03-10", end="2026-03-11")
    assert len(text) < history.READ_MAX_CHARS + 500
    assert text.count(body) == 2
    assert "cursor" in text


def test_one_long_message_is_cut_so_the_page_moves_on() -> None:
    rows = [
        TranscriptRow(1, MINE, "in", None, T0, "y" * 50),
        TranscriptRow(2, MINE, "in", None, T0, "short"),
    ]
    page = page_rows(rows, max_rows=10, max_chars=20)
    assert [r.id for r in page.rows] == [1]
    assert page.rows[0].cut is True
    assert len(page.rows[0].content) == 20
    assert page.cursor == "1"
    assert page_rows(rows[1:], max_rows=10, max_chars=20).cursor is None


async def test_a_cut_message_is_marked() -> None:
    repo = FakeTranscriptRepo()
    repo.add(MINE, "out", "z" * (history.READ_MAX_CHARS + 10), at=T0)
    text = await history.do_read_history(_deps(repo), start="2026-03-10", end="2026-03-11")
    assert "[message cut]" in text


# ── times ───────────────────────────────────────────────────────────────────


def test_a_time_with_no_offset_is_local() -> None:
    at = history.parse_time("2026-03-10T10:00", TZ)
    assert at.astimezone(UTC) == datetime(2026, 3, 10, 14, 0, tzinfo=UTC)
    assert history.parse_time("2026-03-10", TZ).hour == 0
    assert history.parse_time("2026-03-10T14:00Z", TZ) == T0
    with pytest.raises(ValueError):
        history.parse_time("", TZ)
    with pytest.raises(ValueError):
        history.parse_time("next tuesday", TZ)


async def test_read_refuses_a_bad_window() -> None:
    repo = _seed()
    deps = _deps(repo)
    assert "ISO" in await history.do_read_history(deps, start="soon")
    assert "after start" in await history.do_read_history(
        deps, start="2026-03-11", end="2026-03-10"
    )
    assert "cursor is not valid" in await history.do_read_history(
        deps, start="2026-03-10", end="2026-03-11", cursor="abc"
    )
    assert repo.read_ids == [[MINE]]


async def test_read_with_no_end_reads_to_now() -> None:
    repo = _seed()
    text = await history.do_read_history(
        _deps(repo), start="2026-03-10", now=T0 + timedelta(minutes=30)
    )
    assert "pale green" in text


async def test_an_empty_window_says_so() -> None:
    text = await history.do_read_history(
        _deps(FakeTranscriptRepo()), start="2026-03-10", end="2026-03-11"
    )
    assert text == "No message in every conversation of alex in this window."


def test_register_wires_the_builtin() -> None:
    wired: dict[str, object] = {}
    history.register(
        type("M", (), {"register_builtin": lambda self, n, f: wired.__setitem__(n, f)})()
    )
    assert wired == {"history": history.build_history_server}


def test_the_store_and_the_index_use_one_text_search_configuration() -> None:
    from joshua_core.store.db import SCHEMA_SQL
    from joshua_core.store.transcript import TS_CONFIG

    assert f"to_tsvector('{TS_CONFIG}', content)" in SCHEMA_SQL
    assert "CREATE INDEX IF NOT EXISTS idx_transcript_fts" in SCHEMA_SQL
