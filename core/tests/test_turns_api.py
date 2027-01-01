"""Turns-API tests: routing, idempotency, delivery, streaming, and auth.

The core app runs over an httpx ``ASGITransport``; the deliverer points at a fake
channels app over another ``ASGITransport``. A fake repo and the stub agent keep
the whole path offline — no DB, no SDK, no network.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from engine_fakes import FakeComposer, fake_derive_profile
from fastapi import FastAPI, Request
from joshua_core.delivery import Deliverer
from joshua_core.engine.manager import ConversationManager
from joshua_core.engine.stub_agent import HANG_MARKER
from joshua_core.engine.types import TurnResult, timeout_reply
from joshua_core.main import build_app
from joshua_core.store.models import Channel, Conversation, Person
from joshua_core.turns import (
    HOLD_MAX,
    TURN_FAILED,
    DraftStore,
    HoldStore,
    RepoMessageClaims,
    TicketStore,
    TurnService,
    dropped_notice,
    message_key,
)
from joshua_shared import config as config_module
from joshua_shared.contracts import Attachment, TurnEvent
from joshua_shared.http import FleetClient

CHANNELS_TOKEN = "chan-tok"
CORE_TOKEN = "core-tok"
LAPTOP_TOKEN = "laptop-tok"

CONFIG = """
name: Test House
timezone: America/New_York
people:
  - id: alex
    name: Alex
    handles:
      telegram: "998877"
groups:
  - id: fam
    channel: telegram
    chat_id: "-100"
core:
  pool_max: 20
"""


def make_settings(**overrides: Any) -> Any:
    text = CONFIG
    for key, value in overrides.items():
        text += f"\n# {key}={value}"
    return config_module.parse(text, env={}, source="<test>")


class TurnsFakeRepo:
    """In-memory store for resolution and the manager's transcript writes."""

    def __init__(self) -> None:
        self.people = {"alex": Person(id="alex", display_name="Alex", role="member")}
        self.handles = {("telegram", "998877"): "alex"}
        self.channels: dict[str, Channel] = {}
        self.conversations: dict[tuple[str, str | None], Conversation] = {}
        self.transcripts: list[dict[str, Any]] = []
        self.sdk_sessions: dict[str, str] = {}
        self.touched: list[str] = []
        self._next = 0
        # The hold, as the ``held_message`` table keeps it: one row per
        # waiting or dropped message.
        self.held: list[dict[str, Any]] = []

    def age_held(self, *, hold_id: str | None = None, **delta: float) -> None:
        """Let the hold age: every message waiting now, or the one named,
        looks this much older, so a test never waits for an age limit."""
        for row in self.held:
            if row["state"] != "waiting" or (hold_id is not None and row["id"] != hold_id):
                continue
            row["held_at"] -= timedelta(**delta)
            row["waiting_since"] -= timedelta(**delta)

    def _thread_held(self, channel: str, person_id: str, state: str) -> list[dict[str, Any]]:
        rows = [
            row
            for row in self.held
            if row["channel"] == channel and row["person_id"] == person_id and row["state"] == state
        ]
        return sorted(rows, key=lambda row: (row["held_at"], row["id"]))

    async def hold_message(
        self,
        *,
        hold_id: str,
        channel: str,
        person_id: str,
        text: str,
        attachments: list[dict[str, Any]] | None = None,
        max_held: int,
    ) -> dict[str, Any] | None:
        if len(self._thread_held(channel, person_id, "waiting")) >= max_held:
            return None
        now = datetime.now(UTC)
        row = {
            "id": hold_id,
            "channel": channel,
            "person_id": person_id,
            "text": text,
            "attachments": list(attachments or []),
            "state": "waiting",
            "held_at": now,
            "waiting_since": now,
        }
        self.held.append(row)
        return dict(row)

    async def return_held_message(
        self,
        *,
        hold_id: str,
        channel: str,
        person_id: str,
        text: str,
    ) -> dict[str, Any]:
        now = datetime.now(UTC)
        row = {
            "id": hold_id,
            "channel": channel,
            "person_id": person_id,
            "text": text,
            "attachments": [],
            "state": "dropped",
            "held_at": now,
            "waiting_since": now,
        }
        self.held.append(row)
        return dict(row)

    async def held_messages(self, channel: str, person_id: str) -> list[dict[str, Any]]:
        return [dict(row) for row in self._thread_held(channel, person_id, "waiting")]

    async def delete_held_message(self, channel: str, person_id: str, hold_id: str) -> bool:
        for row in self._thread_held(channel, person_id, "waiting"):
            if row["id"] == hold_id:
                self.held.remove(row)
                return True
        return False

    async def take_held_messages(self, channel: str, person_id: str) -> list[dict[str, Any]]:
        rows = self._thread_held(channel, person_id, "waiting")
        for row in rows:
            self.held.remove(row)
        return [dict(row) for row in rows]

    async def take_next_held_message(self, channel: str) -> dict[str, Any] | None:
        rows = [row for row in self.held if row["channel"] == channel and row["state"] == "waiting"]
        if not rows:
            return None
        oldest = sorted(rows, key=lambda row: (row["held_at"], row["id"]))[0]
        self.held.remove(oldest)
        return dict(oldest)

    async def held_channels(self) -> list[str]:
        return sorted({row["channel"] for row in self.held if row["state"] == "waiting"})

    async def drop_aged_held_messages(self, channel: str, person_id: str, max_age_s: float) -> int:
        cutoff = datetime.now(UTC) - timedelta(seconds=max_age_s)
        waiting = self._thread_held(channel, person_id, "waiting")
        old = [row for row in waiting if row["waiting_since"] < cutoff]
        for row in old:
            row["state"] = "dropped"
        return len(old)

    async def take_dropped_held_messages(
        self, channel: str, person_id: str
    ) -> list[dict[str, Any]]:
        rows = self._thread_held(channel, person_id, "dropped")
        for row in rows:
            self.held.remove(row)
        return [dict(row) for row in rows]

    async def wake_held_messages(self, channel: str, person_id: str) -> None:
        now = datetime.now(UTC)
        for row in self._thread_held(channel, person_id, "waiting"):
            row["waiting_since"] = now

    async def get_person(self, person_id: str) -> Person | None:
        return self.people.get(person_id)

    async def get_person_by_handle(self, channel_type: str, handle: str) -> Person | None:
        person_id = self.handles.get((channel_type, handle))
        return self.people.get(person_id) if person_id else None

    async def get_channel(self, channel_id: str) -> Channel | None:
        return self.channels.get(channel_id)

    async def main_conversation(self, person_id: str) -> Conversation | None:
        """No direct channel in this fake, so the terminal conversation stays
        the fallback of a turn on the main thread."""
        return None

    async def find_workspace_for(self, person_id: str, ref: str) -> None:
        """This fake holds no workspace, so a ``workspace:`` thread is named
        by the ref of the turn itself. ``test_workspaces_turns`` has the
        workspaces."""
        return None

    async def upsert_channel(
        self,
        channel_id: str,
        channel_type: str,
        display_name: str | None = None,
        default_person_id: str | None = None,
        config: dict[str, Any] | None = None,
        session_mode: str = "per_person",
    ) -> None:
        self.channels[channel_id] = Channel(
            id=channel_id,
            channel_type=channel_type,
            display_name=display_name,
            default_person_id=default_person_id,
            session_mode=session_mode,
        )

    async def get_or_create_conversation(
        self, channel_id: str, person_id: str | None
    ) -> Conversation:
        key = (channel_id, person_id)
        conv = self.conversations.get(key)
        if conv is None:
            self._next += 1
            conv = Conversation(id=f"conv-{self._next}", channel_id=channel_id, person_id=person_id)
            self.conversations[key] = conv
        return conv

    async def add_transcript(
        self,
        conversation_id: str,
        direction: str,
        content: str,
        status: str = "ok",
        meta: dict[str, Any] | None = None,
    ) -> int:
        self.transcripts.append(
            {
                "conversation_id": conversation_id,
                "direction": direction,
                "content": content,
                "status": status,
                "meta": meta or {},
            }
        )
        # The id of the row, as the store gives it: the rows are numbered from one.
        return len(self.transcripts)

    async def set_sdk_session(
        self,
        conversation_id: str,
        session_id: str,
        last_channel_id: str | None = None,
        inference_endpoint: str | None = None,
    ) -> None:
        self.sdk_sessions[conversation_id] = session_id

    async def touch_conversation(
        self, conversation_id: str, last_channel_id: str | None = None
    ) -> None:
        self.touched.append(conversation_id)


class FailingManager:
    """A manager whose turn always raises, to drive the failure-delivery path."""

    async def run_turn(self, *args: Any, **kwargs: Any) -> TurnResult:
        raise RuntimeError("boom")


class BlockingManager:
    """A manager whose first turn waits, so a message arrives while it runs.

    ``started`` is set once the first turn runs, and ``gate`` releases it.
    ``texts`` holds the text of each turn, in order.
    """

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.gate = asyncio.Event()
        self.texts: list[str] = []

    async def run_turn(self, channel: Any, conversation: Any, text: str, **kwargs: Any):  # type: ignore[no-untyped-def]
        self.texts.append(text)
        if len(self.texts) == 1:
            self.started.set()
            await self.gate.wait()
        return TurnResult(text=f"reply {len(self.texts)}")


class WaitingManager:
    """A manager whose turns wait at a gate, so a message written now is held.

    The turn of a thread keeps running until a test sets ``gate``; each turn
    after that runs at once. ``texts`` and ``files`` hold the text and the file
    names of every turn, in order, and ``started`` is set once a turn runs.
    """

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.gate = asyncio.Event()
        self.texts: list[str] = []
        self.files: list[list[str]] = []

    async def run_turn(self, channel: Any, conversation: Any, text: str, **kwargs: Any):  # type: ignore[no-untyped-def]
        self.texts.append(text)
        self.files.append([a.name for a in kwargs.get("attachments") or []])
        self.started.set()
        await self.gate.wait()
        return TurnResult(text=f"reply to {text}")


class DrainManager:
    """A manager that records every turn and tells how many ran at once.

    The first turn waits for ``gate``, so a test queues messages behind it.
    Every turn after that gives the event loop a turn of its own, so a second
    turn of the same thread would show in ``most``.
    """

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.started = asyncio.Event()
        self.gate = asyncio.Event()
        self.running = 0
        # The most turns that ran together.
        self.most = 0

    async def run_turn(self, channel: Any, conversation: Any, text: str, **kwargs: Any):  # type: ignore[no-untyped-def]
        self.texts.append(text)
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            if len(self.texts) == 1:
                self.started.set()
                await self.gate.wait()
            else:
                await asyncio.sleep(0)
            return TurnResult(text=f"reply to {text}")
        finally:
            self.running -= 1


def make_fake_channels(received: list[dict[str, Any]]) -> FastAPI:
    app = FastAPI()

    @app.post("/v1/deliver")
    async def deliver(request: Request) -> dict[str, bool]:
        received.append(await request.json())
        return {"ok": True}

    return app


def build_turns(
    repo: TurnsFakeRepo,
    settings: Any,
    received: list[dict[str, Any]],
    tmp_path: Any,
    *,
    manager: Any | None = None,
    claims: Any | None = None,
) -> TurnService:
    if manager is None:
        manager = ConversationManager(
            repo=repo,
            settings=settings,
            composer=FakeComposer(),
            derive_profile=fake_derive_profile,
            agent_backend="stub",
            data_dir=tmp_path,
        )
    client = FleetClient(
        "http://channels",
        CORE_TOKEN,
        transport=httpx.ASGITransport(app=make_fake_channels(received)),
    )
    deliverer = Deliverer(client)
    return TurnService(
        repo=repo, settings=settings, manager=manager, deliverer=deliverer, claims=claims
    )


def core_client(turns: TurnService) -> httpx.AsyncClient:
    app = build_app()
    app.state.ctx = SimpleNamespace(turns=turns)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://core")


@pytest.fixture(autouse=True)
def _fleet_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JOSHUA_TOKEN_CHANNELS", CHANNELS_TOKEN)
    monkeypatch.setenv("JOSHUA_TOKEN_CORE", CORE_TOKEN)
    monkeypatch.setenv("JOSHUA_TOKEN_LAPTOP", LAPTOP_TOKEN)


def dm_event(**overrides: Any) -> dict[str, Any]:
    event = {
        "channel": "telegram:998877",
        "chat": {"kind": "dm", "id": "998877"},
        "handle": {"type": "telegram", "id": "998877"},
        "text": "hello there",
        "message_id": "m-1",
    }
    event.update(overrides)
    return event


def cli_stream_event(**overrides: Any) -> dict[str, Any]:
    """A viewer turn of the ``cli:alex`` thread, as channels posts it."""
    return dm_event(
        channel="cli:alex",
        chat={"kind": "dm", "id": "alex"},
        handle={"type": "cli", "id": "alex"},
        message_id=None,
        **overrides,
    )


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_dm_turn_delivers_stub_reply(tmp_path) -> None:
    repo = TurnsFakeRepo()
    received: list[dict[str, Any]] = []
    turns = build_turns(repo, make_settings(), received, tmp_path)

    async with core_client(turns) as client:
        resp = await client.post("/v1/turns", json=dm_event(), headers=bearer(CHANNELS_TOKEN))
        assert resp.status_code == 202
        assert resp.json()["accepted"] is True
        await turns.drain()

    assert len(received) == 1
    assert received[0]["channel"] == "telegram:998877"
    assert received[0]["text"].startswith("(stub)")
    assert repo.channels["telegram:998877"].session_mode == "per_person"


async def test_group_turn_is_speaker_labelled(tmp_path) -> None:
    repo = TurnsFakeRepo()
    received: list[dict[str, Any]] = []
    turns = build_turns(repo, make_settings(), received, tmp_path)
    event = {
        "channel": "telegram:-100",
        "chat": {"kind": "group", "id": "-100", "title": "Everyone"},
        "handle": {"type": "telegram", "id": "998877"},
        "text": "hi all",
        "message_id": "g-1",
    }

    async with core_client(turns) as client:
        resp = await client.post("/v1/turns", json=event, headers=bearer(CHANNELS_TOKEN))
        assert resp.status_code == 202
        await turns.drain()

    in_row = next(r for r in repo.transcripts if r["direction"] == "in")
    assert in_row["meta"]["speaker"] == "Alex"
    assert repo.channels["telegram:-100"].session_mode == "shared"


async def test_unknown_handle_leaves_store_unchanged(tmp_path) -> None:
    repo = TurnsFakeRepo()
    received: list[dict[str, Any]] = []
    turns = build_turns(repo, make_settings(), received, tmp_path)
    event = dm_event(
        channel="telegram:404",
        chat={"kind": "dm", "id": "404"},
        handle={"type": "telegram", "id": "000"},
    )

    async with core_client(turns) as client:
        resp = await client.post("/v1/turns", json=event, headers=bearer(CHANNELS_TOKEN))

    assert resp.status_code == 403
    assert resp.json() == {"reason": "unknown_sender"}
    assert repo.channels == {}
    assert repo.transcripts == []
    assert received == []


async def test_duplicate_message_id_not_rerun(tmp_path) -> None:
    repo = TurnsFakeRepo()
    received: list[dict[str, Any]] = []
    turns = build_turns(repo, make_settings(), received, tmp_path)

    async with core_client(turns) as client:
        first = await client.post("/v1/turns", json=dm_event(), headers=bearer(CHANNELS_TOKEN))
        await turns.drain()
        second = await client.post("/v1/turns", json=dm_event(), headers=bearer(CHANNELS_TOKEN))
        await turns.drain()

    assert first.status_code == 202
    assert second.status_code == 200
    assert second.json() == {"accepted": False, "reason": "duplicate"}
    assert len(received) == 1


class ClaimsRepo:
    """The ``turn_message_seen`` table in memory, shared by two processes."""

    def __init__(self, *, fail: bool = False) -> None:
        self.keys: set[str] = set()
        self.fail = fail

    async def claim_message(self, key: str, ttl_seconds: int) -> bool:
        if self.fail:
            raise ConnectionError("the database went away")
        if key in self.keys:
            return False
        self.keys.add(key)
        return True


async def test_a_restart_does_not_rerun_a_message(tmp_path) -> None:
    """Channels posts the messages of the last minutes again after a restart.
    The claims are in the database, so a new core, with nothing in memory,
    drops the message that the old core already ran."""
    store = ClaimsRepo()
    received: list[dict[str, Any]] = []
    before = build_turns(
        TurnsFakeRepo(), make_settings(), received, tmp_path, claims=RepoMessageClaims(store)
    )
    async with core_client(before) as client:
        first = await client.post("/v1/turns", json=dm_event(), headers=bearer(CHANNELS_TOKEN))
        await before.drain()

    after = build_turns(
        TurnsFakeRepo(), make_settings(), received, tmp_path, claims=RepoMessageClaims(store)
    )
    async with core_client(after) as client:
        again = await client.post("/v1/turns", json=dm_event(), headers=bearer(CHANNELS_TOKEN))
        await after.drain()

    assert first.status_code == 202
    assert again.json() == {"accepted": False, "reason": "duplicate"}
    assert len(received) == 1


async def test_a_failing_claim_store_still_runs_the_turn(tmp_path) -> None:
    """A claim that cannot be written never drops a message. The cache in
    memory still catches a duplicate inside the same process."""
    received: list[dict[str, Any]] = []
    turns = build_turns(
        TurnsFakeRepo(),
        make_settings(),
        received,
        tmp_path,
        claims=RepoMessageClaims(ClaimsRepo(fail=True)),
    )
    async with core_client(turns) as client:
        first = await client.post("/v1/turns", json=dm_event(), headers=bearer(CHANNELS_TOKEN))
        await turns.drain()
        second = await client.post("/v1/turns", json=dm_event(), headers=bearer(CHANNELS_TOKEN))
        await turns.drain()

    assert first.status_code == 202
    assert second.json() == {"accepted": False, "reason": "duplicate"}
    assert len(received) == 1


def test_the_message_key_names_the_channel_and_the_chat() -> None:
    """A Telegram message id is unique only in its chat: the same id in
    another chat or on another channel is another message."""
    one = TurnEvent.model_validate(dm_event())
    other_chat = TurnEvent.model_validate(
        dm_event(channel="telegram:112233", chat={"kind": "dm", "id": "112233"})
    )
    other_channel = TurnEvent.model_validate(dm_event(channel="imessage:998877"))
    keys = {message_key(one), message_key(other_chat), message_key(other_channel)}
    assert len(keys) == 3
    assert message_key(TurnEvent.model_validate(dm_event(message_id=None))) is None


async def test_turn_failure_delivers_fallback(tmp_path) -> None:
    repo = TurnsFakeRepo()
    received: list[dict[str, Any]] = []
    turns = build_turns(repo, make_settings(), received, tmp_path, manager=FailingManager())

    async with core_client(turns) as client:
        resp = await client.post("/v1/turns", json=dm_event(), headers=bearer(CHANNELS_TOKEN))
        assert resp.status_code == 202
        await turns.drain()

    assert received == [{"channel": "telegram:998877", "text": TURN_FAILED, "attachments": []}]


async def test_capacity_rejects_with_429(tmp_path) -> None:
    repo = TurnsFakeRepo()
    received: list[dict[str, Any]] = []
    settings = make_settings()
    settings.core.pool_max = 0
    turns = build_turns(repo, settings, received, tmp_path)

    async with core_client(turns) as client:
        resp = await client.post("/v1/turns", json=dm_event(), headers=bearer(CHANNELS_TOKEN))

    assert resp.status_code == 429
    assert resp.json()["reason"] == "overloaded"


async def test_a_streamed_turn_past_its_limit_names_it_and_keeps_the_message(tmp_path) -> None:
    """A turn that ran past ``inference.timeout_seconds``: the ``done`` frame
    says the turn timed out and its text names the limit, and the words of the
    person go back to the hold as a dropped message, so the person reads them
    and one action sends them again."""
    repo = TurnsFakeRepo()
    settings = make_settings()
    settings.inference.timeout_seconds = 0.05
    turns = build_turns(repo, settings, [], tmp_path)
    event = dm_event(
        channel="cli:alex",
        chat={"kind": "dm", "id": "alex"},
        handle={"type": "cli", "id": "alex"},
        message_id=None,
        text=f"look into the pipeline {HANG_MARKER}",
    )

    async with core_client(turns) as client:
        async with client.stream(
            "POST", "/v1/turns/stream", json=event, headers=bearer(CHANNELS_TOKEN)
        ) as resp:
            body = ""
            async for chunk in resp.aiter_text():
                body += chunk
        await turns.drain()
        listed = await client.get(
            "/v1/holds",
            params={"channel": "cli:alex", "person": "alex"},
            headers=bearer(CHANNELS_TOKEN),
        )

    done = json.loads(body.split("event: done\ndata: ")[1].splitlines()[0])
    assert done["timed_out"] is True
    assert done["text"] == timeout_reply(0.05)
    assert done["text"] != TURN_FAILED
    assert [m["text"] for m in listed.json()["dropped"]] == [event["text"]]
    # The hold itself is empty: the message waits for no turn, and the next
    # read of the hold does not give it a second time.
    assert listed.json()["held"] == []
    again = await turns.held("cli:alex", "alex")
    assert again["dropped"] == []


async def test_stream_yields_delta_then_done(tmp_path) -> None:
    repo = TurnsFakeRepo()
    received: list[dict[str, Any]] = []
    turns = build_turns(repo, make_settings(), received, tmp_path)
    event = dm_event(
        channel="cli:alex",
        chat={"kind": "dm", "id": "alex"},
        handle={"type": "cli", "id": "alex"},
        message_id=None,
    )

    async with core_client(turns) as client:
        async with client.stream(
            "POST", "/v1/turns/stream", json=event, headers=bearer(CHANNELS_TOKEN)
        ) as resp:
            assert resp.status_code == 200
            body = ""
            async for chunk in resp.aiter_text():
                body += chunk

    assert "event: delta" in body
    assert "event: done" in body
    assert body.index("event: delta") < body.index("event: done")
    assert received == []


async def test_the_stream_says_when_a_file_of_the_message_is_ready(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A client reads that the file is ready on the stream it already holds, so
    it swaps the placeholder for the picture with no poll. The frame names the
    row of the message, the place of the file in it, and the path the file is
    filed under."""

    async def no_describer(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("no model in this test")

    monkeypatch.setattr("joshua_core.engine.manager.describe_attachment", no_describer)
    repo = TurnsFakeRepo()
    turns = build_turns(repo, make_settings(), [], tmp_path)
    rel = "people/alex/attachments/2026/11/photo.jpg"
    stored = tmp_path / rel
    stored.parent.mkdir(parents=True)
    stored.write_bytes(b"\xff\xd8\xff" + b"0" * 100)
    event = dm_event(
        channel="cli:alex",
        chat={"kind": "dm", "id": "alex"},
        handle={"type": "cli", "id": "alex"},
        message_id=None,
        attachments=[
            {
                "path": rel,
                "mime": "image/jpeg",
                "name": "photo.jpg",
                "original_name": "IMG_1.jpg",
            }
        ],
    )

    async with core_client(turns) as client:
        async with client.stream(
            "POST", "/v1/turns/stream", json=event, headers=bearer(CHANNELS_TOKEN)
        ) as resp:
            assert resp.status_code == 200
            body = ""
            async for chunk in resp.aiter_text():
                body += chunk

    assert "event: attachment" in body
    frame = next(
        line for line in body.splitlines() if line.startswith("data: ") and '"message_id"' in line
    )
    assert json.loads(frame.removeprefix("data: ")) == {
        "message_id": 1,
        "attachment_id": 0,
        "path": rel,
        "name": "IMG_1.jpg",
        "mime": "image/jpeg",
        "size": 103,
    }
    # The row of the message says the same, for a client that reloads.
    assert repo.transcripts[0]["meta"]["attachments"][0]["ready"] is True


async def test_missing_bearer_is_401(tmp_path) -> None:
    repo = TurnsFakeRepo()
    turns = build_turns(repo, make_settings(), [], tmp_path)
    async with core_client(turns) as client:
        resp = await client.post("/v1/turns", json=dm_event())
    assert resp.status_code == 401


async def test_core_or_laptop_forbidden_on_turns(tmp_path) -> None:
    repo = TurnsFakeRepo()
    turns = build_turns(repo, make_settings(), [], tmp_path)
    async with core_client(turns) as client:
        for token in (CORE_TOKEN, LAPTOP_TOKEN):
            resp = await client.post("/v1/turns", json=dm_event(), headers=bearer(token))
            assert resp.status_code == 403


async def test_laptop_stream_needs_cli_handle(tmp_path) -> None:
    repo = TurnsFakeRepo()
    received: list[dict[str, Any]] = []
    turns = build_turns(repo, make_settings(), received, tmp_path)

    async with core_client(turns) as client:
        telegram = await client.post(
            "/v1/turns/stream", json=dm_event(message_id=None), headers=bearer(LAPTOP_TOKEN)
        )
        assert telegram.status_code == 403

        cli_event = dm_event(
            channel="cli:alex",
            chat={"kind": "dm", "id": "alex"},
            handle={"type": "cli", "id": "alex"},
            message_id=None,
        )
        async with client.stream(
            "POST", "/v1/turns/stream", json=cli_event, headers=bearer(LAPTOP_TOKEN)
        ) as resp:
            assert resp.status_code == 200


# --- the fold ---------------------------------------------------------------


async def test_messages_that_arrive_during_a_turn_join_the_next_turn(tmp_path) -> None:
    repo = TurnsFakeRepo()
    received: list[dict[str, Any]] = []
    manager = BlockingManager()
    turns = build_turns(repo, make_settings(), received, tmp_path, manager=manager)

    async with core_client(turns) as client:
        first = await client.post("/v1/turns", json=dm_event(), headers=bearer(CHANNELS_TOKEN))
        await manager.started.wait()
        second = await client.post(
            "/v1/turns",
            json=dm_event(text="in the afternoon", message_id="m-2"),
            headers=bearer(CHANNELS_TOKEN),
        )
        third = await client.post(
            "/v1/turns",
            json=dm_event(text="no, in the morning", message_id="m-3"),
            headers=bearer(CHANNELS_TOKEN),
        )
        manager.gate.set()
        await turns.drain()

    assert first.json()["turn_id"]
    assert second.json() == {"accepted": True, "folded": True}
    assert third.json() == {"accepted": True, "folded": True}
    # The two messages reach the agent together, as one turn, one per line.
    assert manager.texts == ["hello there", "in the afternoon\nno, in the morning"]
    assert [r["text"] for r in received] == ["reply 1", "reply 2"]


async def test_a_folded_message_that_waited_too_long_is_dropped(tmp_path) -> None:
    repo = TurnsFakeRepo()
    received: list[dict[str, Any]] = []
    manager = BlockingManager()
    settings = make_settings()
    settings.core.hold_max_age_s = 0.01
    turns = build_turns(repo, settings, received, tmp_path, manager=manager)

    async with core_client(turns) as client:
        await client.post("/v1/turns", json=dm_event(), headers=bearer(CHANNELS_TOKEN))
        await manager.started.wait()
        await client.post(
            "/v1/turns",
            json=dm_event(text="and one more", message_id="m-2"),
            headers=bearer(CHANNELS_TOKEN),
        )
        await asyncio.sleep(0.05)
        manager.gate.set()
        await turns.drain()

    # The message never runs hours later: it is dropped, and the channel gets
    # its words back, so the person sends them again.
    assert manager.texts == ["hello there"]
    assert [r["text"] for r in received] == ["reply 1", dropped_notice(["and one more"])]
    assert "and one more" in received[1]["text"]


# --- the hold ---------------------------------------------------------------


def thread_body(**overrides: Any) -> dict[str, Any]:
    """The body of a hold or a draft call: the thread, the person, the text."""
    body = {"channel": "cli:alex", "person": "alex"}
    body.update(overrides)
    return body


async def a_turn_runs(
    client: httpx.AsyncClient, manager: WaitingManager, event: dict[str, Any] | None = None
) -> None:
    """Start a turn of a thread and wait until it runs, so a message written
    after this call waits in the hold instead of going at once."""
    started = await client.post(
        "/v1/turns",
        json=event or cli_stream_event(text="the turn that runs"),
        headers=bearer(CHANNELS_TOKEN),
    )
    assert started.status_code == 202
    await manager.started.wait()


async def let_the_turn_end(turns: TurnService, manager: WaitingManager) -> None:
    """Open the gate of the manager and wait for every turn to finish."""
    manager.gate.set()
    await turns.drain()


async def test_a_message_sent_while_a_turn_runs_is_held(tmp_path) -> None:
    manager = WaitingManager()
    turns = build_turns(TurnsFakeRepo(), make_settings(), [], tmp_path, manager=manager)

    async with core_client(turns) as client:
        await a_turn_runs(client, manager)
        added = await client.post(
            "/v1/holds", json=thread_body(text="  and one more  "), headers=bearer(CHANNELS_TOKEN)
        )
        listed = await client.get(
            "/v1/holds",
            params={"channel": "cli:alex", "person": "alex"},
            headers=bearer(CHANNELS_TOKEN),
        )
        await let_the_turn_end(turns, manager)

    assert added.status_code == 200
    assert added.json()["message"]["text"] == "and one more"
    held = listed.json()["held"]
    assert [m["text"] for m in held] == ["and one more"]
    assert held[0]["id"] == added.json()["message"]["id"]
    assert held[0]["at"]


async def test_a_message_held_while_no_turn_runs_goes_at_once(tmp_path) -> None:
    """The client held a message for a turn that is not there: an event turn
    that ended, the running charm of a long job, a ``pending`` row it read too
    early. Core knows that no turn of the thread runs, so the message goes."""
    manager = DrainManager()
    manager.gate.set()
    turns = build_turns(TurnsFakeRepo(), make_settings(), [], tmp_path, manager=manager)

    async with core_client(turns) as client:
        added = await client.post(
            "/v1/holds", json=thread_body(text="and one more"), headers=bearer(CHANNELS_TOKEN)
        )
        await turns.drain()
        left = await client.get(
            "/v1/holds",
            params={"channel": "cli:alex", "person": "alex"},
            headers=bearer(CHANNELS_TOKEN),
        )

    assert added.status_code == 200
    assert manager.texts == ["and one more"]
    # Nothing waits: the message ran, and it is not given back as dropped.
    assert left.json() == {"held": [], "dropped": []}


async def test_take_gives_the_held_messages_as_one_turn_and_empties_the_hold(tmp_path) -> None:
    manager = WaitingManager()
    turns = build_turns(TurnsFakeRepo(), make_settings(), [], tmp_path, manager=manager)

    async with core_client(turns) as client:
        await a_turn_runs(client, manager)
        for text in ("first", "second", "third"):
            await client.post(
                "/v1/holds", json=thread_body(text=text), headers=bearer(CHANNELS_TOKEN)
            )
        taken = await client.post(
            "/v1/holds/take", json=thread_body(), headers=bearer(CHANNELS_TOKEN)
        )
        again = await client.post(
            "/v1/holds/take", json=thread_body(), headers=bearer(CHANNELS_TOKEN)
        )
        await let_the_turn_end(turns, manager)

    assert taken.json()["text"] == "first\nsecond\nthird"
    assert [m["text"] for m in taken.json()["held"]] == ["first", "second", "third"]
    # The second caller finds nothing: the messages go as one turn, once.
    assert again.json() == {"text": "", "held": [], "dropped": []}


async def test_a_held_message_can_be_removed_before_it_goes(tmp_path) -> None:
    manager = WaitingManager()
    turns = build_turns(TurnsFakeRepo(), make_settings(), [], tmp_path, manager=manager)

    async with core_client(turns) as client:
        await a_turn_runs(client, manager)
        first = await client.post(
            "/v1/holds", json=thread_body(text="keep"), headers=bearer(CHANNELS_TOKEN)
        )
        second = await client.post(
            "/v1/holds", json=thread_body(text="drop"), headers=bearer(CHANNELS_TOKEN)
        )
        hold_id = second.json()["message"]["id"]
        removed = await client.delete(
            f"/v1/holds/{hold_id}",
            params={"channel": "cli:alex", "person": "alex"},
            headers=bearer(CHANNELS_TOKEN),
        )
        missing = await client.delete(
            f"/v1/holds/{hold_id}",
            params={"channel": "cli:alex", "person": "alex"},
            headers=bearer(CHANNELS_TOKEN),
        )
        await let_the_turn_end(turns, manager)

    assert removed.status_code == 200
    assert [m["id"] for m in removed.json()["held"]] == [first.json()["message"]["id"]]
    assert missing.status_code == 404
    assert missing.json() == {"reason": "unknown_hold"}


async def test_each_thread_holds_its_own_messages(tmp_path) -> None:
    manager = WaitingManager()
    turns = build_turns(TurnsFakeRepo(), make_settings(), [], tmp_path, manager=manager)

    async with core_client(turns) as client:
        await a_turn_runs(client, manager)
        await a_turn_runs(client, manager, dm_event())
        await client.post(
            "/v1/holds", json=thread_body(text="on the screen"), headers=bearer(CHANNELS_TOKEN)
        )
        await client.post(
            "/v1/holds",
            json=thread_body(channel="telegram:998877", text="on the phone"),
            headers=bearer(CHANNELS_TOKEN),
        )
        screen = await client.get(
            "/v1/holds",
            params={"channel": "cli:alex", "person": "alex"},
            headers=bearer(CHANNELS_TOKEN),
        )
        phone = await client.get(
            "/v1/holds",
            params={"channel": "telegram:998877", "person": "alex"},
            headers=bearer(CHANNELS_TOKEN),
        )
        await let_the_turn_end(turns, manager)

    assert [m["text"] for m in screen.json()["held"]] == ["on the screen"]
    assert [m["text"] for m in phone.json()["held"]] == ["on the phone"]


async def test_an_empty_message_is_not_held(tmp_path) -> None:
    turns = build_turns(TurnsFakeRepo(), make_settings(), [], tmp_path)

    async with core_client(turns) as client:
        resp = await client.post(
            "/v1/holds", json=thread_body(text="   "), headers=bearer(CHANNELS_TOKEN)
        )

    assert resp.status_code == 400
    assert resp.json() == {"reason": "bad_request"}


async def test_a_full_hold_refuses_the_next_message(tmp_path) -> None:
    manager = WaitingManager()
    turns = build_turns(TurnsFakeRepo(), make_settings(), [], tmp_path, manager=manager)

    async with core_client(turns) as client:
        await a_turn_runs(client, manager)
        for index in range(HOLD_MAX):
            ok = await client.post(
                "/v1/holds", json=thread_body(text=f"m{index}"), headers=bearer(CHANNELS_TOKEN)
            )
            assert ok.status_code == 200
        full = await client.post(
            "/v1/holds", json=thread_body(text="one too many"), headers=bearer(CHANNELS_TOKEN)
        )
        await let_the_turn_end(turns, manager)

    assert full.status_code == 429
    assert full.json() == {"reason": "hold_full"}


async def test_a_held_message_past_the_age_limit_is_dropped_with_its_text() -> None:
    repo = TurnsFakeRepo()
    holds = HoldStore(repo, max_age_s=60.0)
    await holds.add("cli:alex", "alex", "sent last night")
    repo.age_held(hours=1)
    await holds.add("cli:alex", "alex", "sent now")

    assert [m.text for m in await holds.list("cli:alex", "alex")] == ["sent now"]
    # The dropped message comes back with its words, so the person keeps them.
    assert [m.text for m in await holds.dropped("cli:alex", "alex")] == ["sent last night"]
    # The person is told once; the next read has nothing to say.
    assert await holds.dropped("cli:alex", "alex") == []
    assert [m.text for m in await holds.take("cli:alex", "alex")] == ["sent now"]


async def test_a_held_message_waits_while_the_turn_of_its_thread_runs(tmp_path) -> None:
    repo = TurnsFakeRepo()
    manager = BlockingManager()
    settings = make_settings()
    settings.core.hold_max_age_s = 900
    turns = build_turns(repo, settings, [], tmp_path, manager=manager)
    thread = thread_body(channel="telegram:998877")

    async with core_client(turns) as client:
        await client.post("/v1/turns", json=dm_event(), headers=bearer(CHANNELS_TOKEN))
        await manager.started.wait()
        await client.post(
            "/v1/holds", json={**thread, "text": "one more thing"}, headers=bearer(CHANNELS_TOKEN)
        )
        # The turn runs for an hour, four times the old limit.
        repo.age_held(hours=1)
        waiting = await client.get(
            "/v1/holds",
            params={"channel": "telegram:998877", "person": "alex"},
            headers=bearer(CHANNELS_TOKEN),
        )
        manager.gate.set()
        await turns.drain()
        taken = await client.post("/v1/holds/take", json=thread, headers=bearer(CHANNELS_TOKEN))

    # The message waited for its turn, however long that turn took, and the end
    # of that turn ran it: core drains the hold, so nothing is left to take.
    assert [m["text"] for m in waiting.json()["held"]] == ["one more thing"]
    assert waiting.json()["dropped"] == []
    assert manager.texts == ["hello there", "one more thing"]
    assert taken.json() == {"text": "", "held": [], "dropped": []}


async def test_a_restart_of_core_keeps_a_held_message(tmp_path) -> None:
    repo = TurnsFakeRepo()
    manager = WaitingManager()
    turns = build_turns(repo, make_settings(), [], tmp_path, manager=manager)

    async with core_client(turns) as client:
        await a_turn_runs(client, manager)
        await client.post(
            "/v1/holds",
            json=thread_body(text="the important thing"),
            headers=bearer(CHANNELS_TOKEN),
        )

        # Core restarts while the message waits: another service over the same
        # database.
        again = build_turns(repo, make_settings(), [], tmp_path)
        async with core_client(again) as other:
            listed = await other.get(
                "/v1/holds",
                params={"channel": "cli:alex", "person": "alex"},
                headers=bearer(CHANNELS_TOKEN),
            )
            taken = await other.post(
                "/v1/holds/take", json=thread_body(), headers=bearer(CHANNELS_TOKEN)
            )
        await let_the_turn_end(turns, manager)

    # The viewer finds the message again, and the next turn sends it.
    assert [m["text"] for m in listed.json()["held"]] == ["the important thing"]
    assert taken.json()["text"] == "the important thing"


async def test_every_hold_route_gives_a_dropped_message_back_with_its_text(tmp_path) -> None:
    repo = TurnsFakeRepo()
    manager = WaitingManager()
    turns = build_turns(repo, make_settings(), [], tmp_path, manager=manager)
    params = {"channel": "cli:alex", "person": "alex"}

    async with core_client(turns) as client:
        await a_turn_runs(client, manager)

        async def dropped(text: str) -> None:
            """One message of the hold was dropped, as a turn that failed or an
            age limit that ran out drops it."""
            await repo.return_held_message(
                hold_id=text.replace(" ", "-"), channel="cli:alex", person_id="alex", text=text
            )

        await dropped("the get one")
        listed = await client.get("/v1/holds", params=params, headers=bearer(CHANNELS_TOKEN))
        await dropped("the post one")
        added = await client.post(
            "/v1/holds", json=thread_body(text="a new one"), headers=bearer(CHANNELS_TOKEN)
        )
        fresh = added.json()["message"]["id"]
        await dropped("the delete one")
        removed = await client.delete(
            f"/v1/holds/{fresh}", params=params, headers=bearer(CHANNELS_TOKEN)
        )
        await dropped("the take one")
        taken = await client.post(
            "/v1/holds/take", json=thread_body(), headers=bearer(CHANNELS_TOKEN)
        )
        await let_the_turn_end(turns, manager)

    # Every route gives the words of the dropped message back, never a count.
    assert [m["text"] for m in listed.json()["dropped"]] == ["the get one"]
    assert [m["text"] for m in added.json()["dropped"]] == ["the post one"]
    assert [m["text"] for m in removed.json()["dropped"]] == ["the delete one"]
    assert removed.json()["held"] == []
    assert [m["text"] for m in taken.json()["dropped"]] == ["the take one"]
    assert taken.json()["text"] == ""


PHOTO = {"path": "attachments/2026/01/photo.png", "mime": "image/png", "name": "photo.png"}


async def test_a_held_message_keeps_its_files_and_the_take_gives_a_ticket(tmp_path) -> None:
    manager = WaitingManager()
    turns = build_turns(TurnsFakeRepo(), make_settings(), [], tmp_path, manager=manager)

    async with core_client(turns) as client:
        await a_turn_runs(client, manager)
        added = await client.post(
            "/v1/holds",
            json=thread_body(text="look at this", attachments=[PHOTO]),
            headers=bearer(CHANNELS_TOKEN),
        )
        listed = await client.get(
            "/v1/holds",
            params={"channel": "cli:alex", "person": "alex"},
            headers=bearer(CHANNELS_TOKEN),
        )
        taken = await client.post(
            "/v1/holds/take", json=thread_body(), headers=bearer(CHANNELS_TOKEN)
        )
        empty = await client.post(
            "/v1/holds/take", json=thread_body(), headers=bearer(CHANNELS_TOKEN)
        )
        await let_the_turn_end(turns, manager)

    # A client reads the name and the type of each file, and no stored path.
    files = [{"name": "photo.png", "mime": "image/png"}]
    assert added.json()["message"]["attachments"] == files
    assert listed.json()["held"][0]["attachments"] == files
    assert taken.json()["held"][0]["attachments"] == files
    assert taken.json()["take_ticket"]
    # A take of a hold with no file carries no ticket.
    assert "take_ticket" not in empty.json()


async def test_the_ticket_of_a_take_carries_the_files_to_one_turn(tmp_path) -> None:
    manager = WaitingManager()
    turns = build_turns(TurnsFakeRepo(), make_settings(), [], tmp_path, manager=manager)

    async with core_client(turns) as client:
        await a_turn_runs(client, manager)
        await client.post(
            "/v1/holds",
            json=thread_body(text="look at this", attachments=[PHOTO]),
            headers=bearer(CHANNELS_TOKEN),
        )
        taken = await client.post(
            "/v1/holds/take", json=thread_body(), headers=bearer(CHANNELS_TOKEN)
        )
        ticket = taken.json()["take_ticket"]
        await let_the_turn_end(turns, manager)
        event = cli_stream_event(text="look at this", held_take=ticket)
        async with client.stream(
            "POST", "/v1/turns/stream", json=event, headers=bearer(CHANNELS_TOKEN)
        ) as first:
            assert first.status_code == 200
            async for _ in first.aiter_text():
                pass
        # The ticket is good for one turn.
        again = await client.post("/v1/turns/stream", json=event, headers=bearer(CHANNELS_TOKEN))

    # The turn that was running carried no file; the next one spends the ticket.
    assert manager.files == [[], ["photo.png"]]
    assert again.status_code == 400
    assert again.json() == {"reason": "unknown_hold_take"}


async def test_a_turn_cannot_redeem_a_ticket_of_another_thread(tmp_path) -> None:
    manager = WaitingManager()
    turns = build_turns(TurnsFakeRepo(), make_settings(), [], tmp_path, manager=manager)

    async with core_client(turns) as client:
        await a_turn_runs(client, manager, dm_event())
        await client.post(
            "/v1/holds",
            json=thread_body(channel="telegram:998877", text="look", attachments=[PHOTO]),
            headers=bearer(CHANNELS_TOKEN),
        )
        taken = await client.post(
            "/v1/holds/take",
            json=thread_body(channel="telegram:998877"),
            headers=bearer(CHANNELS_TOKEN),
        )
        ticket = taken.json()["take_ticket"]
        # The main thread of the same person cannot spend the phone's ticket.
        foreign = await client.post(
            "/v1/turns/stream",
            json=cli_stream_event(text="look", held_take=ticket),
            headers=bearer(CHANNELS_TOKEN),
        )
        unknown = await client.post(
            "/v1/turns/stream",
            json=cli_stream_event(text="look", held_take="not a ticket"),
            headers=bearer(CHANNELS_TOKEN),
        )
        await let_the_turn_end(turns, manager)

    assert foreign.status_code == 400
    assert foreign.json() == {"reason": "unknown_hold_take"}
    assert unknown.status_code == 400
    # No turn ran for either: the one turn is the one that was already running.
    assert manager.files == [[]]


def test_a_ticket_of_a_take_is_forgotten_past_the_age_limit() -> None:
    now = [1_000.0]
    tickets = TicketStore(max_age_s=60.0, clock=lambda: now[0])
    files = [Attachment(path="attachments/2026/01/photo.png", mime="image/png", name="photo.png")]
    ticket = tickets.add("cli:alex", "alex", files)
    now[0] += 3_600.0

    assert tickets.redeem(ticket, "cli:alex", "alex") is None


async def test_holds_need_an_allowed_caller(tmp_path) -> None:
    turns = build_turns(TurnsFakeRepo(), make_settings(), [], tmp_path)

    async with core_client(turns) as client:
        nobody = await client.post("/v1/holds", json=thread_body(text="hi"))
        core = await client.post(
            "/v1/holds", json=thread_body(text="hi"), headers=bearer(CORE_TOKEN)
        )
        laptop = await client.post(
            "/v1/holds", json=thread_body(text="hi"), headers=bearer(LAPTOP_TOKEN)
        )

    assert nobody.status_code == 401
    assert core.status_code == 403
    assert laptop.status_code == 200


# --- the drain of the hold --------------------------------------------------


async def test_the_messages_of_a_hold_run_one_turn_at_a_time_in_order(tmp_path) -> None:
    """Core drains the hold: the end of each turn of a thread runs the oldest
    message that waits in it, so the queue empties in the order the person
    wrote it, one turn at a time, with no client in the loop."""
    repo = TurnsFakeRepo()
    manager = DrainManager()
    turns = build_turns(repo, make_settings(), [], tmp_path, manager=manager)

    async with core_client(turns) as client:
        await client.post(
            "/v1/turns", json=cli_stream_event(text="the first one"), headers=bearer(CHANNELS_TOKEN)
        )
        await manager.started.wait()
        for text in ("then this", "and this", "and this last one"):
            added = await client.post(
                "/v1/holds", json=thread_body(text=text), headers=bearer(CHANNELS_TOKEN)
            )
            assert added.status_code == 200
        manager.gate.set()
        await turns.drain()
        left = await client.get(
            "/v1/holds",
            params={"channel": "cli:alex", "person": "alex"},
            headers=bearer(CHANNELS_TOKEN),
        )

    assert manager.texts == ["the first one", "then this", "and this", "and this last one"]
    assert manager.most == 1
    assert left.json() == {"held": [], "dropped": []}


async def test_a_held_message_that_fails_comes_back_with_its_words(tmp_path) -> None:
    """A drained turn that raises never swallows the message: the words go back
    to the hold as a dropped message, so the screen offers them again."""
    repo = TurnsFakeRepo()
    turns = build_turns(repo, make_settings(), [], tmp_path, manager=FailingManager())

    async with core_client(turns) as client:
        await client.post(
            "/v1/holds", json=thread_body(text="the one that fails"), headers=bearer(CHANNELS_TOKEN)
        )
        await turns.resume_holds()
        await turns.drain()
        answer = await client.get(
            "/v1/holds",
            params={"channel": "cli:alex", "person": "alex"},
            headers=bearer(CHANNELS_TOKEN),
        )

    assert answer.json()["held"] == []
    assert [m["text"] for m in answer.json()["dropped"]] == ["the one that fails"]


async def test_the_start_of_core_drains_a_hold_that_was_waiting(tmp_path) -> None:
    """Core stopped while a message waited: no turn of the thread is left to
    end, so the start of core runs what the hold still holds."""
    repo = TurnsFakeRepo()
    manager = WaitingManager()
    turns = build_turns(repo, make_settings(), [], tmp_path, manager=manager)

    async with core_client(turns) as client:
        await a_turn_runs(client, manager)
        for text in ("one", "two"):
            await client.post(
                "/v1/holds", json=thread_body(text=text), headers=bearer(CHANNELS_TOKEN)
            )

        # Core restarts while they wait: another service over the same database.
        started = DrainManager()
        started.gate.set()
        again = build_turns(repo, make_settings(), [], tmp_path, manager=started)
        async with core_client(again) as other:
            await again.resume_holds()
            await again.drain()
            left = await other.get(
                "/v1/holds",
                params={"channel": "cli:alex", "person": "alex"},
                headers=bearer(CHANNELS_TOKEN),
            )
        await let_the_turn_end(turns, manager)

    assert started.texts == ["one", "two"]
    assert left.json() == {"held": [], "dropped": []}


async def test_a_hold_with_no_thread_gives_its_words_back(tmp_path) -> None:
    """The person of a waiting hold is gone: nothing resolves and nothing runs,
    so the words come back as a dropped message and the start of core goes on."""
    repo = TurnsFakeRepo()
    manager = DrainManager()
    turns = build_turns(repo, make_settings(), [], tmp_path, manager=manager)

    async with core_client(turns) as client:
        await client.post(
            "/v1/holds",
            json=thread_body(channel="cli:nobody", person="nobody", text="hello?"),
            headers=bearer(CHANNELS_TOKEN),
        )
        await turns.resume_holds()
        await turns.drain()
        left = await client.get(
            "/v1/holds",
            params={"channel": "cli:nobody", "person": "nobody"},
            headers=bearer(CHANNELS_TOKEN),
        )

    assert manager.texts == []
    assert left.json()["held"] == []
    assert [m["text"] for m in left.json()["dropped"]] == ["hello?"]


# --- the draft of a composer -------------------------------------------------


async def test_the_composer_draft_comes_back_and_a_send_clears_it(tmp_path) -> None:
    turns = build_turns(TurnsFakeRepo(), make_settings(), [], tmp_path)

    async with core_client(turns) as client:
        saved = await client.post(
            "/v1/drafts",
            json=thread_body(text="half a message"),
            headers=bearer(CHANNELS_TOKEN),
        )
        read = await client.get(
            "/v1/drafts",
            params={"channel": "cli:alex", "person": "alex"},
            headers=bearer(CHANNELS_TOKEN),
        )
        cleared = await client.post(
            "/v1/drafts", json=thread_body(text=""), headers=bearer(CHANNELS_TOKEN)
        )
        gone = await client.get(
            "/v1/drafts",
            params={"channel": "cli:alex", "person": "alex"},
            headers=bearer(CHANNELS_TOKEN),
        )

    assert saved.json()["text"] == "half a message"
    assert read.json()["text"] == "half a message"
    assert read.json()["at"]
    # An empty text clears the draft, as a send does.
    assert cleared.json() == {"text": "", "at": None}
    assert gone.json() == {"text": "", "at": None}


async def test_a_draft_is_private_to_its_person(tmp_path) -> None:
    repo = TurnsFakeRepo()
    repo.people["sam"] = Person(id="sam", display_name="Sam", role="member")
    turns = build_turns(repo, make_settings(), [], tmp_path)

    async with core_client(turns) as client:
        for person, text in (("alex", "alex is typing"), ("sam", "sam is typing")):
            await client.post(
                "/v1/drafts",
                json=thread_body(channel="workspace:solar", person=person, text=text),
                headers=bearer(CHANNELS_TOKEN),
            )
        read = {}
        for person in ("alex", "sam"):
            answer = await client.get(
                "/v1/drafts",
                params={"channel": "workspace:solar", "person": person},
                headers=bearer(CHANNELS_TOKEN),
            )
            read[person] = answer.json()["text"]

    # One thread, two people: each composer holds its own draft.
    assert read == {"alex": "alex is typing", "sam": "sam is typing"}


def test_a_draft_past_the_age_limit_is_dropped() -> None:
    now = [1_000.0]
    drafts = DraftStore(max_age_s=60.0, clock=lambda: now[0])
    drafts.save("thread", "written last night")
    now[0] += 3_600.0

    assert drafts.get("thread") is None


async def test_drafts_need_an_allowed_caller(tmp_path) -> None:
    turns = build_turns(TurnsFakeRepo(), make_settings(), [], tmp_path)

    async with core_client(turns) as client:
        nobody = await client.post("/v1/drafts", json=thread_body(text="hi"))
        core = await client.post(
            "/v1/drafts", json=thread_body(text="hi"), headers=bearer(CORE_TOKEN)
        )
        laptop = await client.post(
            "/v1/drafts", json=thread_body(text="hi"), headers=bearer(LAPTOP_TOKEN)
        )

    assert nobody.status_code == 401
    assert core.status_code == 403
    assert laptop.status_code == 200
