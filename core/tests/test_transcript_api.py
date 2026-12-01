"""Offline tests for ``GET /v1/transcript``.

A fake repo holds the transcript in memory and pages it the way
``Repo.transcript_page`` does. The real query runs in ``test_store.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from joshua_core.main import build_app
from joshua_core.store.models import Conversation, Workspace, WorkspaceJob
from joshua_core.store.repo import TRANSCRIPT_PAGE_MAX
from joshua_core.transcript_api import (
    SAFE_META_KEYS,
    TRANSCRIPT_PATH,
    build_transcript_router,
    message,
    safe_meta,
)
from starlette.testclient import TestClient

CHANNELS = "chan-tok"
LAPTOP = "laptop-tok"
GATEWAY = "gw-tok"

BASE = datetime(2026, 3, 4, 12, 0, 0, tzinfo=UTC)


class FakeRepo:
    """One conversation, ``cli:alex`` for ``alex``, with ``rows`` in id order."""

    def __init__(self, count: int = 5) -> None:
        self.conversation = Conversation(id="conv-1", channel_id="cli:alex", person_id="alex")
        self.rows: list[dict[str, Any]] = []
        for i in range(1, count + 1):
            self.rows.append(
                {
                    "id": i,
                    "direction": "in" if i % 2 else "out",
                    "content": f"message {i}",
                    "status": "ok",
                    "meta": {"turn_id": f"t{i}"},
                    "created_at": BASE + timedelta(seconds=i),
                }
            )
        self.lookups: list[tuple[str, str | None]] = []
        self.created = 0

    async def find_conversation(self, channel_id: str, person_id: str | None) -> Any:
        self.lookups.append((channel_id, person_id))
        if (channel_id, person_id) == ("cli:alex", "alex"):
            return self.conversation
        return None

    async def get_or_create_conversation(self, channel_id: str, person_id: str | None) -> Any:
        self.created += 1
        raise AssertionError("the transcript route must never create a conversation")

    async def running_workspace_jobs(self, workspace_id: str) -> list[Any]:
        """The long jobs of a workspace: none runs, so no thread has the charm.
        A test of the charm gives the route its own list."""
        return []

    async def transcript_page(
        self, conversation_id: str, limit: int = 50, before: int | None = None
    ) -> tuple[list[dict[str, Any]], int | None]:
        limit = max(1, min(limit, TRANSCRIPT_PAGE_MAX))
        older = [r for r in self.rows if before is None or r["id"] < before]
        page = older[-limit:]
        more = len(older) > limit
        return page, (page[0]["id"] if more and page else None)


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("JOSHUA_TOKEN_CHANNELS", CHANNELS)
    monkeypatch.setenv("JOSHUA_TOKEN_LAPTOP", LAPTOP)
    monkeypatch.setenv("JOSHUA_TOKEN_GATEWAY", GATEWAY)
    app = FastAPI()
    app.state.ctx = SimpleNamespace(repo=FakeRepo())
    app.include_router(build_transcript_router())
    tc = TestClient(app)
    tc.repo = app.state.ctx.repo  # type: ignore[attr-defined]
    return tc


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _get(client: TestClient, token: str | None = CHANNELS, **params: Any) -> Any:
    query = {"channel": "cli:alex", "person": "alex", **params}
    headers = _bearer(token) if token else {}
    return client.get(TRANSCRIPT_PATH, params=query, headers=headers)


def test_the_core_app_serves_the_route() -> None:
    assert TRANSCRIPT_PATH in build_app().openapi()["paths"]


# --- the main thread ---------------------------------------------------------


def test_the_main_thread_reads_the_main_conversation(client: TestClient) -> None:
    main = Conversation(id="dm-1", channel_id="imessage:+1", person_id="alex")

    async def main_conversation(person_id: str) -> Any:
        return main if person_id == "alex" else None

    client.repo.main_conversation = main_conversation
    body = _get(client, thread="main").json()
    assert body["conversation_id"] == "dm-1"
    # Without the field, and without a main conversation, the terminal one is read.
    assert _get(client).json()["conversation_id"] == "conv-1"
    client.repo.main_conversation = lambda person_id: _none()
    assert _get(client, thread="main").json()["conversation_id"] == "conv-1"


async def _none() -> None:
    return None


# --- a workspace thread ------------------------------------------------------

EMPTY = {
    "conversation_id": None,
    "messages": [],
    "next_before": None,
    "pending": None,
    "running": None,
}

SHARED = Workspace(
    id="11111111-1111-4111-8111-111111111111",
    slug="thanksgiving",
    title="Thanksgiving",
    owner="alex",
    shared=True,
    members=("mia",),
)
PERSONAL = Workspace(
    id="22222222-2222-4222-8222-222222222222", slug="solar", title="Solar", owner="alex"
)


def _workspaces(client: TestClient) -> None:
    """Give the fake repo the two workspaces and the thread each one has."""
    threads = {
        SHARED.id: Conversation(id="ws-shared", channel_id=SHARED.channel_id, person_id=None),
        PERSONAL.id: Conversation(id="ws-solar", channel_id=PERSONAL.channel_id, person_id="alex"),
    }

    async def find_workspace_for(person_id: str, ref: str) -> Any:
        for workspace in (SHARED, PERSONAL):
            if person_id in workspace.people and ref in (workspace.id, workspace.slug):
                return workspace
        return None

    async def workspace_conversation(workspace: Workspace) -> Conversation:
        return threads[workspace.id]

    client.repo.find_workspace_for = find_workspace_for
    client.repo.workspace_conversation = workspace_conversation


def test_a_member_reads_the_whole_shared_thread(client: TestClient) -> None:
    _workspaces(client)
    client.repo.rows[0]["meta"] = {"turn_id": "t1", "speaker": "Mia"}

    body = _get(client, channel=f"workspace:{SHARED.id}", person="mia").json()

    assert body["conversation_id"] == "ws-shared"
    assert [m["id"] for m in body["messages"]] == [1, 2, 3, 4, 5]
    assert body["messages"][0]["meta"] == {"turn_id": "t1", "speaker": "Mia"}
    # The thread of everyone, not a conversation of the person who reads it.
    assert client.repo.lookups == []


def test_the_owner_reads_the_shared_thread_by_its_slug(client: TestClient) -> None:
    _workspaces(client)
    body = _get(client, channel="workspace:thanksgiving", person="alex").json()
    assert body["conversation_id"] == "ws-shared"


def test_a_personal_workspace_reads_the_owner_thread(client: TestClient) -> None:
    _workspaces(client)
    body = _get(client, channel="workspace:solar", person="alex").json()
    assert body["conversation_id"] == "ws-solar"


def test_a_workspace_the_person_does_not_reach_is_empty(client: TestClient) -> None:
    _workspaces(client)
    for channel, person in (
        (f"workspace:{SHARED.id}", "robin"),  # not one of its people
        ("workspace:solar", "mia"),  # alex's own workspace
        ("workspace:nothing", "alex"),  # no such workspace
        (f"workspace:{SHARED.id}", None),  # no person at all
    ):
        params = {"channel": channel, "person": person} if person else {"channel": channel}
        response = client.get(TRANSCRIPT_PATH, params=params, headers=_bearer(CHANNELS))
        assert response.status_code == 200
        assert response.json() == EMPTY, channel
    assert client.repo.lookups == [] and client.repo.created == 0


def test_a_workspace_thread_carries_the_running_charm_of_its_jobs(client: TestClient) -> None:
    """A long job of the workspace has not ended, so the read of its thread
    says what the person waits on. Two jobs at once are one charm."""
    _workspaces(client)

    async def running(workspace_id: str) -> list[WorkspaceJob]:
        return [
            WorkspaceJob(
                id="j-1",
                workspace_id=workspace_id,
                kind="developer",
                label="Waiting on the developer run",
                started_at=BASE,
            ),
            WorkspaceJob(id="j-2", workspace_id=workspace_id, kind="assignment", started_at=BASE),
        ]

    client.repo.running_workspace_jobs = running
    body = _get(client, channel="workspace:solar", person="alex").json()
    assert body["running"] == {
        "label": "Waiting on the developer run",
        "since": BASE.isoformat(),
    }
    # A normal chat has no workspace and no charm.
    assert _get(client).json()["running"] is None


# --- auth ------------------------------------------------------------------


def test_channels_may_read(client: TestClient) -> None:
    assert _get(client, CHANNELS).status_code == 200


def test_laptop_may_read(client: TestClient) -> None:
    assert _get(client, LAPTOP).status_code == 200


def test_gateway_is_forbidden(client: TestClient) -> None:
    response = _get(client, GATEWAY)
    assert response.status_code == 403
    assert client.repo.lookups == []


def test_no_token_is_unauthorized(client: TestClient) -> None:
    response = _get(client, None)
    assert response.status_code == 401
    assert client.repo.lookups == []


def test_a_wrong_token_is_unauthorized(client: TestClient) -> None:
    assert _get(client, "not-a-token").status_code == 401


# --- query -----------------------------------------------------------------


def test_a_missing_channel_is_a_bad_request(client: TestClient) -> None:
    response = client.get(TRANSCRIPT_PATH, params={"person": "alex"}, headers=_bearer(CHANNELS))
    assert response.status_code == 400
    assert response.json() == {"reason": "bad_request"}


def test_a_blank_channel_is_a_bad_request(client: TestClient) -> None:
    assert _get(client, channel="  ").status_code == 400


@pytest.mark.parametrize("limit", ["0", "201", "-1", "many"])
def test_a_bad_limit_is_422(client: TestClient, limit: str) -> None:
    assert _get(client, limit=limit).status_code == 422


@pytest.mark.parametrize("before", ["0", "-5", "abc"])
def test_a_bad_before_is_422(client: TestClient, before: str) -> None:
    assert _get(client, before=before).status_code == 422


def test_an_unknown_conversation_is_empty(client: TestClient) -> None:
    response = _get(client, channel="cli:nobody", person="nobody")
    assert response.status_code == 200
    assert response.json() == {
        "conversation_id": None,
        "messages": [],
        "next_before": None,
        "pending": None,
        "running": None,
    }
    assert client.repo.created == 0


def test_no_person_looks_up_the_group_conversation(client: TestClient) -> None:
    response = client.get(
        TRANSCRIPT_PATH, params={"channel": "telegram:-100"}, headers=_bearer(CHANNELS)
    )
    assert response.status_code == 200
    assert response.json()["messages"] == []
    assert client.repo.lookups == [("telegram:-100", None)]


# --- reply -----------------------------------------------------------------


def test_messages_are_oldest_first_with_the_reply_shape(client: TestClient) -> None:
    body = _get(client).json()
    assert body["conversation_id"] == "conv-1"
    assert [m["id"] for m in body["messages"]] == [1, 2, 3, 4, 5]
    assert body["next_before"] is None
    first = body["messages"][0]
    assert first == {
        "id": 1,
        "direction": "in",
        "text": "message 1",
        "status": "ok",
        "at": "2026-03-04T12:00:01+00:00",
        "meta": {"turn_id": "t1"},
    }


def test_before_pages_back_to_the_start(client: TestClient) -> None:
    first = _get(client, limit=2).json()
    assert [m["id"] for m in first["messages"]] == [4, 5]
    assert first["next_before"] == 4

    second = _get(client, limit=2, before=first["next_before"]).json()
    assert [m["id"] for m in second["messages"]] == [2, 3]
    assert second["next_before"] == 2

    last = _get(client, limit=2, before=second["next_before"]).json()
    assert [m["id"] for m in last["messages"]] == [1]
    assert last["next_before"] is None


def test_the_route_drops_a_meta_key_that_is_not_safe(client: TestClient) -> None:
    client.repo.rows[0]["meta"] = {
        "turn_id": "t1",
        "tools": ["search_memory"],
        "cost_usd": 0.12,
        "usage": {"input_tokens": 10},
        "written": ["wiki/journal/2026/03/04/entry.md"],
        "speaker": "Mia",
    }
    meta = _get(client).json()["messages"][0]["meta"]
    # The speaker stays: it is the name the people of the thread see anyway.
    assert meta == {"turn_id": "t1", "tools": ["search_memory"], "speaker": "Mia"}


# --- helpers ---------------------------------------------------------------


def test_safe_meta_keeps_only_the_listed_keys() -> None:
    full = {key: 1 for key in SAFE_META_KEYS}
    full.update({"lock_wait_ms": 3, "write_failed": ["x"], "event": True})
    assert safe_meta(full) == {key: 1 for key in SAFE_META_KEYS}


def test_safe_meta_of_a_value_that_is_not_a_dict_is_empty() -> None:
    assert safe_meta(None) == {}
    assert safe_meta(["turn_id"]) == {}


def test_message_renders_a_time_in_utc() -> None:
    eastern = timezone(timedelta(hours=-5))
    row = {
        "id": 7,
        "direction": "out",
        "content": "hi",
        "status": None,
        "meta": {},
        "created_at": datetime(2026, 3, 4, 7, 0, 0, tzinfo=eastern),
    }
    rendered = message(row)
    assert rendered["at"] == "2026-03-04T12:00:00+00:00"
    assert rendered["status"] == "ok"


def test_message_takes_a_naive_time_as_utc() -> None:
    row = {"id": 1, "direction": "in", "content": "x", "created_at": datetime(2026, 3, 4)}
    assert message(row)["at"] == "2026-03-04T00:00:00+00:00"


def test_message_with_no_time_has_no_at() -> None:
    row = {"id": 1, "direction": "in", "content": "x"}
    assert message(row)["at"] is None


# --- pending and attachments ---------------------------------------------------


def test_an_idle_conversation_has_no_pending(client: TestClient) -> None:
    client.app.state.ctx.manager = SimpleNamespace(pending_for=lambda conversation_id: None)
    assert _get(client).json()["pending"] is None
    # An unknown conversation answers the same field.
    assert _get(client, person="nobody").json()["pending"] is None


def test_a_turn_in_flight_is_pending(client: TestClient) -> None:
    seen: list[str] = []
    pending = {
        "turn_id": "t-1",
        "state": "queued",
        "since": "2026-03-04T12:00:00+00:00",
        "text": "hi",
    }

    def pending_for(conversation_id: str) -> dict[str, Any]:
        seen.append(conversation_id)
        return pending

    client.app.state.ctx.manager = SimpleNamespace(pending_for=pending_for)
    assert _get(client).json()["pending"] == pending
    assert seen == ["conv-1"]


def test_the_attachments_of_a_message_pass_the_filter() -> None:
    files = [
        {"path": "wiki/attachments/2026/11/a.jpg", "mime": "image/jpeg", "name": "a.jpg", "size": 3}
    ]
    assert safe_meta({"attachments": files, "usage": {"x": 1}}) == {"attachments": files}
