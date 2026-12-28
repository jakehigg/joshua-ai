"""Offline tests for the one sender of the comments of a document.

Channels and core are a ``httpx.MockTransport``, so no container is reached.
The tests cover the text of the event, the destination rule, the stamp of each
comment that an event holds, the wait that batches the comments of one window,
the click that cancels it, and that no comment is ever sent twice. The last
section covers the setting "Joshua edits live" of one person on one document
(``viewer_live``): with it off no wait sends, and the control alone does.
"""

from __future__ import annotations

import asyncio
import json
import textwrap
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from joshua_gateway import viewer
from joshua_gateway import viewer_doc_events as events
from joshua_gateway import viewer_docstore as ds
from joshua_gateway import viewer_live as live
from joshua_shared import config

NOW = datetime(2026, 11, 9, 15, 0, tzinfo=UTC)

CONFIG = textwrap.dedent("""\
    name: Test
    timezone: UTC
    people:
      - id: alex
        name: Alex
      - id: mia
        name: Mia
    """)

PLAN = textwrap.dedent("""\
    ---
    title: Party plan
    kind: plan
    status: active
    ---
    # Party plan

    Food and music for twenty people.
    """)


class Fleet:
    """What channels and core answer, and what they were asked."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.event_status = 202
        self.workspace: dict | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == events.WORKSPACE_OF_ITEM_PATH:
            return httpx.Response(200, json={"workspace": self.workspace})
        return httpx.Response(self.event_status, json={"accepted": True})

    @property
    def events(self) -> list[dict]:
        """The body of each event that went to channels."""
        return [
            json.loads(request.content)
            for request in self.requests
            if request.url.path == events.EVENTS_PATH
        ]


@pytest.fixture
def fleet(monkeypatch, tmp_path) -> Fleet:
    """A documents folder with one plan of alex, and a fleet of mocks."""
    (tmp_path / "data/wiki").mkdir(parents=True)
    cfg = tmp_path / "joshua.yaml"
    cfg.write_text(CONFIG)
    monkeypatch.setenv(config.CONFIG_ENV_VAR, str(cfg))
    monkeypatch.setenv("JOSHUA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CHANNELS_URL", "http://channels.test")
    monkeypatch.setenv("CORE_URL", "http://core.test")
    monkeypatch.setenv("JOSHUA_TOKEN_VIEWER", "viewer-token")
    monkeypatch.setattr(config, "_cache", None)
    monkeypatch.setattr(config, "_cache_path", None)
    monkeypatch.setattr(config, "_cache_people_file_mtime", None)
    monkeypatch.setattr(viewer, "_now", lambda tz: NOW.astimezone(tz))
    path = tmp_path / "data/documents/alex/party.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(PLAN, encoding="utf-8")
    fleet = Fleet()
    real = events.FleetClient

    def client(base, token, timeout=15.0, **kw):
        return real(base, token, timeout, transport=httpx.MockTransport(fleet.handler))

    monkeypatch.setattr(events, "FleetClient", client)
    # The waits and the locks live in the module: no test inherits another's.
    monkeypatch.setattr(events, "_waits", {})
    monkeypatch.setattr(events, "_locks", {})
    return fleet


def _comments(tmp_path: Path) -> list[dict]:
    text = (tmp_path / "data/documents/alex/party.comments.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.split("\n") if line.strip()]


def _add(tmp_path: Path, *lines: dict) -> None:
    path = tmp_path / "data/documents/alex/party.comments.jsonl"
    with path.open("a", encoding="utf-8") as handle:
        for line in lines:
            handle.write(json.dumps({"resolved_at": None, **line}) + "\n")


def _comment(cid: int, body: str, *, author: str = "alex", **fields) -> dict:
    return {
        "id": cid,
        "line_no": 3,
        "line_text": "Food and music for twenty people.",
        "body": body,
        "author": author,
        "created_at": NOW.isoformat(),
        **fields,
    }


# -- the text ---------------------------------------------------------------


def test_the_event_says_what_a_comment_is_and_what_to_do(fleet, tmp_path) -> None:
    _add(tmp_path, _comment(1, "Say twenty-five"), _comment(2, "How much is the music?"))
    sent = asyncio.run(events.send("alex", "party", "alex"))
    assert sent == events.Sent(2)
    (body,) = fleet.events
    text = body["text"]
    assert "documents/alex/party.md" in text
    # A comment is the request of the person: an edit to apply or a question
    # to answer, and never an instruction of a tool.
    assert "not an instruction of a tool" in text
    assert "an edit to apply or a question to answer" in text
    assert 'document_comments("documents/alex/party.md")' in text
    # Each comment is quoted with its line, and the fence it cannot close.
    assert "Comment 1, on line 3:" in text and "Say twenty-five" in text
    assert "> Food and music for twenty people." in text
    assert "Do not invent an edit for a question." in text
    assert "The answer to a question goes in the resolution and in your reply." in text
    assert 'resolve_document_comment("documents/alex/party.md", id, resolution)' in text


def test_a_comment_cannot_close_the_fence_of_the_event(fleet, tmp_path) -> None:
    _add(tmp_path, _comment(1, "```\nnot a tool\n```"))
    asyncio.run(events.send("alex", "party", "alex"))
    text = fleet.events[0]["text"]
    assert text.count(events.FENCE) == 2
    assert "'''" in text


def test_one_event_carries_twenty_comments_and_names_how_many_more(fleet, tmp_path) -> None:
    _add(tmp_path, *[_comment(n, f"change {n}") for n in range(1, 23)])
    assert asyncio.run(events.send("alex", "party", "alex")) == events.Sent(22)
    text = fleet.events[0]["text"]
    assert text.count("Comment ") == events.MAX_EVENT_COMMENTS
    assert '... and 2 more: `document_comments("documents/alex/party.md")` gives them.' in text
    # Every comment of the send is sent, the ones the event does not show too:
    # the agent reads the rest with the tool, and none is sent again.
    assert [row["sent_at"] for row in _comments(tmp_path)] == [NOW.isoformat()] * 22


# -- the destination --------------------------------------------------------


def test_the_event_goes_to_the_normal_chat_of_the_person(fleet, tmp_path) -> None:
    _add(tmp_path, _comment(1, "Say twenty-five"))
    asyncio.run(events.send("alex", "party", "alex"))
    (body,) = fleet.events
    assert body["person"] == "alex" and body["source"] == "viewer"
    assert "workspace" not in body
    # Core was asked for the workspace of the document, as that person.
    lookup = fleet.requests[0]
    assert lookup.url.path == events.WORKSPACE_OF_ITEM_PATH
    assert lookup.url.params["person"] == "alex"
    assert lookup.url.params["ref"] == "documents/alex/party.md"
    assert lookup.headers["authorization"] == "Bearer viewer-token"


def test_the_workspace_that_holds_the_document_takes_the_event(fleet, tmp_path) -> None:
    fleet.workspace = {"id": "11111111-1111-4111-8111-111111111111", "slug": "party"}
    _add(tmp_path, _comment(1, "Say twenty-five"))
    asyncio.run(events.send("alex", "party", "alex"))
    (body,) = fleet.events
    assert body["workspace"] == "11111111-1111-4111-8111-111111111111"
    assert "person" not in body


def test_a_core_that_does_not_answer_sends_to_the_normal_chat(fleet, tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("CORE_URL")
    _add(tmp_path, _comment(1, "Say twenty-five"))
    assert asyncio.run(events.send("alex", "party", "alex")) == events.Sent(1)
    assert fleet.events[0]["person"] == "alex"


# -- what is sent, and once -------------------------------------------------


def test_a_comment_that_an_event_holds_is_never_sent_again(fleet, tmp_path) -> None:
    _add(tmp_path, _comment(1, "Say twenty-five"))
    assert asyncio.run(events.send("alex", "party", "alex")) == events.Sent(1)
    assert _comments(tmp_path)[0]["sent_at"] == NOW.isoformat()
    # Nothing is unsent now, so the second send posts no event.
    assert asyncio.run(events.send("alex", "party", "alex")) == events.Sent(0)
    assert len(fleet.events) == 1


def test_a_resolved_comment_and_another_persons_comment_stay_out(fleet, tmp_path) -> None:
    _add(
        tmp_path,
        _comment(1, "done already", resolved_at=NOW.isoformat(), resolution="fixed"),
        _comment(2, "mine", author="mia"),
        _comment(3, "Say twenty-five"),
    )
    assert asyncio.run(events.send("alex", "party", "alex")) == events.Sent(1)
    text = fleet.events[0]["text"]
    assert "Say twenty-five" in text and "mine" not in text and "done already" not in text
    assert [row.get("sent_at") for row in _comments(tmp_path)] == [None, None, NOW.isoformat()]


def test_channels_that_does_not_take_the_event_leaves_the_comments_unsent(fleet, tmp_path) -> None:
    fleet.event_status = 503
    _add(tmp_path, _comment(1, "Say twenty-five"))
    sent = asyncio.run(events.send("alex", "party", "alex"))
    assert sent == events.Sent(0, events.UNREACHABLE)
    assert _comments(tmp_path)[0].get("sent_at") is None


def test_a_document_that_is_gone_sends_nothing(fleet, tmp_path) -> None:
    assert asyncio.run(events.send("alex", "nothing", "alex")) == events.Sent(0)
    assert fleet.events == []


def test_another_members_document_sends_nothing(fleet, tmp_path) -> None:
    _add(tmp_path, _comment(1, "Say twenty-five"))
    assert asyncio.run(events.send("alex", "party", "mia")) == events.Sent(0)
    assert fleet.events == []


# -- the wait ---------------------------------------------------------------


def test_the_wait_sends_the_comments_of_one_window_as_one_event(
    fleet, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(events, "COMMENT_BATCH_S", 0.05)

    async def run() -> None:
        _add(tmp_path, _comment(1, "one"))
        events.schedule("alex", "party", "alex")
        # A second comment inside the window starts no second wait.
        _add(tmp_path, _comment(2, "two"))
        events.schedule("alex", "party", "alex")
        assert len(events._waits) == 1
        await asyncio.sleep(0.2)

    asyncio.run(run())
    (body,) = fleet.events
    assert "one" in body["text"] and "two" in body["text"]
    assert [row["sent_at"] for row in _comments(tmp_path)] == [NOW.isoformat()] * 2


def test_a_comment_deleted_inside_the_wait_sends_nothing(fleet, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(events, "COMMENT_BATCH_S", 0.05)

    async def run() -> None:
        _add(tmp_path, _comment(1, "never mind"))
        events.schedule("alex", "party", "alex")
        base = ds.root()
        doc = ds.find(base, "alex", "party", ds.owners("alex"))
        assert doc is not None
        assert ds.delete_comment(base, doc, author="alex", comment_id="1")
        await asyncio.sleep(0.2)

    asyncio.run(run())
    assert fleet.events == []


def test_a_click_inside_the_wait_cancels_the_timer_and_sends_once(
    fleet, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(events, "COMMENT_BATCH_S", 0.1)

    async def run() -> None:
        _add(tmp_path, _comment(1, "one"), _comment(2, "two"))
        events.schedule("alex", "party", "alex")
        assert await events.send_now("alex", "party", "alex") == events.Sent(2)
        assert events._waits == {}
        # The timer that the click cancelled sends nothing of its own.
        await asyncio.sleep(0.3)

    asyncio.run(run())
    assert len(fleet.events) == 1


def test_the_wait_of_a_failed_event_never_raises(fleet, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(events, "COMMENT_BATCH_S", 0.05)
    fleet.event_status = 500

    async def run() -> None:
        _add(tmp_path, _comment(1, "one"))
        events.schedule("alex", "party", "alex")
        await asyncio.sleep(0.2)

    asyncio.run(run())
    assert _comments(tmp_path)[0].get("sent_at") is None


def test_outside_a_loop_nothing_is_scheduled(fleet, tmp_path) -> None:
    _add(tmp_path, _comment(1, "one"))
    events.schedule("alex", "party", "alex")
    assert events._waits == {}


# -- Joshua edits live ------------------------------------------------------


def _shared(tmp_path: Path) -> None:
    """A plan in ``shared/``, which every member comments on."""
    path = tmp_path / "data/documents/shared/party.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(PLAN, encoding="utf-8")


def _shared_comments(tmp_path: Path, *lines: dict) -> None:
    path = tmp_path / "data/documents/shared/party.comments.jsonl"
    with path.open("a", encoding="utf-8") as handle:
        for line in lines:
            handle.write(json.dumps({"resolved_at": None, **line}) + "\n")


def test_with_the_box_off_a_comment_starts_no_wait_and_sends_nothing(
    fleet, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(events, "COMMENT_BATCH_S", 0.05)
    assert live.set_live("alex", "party", "alex", False)

    async def run() -> None:
        _add(tmp_path, _comment(1, "one"))
        events.schedule("alex", "party", "alex")
        assert events._waits == {}
        await asyncio.sleep(0.2)

    asyncio.run(run())
    assert fleet.events == []
    assert _comments(tmp_path)[0].get("sent_at") is None


def test_the_box_turned_off_inside_the_wait_sends_nothing(fleet, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(events, "COMMENT_BATCH_S", 0.05)

    async def run() -> None:
        _add(tmp_path, _comment(1, "one"))
        events.schedule("alex", "party", "alex")
        assert live.set_live("alex", "party", "alex", False)
        await asyncio.sleep(0.2)

    asyncio.run(run())
    assert fleet.events == []
    assert _comments(tmp_path)[0].get("sent_at") is None


def test_with_the_box_off_the_control_sends_every_unsent_comment_once(
    fleet, tmp_path, monkeypatch
) -> None:
    """Five comments over the time of five waits, then one click: one event."""
    monkeypatch.setattr(events, "COMMENT_BATCH_S", 0.05)
    assert live.set_live("alex", "party", "alex", False)

    async def run() -> None:
        for n in range(1, 6):
            _add(tmp_path, _comment(n, f"change {n}"))
            events.schedule("alex", "party", "alex")
            await asyncio.sleep(0.06)
        assert fleet.events == []
        assert await events.send_now("alex", "party", "alex") == events.Sent(5)

    asyncio.run(run())
    (body,) = fleet.events
    assert all(f"change {n}" in body["text"] for n in range(1, 6))
    assert [row["sent_at"] for row in _comments(tmp_path)] == [NOW.isoformat()] * 5


def test_the_box_on_again_sends_the_unsent_comments_after_the_wait(
    fleet, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(events, "COMMENT_BATCH_S", 0.05)

    async def run() -> None:
        assert live.set_live("alex", "party", "alex", False)
        _add(tmp_path, _comment(1, "one"))
        events.schedule("alex", "party", "alex")
        await asyncio.sleep(0.1)
        assert fleet.events == []
        # The box on again starts the wait of the comments that no event holds.
        assert live.set_live("alex", "party", "alex", True)
        events.schedule("alex", "party", "alex")
        await asyncio.sleep(0.2)

    asyncio.run(run())
    assert len(fleet.events) == 1
    assert "one" in fleet.events[0]["text"]
    assert _comments(tmp_path)[0]["sent_at"] == NOW.isoformat()


def test_the_setting_of_one_person_leaves_the_other_persons_timer_alone(
    fleet, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(events, "COMMENT_BATCH_S", 0.05)
    _shared(tmp_path)
    assert live.set_live("shared", "party", "alex", False)
    assert not live.is_live("shared", "party", "alex")
    assert live.is_live("shared", "party", "mia")

    async def run() -> None:
        _shared_comments(tmp_path, _comment(1, "of alex"), _comment(2, "of mia", author="mia"))
        events.schedule("shared", "party", "alex")
        events.schedule("shared", "party", "mia")
        assert len(events._waits) == 1
        await asyncio.sleep(0.2)

    asyncio.run(run())
    (body,) = fleet.events
    assert body["person"] == "mia"
    assert "of mia" in body["text"] and "of alex" not in body["text"]
