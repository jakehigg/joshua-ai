"""A turn on a ``workspace:`` channel, offline: core resolves it only for the
people of the workspace, never creates the channel, and delivers nothing. A
shared workspace is one thread of everyone, and its turn carries the speaker.
Core drains the hold of a workspace thread, so the queue of a chat runs with no
client connected."""

from __future__ import annotations

import asyncio
from typing import Any

from engine_fakes import FakeComposer, fake_derive_profile
from joshua_core.engine.manager import ConversationManager
from joshua_core.store.models import Channel, Conversation, Person, Workspace
from test_turns_api import (
    CHANNELS_TOKEN,
    DrainManager,
    TurnsFakeRepo,
    _fleet_tokens,  # noqa: F401 — the autouse fixture of the fleet tokens
    bearer,
    build_turns,
    core_client,
    dm_event,
    make_settings,
    thread_body,
)

WS_ID = "33333333-3333-3333-3333-333333333333"
SHARED_ID = "66666666-6666-6666-6666-666666666666"


class WorkspaceRepo(TurnsFakeRepo):
    """The turns fake repo with one workspace of alex, one of mia, and one
    shared workspace of alex that mia is a member of."""

    def __init__(self) -> None:
        super().__init__()
        self.people["mia"] = Person(id="mia", display_name="Mia", role="member")
        self.people["robin"] = Person(id="robin", display_name="Robin", role="guest")
        self.workspaces = {
            WS_ID: Workspace(id=WS_ID, slug="solar", title="Solar", owner="alex"),
            "44444444-4444-4444-4444-444444444444": Workspace(
                id="44444444-4444-4444-4444-444444444444", slug="trip", title="Trip", owner="mia"
            ),
            SHARED_ID: Workspace(
                id=SHARED_ID,
                slug="thanksgiving",
                title="Thanksgiving",
                owner="alex",
                shared=True,
                members=("mia",),
            ),
        }
        self.channels[f"workspace:{WS_ID}"] = Channel(
            id=f"workspace:{WS_ID}", channel_type="workspace", default_person_id="alex"
        )
        self.channels[f"workspace:{SHARED_ID}"] = Channel(
            id=f"workspace:{SHARED_ID}",
            channel_type="workspace",
            default_person_id="alex",
            session_mode="shared",
        )

    async def find_workspace_for(self, person_id: str, ref: str) -> Workspace | None:
        for w in self.workspaces.values():
            if person_id in w.people and ref in (w.slug, w.id):
                return w
        return None

    async def workspace_conversation(self, workspace: Workspace) -> Conversation:
        return await self.get_or_create_conversation(
            workspace.channel_id, None if workspace.shared else workspace.owner
        )

    async def get_workspace(self, workspace_id: str) -> Workspace | None:
        return self.workspaces.get(workspace_id)


class GatedManager:
    """The real manager with its first turn held open, so a test queues
    messages behind a turn that runs, as the owner of a chat does.

    It records the text of each turn and the most turns that ran together.
    """

    def __init__(self, inner: ConversationManager) -> None:
        self._inner = inner
        self.texts: list[str] = []
        self.started = asyncio.Event()
        self.gate = asyncio.Event()
        self.running = 0
        self.most = 0

    async def run_turn(self, channel: Any, conversation: Any, text: str, **kwargs: Any) -> Any:
        self.texts.append(text)
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            if len(self.texts) == 1:
                self.started.set()
                await self.gate.wait()
            return await self._inner.run_turn(channel, conversation, text, **kwargs)
        finally:
            self.running -= 1


class SpeakerManager(DrainManager):
    """The recording manager, with the speaker of each turn.

    A shared workspace labels each message with who wrote it, so the test of
    the drain reads the speaker of the turn core started.
    """

    def __init__(self) -> None:
        super().__init__()
        self.speakers: list[str | None] = []

    async def run_turn(self, channel: Any, conversation: Any, text: str, **kwargs: Any) -> Any:
        self.speakers.append(kwargs.get("speaker"))
        return await super().run_turn(channel, conversation, text, **kwargs)


def gated_manager(repo: TurnsFakeRepo, settings: Any, tmp_path: Any) -> GatedManager:
    return GatedManager(
        ConversationManager(
            repo=repo,
            settings=settings,
            composer=FakeComposer(),
            derive_profile=fake_derive_profile,
            agent_backend="stub",
            data_dir=tmp_path,
        )
    )


def _event(channel: str, person: str = "alex", **extra: Any) -> dict[str, Any]:
    return dm_event(
        channel=channel,
        chat={"kind": "dm", "id": person},
        handle={"type": "cli", "id": person},
        message_id=None,
        **extra,
    )


async def test_an_owner_turn_runs_and_nothing_is_delivered(tmp_path) -> None:
    repo = WorkspaceRepo()
    received: list[dict[str, Any]] = []
    turns = build_turns(repo, make_settings(), received, tmp_path)

    async with core_client(turns) as client:
        for ref in ("solar", WS_ID):
            resp = await client.post(
                "/v1/turns", json=_event(f"workspace:{ref}"), headers=bearer(CHANNELS_TOKEN)
            )
            assert resp.status_code == 202
        await turns.drain()

    assert received == []  # transcript-only
    rows = [r for r in repo.transcripts if r["direction"] == "out"]
    assert len(rows) == 2 and rows[0]["content"].startswith("(stub)")
    assert list(repo.conversations) == [(f"workspace:{WS_ID}", "alex")]
    # A personal workspace is the owner's thread alone: no speaker on its rows.
    assert all("speaker" not in r["meta"] for r in repo.transcripts)


async def test_a_member_turn_runs_in_the_shared_thread_and_carries_her_name(tmp_path) -> None:
    repo = WorkspaceRepo()
    received: list[dict[str, Any]] = []
    turns = build_turns(repo, make_settings(), received, tmp_path)

    async with core_client(turns) as client:
        for ref, person in (("thanksgiving", "mia"), (SHARED_ID, "alex")):
            resp = await client.post(
                "/v1/turns",
                json=_event(f"workspace:{ref}", person),
                headers=bearer(CHANNELS_TOKEN),
            )
            assert resp.status_code == 202
        await turns.drain()

    assert received == []  # transcript-only, as any workspace turn
    # One thread of everyone: the conversation of the shared channel has no person.
    assert list(repo.conversations) == [(f"workspace:{SHARED_ID}", None)]
    rows = [r for r in repo.transcripts if r["direction"] == "in"]
    assert [r["meta"]["speaker"] for r in rows] == ["Mia", "Alex"]
    assert [r["content"] for r in rows] == ["hello there", "hello there"]


async def test_the_stream_runs_on_the_workspace_thread(tmp_path) -> None:
    repo = WorkspaceRepo()
    turns = build_turns(repo, make_settings(), [], tmp_path)
    async with core_client(turns) as client:
        async with client.stream(
            "POST",
            "/v1/turns/stream",
            json=_event("workspace:solar"),
            headers=bearer(CHANNELS_TOKEN),
        ) as resp:
            assert resp.status_code == 200
            body = "".join([c async for c in resp.aiter_text()])
    assert "event: done" in body
    assert (f"workspace:{WS_ID}", "alex") in repo.conversations


async def test_a_foreign_or_unknown_workspace_is_refused_and_creates_nothing(tmp_path) -> None:
    repo = WorkspaceRepo()
    before = set(repo.channels)
    turns = build_turns(repo, make_settings(), [], tmp_path)

    async with core_client(turns) as client:
        for channel, person in (
            ("workspace:trip", "alex"),  # the slug of mia's workspace
            ("workspace:44444444-4444-4444-4444-444444444444", "alex"),  # her id
            ("workspace:solar", "mia"),  # alex's, asked for by mia
            ("workspace:thanksgiving", "robin"),  # the shared one, and he is not in it
            ("workspace:nothing", "alex"),
            ("workspace:55555555-5555-5555-5555-555555555555", "alex"),
        ):
            resp = await client.post(
                "/v1/turns", json=_event(channel, person), headers=bearer(CHANNELS_TOKEN)
            )
            assert resp.status_code == 403, channel
            assert resp.json()["reason"] == "unknown_sender"
            stream = await client.post(
                "/v1/turns/stream", json=_event(channel, person), headers=bearer(CHANNELS_TOKEN)
            )
            assert stream.status_code == 403

    assert set(repo.channels) == before
    assert repo.conversations == {}
    assert repo.transcripts == []


async def test_three_queued_turns_of_a_workspace_run_with_no_client(tmp_path) -> None:
    """The owner queues three messages in a workspace chat and closes the tab.

    Core drains the hold with no client in the loop: each turn ends and the
    next message of the queue runs, in the order the owner wrote it, one turn
    at a time. The client that comes back sends nothing, because the hold is
    empty, and reads the three replies from the transcript.
    """
    repo = WorkspaceRepo()
    received: list[dict[str, Any]] = []
    manager = gated_manager(repo, make_settings(), tmp_path)
    turns = build_turns(repo, make_settings(), received, tmp_path, manager=manager)
    queued = ("then the tests", "then the docs", "then the changelog")

    async with core_client(turns) as client:
        first = await client.post(
            "/v1/turns",
            json=_event("workspace:solar", text="start the work"),
            headers=bearer(CHANNELS_TOKEN),
        )
        assert first.status_code == 202
        await manager.started.wait()
        for text in queued:
            added = await client.post(
                "/v1/holds",
                json=thread_body(channel="workspace:solar", text=text),
                headers=bearer(CHANNELS_TOKEN),
            )
            assert added.status_code == 200

    # The tab is closed: no client reads core while the queue runs.
    manager.gate.set()
    await turns.drain()

    async with core_client(turns) as client:
        left = await client.get(
            "/v1/holds",
            params={"channel": "workspace:solar", "person": "alex"},
            headers=bearer(CHANNELS_TOKEN),
        )

    assert manager.texts == ["start the work", *queued]
    assert manager.most == 1  # one turn at a time, for one workspace
    assert received == []  # transcript-only, as any workspace turn
    # The client that comes back has nothing to send, and the thread holds the
    # message and the reply of each queued turn.
    assert left.json() == {"held": [], "dropped": []}
    rows = [(r["direction"], r["content"]) for r in repo.transcripts]
    assert [text for direction, text in rows if direction == "in"] == [
        "start the work",
        *queued,
    ]
    assert len([text for direction, text in rows if direction == "out"]) == 4


async def test_the_drain_of_a_shared_thread_runs_each_message_as_its_writer(tmp_path) -> None:
    """A shared workspace is one thread of everyone, and its hold is one queue.

    Mia writes while Alex's turn runs, so core runs her message after his, as
    her own turn: the turn carries her name and no client sends it.
    """
    repo = WorkspaceRepo()
    manager = SpeakerManager()
    turns = build_turns(repo, make_settings(), [], tmp_path, manager=manager)

    async with core_client(turns) as client:
        first = await client.post(
            "/v1/turns",
            json=_event("workspace:thanksgiving", "alex", text="who brings the pie?"),
            headers=bearer(CHANNELS_TOKEN),
        )
        assert first.status_code == 202
        await manager.started.wait()
        added = await client.post(
            "/v1/holds",
            json=thread_body(channel="workspace:thanksgiving", person="mia", text="I will"),
            headers=bearer(CHANNELS_TOKEN),
        )
        assert added.status_code == 200
        manager.gate.set()
        await turns.drain()
        left = await client.get(
            "/v1/holds",
            params={"channel": "workspace:thanksgiving", "person": "mia"},
            headers=bearer(CHANNELS_TOKEN),
        )

    assert manager.texts == ["who brings the pie?", "I will"]
    assert manager.most == 1
    assert left.json() == {"held": [], "dropped": []}
    # One thread of everyone, and each turn carries who wrote its message.
    assert list(repo.conversations) == [(f"workspace:{SHARED_ID}", None)]
    assert manager.speakers == ["Alex", "Mia"]


async def test_a_workspace_turn_from_a_group_is_refused(tmp_path) -> None:
    repo = WorkspaceRepo()
    turns = build_turns(repo, make_settings(), [], tmp_path)
    event = _event("workspace:solar")
    event["chat"] = {"kind": "group", "id": "-100"}
    event["handle"] = {"type": "telegram", "id": "998877"}
    async with core_client(turns) as client:
        resp = await client.post("/v1/turns", json=event, headers=bearer(CHANNELS_TOKEN))
    assert resp.status_code == 403
