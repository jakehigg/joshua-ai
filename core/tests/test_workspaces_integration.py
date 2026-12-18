"""Workspaces against the real Postgres repo and the real routes: the schema,
the slugs, the scoping, the channel and conversation of a create, the items,
the nightly skip, the main conversation, the usage by conversation, the read
state and the notify mode of each person, and the two people of a shared
workspace writing one thread."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from engine_fakes import FakeComposer, fake_derive_profile
from fastapi import FastAPI
from joshua_core import workspace_jobs
from joshua_core.engine.manager import ConversationManager
from joshua_core.engine.usage import Usage
from joshua_core.engine.workspace import WorkspaceBlock
from joshua_core.store.repo import SlugTaken
from joshua_core.store.transcript import SILENT_REPLY
from joshua_core.store.usage_events import UsageEvent
from joshua_core.transcript_api import build_transcript_router
from joshua_core.turns import TurnService
from joshua_core.turns import build_router as build_turns_router
from joshua_core.usage_api import build_usage_router
from joshua_core.workspace_notes import notes_path, notes_url, read_notes, write_notes
from joshua_core.workspaces_api import build_workspaces_router
from joshua_shared import config as config_module
from joshua_shared.layout import agent_path

pytestmark = pytest.mark.integration

VIEWER = "viewer-token"
MCP = "mcp-token"
CHANNELS = "channels-token"
GATEWAY = "gateway-token"

CONFIG = """
name: Test House
timezone: America/New_York
people:
  - id: alex
    name: Alex
    role: member
  - id: mia
    name: Mia
    role: member
  - id: gus
    name: Gus
    role: guest
  - id: robin
    name: Robin
    role: owner
mcp:
  tasks:
    type: http
    url: "http://tasks/mcp"
    description: Tasks and projects
  github:
    type: http
    url: "http://gh/mcp"
  private:
    type: http
    url: "http://p/mcp"
    allow:
      - mia
workspaces:
  models:
    - model-a
    - model-b
"""


@pytest.fixture(autouse=True)
def _tokens(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    # The notes of a workspace are a document on the volume, so every route
    # that reads or writes them works in a volume of this test.
    monkeypatch.setenv("JOSHUA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("JOSHUA_TOKEN_VIEWER", VIEWER)
    monkeypatch.setenv("JOSHUA_TOKEN_MCP", MCP)
    monkeypatch.setenv("JOSHUA_TOKEN_CHANNELS", CHANNELS)
    monkeypatch.setenv("JOSHUA_TOKEN_GATEWAY", GATEWAY)


@pytest.fixture
async def seeded(repo):
    await repo.upsert_person("alex", "Alex", "member")
    await repo.upsert_person("mia", "Mia", "member")
    yield repo
    # Leave no person behind: the boot test expects a store with none of mine.
    async with repo._db.pool.connection() as conn:
        await conn.execute("TRUNCATE people, channels, usage_event RESTART IDENTITY CASCADE")


def _app(repo, settings=None, turns=None) -> FastAPI:
    settings = settings or config_module.parse(CONFIG, env={}, source="<test>")
    app = FastAPI()
    app.state.ctx = SimpleNamespace(
        settings=settings,
        repo=repo,
        manager=SimpleNamespace(workspace_block=None, pending_for=lambda conversation_id: None),
        # The turns and the holds, for the test that runs a turn. The other
        # tests call no route of that router.
        turns=turns,
    )
    app.include_router(build_workspaces_router())
    app.include_router(build_transcript_router())
    app.include_router(build_usage_router(clock=lambda: datetime.now(UTC)))
    app.include_router(build_turns_router())
    return app


@pytest.fixture
async def client(seeded):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app(seeded)), base_url="http://core"
    ) as c:
        yield c


def _write_agent(data_dir, slug: str, *, kind: str, tools: str = "[]") -> None:
    """One agent file in the library of this test volume."""
    path = agent_path(slug, data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\nname: {slug}\ndescription: A test agent.\nkind: {kind}\ntools: {tools}\n---\n"
        "\nWrite well.\n"
    )


def _h(token: str = VIEWER) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _create(client, person="alex", **body: Any) -> dict[str, Any]:
    body.setdefault("title", "Solar install")
    resp = await client.post("/v1/workspaces", params={"person": person}, json=body, headers=_h())
    assert resp.status_code == 201, resp.text
    return resp.json()


# --- the schema and the repo -------------------------------------------------


async def test_the_schema_is_idempotent_and_rejects_bad_values(seeded) -> None:
    await seeded._db.init_schema()  # a second run adds nothing and fails nothing
    await seeded._db.init_schema()
    import psycopg

    with pytest.raises(psycopg.errors.CheckViolation):
        await seeded.create_workspace("alex", "Bad notify", notify="always")
    with pytest.raises(psycopg.errors.CheckViolation):
        await seeded.create_workspace("alex", "Bad agent", agent="Not a slug")
    ws = await seeded.create_workspace("alex", "Good")
    with pytest.raises(psycopg.errors.CheckViolation):
        await seeded.update_workspace(ws.id, status="deleted")
    with pytest.raises(psycopg.errors.CheckViolation):
        await seeded.add_workspace_item(ws.id, "photo", "r", "t")


async def test_create_makes_the_channel_the_conversation_and_unique_slugs(seeded) -> None:
    first = await seeded.create_workspace("alex", "Solar install!", goal="Go solar")
    second = await seeded.create_workspace("alex", "Solar install!")
    other = await seeded.create_workspace("mia", "Solar install!")
    odd = await seeded.create_workspace("alex", "???")

    assert (first.slug, second.slug, other.slug, odd.slug) == (
        "solar-install",
        "solar-install-2",
        "solar-install",
        "workspace",
    )
    channel = await seeded.get_channel(f"workspace:{first.id}")
    assert channel.channel_type == "workspace"
    assert channel.session_mode == "per_person"
    assert channel.default_person_id == "alex"
    conversation = await seeded.find_conversation(f"workspace:{first.id}", "alex")
    assert conversation is not None
    assert first.notify == "none" and first.status == "active" and first.servers == ()
    # A workspace made with no agent picked one: it writes as Joshua writes
    # everywhere else, and keeps the servers it was given.
    assert first.agent == ""


async def test_the_agent_is_stored_on_the_create_and_on_the_change(seeded) -> None:
    """The ``agent`` column: the slug of an agent of the library, or ``''``."""
    made = await seeded.create_workspace("alex", "Rewrite the docs", agent="ste")
    assert made.agent == "ste"
    assert (await seeded.get_workspace(made.id)).agent == "ste"
    changed = await seeded.update_workspace(made.id, agent="coach")
    assert changed.agent == "coach"
    assert (await seeded.update_workspace(made.id, agent="")).agent == ""


async def test_closing_a_workspace_frees_its_name_and_keeps_its_own_slug(seeded) -> None:
    first = await seeded.create_workspace("alex", "Test")
    closed = await seeded.update_workspace(first.id, status="archived")

    # The closed row keeps the slug it was created with, and nothing renames it.
    assert closed.slug == "test" and closed.status == "archived"
    # The name is free at once, so a new workspace of the same title takes it.
    second = await seeded.create_workspace("alex", "Test")
    assert second.slug == "test" and second.id != first.id
    # The bare slug names the live workspace; the closed one answers to its id,
    # which is its permanent address.
    assert (await seeded.find_workspace_for("alex", "test")).id == second.id
    assert (await seeded.find_workspace_for("alex", "alex/test")).id == second.id
    assert (await seeded.find_workspace_for("alex", first.id)).id == first.id
    # A second change of the closed row still writes no slug.
    again = await seeded.update_workspace(first.id, status="archived", title="Test (old)")
    assert again.slug == "test"

    # A shared workspace frees its name too: its create takes no number, so
    # without this the name would stay refused for everyone.
    shared = await seeded.create_workspace("alex", "Thanksgiving", members=["mia"])
    assert (await seeded.update_workspace(shared.id, status="archived")).slug == "thanksgiving"
    new_shared = await seeded.create_workspace("mia", "Thanksgiving", members=["alex"])
    assert new_shared.slug == "thanksgiving"
    for person in ("alex", "mia"):
        assert (await seeded.find_workspace_for(person, "shared/thanksgiving")).id == new_shared.id
    assert (await seeded.find_workspace_for("mia", shared.id)).id == shared.id


async def test_closing_a_workspace_stamps_the_day_and_opening_it_again_clears_it(
    client, seeded
) -> None:
    made = await seeded.create_workspace("alex", "Test")
    assert made.archived_at is None
    assert (await seeded.update_workspace(made.id, title="Test again")).archived_at is None

    closed = await seeded.update_workspace(made.id, status="archived")
    assert closed.archived_at is not None
    # A second close keeps the day the workspace was closed, and an edit of the
    # closed row never moves it.
    again = await seeded.update_workspace(made.id, status="archived", goal="done")
    assert again.archived_at == closed.archived_at
    assert (await seeded.update_workspace(made.id, goal="done for good")).archived_at == (
        closed.archived_at
    )

    # The stamp is on the answer the viewer reads: the Profile page says the
    # day each closed workspace was closed.
    answer = await client.get("/v1/workspaces", params={"person": "alex"}, headers=_h())
    assert answer.json()["workspaces"][0]["archived_at"] == closed.archived_at.isoformat()

    # A workspace that is opened again is not closed, so it carries no stamp.
    assert (await seeded.update_workspace(made.id, status="active")).archived_at is None
    answer = await client.get("/v1/workspaces", params={"person": "alex"}, headers=_h())
    assert answer.json()["workspaces"][0]["archived_at"] is None


async def test_a_slug_that_only_archived_rows_hold_names_the_newest(seeded) -> None:
    older = await seeded.create_workspace("alex", "Test")
    await seeded.update_workspace(older.id, status="archived")
    newer = await seeded.create_workspace("alex", "Test")
    await seeded.update_workspace(newer.id, status="archived")

    assert older.slug == newer.slug == "test"
    # No live row holds the slug, so it names the archived row made last. Each
    # row still answers to its own id.
    assert (await seeded.find_workspace_for("alex", "test")).id == newer.id
    assert (await seeded.find_workspace_for("alex", "alex/test")).id == newer.id
    assert (await seeded.find_workspace_for("alex", older.id)).id == older.id


async def test_find_scopes_to_the_people_and_takes_a_slug_or_an_id(seeded) -> None:
    ws = await seeded.create_workspace("alex", "Trip")
    shared = await seeded.create_workspace("alex", "Thanksgiving", members=["mia"])
    assert (await seeded.find_workspace_for("alex", "trip")).id == ws.id
    assert (await seeded.find_workspace_for("alex", ws.id)).id == ws.id
    assert await seeded.find_workspace_for("mia", "trip") is None
    assert await seeded.find_workspace_for("mia", ws.id) is None
    assert await seeded.find_workspace_for("alex", "") is None
    assert await seeded.find_workspace_for("alex", "not-a-uuid-or-slug") is None
    assert await seeded.get_workspace("nonsense") is None
    # The two-segment ref names the namespace: `<owner>` or `shared`.
    assert (await seeded.find_workspace_for("alex", "alex/trip")).id == ws.id
    assert await seeded.find_workspace_for("mia", "alex/trip") is None
    assert await seeded.find_workspace_for("alex", "mia/trip") is None
    assert await seeded.find_workspace_for("alex", "shared/trip") is None
    # Anything else is no workspace at all.
    for ref in ("/trip", "trip/", "alex/trip/items", "alex//trip"):
        assert await seeded.find_workspace_for("alex", ref) is None, ref
    # A shared workspace reaches its people, by either namespace and by its id.
    for person in ("alex", "mia"):
        assert (await seeded.find_workspace_for(person, "shared/thanksgiving")).id == shared.id
        assert (await seeded.find_workspace_for(person, "alex/thanksgiving")).id == shared.id
        assert (await seeded.find_workspace_for(person, shared.id)).id == shared.id
    # A ref with a slash also reaches a route URL-encoded.
    assert (await seeded.find_workspace_for("mia", "shared%2Fthanksgiving")).id == shared.id
    assert await seeded.find_workspace_for("robin", "shared/thanksgiving") is None
    assert await seeded.find_workspace_for("robin", shared.id) is None
    # The one-segment ref is the person's own slug: a member reaches no shared
    # workspace with it.
    assert await seeded.find_workspace_for("mia", "thanksgiving") is None
    # A turn runs in a workspace of its own person, so it asks for the owner.
    assert (await seeded.find_workspace("alex", "shared/thanksgiving")).id == shared.id
    assert await seeded.find_workspace("mia", "shared/thanksgiving") is None


async def test_a_shared_create_makes_one_thread_for_everyone(seeded) -> None:
    shared = await seeded.create_workspace("alex", "Thanksgiving", members=["mia"])

    assert shared.shared is True and shared.slug == "thanksgiving"
    assert shared.members == ("mia",) and shared.people == ("alex", "mia")
    channel = await seeded.get_channel(shared.channel_id)
    assert channel.session_mode == "shared" and channel.default_person_id == "alex"
    conversation = await seeded.find_conversation(shared.channel_id, None)
    assert conversation is not None and conversation.person_id is None
    assert await seeded.find_conversation(shared.channel_id, "alex") is None
    assert (await seeded.workspace_conversation(shared)).id == conversation.id
    # The slug of a shared workspace is one for everyone, and takes no number.
    with pytest.raises(SlugTaken) as taken:
        await seeded.create_workspace("mia", "Thanksgiving!", members=["alex"])
    assert taken.value.slug == "thanksgiving"
    # A personal workspace of another person keeps that slug: it is unique for
    # its owner alone.
    personal = await seeded.create_workspace("mia", "Thanksgiving")
    assert personal.slug == "thanksgiving"
    assert personal.shared is False and personal.members == ()
    assert (await seeded.workspace_conversation(personal)).person_id == "mia"


async def test_list_gives_a_person_their_own_and_the_shared_ones(seeded) -> None:
    mine = await seeded.create_workspace("mia", "Trip")
    shared = await seeded.create_workspace("alex", "Thanksgiving", members=["mia"])

    assert {w.id for w in await seeded.list_workspaces("mia")} == {mine.id, shared.id}
    assert [w.id for w in await seeded.list_workspaces("alex")] == [shared.id]
    await seeded.update_workspace(shared.id, status="paused")
    assert [w.id for w in await seeded.list_workspaces("mia", "active")] == [mine.id]


async def test_a_message_moves_its_workspace_to_the_top_of_the_list(client, seeded) -> None:
    """The list orders by the activity of the thread.

    ``updated_at`` is the last edit of the workspace row and says nothing
    about the thread, so a workspace somebody writes in every day would sit
    below one that nobody has touched since its last settings change. Every
    row of the thread stamps ``last_activity_at`` instead, whoever wrote it,
    and the list orders by that stamp.
    """
    older = await seeded.create_workspace("alex", "Solar install")
    newer = await seeded.create_workspace("alex", "Thanksgiving", members=["mia"])

    async def listed() -> list[str]:
        answer = await client.get("/v1/workspaces", params={"person": "alex"}, headers=_h())
        return [w["slug"] for w in answer.json()["workspaces"]]

    assert await listed() == ["thanksgiving", "solar-install"]

    # A person writing in the older thread moves it to the top, and changes
    # nothing else of the workspace.
    conv = (await seeded.workspace_conversation(older)).id
    await seeded.add_transcript(conv, "in", "the panels arrive on Friday")
    assert await listed() == ["solar-install", "thanksgiving"]
    moved = await seeded.get_workspace(older.id)
    assert moved.updated_at == older.updated_at
    assert moved.last_activity_at > older.last_activity_at
    assert (moved.title, moved.status, moved.servers) == (older.title, older.status, older.servers)

    # A row of any writer counts: Joshua answering in the shared thread, and a
    # row that normal chat injected.
    await seeded.add_transcript((await seeded.workspace_conversation(newer)).id, "out", "Mia does.")
    assert await listed() == ["thanksgiving", "solar-install"]
    await seeded.add_chat_row(conv, "a line from the normal chat")
    assert await listed() == ["solar-install", "thanksgiving"]

    # The stamp is on the answer the viewer reads.
    answer = await client.get("/v1/workspaces", params={"person": "alex"}, headers=_h())
    stamp = (await seeded.get_workspace(older.id)).last_activity_at
    assert answer.json()["workspaces"][0]["last_activity_at"] == stamp.isoformat()

    # A conversation that is no workspace thread moves no workspace.
    await seeded.upsert_channel("telegram:1", "telegram", session_mode="per_person")
    direct = await seeded.get_or_create_conversation("telegram:1", "alex")
    before = {w.slug: w.last_activity_at for w in await seeded.list_workspaces("alex")}
    await seeded.add_transcript(direct.id, "in", "hello")
    assert {w.slug: w.last_activity_at for w in await seeded.list_workspaces("alex")} == before


async def test_items_update_in_place_and_order_pinned_then_newest(seeded) -> None:
    ws = await seeded.create_workspace("alex", "Trip")
    a = await seeded.add_workspace_item(ws.id, "document", "a", "First")
    await seeded.add_workspace_item(ws.id, "link", "b", "Second", url="https://b")
    await seeded.update_workspace_item(ws.id, a.id, pinned=True)
    again = await seeded.add_workspace_item(ws.id, "document", "a", "First, renamed")

    items = await seeded.list_workspace_items(ws.id)
    assert again.id == a.id
    assert [i.title for i in items] == ["First, renamed", "Second"]
    assert items[0].pinned is True  # the pin survives the update
    assert items[1].url == "https://b"


async def test_seen_flag_and_marking(seeded) -> None:
    ws = await seeded.create_workspace("alex", "Trip")
    await seeded.add_workspace_item(ws.id, "link", "new", "From chat", seen=False)
    await seeded.add_workspace_item(ws.id, "link", "old", "Old")
    unseen = await seeded.list_workspace_items(ws.id, unseen_only=True)
    assert [i.ref for i in unseen] == ["new"]
    # An update from inside the workspace does not hide a row that is still new.
    await seeded.add_workspace_item(ws.id, "link", "new", "From chat", seen=True)
    assert len(await seeded.list_workspace_items(ws.id, unseen_only=True)) == 1
    await seeded.mark_items_seen([])
    await seeded.mark_items_seen([i.id for i in await seeded.list_workspace_items(ws.id)])
    assert await seeded.list_workspace_items(ws.id, unseen_only=True) == []
    # A re-send from normal chat makes a seen item new again.
    await seeded.add_workspace_item(ws.id, "link", "new", "From chat", seen=False)
    assert [i.ref for i in await seeded.list_workspace_items(ws.id, unseen_only=True)] == ["new"]


async def test_item_calls_ignore_a_bad_id_and_another_workspace(seeded) -> None:
    ws = await seeded.create_workspace("alex", "Trip")
    other = await seeded.create_workspace("alex", "Other")
    item = await seeded.add_workspace_item(ws.id, "link", "a", "A")
    assert await seeded.update_workspace_item(ws.id, "nope", pinned=True) is None
    assert await seeded.delete_workspace_item(ws.id, "nope") is False
    assert await seeded.update_workspace_item(other.id, item.id, pinned=True) is None
    assert await seeded.delete_workspace_item(other.id, item.id) is False
    assert await seeded.delete_workspace_item(ws.id, item.id) is True


async def test_the_workspace_of_an_item_is_the_busiest_one_the_person_reaches(seeded) -> None:
    quiet = await seeded.create_workspace("alex", "Quiet")
    busy = await seeded.create_workspace("alex", "Busy")
    shared = await seeded.create_workspace("alex", "Shared", members=["mia"])
    ref = "documents/alex/quote.md"
    for ws in (quiet, busy, shared):
        await seeded.add_workspace_item(ws.id, "document", ref, "Quote")
    # The thread with the newest activity wins when two workspaces hold it.
    await seeded.add_transcript(
        (await seeded.find_conversation(f"workspace:{busy.id}", "alex")).id, "in", "hello"
    )
    assert (await seeded.workspace_of_item("alex", ref)).id == busy.id
    # Mia reaches the shared one only.
    assert (await seeded.workspace_of_item("mia", ref)).id == shared.id
    assert await seeded.workspace_of_item("gus", ref) is None
    # No item, no person, no ref, and an archived workspace all give nothing.
    assert await seeded.workspace_of_item("alex", "documents/alex/other.md") is None
    assert await seeded.workspace_of_item("", ref) is None
    assert await seeded.workspace_of_item("alex", "") is None
    for ws in (quiet, busy, shared):
        await seeded.update_workspace(ws.id, status="archived")
    assert await seeded.workspace_of_item("alex", ref) is None


async def test_update_rejects_an_unknown_field(seeded) -> None:
    ws = await seeded.create_workspace("alex", "Trip")
    with pytest.raises(ValueError):
        await seeded.update_workspace(ws.id, owner="mia")
    assert (await seeded.update_workspace(ws.id)).id == ws.id


async def test_rollover_skips_workspace_conversations(seeded) -> None:
    ws = await seeded.create_workspace("alex", "Trip")
    await seeded.upsert_channel("telegram:1", "telegram")
    plain = await seeded.get_or_create_conversation("telegram:1", "alex")
    work = await seeded.find_conversation(f"workspace:{ws.id}", "alex")
    await seeded.set_sdk_session(plain.id, "s-plain")
    await seeded.set_sdk_session(work.id, "s-work")

    rolled = await seeded.rollover_sessions(date.today() + timedelta(days=1))

    assert rolled == 1
    assert (await seeded.get_conversation(plain.id)).sdk_session_id is None
    assert (await seeded.get_conversation(work.id)).sdk_session_id == "s-work"


async def test_clear_sdk_session(seeded) -> None:
    ws = await seeded.create_workspace("alex", "Trip")
    conv = await seeded.find_conversation(f"workspace:{ws.id}", "alex")
    await seeded.set_sdk_session(conv.id, "s1")
    await seeded.clear_sdk_session(conv.id)
    assert (await seeded.get_conversation(conv.id)).sdk_session_id is None


async def test_main_conversation_is_the_latest_direct_non_workspace_thread(seeded) -> None:
    assert await seeded.main_conversation("alex") is None
    ws = await seeded.create_workspace("alex", "Trip")  # newest, but a workspace
    await seeded.upsert_channel("telegram:1", "telegram", session_mode="per_person")
    await seeded.upsert_channel("telegram:-9", "telegram", session_mode="shared")
    await seeded.upsert_channel("voice:room-1", "voice", session_mode="per_person")
    await seeded.upsert_channel("cli:alex", "cli", session_mode="per_person")
    old = await seeded.get_or_create_conversation("telegram:1", "alex")
    await seeded.get_or_create_conversation("telegram:-9", None)
    await seeded.get_or_create_conversation("voice:room-1", "alex")
    await seeded.get_or_create_conversation("cli:alex", "alex")  # the terminal is never main
    await seeded.touch_conversation(
        (await seeded.find_conversation(f"workspace:{ws.id}", "alex")).id
    )
    await seeded.touch_conversation(old.id, last_channel_id="imessage:+1")

    found = await seeded.main_conversation("alex")
    assert found.id == old.id and found.last_channel_id == "imessage:+1"
    assert await seeded.main_conversation("mia") is None


async def test_the_read_mark_is_one_for_each_person_of_a_thread(seeded) -> None:
    """The mark of what a person has read, and the rows after it.

    One shared thread holds one row for each of its people, so Alex reading it
    leaves Mia's count where it was. A reply that says nothing is not counted:
    the thread does not show it either.
    """
    shared = await seeded.create_workspace("alex", "Thanksgiving", members=["mia"])
    conv = (await seeded.workspace_conversation(shared)).id
    assert await seeded.conversation_read("alex", conv) is None
    first = await seeded.add_transcript(conv, "in", "who brings the pie?")
    await seeded.add_transcript(conv, "out", "Mia does.")
    silent = await seeded.add_transcript(conv, "out", SILENT_REPLY)
    assert await seeded.unread_counts("alex", [conv]) == {conv: 2}
    assert await seeded.unread_counts("mia", [conv]) == {conv: 2}

    read = await seeded.mark_conversation_read("alex", conv, first)
    assert read.person_id == "alex" and read.conversation_id == conv
    assert read.last_read_turn_id == first and read.last_read_at is not None
    assert (await seeded.conversation_read("alex", conv)).last_read_turn_id == first
    assert await seeded.unread_counts("alex", [conv]) == {conv: 1}
    assert await seeded.unread_counts("mia", [conv]) == {conv: 2}

    # Read to the end: nothing is unread, so the thread is not in the answer.
    await seeded.mark_conversation_read("alex", conv, silent)
    assert await seeded.unread_counts("alex", [conv]) == {}
    # The mark never moves back.
    back = await seeded.mark_conversation_read("alex", conv, first)
    assert back.last_read_turn_id == silent
    assert await seeded.unread_counts("alex", []) == {}

    # A thread a person has read nothing of counts every row it shows that
    # somebody else wrote. Mia's own line is not one of them.
    mine = await seeded.create_workspace("mia", "Trip")
    other = (await seeded.workspace_conversation(mine)).id
    await seeded.add_transcript(other, "in", "which cabin?")
    assert await seeded.unread_counts("mia", [conv, other]) == {conv: 2}
    await seeded.add_transcript(other, "out", "Cabin four is free.")
    assert await seeded.unread_counts("mia", [conv, other]) == {conv: 2, other: 1}


async def test_the_unread_count_skips_the_turns_the_reader_wrote(seeded) -> None:
    """The count is what somebody else said: Joshua, or another person here.

    Alex sends a message and leaves the workspace at once: his own turn is not
    unread, so his badge stays at zero until somebody answers. The same turn
    counts for Mia, who has not read it.
    """
    shared = await seeded.create_workspace("alex", "Thanksgiving", members=["mia"])
    conv = (await seeded.workspace_conversation(shared)).id

    # His own turn, which a shared thread stamps with his name.
    await seeded.add_transcript(conv, "in", "who brings the pie?", meta={"speaker": "Alex"})
    assert await seeded.unread_counts("alex", [conv]) == {}
    assert await seeded.unread_counts("mia", [conv]) == {conv: 1}

    # A turn of Joshua's counts for both of them.
    await seeded.add_transcript(conv, "out", "Mia does.")
    assert await seeded.unread_counts("alex", [conv]) == {conv: 1}
    assert await seeded.unread_counts("mia", [conv]) == {conv: 2}

    # A turn of the other person's counts for the reader, never for its author.
    await seeded.add_transcript(conv, "in", "I can bring two.", meta={"speaker": "Mia"})
    assert await seeded.unread_counts("alex", [conv]) == {conv: 2}
    assert await seeded.unread_counts("mia", [conv]) == {conv: 2}

    # A thread of one person carries no name: the person of the thread wrote it.
    mine = await seeded.create_workspace("alex", "Trip")
    own = (await seeded.workspace_conversation(mine)).id
    await seeded.add_transcript(own, "in", "which cabin?")
    assert await seeded.unread_counts("alex", [own]) == {}


async def test_the_notify_mode_is_one_for_each_person_of_a_workspace(seeded) -> None:
    """``notify_prefs``: a mode of their own, and the send stamp of the guard.

    Nobody has a row until a mode is set, so the table is empty while every
    person takes the default of the workspace.
    """
    shared = await seeded.create_workspace("alex", "Thanksgiving", members=["mia"])
    assert await seeded.notify_prefs.get("alex", shared.id) is None
    assert await seeded.notify_prefs.list_for(shared.id) == []

    mine = await seeded.notify_prefs.set_mode("alex", shared.id, "all")
    assert mine.person_id == "alex" and mine.workspace_id == shared.id
    assert mine.mode == "all" and mine.last_notified_at is None
    assert (await seeded.notify_prefs.set_mode("mia", shared.id, "off")).mode == "off"
    assert [(p.person_id, p.mode) for p in await seeded.notify_prefs.list_for(shared.id)] == [
        ("alex", "all"),
        ("mia", "off"),
    ]
    # A second write replaces the mode of that person alone.
    assert (await seeded.notify_prefs.set_mode("alex", shared.id, "decide")).mode == "decide"
    assert (await seeded.notify_prefs.get("mia", shared.id)).mode == "off"
    with pytest.raises(ValueError):
        await seeded.notify_prefs.set_mode("alex", shared.id, "sometimes")

    # The stamp of a send keeps the mode, and a person with no row gets one.
    moment = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)
    stamped = await seeded.notify_prefs.mark_sent("alex", shared.id, mode="decide", at=moment)
    assert stamped.mode == "decide" and stamped.last_notified_at == moment
    other = await seeded.create_workspace("mia", "Trip")
    fresh = await seeded.notify_prefs.mark_sent("mia", other.id, at=moment)
    assert fresh.mode == "decide" and fresh.last_notified_at == moment
    assert await seeded.notify_prefs.list_for(other.id) == [fresh]


# --- the routes ------------------------------------------------------------------


async def test_the_bearer_the_list_and_the_person_are_checked(client) -> None:
    params = {"person": "alex"}
    assert (await client.get("/v1/workspaces", params=params)).status_code == 401
    assert (
        await client.get("/v1/workspaces", params=params, headers=_h("nope"))
    ).status_code == 401
    assert (await client.get("/v1/workspaces", params=params, headers=_h(MCP))).status_code == 403
    assert (await client.get("/v1/workspaces", headers=_h())).status_code == 400
    for person in ("nobody", "gus"):  # unknown, and a guest
        resp = await client.get("/v1/workspaces", params={"person": person}, headers=_h())
        assert resp.status_code == 403
    # An owner writes as a member does, so the person gate admits one.
    owned = await client.get("/v1/workspaces", params={"person": "robin"}, headers=_h())
    assert owned.status_code == 200
    assert owned.json() == {"workspaces": []}


async def test_an_empty_allowed_callers_turns_the_routes_off(seeded) -> None:
    settings = config_module.parse(CONFIG + "  allowed_callers:\n", env={}, source="<test>")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app(seeded, settings)), base_url="http://core"
    ) as c:
        resp = await c.get("/v1/workspaces", params={"person": "alex"}, headers=_h())
    assert resp.status_code == 403


async def test_create_list_get_patch(client) -> None:
    made = await _create(
        client,
        goal=" Go solar ",
        model="model-a",
        servers=["tasks", "tasks", "github"],
        notify="questions",
    )
    assert made["slug"] == "solar-install" and made["goal"] == "Go solar"
    assert made["servers"] == ["tasks", "github"] and made["notify"] == "questions"
    assert made["channel"] == f"workspace:{made['id']}"

    listing = (await client.get("/v1/workspaces", params={"person": "alex"}, headers=_h())).json()
    assert [w["slug"] for w in listing["workspaces"]] == ["solar-install"]
    for ref in (made["slug"], made["id"]):
        got = await client.get(f"/v1/workspaces/{ref}", params={"person": "alex"}, headers=_h())
        assert got.json()["id"] == made["id"]

    patched = await client.patch(
        "/v1/workspaces/solar-install",
        params={"person": "alex"},
        headers=_h(),
        json={
            "notes": "Lauren is vegetarian",
            "status": "paused",
            "model": "",
            "servers": [],
            "title": "Solar!",
        },
    )
    body = patched.json()
    assert patched.status_code == 200
    assert (body["notes"], body["status"], body["model"], body["servers"]) == (
        "Lauren is vegetarian",
        "paused",
        None,
        [],
    )
    assert body["title"] == "Solar!" and body["slug"] == "solar-install"

    paused = await client.get(
        "/v1/workspaces", params={"person": "alex", "status": "paused"}, headers=_h()
    )
    assert len(paused.json()["workspaces"]) == 1
    active = await client.get(
        "/v1/workspaces", params={"person": "alex", "status": "active"}, headers=_h()
    )
    assert active.json()["workspaces"] == []
    bad = await client.get(
        "/v1/workspaces", params={"person": "alex", "status": "gone"}, headers=_h()
    )
    assert bad.status_code == 422


async def test_a_shared_workspace_is_made_once_and_reaches_every_person(client, seeded) -> None:
    made = await _create(client, title="Thanksgiving", members=["mia", "mia"])
    assert made["slug"] == "thanksgiving"
    assert made["shared"] is True and made["members"] == ["mia"]
    channel = await seeded.get_channel(made["channel"])
    assert channel.session_mode == "shared"
    assert (await seeded.find_conversation(made["channel"], None)) is not None

    # A second shared workspace of that slug, by any person, is refused.
    again = await client.post(
        "/v1/workspaces",
        params={"person": "mia"},
        headers=_h(),
        json={"title": "Thanksgiving", "members": ["alex"]},
    )
    assert again.status_code == 409 and again.json()["slug"] == "thanksgiving"

    mia = {"person": "mia"}
    listing = (await client.get("/v1/workspaces", params=mia, headers=_h())).json()
    assert [w["slug"] for w in listing["workspaces"]] == ["thanksgiving"]
    # Both namespaces reach it, in the path and URL-encoded alike.
    for ref in ("shared/thanksgiving", "alex/thanksgiving", "shared%2Fthanksgiving"):
        got = await client.get(f"/v1/workspaces/{ref}", params=mia, headers=_h())
        assert got.status_code == 200 and got.json()["id"] == made["id"], ref
    block = await client.get("/v1/workspaces/shared/thanksgiving/block", params=mia, headers=_h())
    assert block.status_code == 200 and "Thanksgiving" in block.text
    item = await client.post(
        "/v1/workspaces/shared/thanksgiving/items",
        params=mia,
        headers=_h(),
        json={"kind": "link", "ref": "https://x", "title": "X"},
    )
    assert item.status_code == 200
    listed = await client.get("/v1/workspaces/shared/thanksgiving/items", params=mia, headers=_h())
    # The notes document of the workspace is the pinned first item, and this
    # link is the second.
    rows = listed.json()["items"]
    assert [i["role"] for i in rows] == ["notes", None]
    assert [i["id"] for i in rows if i["role"] is None] == [item.json()["id"]]

    # A new title leaves the channel shared, and no patch carries the people.
    patched = await client.patch(
        "/v1/workspaces/shared/thanksgiving",
        params=mia,
        headers=_h(),
        json={"title": "Thanksgiving dinner"},
    )
    assert patched.status_code == 200 and patched.json()["members"] == ["mia"]
    assert (await seeded.get_channel(made["channel"])).session_mode == "shared"
    for body in ({"members": ["gus"]}, {"shared": False}):
        refused = await client.patch(
            "/v1/workspaces/shared/thanksgiving", params=mia, headers=_h(), json=body
        )
        assert refused.status_code == 422, body


async def test_each_person_of_a_shared_workspace_has_an_unread_count_of_their_own(
    client, seeded
) -> None:
    """The count the list gives, and the route that clears it.

    Alex and Mia read one thread, so each of them has a count of their own, and
    Alex marking it read leaves Mia's count whole.
    """
    made = await _create(client, title="Thanksgiving", members=["mia"])
    conv = (await seeded.find_conversation(made["channel"], None)).id
    first = await seeded.add_transcript(conv, "in", "who brings the pie?")
    newest = await seeded.add_transcript(conv, "out", "Mia does.")

    async def counts(person: str) -> dict[str, int]:
        resp = await client.get("/v1/workspaces", params={"person": person}, headers=_h())
        assert resp.status_code == 200, resp.text
        return {w["slug"]: w["unread"] for w in resp.json()["workspaces"]}

    assert await counts("alex") == {"thanksgiving": 2}
    assert await counts("mia") == {"thanksgiving": 2}

    read = await client.post(
        f"/v1/workspaces/shared/{made['slug']}/read",
        params={"person": "alex"},
        json={"turn_id": first},
        headers=_h(),
    )
    assert read.status_code == 200, read.text
    assert read.json()["conversation"] == conv
    assert read.json()["last_read_turn_id"] == first and read.json()["unread"] == 1
    assert "T" in read.json()["last_read_at"]
    assert await counts("alex") == {"thanksgiving": 1}
    assert await counts("mia") == {"thanksgiving": 2}

    # Mia reads the whole thread: hers is clear, and his stays where it was.
    hers = await client.post(
        f"/v1/workspaces/shared/{made['slug']}/read",
        params={"person": "mia"},
        json={"turn_id": newest},
        headers=_h(),
    )
    assert hers.status_code == 200 and hers.json()["unread"] == 0
    assert await counts("mia") == {"thanksgiving": 0}
    assert await counts("alex") == {"thanksgiving": 1}


async def test_the_list_and_the_read_say_when_a_turn_of_the_thread_is_in_flight(seeded) -> None:
    """``turn_in_flight`` is one source of the charm beside the name of a
    workspace in the viewer: a turn of its thread has not finished. It comes
    from the manager's memory, so a quiet workspace carries False."""
    working = await seeded.create_workspace("alex", "Solar install")
    quiet = await seeded.create_workspace("alex", "Trip")
    thread = (await seeded.workspace_conversation(working)).id
    app = _app(seeded)
    app.state.ctx.manager = SimpleNamespace(
        workspace_block=None,
        pending_for=lambda conversation_id: {"turn_id": 3} if conversation_id == thread else None,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://core"
    ) as c:
        listing = await c.get("/v1/workspaces", params={"person": "alex"}, headers=_h())
        assert listing.status_code == 200, listing.text
        assert {w["slug"]: w["turn_in_flight"] for w in listing.json()["workspaces"]} == {
            "solar-install": True,
            "trip": False,
        }
        for ref, expected in ((working.id, True), (quiet.id, False)):
            one = await c.get(f"/v1/workspaces/{ref}", params={"person": "alex"}, headers=_h())
            assert one.json()["turn_in_flight"] is expected


async def test_the_read_route_checks_the_workspace_and_the_body(client) -> None:
    made = await _create(client)
    alex, mia = {"person": "alex"}, {"person": "mia"}
    read = lambda p, b: client.post(  # noqa: E731
        f"/v1/workspaces/{made['slug']}/read", params=p, json=b, headers=_h()
    )
    assert (await read(mia, {"turn_id": 1})).status_code == 404  # another person's
    assert (await read(alex, {})).status_code == 422
    assert (await read(alex, {"turn_id": -1})).status_code == 422
    assert (await read(alex, {"turn_id": 1, "extra": 1})).status_code == 422
    # A row id ahead of the thread is the newest row the screen has seen.
    assert (await read(alex, {"turn_id": 0})).status_code == 200
    assert (await read(alex, {"turn_id": 99})).json()["unread"] == 0


async def test_the_notify_route_reads_and_writes_the_mode_of_one_person(client) -> None:
    """The control of the workspace page: the mode of the person who is signed
    in, and the default of the workspace beside it."""
    shared = await _create(client, title="Thanksgiving", members=["mia"])
    personal = await _create(client)
    get = lambda slug, p: client.get(f"/v1/workspaces/{slug}/notify", params=p, headers=_h())  # noqa: E731
    post = lambda slug, p, b: client.post(  # noqa: E731
        f"/v1/workspaces/{slug}/notify", params=p, json=b, headers=_h()
    )
    alex, mia = {"person": "alex"}, {"person": "mia"}

    # A shared workspace decides; a personal one notifies nobody.
    assert (await get(f"shared/{shared['slug']}", alex)).json() == {
        "mode": "decide",
        "default": "decide",
    }
    assert (await get(personal["slug"], alex)).json() == {"mode": "off", "default": "off"}

    written = await post(f"shared/{shared['slug']}", alex, {"mode": "all"})
    assert written.status_code == 200, written.text
    assert written.json() == {"mode": "all", "default": "decide"}
    assert (await get(f"shared/{shared['slug']}", alex)).json()["mode"] == "all"
    # The mode is of that person alone: Mia keeps the default.
    assert (await get(f"shared/{shared['slug']}", mia)).json()["mode"] == "decide"
    assert (await post(f"shared/{shared['slug']}", mia, {"mode": "off"})).status_code == 200
    assert (await get(f"shared/{shared['slug']}", alex)).json()["mode"] == "all"

    assert (await post(f"shared/{shared['slug']}", alex, {"mode": "sometimes"})).status_code == 422
    assert (await post(f"shared/{shared['slug']}", alex, {})).status_code == 422
    assert (await post(personal["slug"], mia, {"mode": "all"})).status_code == 404
    assert (await get(personal["slug"], mia)).status_code == 404


async def test_a_create_checks_every_person_and_their_servers(client) -> None:
    post = lambda p, b: client.post("/v1/workspaces", params=p, json=b, headers=_h())  # noqa: E731
    alex, mia = {"person": "alex"}, {"person": "mia"}
    # A guest and an unknown person never hold a workspace.
    for members in (["gus"], ["nobody"], ["mia", "gus"], ["shared"]):
        resp = await post(alex, {"title": "T", "members": members})
        assert resp.status_code == 422, members
    # `private` is allowed for mia only, so a workspace of both may not use it.
    refused = await post(mia, {"title": "P", "members": ["alex"], "servers": ["private"]})
    assert refused.status_code == 422
    # The detail is a sentence for the screen: who cannot use which server, and why.
    assert refused.json()["detail"] == (
        "Alex cannot use private. A shared workspace can use only the servers that"
        " all its people can use. Clear these servers and try again."
    )
    allowed = await post(mia, {"title": "P", "members": ["alex"], "servers": ["tasks"]})
    assert allowed.status_code == 201 and allowed.json()["servers"] == ["tasks"]


async def test_the_person_id_shared_is_reserved_for_the_namespace(seeded) -> None:
    """``shared`` names the namespace of a shared workspace in a link and in a
    ref, so the create refuses it as an owner and as a member."""
    config = CONFIG.replace(
        "  - id: gus", "  - id: shared\n    name: Shared\n    role: member\n  - id: gus"
    )
    settings = config_module.parse(config, env={}, source="<test>")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app(seeded, settings)), base_url="http://core"
    ) as c:
        for person, body in (
            ("shared", {"title": "Thanksgiving"}),
            ("alex", {"title": "Thanksgiving", "members": ["shared"]}),
        ):
            resp = await c.post(
                "/v1/workspaces", params={"person": person}, json=body, headers=_h()
            )
            assert resp.status_code == 422, person
            assert "reserved" in resp.json()["detail"]


async def test_another_owner_gets_404_on_every_route(client) -> None:
    made = await _create(client)
    item = (
        await client.post(
            "/v1/workspaces/solar-install/items",
            params={"person": "alex"},
            headers=_h(),
            json={"kind": "link", "ref": "https://x", "title": "X"},
        )
    ).json()
    mia = {"person": "mia"}
    slug = made["slug"]
    calls = [
        client.get(f"/v1/workspaces/{slug}", params=mia, headers=_h()),
        client.get(f"/v1/workspaces/{made['id']}", params=mia, headers=_h()),
        client.patch(f"/v1/workspaces/{slug}", params=mia, headers=_h(), json={"goal": "x"}),
        client.get(f"/v1/workspaces/{slug}/items", params=mia, headers=_h()),
        client.post(
            f"/v1/workspaces/{slug}/items",
            params=mia,
            headers=_h(),
            json={"kind": "link", "ref": "r"},
        ),
        client.patch(
            f"/v1/workspaces/{slug}/items/{item['id']}",
            params=mia,
            headers=_h(),
            json={"pinned": True},
        ),
        client.delete(f"/v1/workspaces/{slug}/items/{item['id']}", params=mia, headers=_h()),
        client.get(f"/v1/workspaces/{slug}/block", params=mia, headers=_h()),
        client.post(f"/v1/workspaces/{slug}/read", params=mia, headers=_h(), json={"turn_id": 1}),
        client.get(f"/v1/workspaces/{slug}/notify", params=mia, headers=_h()),
        client.post(
            f"/v1/workspaces/{slug}/notify", params=mia, headers=_h(), json={"mode": "off"}
        ),
    ]
    for call in calls:
        assert (await call).status_code == 404
    mine = (await client.get("/v1/workspaces", params=mia, headers=_h())).json()
    assert mine["workspaces"] == []
    untouched = await client.get(f"/v1/workspaces/{slug}", params={"person": "alex"}, headers=_h())
    assert untouched.json()["goal"] == ""


async def test_validation_of_servers_model_and_bodies(client) -> None:
    mia = {"person": "mia"}
    alex = {"person": "alex"}
    post = lambda p, b: client.post("/v1/workspaces", params=p, json=b, headers=_h())  # noqa: E731
    # `private` is allowed for mia only.
    alone = await post(alex, {"title": "T", "servers": ["private"]})
    assert alone.status_code == 422
    assert alone.json()["detail"] == (
        "This workspace cannot use private. Clear these servers and try again."
    )
    assert (await post(mia, {"title": "T", "servers": ["private"]})).status_code == 201
    assert (await post(alex, {"title": "T", "servers": ["nope"]})).status_code == 422
    assert (await post(alex, {"title": "T", "model": "model-z"})).status_code == 422
    assert (await post(alex, {"title": ""})).status_code == 422
    assert (await post(alex, {"title": "T", "notify": "always"})).status_code == 422
    assert (await post(alex, {"title": "T", "agent": "nope"})).status_code == 422
    assert (await post(alex, {"title": "T", "extra": 1})).status_code == 422
    made = await _create(client)
    patch = lambda b: client.patch(  # noqa: E731
        f"/v1/workspaces/{made['slug']}", params=alex, json=b, headers=_h()
    )
    assert (await patch({"servers": ["nope"]})).status_code == 422
    assert (await patch({"model": "model-z"})).status_code == 422
    assert (await patch({"status": "gone"})).status_code == 422
    assert (await patch({"agent": "nope"})).status_code == 422


async def test_the_routes_take_and_give_back_the_agent(client, tmp_path) -> None:
    """``agent`` on the create, the read, and the patch. The default is none,
    which writes as Joshua writes everywhere else. Only an agent of the library,
    and only one of kind ``workspace``, is accepted."""
    _write_agent(tmp_path, "ste", kind="workspace")
    _write_agent(tmp_path, "coach", kind="workspace")
    _write_agent(tmp_path, "chat", kind="chat")

    plain = await _create(client, title="Plain")
    assert plain["agent"] == ""
    made = await _create(client, title="Docs", agent="ste")
    assert made["agent"] == "ste"

    got = await client.get(f"/v1/workspaces/{made['id']}", params={"person": "alex"}, headers=_h())
    assert got.json()["agent"] == "ste"
    patched = await client.patch(
        f"/v1/workspaces/{made['id']}",
        params={"person": "alex"},
        headers=_h(),
        json={"agent": "coach"},
    )
    assert patched.status_code == 200 and patched.json()["agent"] == "coach"
    # The chat agent is the base of every chat, and no workspace picks it.
    assert (
        await client.patch(
            f"/v1/workspaces/{made['id']}",
            params={"person": "alex"},
            headers=_h(),
            json={"agent": "chat"},
        )
    ).status_code == 422
    # Nothing is also an answer: the picker clears the agent.
    cleared = await client.patch(
        f"/v1/workspaces/{made['id']}", params={"person": "alex"}, headers=_h(), json={"agent": ""}
    )
    assert cleared.status_code == 200 and cleared.json()["agent"] == ""


async def test_any_model_is_accepted_when_the_list_is_empty(seeded) -> None:
    text = CONFIG.split("workspaces:")[0]
    settings = config_module.parse(text, env={}, source="<test>")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app(seeded, settings)), base_url="http://core"
    ) as c:
        resp = await c.post(
            "/v1/workspaces",
            params={"person": "alex"},
            headers=_h(),
            json={"title": "T", "model": "anything-at-all"},
        )
    assert resp.status_code == 201 and resp.json()["model"] == "anything-at-all"


async def test_item_routes(client) -> None:
    await _create(client)
    base, params = "/v1/workspaces/solar-install/items", {"person": "alex"}
    added = await client.post(
        base,
        params=params,
        headers=_h(),
        json={"kind": "document", "ref": "quote", "title": "Quote", "url": "https://v/quote"},
    )
    item = added.json()
    assert added.status_code == 200 and item["added_by"] == "person" and item["seen"] is True
    # The same kind and ref updates the row.
    again = await client.post(
        base, params=params, headers=_h(), json={"kind": "document", "ref": "quote", "title": "New"}
    )
    assert again.json()["id"] == item["id"] and again.json()["title"] == "New"
    assert (
        await client.post(base, params=params, headers=_h(), json={"kind": "photo", "ref": "r"})
    ).status_code == 422
    for bad in ("javascript:alert(1)", "data:text/html,x", "//evil.example/x"):
        refused = await client.post(
            base,
            params=params,
            headers=_h(),
            json={"kind": "link", "ref": "r", "title": "t", "url": bad},
        )
        assert refused.status_code == 422, bad
    relative = await client.post(
        base,
        params=params,
        headers=_h(),
        json={"kind": "link", "ref": "rel", "title": "t", "url": "/assignments/3"},
    )
    assert relative.status_code == 200 and relative.json()["url"] == "/assignments/3"

    pinned = await client.patch(
        f"{base}/{item['id']}", params=params, headers=_h(), json={"pinned": True}
    )
    assert pinned.json()["pinned"] is True
    assert (
        await client.patch(f"{base}/nope", params=params, headers=_h(), json={"pinned": True})
    ).status_code == 404
    listing = (await client.get(base, params=params, headers=_h())).json()["items"]
    assert [i["ref"] for i in listing if i["role"] is None] == ["quote", "rel"]
    assert (
        await client.delete(f"{base}/{item['id']}", params=params, headers=_h())
    ).status_code == 204
    assert (
        await client.delete(f"{base}/{item['id']}", params=params, headers=_h())
    ).status_code == 404


async def test_the_of_item_route_names_the_workspace_of_one_item(client) -> None:
    made = await _create(client)
    params = {"person": "alex"}
    await client.post(
        "/v1/workspaces/solar-install/items",
        params=params,
        headers=_h(),
        json={"kind": "document", "ref": "documents/alex/quote.md", "title": "Quote"},
    )
    found = await client.get(
        "/v1/workspaces/of-item",
        params={**params, "ref": "documents/alex/quote.md"},
        headers=_h(),
    )
    assert found.status_code == 200 and found.json()["workspace"]["id"] == made["id"]
    # An item of no workspace, and an item of another person's workspace, give
    # no workspace, so the event goes to the normal chat.
    for person, ref in (("alex", "documents/alex/other.md"), ("mia", "documents/alex/quote.md")):
        empty = await client.get(
            "/v1/workspaces/of-item", params={"person": person, "ref": ref}, headers=_h()
        )
        assert empty.status_code == 200 and empty.json()["workspace"] is None
    no_ref = await client.get("/v1/workspaces/of-item", params=params, headers=_h())
    assert no_ref.status_code == 400
    assert (await client.get("/v1/workspaces/of-item", headers=_h())).status_code == 400


async def test_a_create_writes_the_notes_document_and_pins_it_first(client, seeded) -> None:
    made = await _create(client)
    workspace = await seeded.get_workspace(made["id"])
    assert made["notes"] == "" and made["notes_url"] == notes_url(workspace)

    items = await seeded.list_workspace_items(made["id"])
    first = items[0]
    assert (first.kind, first.role, first.pinned) == ("document", "notes", True)
    assert first.ref == notes_path(workspace) and first.url == notes_url(workspace)

    # The person writes every section of the notes, the rules among them.
    patched = await client.patch(
        f"/v1/workspaces/{made['slug']}",
        params={"person": "alex"},
        headers=_h(),
        json={"notes": "## Rules\n\n- no calls before nine"},
    )
    assert patched.status_code == 200
    assert "- no calls before nine" in patched.json()["notes"]
    assert read_notes(workspace) == "## Rules\n\n- no calls before nine"
    # The write goes to the document and leaves no second item behind.
    assert len(await seeded.list_workspace_items(made["id"])) == 1


async def test_the_block_route_gives_the_block_text_and_marks_nothing(client, seeded) -> None:
    made = await _create(client, goal="Go solar")
    workspace = await seeded.get_workspace(made["id"])
    write_notes(workspace, "Stay under budget")
    await seeded.add_workspace_item(made["id"], "plan", "p1", "Roof plan", seen=False)

    resp = await client.get(
        "/v1/workspaces/solar-install/block", params={"person": "alex"}, headers=_h()
    )
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/plain")
    text = resp.text
    assert text.startswith("[Workspace: Solar install (solar-install)]")
    assert "Goal: Go solar" in text and "Stay under budget" in text
    assert "- plan: Roof plan (p1)" in text and "New since your last turn" in text
    assert len(await seeded.list_workspace_items(made["id"], unseen_only=True)) == 1


async def test_the_block_provider_against_the_real_store(seeded) -> None:
    ws = await seeded.create_workspace("alex", "Trip", goal="Plan")
    conv = await seeded.find_conversation(ws.channel_id, "alex")
    await seeded.add_transcript(conv.id, "in", "where do we stay?")
    await seeded.add_transcript(conv.id, "out", "A cabin, maybe.")
    await seeded.add_workspace_item(ws.id, "link", "a", "Cabin", seen=False)
    channel = await seeded.get_channel(ws.channel_id)
    ctx = SimpleNamespace(channel=channel, conversation=conv, fresh_session=True, after_turn=[])

    text = await WorkspaceBlock(seeded)(ctx)

    assert "alex: where do we stay?" in text and "you: A cabin, maybe." in text
    assert "New since your last turn" in text
    for settle in ctx.after_turn:
        await settle()
    assert await seeded.list_workspace_items(ws.id, unseen_only=True) == []


# --- the transcript ----------------------------------------------------------------------


async def test_the_transcript_reads_a_workspace_by_slug_or_id_for_its_owner(client, seeded) -> None:
    made = await _create(client)
    conv = await seeded.find_conversation(f"workspace:{made['id']}", "alex")
    await seeded.add_transcript(conv.id, "in", "hello")
    for ref in (made["slug"], made["id"]):
        resp = await client.get(
            "/v1/transcript",
            params={"channel": f"workspace:{ref}", "person": "alex"},
            headers=_h(CHANNELS),
        )
        body = resp.json()
        assert body["conversation_id"] == conv.id
        assert [m["text"] for m in body["messages"]] == ["hello"]
    for params in (
        {"channel": f"workspace:{made['slug']}", "person": "mia"},
        {"channel": f"workspace:{made['slug']}"},
        {"channel": "workspace:nothing", "person": "alex"},
    ):
        body = (await client.get("/v1/transcript", params=params, headers=_h(CHANNELS))).json()
        assert body == {
            "conversation_id": None,
            "messages": [],
            "next_before": None,
            "pending": None,
            "running": None,
        }


async def test_the_transcript_of_a_shared_workspace_reads_for_every_person(client, seeded) -> None:
    made = await _create(client, title="Thanksgiving", members=["mia"])
    conv = await seeded.find_conversation(made["channel"], None)
    await seeded.add_transcript(conv.id, "in", "who brings the pie?")

    # The shared namespace reads for every person; the one-segment slug is the
    # owner's own.
    for person, ref in (
        ("alex", made["slug"]),
        ("alex", f"shared/{made['slug']}"),
        ("mia", f"shared/{made['slug']}"),
    ):
        body = (
            await client.get(
                "/v1/transcript",
                params={"channel": f"workspace:{ref}", "person": person},
                headers=_h(CHANNELS),
            )
        ).json()
        assert body["conversation_id"] == conv.id, (person, ref)
        assert [m["text"] for m in body["messages"]] == ["who brings the pie?"]


# --- usage by conversation -------------------------------------------------------------------


async def test_usage_group_conversation(client, seeded) -> None:
    made = await _create(client)
    work = await seeded.find_conversation(f"workspace:{made['id']}", "alex")
    await seeded.upsert_channel("telegram:1", "telegram")
    plain = await seeded.get_or_create_conversation("telegram:1", "alex")
    for conversation, counts in ((work, (100, 10)), (work, (50, 5)), (plain, (7, 1))):
        await seeded.add_usage_event(
            UsageEvent(
                kind="chat",
                name="chat",
                usage=Usage(input=counts[0], output=counts[1]),
                conversation_id=conversation.id,
            )
        )
    await seeded.add_usage_event(
        UsageEvent(kind="reflection", name="reflection", usage=Usage(input=999))
    )
    # A conversation of another person is never listed for alex.
    await seeded.upsert_channel("telegram:2", "telegram")
    theirs = await seeded.get_or_create_conversation("telegram:2", "mia")
    await seeded.add_usage_event(
        UsageEvent(kind="chat", name="chat", usage=Usage(input=5), conversation_id=theirs.id)
    )

    resp = await client.get(
        "/v1/usage", params={"group": "conversation", "person": "alex"}, headers=_h()
    )
    body = resp.json()
    rows = {r["conversation_id"]: r for r in body["conversations"]}

    assert resp.status_code == 200 and body["days"] == 30
    assert set(rows) == {work.id, plain.id}  # a row with no conversation is not listed
    assert rows[work.id]["workspace"] == {"slug": "solar-install", "title": "Solar install"}
    assert (rows[work.id]["calls"], rows[work.id]["input"], rows[work.id]["output"]) == (2, 150, 15)
    assert rows[plain.id]["workspace"] is None
    assert body["conversations"][0]["conversation_id"] == work.id  # the larger total first

    default = (await client.get("/v1/usage", headers=_h())).json()
    assert "groups" in default and "conversations" not in default  # unchanged without group
    bad = await client.get("/v1/usage", params={"group": "person"}, headers=_h())
    assert bad.status_code == 422
    # The person is required, and must be a member.
    no_person = await client.get("/v1/usage", params={"group": "conversation"}, headers=_h())
    assert no_person.status_code == 422
    stranger = await client.get(
        "/v1/usage", params={"group": "conversation", "person": "nobody"}, headers=_h()
    )
    assert stranger.status_code == 403


async def test_options_list_the_servers_of_the_person_and_the_models(client, tmp_path) -> None:
    # The agents of the picker: each agent of kind ``workspace`` of the library,
    # by slug. The chat agent is the base of every chat, so it is not one.
    _write_agent(tmp_path, "ste", kind="workspace")
    _write_agent(tmp_path, "coach", kind="workspace")
    _write_agent(tmp_path, "chat", kind="chat")
    resp = await client.get("/v1/workspaces/options", params={"person": "alex"}, headers=_h())
    assert resp.status_code == 200
    body = resp.json()
    # Each model of the instance, with the name a person reads. These two have
    # no name of their own, so each one reads as its id.
    assert body["models"] == [
        {"id": "model-a", "name": "model-a"},
        {"id": "model-b", "name": "model-b"},
    ]
    assert body["agents"] == [
        {"slug": "coach", "name": "coach", "description": "A test agent."},
        {"slug": "ste", "name": "ste", "description": "A test agent."},
    ]
    # A server with no description shows its name. A private server is hidden.
    assert body["servers"] == [
        {"name": "tasks", "description": "Tasks and projects"},
        {"name": "github", "description": "github"},
    ]
    # Everyone on the roster who writes, the caller apart: never a guest. Each
    # one carries the servers they may use, kept to the servers alex sees, so
    # the private server of mia is named nowhere.
    assert body["people"] == [
        {"id": "mia", "name": "Mia", "servers": ["tasks", "github"]},
        {"id": "robin", "name": "Robin", "servers": ["tasks", "github"]},
    ]
    mia = await client.get("/v1/workspaces/options", params={"person": "mia"}, headers=_h())
    assert [s["name"] for s in mia.json()["servers"]] == ["tasks", "github", "private"]
    assert [p["id"] for p in mia.json()["people"]] == ["alex", "robin"]
    assert (
        await client.get("/v1/workspaces/options", params={"person": "alex"})
    ).status_code == 401


async def test_options_name_a_hidden_server_in_no_person(client) -> None:
    # ``private`` is scoped to mia. The options of anyone else name it neither
    # in their own servers nor in an entry of ``people``.
    for person in ("alex", "robin"):
        body = (
            await client.get("/v1/workspaces/options", params={"person": person}, headers=_h())
        ).json()
        assert "private" not in [server["name"] for server in body["servers"]]
        for other in body["people"]:
            assert "private" not in other["servers"]


async def test_a_workspace_titled_options_does_not_take_the_route_name(client) -> None:
    ws = await _create(client, title="Options")
    assert ws["slug"] == "options-1"


async def test_create_workspace_leaves_no_row_when_the_channel_fails(seeded, monkeypatch) -> None:
    async def broken(*a, **k):
        raise RuntimeError("channel write failed")

    monkeypatch.setattr(seeded, "upsert_channel", broken)
    with pytest.raises(RuntimeError):
        await seeded.create_workspace("alex", "Doomed")
    assert await seeded.list_workspaces("alex") == []


async def test_repo_items_are_the_repository_map_of_the_workspace(client) -> None:
    made = await _create(client)
    base, params = "/v1/workspaces/solar-install/items", {"person": "alex"}
    # The address is stored in one spelling, so a URL and the short form are
    # one repository.
    added = await client.post(
        base,
        params=params,
        headers=_h(),
        json={"kind": "repo", "ref": "https://GitHub.com/owner/Core.git", "title": "core"},
    )
    assert added.status_code == 200
    item = added.json()
    assert item["ref"] == "github.com/owner/core" and item["state"] == "live"
    old = await client.post(
        base,
        params=params,
        headers=_h(),
        json={
            "kind": "repo",
            "ref": "github.com/owner/infra",
            "title": "cluster config",
            "state": "retired",
        },
    )
    assert old.json()["state"] == "retired"
    # Only a repo item has a state, and a repo item needs an address.
    for bad in (
        {"kind": "document", "ref": "quote", "state": "live"},
        {"kind": "repo", "ref": "  "},
    ):
        assert (await client.post(base, params=params, headers=_h(), json=bad)).status_code == 422

    # The gateway reads the map by id, with no person.
    path = f"/v1/workspaces/by-id/{made['id']}/repos"
    served = await client.get(path, headers=_h(GATEWAY))
    assert served.status_code == 200
    assert served.json() == {
        "repos": [
            {"address": "github.com/owner/infra", "role": "cluster config", "state": "retired"},
            {"address": "github.com/owner/core", "role": "core", "state": "live"},
        ]
    }

    # A person retires one, and the map says so.
    retired = await client.patch(
        f"{base}/{item['id']}", params=params, headers=_h(), json={"state": "retired"}
    )
    assert retired.json()["state"] == "retired"
    states = {
        r["address"]: r["state"]
        for r in (await client.get(path, headers=_h(GATEWAY))).json()["repos"]
    }
    assert states["github.com/owner/core"] == "retired"

    assert (await client.get(path)).status_code == 401
    assert (await client.get(path, headers=_h(CHANNELS))).status_code == 403
    missing = "/v1/workspaces/by-id/22222222-2222-4222-8222-222222222222/repos"
    assert (await client.get(missing, headers=_h(GATEWAY))).status_code == 404


# --- the gateway records items by id -------------------------------------------------------


async def test_the_gateway_records_an_item_by_id_with_no_person(client, seeded) -> None:
    made = await _create(client)
    path = f"/v1/workspaces/by-id/{made['id']}/items"
    body = {
        "kind": "document",
        "ref": "documents/alex/plan.md",
        "title": "The plan",
        "url": "/documents/alex/plan",
        "added_by": "tool:documents",
    }
    first = await client.post(path, headers=_h(GATEWAY), json=body)
    assert first.status_code == 200
    item = first.json()
    assert item["added_by"] == "tool:documents" and item["seen"] is True

    # The same kind and ref updates the row. An empty title keeps the title.
    again = await client.post(path, headers=_h(GATEWAY), json={**body, "title": ""})
    assert again.json()["id"] == item["id"] and again.json()["title"] == "The plan"
    renamed = await client.post(path, headers=_h(GATEWAY), json={**body, "title": "New name"})
    assert renamed.json()["title"] == "New name"
    # This document and the notes document the create pinned.
    assert len(await seeded.list_workspace_items(made["id"])) == 2

    # A new item with no title shows its ref.
    bare = await client.post(
        path,
        headers=_h(GATEWAY),
        json={"kind": "wiki", "ref": "notes/solar.md", "title": "", "added_by": "tool:joshua"},
    )
    assert bare.json()["title"] == "notes/solar.md"


async def test_the_by_id_route_checks_the_caller_the_workspace_and_the_body(client) -> None:
    made = await _create(client)
    path = f"/v1/workspaces/by-id/{made['id']}/items"
    good = {"kind": "link", "ref": "r", "title": "t", "added_by": "tool:x"}
    assert (await client.post(path, json=good)).status_code == 401
    assert (await client.post(path, headers=_h(CHANNELS), json=good)).status_code == 403
    missing = "/v1/workspaces/by-id/22222222-2222-4222-8222-222222222222/items"
    assert (await client.post(missing, headers=_h(GATEWAY), json=good)).status_code == 404
    assert (
        await client.post("/v1/workspaces/by-id/nope/items", headers=_h(GATEWAY), json=good)
    ).status_code == 404
    for bad in (
        {**good, "added_by": "person"},
        {k: v for k, v in good.items() if k != "added_by"},
        {**good, "kind": "photo"},
        {**good, "url": "javascript:alert(1)"},
    ):
        assert (await client.post(path, headers=_h(GATEWAY), json=bad)).status_code == 422, bad


# --- the running charm of a long job ------------------------------------------------------


async def test_a_job_lights_the_charm_until_it_ends_and_two_jobs_are_one(client, seeded) -> None:
    """The start of a long job puts the charm on the workspace and its thread,
    two jobs at once are one charm, and the end of the last one takes it off."""
    made = await _create(client)
    jobs = f"/v1/workspaces/by-id/{made['id']}/jobs"

    started = await client.post(
        jobs,
        headers=_h(GATEWAY),
        json={"kind": "developer", "ref": "task-7", "label": "Waiting on the developer run"},
    )
    assert started.status_code == 200
    assert started.json()["running"]["label"] == "Waiting on the developer run"

    # The list, the read of one workspace, and the thread all carry the charm.
    listed = (
        await client.get("/v1/workspaces", params={"person": "alex"}, headers=_h(VIEWER))
    ).json()
    assert listed["workspaces"][0]["running"]["label"] == workspace_jobs.RUNNING_LABEL
    read = await client.get(
        f"/v1/workspaces/{made['slug']}", params={"person": "alex"}, headers=_h(VIEWER)
    )
    assert read.json()["running"]["label"] == "Waiting on the developer run"
    thread = await client.get(
        "/v1/transcript",
        params={"channel": f"workspace:{made['id']}", "person": "alex"},
        headers=_h(CHANNELS),
    )
    assert thread.json()["running"]["label"] == "Waiting on the developer run"

    # A second job of another kind joins it, and the charm stays the one of the
    # oldest job: two jobs at once are one charm.
    await client.post(jobs, headers=_h(GATEWAY), json={"kind": "assignment", "ref": "a-3"})
    ended = await client.post(
        jobs + "/end", headers=_h(GATEWAY), json={"kind": "developer", "ref": "task-7"}
    )
    assert ended.json()["ended"] == 1
    assert ended.json()["running"]["label"] == workspace_jobs.RUNNING_LABEL

    # The failed end of the last job takes the charm off and leaves a line in
    # the thread that says what failed.
    last = await client.post(
        jobs + "/end",
        headers=_h(GATEWAY),
        json={"kind": "assignment", "ref": "a-3", "outcome": "failed", "detail": "the build broke"},
    )
    assert last.json() == {"ended": 1, "running": None}
    conv = await seeded.find_conversation(f"workspace:{made['id']}", "alex")
    rows, _ = await seeded.transcript_page(conv.id, 10, None)
    assert [row["content"] for row in rows] == [
        workspace_jobs.FAILED_LINE.format(detail="the build broke")
    ]
    assert (
        await client.get(
            "/v1/transcript",
            params={"channel": f"workspace:{made['id']}", "person": "alex"},
            headers=_h(CHANNELS),
        )
    ).json()["running"] is None


async def test_the_ref_names_the_row_and_the_sweep_ends_a_job_whose_end_was_lost(seeded) -> None:
    """In the store, the ref is the key of the pair: one ref is one row, and an
    end that names it finds it whatever kind the start wrote. A row whose end
    never arrived is closed on its age by the sweep, and a job that started a
    moment ago keeps its charm."""
    ws = await seeded.create_workspace("alex", "Solar", goal="Install")
    first = await seeded.start_workspace_job(ws.id, "agent", ref="task-7", label="The run")
    again = await seeded.start_workspace_job(ws.id, "developer", ref="task-7")
    assert again.id == first.id
    ended = await seeded.end_workspace_jobs(ws.id, kind="developer", ref="task-7")
    assert [job.id for job in ended] == [first.id]
    assert await seeded.running_workspace_jobs(ws.id) == []

    stale = await seeded.start_workspace_job(ws.id, "developer", ref="task-8")
    fresh = await seeded.start_workspace_job(ws.id, "developer", ref="task-9")
    async with seeded._db.pool.connection() as conn:
        await conn.execute(
            "UPDATE workspace_jobs SET started_at = now() - interval '2 days' WHERE id = %s",
            (stale.id,),
        )
    swept = await workspace_jobs.sweep(seeded)
    assert [(job.id, job.outcome) for job in swept] == [(stale.id, workspace_jobs.DONE)]
    assert [job.id for job in await seeded.running_workspace_jobs(ws.id)] == [fresh.id]


async def test_the_job_routes_check_the_caller_the_workspace_and_the_body(client) -> None:
    made = await _create(client)
    jobs = f"/v1/workspaces/by-id/{made['id']}/jobs"
    good = {"kind": "developer"}
    assert (await client.post(jobs, json=good)).status_code == 401
    assert (await client.post(jobs, headers=_h(CHANNELS), json=good)).status_code == 403
    missing = "/v1/workspaces/by-id/22222222-2222-4222-8222-222222222222/jobs"
    assert (await client.post(missing, headers=_h(GATEWAY), json=good)).status_code == 404
    for bad in ({"kind": "Developer run"}, {}, {**good, "nope": 1}):
        assert (await client.post(jobs, headers=_h(GATEWAY), json=bad)).status_code == 422, bad
    for bad in ({"outcome": "broke"}, {"kind": "x" * 40}):
        assert (
            await client.post(jobs + "/end", headers=_h(GATEWAY), json=bad)
        ).status_code == 422, bad
    # An end with neither a kind nor a ref is the end of every job of it.
    assert (await client.post(jobs + "/end", headers=_h(GATEWAY), json={})).json()["ended"] == 0


# --- normal chat and workspaces -----------------------------------------------------------


async def test_chat_rows_are_unseen_until_marked_and_the_block_shows_them_once(seeded) -> None:
    ws = await seeded.create_workspace("alex", "Trip", goal="Plan")
    conv = await seeded.find_conversation(ws.channel_id, "alex")
    row = await seeded.add_chat_row(conv.id, "book the cabin")
    await seeded.add_transcript(conv.id, "inject", "an event row", meta={"event": True})
    assert [r["content"] for r in await seeded.unseen_chat_rows(conv.id)] == ["book the cabin"]
    channel = await seeded.get_channel(ws.channel_id)
    ctx = SimpleNamespace(channel=channel, conversation=conv, fresh_session=False, after_turn=[])

    text = await WorkspaceBlock(seeded)(ctx)

    assert "From normal chat, since your last turn:" in text and "book the cabin" in text
    assert await seeded.unseen_chat_rows(conv.id) != []  # not before the turn succeeds
    for settle in ctx.after_turn:
        await settle()
    assert await seeded.unseen_chat_rows(conv.id) == []
    ctx.after_turn.clear()
    assert "book the cabin" not in await WorkspaceBlock(seeded)(ctx)
    tail = await seeded.transcript_tail(conv.id, 5)
    assert tail[0]["meta"] == {"source": "normal_chat", "seen": True} and row > 0
    assert tail[0]["direction"] == "inject"


async def test_list_all_workspaces_filters_by_status(seeded) -> None:
    a = await seeded.create_workspace("alex", "Alpha")
    await seeded.create_workspace("mia", "Beta")
    await seeded.update_workspace(a.id, status="paused")
    assert {w.title for w in await seeded.list_all_workspaces()} == {"Alpha", "Beta"}
    assert [w.title for w in await seeded.list_all_workspaces("active")] == ["Beta"]


async def test_the_workspaces_source_is_indexed_for_each_person_and_hidden_from_recall(
    seeded, monkeypatch
) -> None:
    from joshua_core.memory import embed as embed_module
    from joshua_core.memory.indexer import Indexer
    from joshua_core.memory.search import search
    from joshua_core.memory.sources.workspaces import WorkspacesSource
    from joshua_core.memory.store import MemoryStore

    vec = [1.0] + [0.0] * 383
    monkeypatch.setattr(embed_module, "embed", lambda text, model="": list(vec))
    ws = await seeded.create_workspace("alex", "Solar install", goal="Go solar")
    await seeded.add_workspace_item(ws.id, "document", "quote", "Roof quote")
    store = MemoryStore(seeded._db.pool)
    indexer = Indexer(
        store, {"workspaces": WorkspacesSource(seeded)}, embed_model="m", chunk_chars=1600
    )

    await indexer.reindex()

    hint = await search(store, "alex", vec, k=3, min_sim=0.5, kinds=("workspace",))
    assert [c.path for c in hint] == [f"workspaces/{ws.id}/alex"]
    assert "Go solar" in hint[0].text and "Roof quote" in hint[0].text
    assert await search(store, "mia", vec, k=3, min_sim=0.5, kinds=("workspace",)) == []
    assert await search(store, "alex", vec, k=3, min_sim=0.5) == []

    # A shared workspace holds one record for each of its people.
    shared = await seeded.create_workspace("alex", "Thanksgiving", members=["mia"])
    await indexer.reindex()
    for person in ("alex", "mia"):
        found = await search(store, person, vec, k=3, min_sim=0.5, kinds=("workspace",))
        assert f"workspaces/{shared.id}/{person}" in [c.path for c in found]

    await seeded.update_workspace(ws.id, status="archived")
    await seeded.update_workspace(shared.id, status="archived")
    await indexer.reindex()
    assert await search(store, "alex", vec, k=3, min_sim=0.5, kinds=("workspace",)) == []
    assert await search(store, "mia", vec, k=3, min_sim=0.5, kinds=("workspace",)) == []


async def test_a_file_item_added_twice_is_one_item_and_keeps_its_title(seeded) -> None:
    ws = await seeded.create_workspace("alex", "Trip")
    path = "wiki/attachments/2026/11/garden-1.jpg"
    url = "/api/v1/files/wiki/attachments/2026/11/garden-1.jpg"
    first = await seeded.add_workspace_item(
        ws.id, "file", path, "a garden bed", url=url, added_by="person", rename=False
    )
    # The agent adds the same file with no title of its own: nothing changes.
    again = await seeded.add_workspace_item(
        ws.id, "file", path, path, added_by="tool:files", rename=False
    )
    assert again.id == first.id
    items = await seeded.list_workspace_items(ws.id)
    assert [(i.title, i.url) for i in items] == [("a garden bed", url)]


# --- two people in one shared thread ---------------------------------------


class _Deliveries:
    """A deliverer that records. A workspace reply reaches no channel."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def deliver(self, target: str, text: str, attachments: Any = ()) -> bool:
        self.sent.append((target, text))
        return True


class _HeldOpenManager:
    """The real manager, with each turn held open until the test lets it end.

    A turn writes its rows, then waits, so the second person writes while the
    turn of the first one still runs.
    """

    def __init__(self, inner: ConversationManager) -> None:
        self._inner = inner
        self.workspace_block = None
        self.running = asyncio.Event()
        self.release = asyncio.Event()

    async def run_turn(self, *args: Any, **kwargs: Any) -> Any:
        result = await self._inner.run_turn(*args, **kwargs)
        self.running.set()
        await self.release.wait()
        return result


def _turn_event(ref: str, person: str, text: str) -> dict[str, Any]:
    """One terminal turn of a person on a workspace thread."""
    return {
        "channel": f"workspace:{ref}",
        "chat": {"kind": "dm", "id": person},
        "handle": {"type": "cli", "id": person},
        "text": text,
        "message_id": None,
    }


async def test_two_people_write_one_shared_thread_and_each_holds_their_own(
    seeded, tmp_path
) -> None:
    """A shared workspace end to end: two people, one thread.

    Alex makes it and writes. Mia writes while his turn still runs, so her
    message waits in the hold of the thread under her name, and goes as her own
    turn after his. Every row lands in the one conversation of the channel with
    the name of the person who wrote it, nothing is delivered to a channel, and
    both of them read the whole thread.
    """
    settings = config_module.parse(CONFIG, env={}, source="<test>")
    manager = _HeldOpenManager(
        ConversationManager(
            repo=seeded,
            settings=settings,
            composer=FakeComposer(),
            derive_profile=fake_derive_profile,
            agent_backend="stub",
            data_dir=tmp_path,
        )
    )
    delivered = _Deliveries()
    turns = TurnService(repo=seeded, settings=settings, manager=manager, deliverer=delivered)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app(seeded, settings, turns)), base_url="http://core"
    ) as c:
        made = await _create(c, title="Thanksgiving", members=["mia"])
        channel, hold = made["channel"], {"channel": made["channel"], "person": "mia"}

        first = await c.post(
            "/v1/turns",
            json=_turn_event(made["slug"], "alex", "who brings the pie?"),
            headers=_h(CHANNELS),
        )
        assert first.status_code == 202
        await asyncio.wait_for(manager.running.wait(), 10)

        # Mia writes while his turn runs. The hold is of the thread and of her:
        # Alex, on the same channel, holds nothing.
        added = await c.post("/v1/holds", json={**hold, "text": "I will"}, headers=_h(CHANNELS))
        assert added.status_code == 200
        his = await c.get(
            "/v1/holds", params={"channel": channel, "person": "alex"}, headers=_h(CHANNELS)
        )
        assert his.json()["held"] == []
        manager.release.set()
        await turns.drain()

        taken = await c.post("/v1/holds/take", json=hold, headers=_h(CHANNELS))
        assert taken.json()["text"] == "I will"
        second = await c.post(
            "/v1/turns",
            json=_turn_event(f"shared/{made['slug']}", "mia", taken.json()["text"]),
            headers=_h(CHANNELS),
        )
        assert second.status_code == 202
        await turns.drain()

        # One thread for everyone: the conversation of the channel belongs to
        # nobody, and neither person has one of their own.
        conversation = await seeded.find_conversation(channel, None)
        assert conversation is not None and conversation.person_id is None
        for person in ("alex", "mia"):
            assert await seeded.find_conversation(channel, person) is None

        # Both of them read that thread, and each row names who wrote it.
        for person in ("alex", "mia"):
            body = (
                await c.get(
                    "/v1/transcript",
                    params={"channel": f"workspace:shared/{made['slug']}", "person": person},
                    headers=_h(CHANNELS),
                )
            ).json()
            rows = [(m["direction"], m["text"], m["meta"].get("speaker")) for m in body["messages"]]
            assert body["conversation_id"] == conversation.id, person
            assert [r[0] for r in rows] == ["in", "out", "in", "out"], person
            assert rows[0] == ("in", "who brings the pie?", "Alex"), person
            assert rows[2] == ("in", "I will", "Mia"), person
            # A reply of Joshua's names nobody.
            assert [r[2] for r in rows[1::2]] == [None, None], person

    assert delivered.sent == []  # a workspace reply reaches no channel
