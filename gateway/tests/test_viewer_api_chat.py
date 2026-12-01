"""Offline tests for the chat routes of the viewer.

Channels is a ``httpx.MockTransport``. The tests cover a turn (JSON and
multipart), the limits, the refusals, the keepalive, the history mapping,
the unconfigured case, and the ``Origin`` check of the turn.
"""

from __future__ import annotations

import asyncio
import json
import os
import textwrap

import httpx
import pytest
from conftest import bad_cookie, signed_in
from joshua_gateway import viewer, viewer_channels
from joshua_gateway.viewer_api import chat
from joshua_shared import config
from starlette.testclient import TestClient

ALEX = signed_in("alex")

CONFIG = textwrap.dedent("""\
    name: Test
    timezone: America/New_York
    people:
      - id: alex
        name: Alex
      - id: sam
        name: Sam
    viewer:
      enabled: true
      users:
        alex: ${VIEWER_PW_ALEX:-}
        sam: ${VIEWER_PW_SAM:-}
    """)

# The upload limit of the instance, which a test can make small.
LIMITS = """\
channels:
  limits:
    max_attachment_bytes: {}
"""

FRAMES = 'event: delta\ndata: {"text": "Hel"}\n\nevent: done\ndata: {"text": "Hello"}\n\n'
TURNS = "/api/v1/chat/alex/turns"
HISTORY = "/api/v1/chat/alex/history"


class Channels:
    """The fake channels: records the requests, answers what the test sets."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.bodies: list[bytes] = []
        self.turn: httpx.Response | None = None
        self.transcript: httpx.Response = httpx.Response(200, json={"messages": []})
        self.held: httpx.Response = httpx.Response(200, json={"held": []})
        self.draft: httpx.Response = httpx.Response(200, json={"text": "", "at": None})
        self.unreachable = False
        self.slow_s = 0.0

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.unreachable:
            raise httpx.ConnectError("no route")
        self.requests.append(request)
        self.bodies.append(request.read())
        if request.url.path == viewer_channels.TRANSCRIPT_PATH:
            return self.transcript
        if request.url.path.startswith(viewer_channels.HELD_PATH):
            return self.held
        if request.url.path == viewer_channels.DRAFT_PATH:
            return self.draft
        if self.slow_s:
            return httpx.Response(200, stream=_Slow(self.slow_s))
        return self.turn or httpx.Response(200, text=FRAMES)


class _Slow(httpx.AsyncByteStream):
    def __init__(self, delay: float) -> None:
        self.delay = delay

    async def __aiter__(self):
        await asyncio.sleep(self.delay)
        yield FRAMES.encode()


@pytest.fixture
def channels() -> Channels:
    return Channels()


@pytest.fixture
def client(monkeypatch, tmp_path, channels, request) -> TestClient:
    # An indirect parameter is the upload limit of the instance, in bytes:
    # ``channels.limits.max_attachment_bytes``. Without one the config sets no
    # limit and the default of the key holds.
    limit = getattr(request, "param", None)
    data = tmp_path / "data"
    (data / "wiki").mkdir(parents=True)
    cfg_path = tmp_path / "joshua.yaml"
    cfg_path.write_text(CONFIG if limit is None else CONFIG + LIMITS.format(limit))
    monkeypatch.setenv(config.CONFIG_ENV_VAR, str(cfg_path))
    monkeypatch.setattr(config, "_cache", None)
    monkeypatch.setattr(config, "_cache_path", None)
    monkeypatch.setenv("JOSHUA_DATA_DIR", str(data))
    monkeypatch.setenv("CHANNELS_URL", "http://channels.test")
    monkeypatch.setenv("JOSHUA_TOKEN_VIEWER", "viewer-token")
    monkeypatch.setenv("SSE_KEEPALIVE_S", "0.05")

    real = viewer_channels.from_env

    def from_env(env=None):
        base = real(os.environ if env is None else env)
        if base is None:
            return None
        return viewer_channels.ChannelsClient(
            "http://channels.test",
            "viewer-token",
            base.settings,
            transport=httpx.MockTransport(channels.handler),
        )

    monkeypatch.setattr(viewer_channels, "from_env", from_env)
    return TestClient(viewer.build_app())


def test_a_json_turn_streams_its_frames(client, channels) -> None:
    response = client.post(TURNS, json={"text": " hello "}, auth=ALEX)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert 'event: delta\ndata: {"text": "Hel"}\n\n' in response.text
    assert response.text.rstrip().endswith('event: done\ndata: {"text": "Hello"}')
    request = channels.requests[0]
    assert request.headers["authorization"] == "Bearer viewer-token"
    assert json.loads(channels.bodies[0]) == {"person": "alex", "text": "hello"}


def test_a_multipart_turn_reaches_channels_as_multipart(client, channels) -> None:
    response = client.post(
        TURNS,
        data={"text": "look"},
        files={"file": ("scan.pdf", b"%PDF-1.4 data", "application/pdf")},
        auth=ALEX,
    )
    assert response.status_code == 200
    assert channels.requests[0].headers["content-type"].startswith("multipart/form-data")
    body = channels.bodies[0]
    assert b"%PDF-1.4 data" in body and b'filename="scan.pdf"' in body and b"look" in body


def test_a_turn_and_a_hold_carry_a_text_file(client, channels) -> None:
    """A text export is a file like any other here: the route refuses no type,
    and the name the person gave reaches channels, which decides from the
    bytes."""
    csv = b"title,pages\nMoby-Dick,635\n"
    turn = client.post(
        TURNS, data={"text": "what is in this"}, files={"file": ("books.csv", csv, "")}, auth=ALEX
    )
    assert turn.status_code == 200
    assert b'filename="books.csv"' in channels.bodies[0] and csv in channels.bodies[0]

    channels.held = httpx.Response(200, json={"held": []})
    hold = client.post(HELD, files={"file": ("notes.md", b"# notes\n", "text/markdown")}, auth=ALEX)
    assert hold.status_code == 200
    assert b'filename="notes.md"' in channels.bodies[1]


@pytest.mark.parametrize("client", [1024], indirect=True)
def test_a_body_over_the_limit_is_413_and_names_it(client, channels) -> None:
    """The limit is one config key, ``channels.limits.max_attachment_bytes``,
    and the app refuses the body itself: a proxy in front has to pass it."""
    response = client.post(TURNS, json={"text": "x" * 4000}, auth=ALEX)
    assert response.status_code == 413
    assert "the limit is 1 KB" in response.json()["error"]
    big = client.post(
        TURNS, data={"text": "a"}, files={"file": ("a.bin", b"z" * 5000, "x/y")}, auth=ALEX
    )
    assert big.status_code == 413
    assert channels.requests == []


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"text": ""}, "text:"),
        ({}, "text:"),
        ({"text": "x" * 8001}, "text:"),
        ([1], "JSON or multipart"),
    ],
)
def test_a_bad_json_turn_is_422(client, body, message) -> None:
    response = client.post(TURNS, json=body, auth=ALEX)
    assert response.status_code == 422
    assert message in response.json()["error"]


def test_a_body_that_is_not_json_is_422(client) -> None:
    response = client.post(TURNS, content=b"{nope", auth=ALEX)
    assert response.status_code == 422


def test_a_form_with_two_files_or_an_empty_one_is_422(client) -> None:
    two = client.post(
        TURNS, files=[("file", ("a", b"1", "x/y")), ("file", ("b", b"2", "x/y"))], auth=ALEX
    )
    assert two.status_code == 422 and "one file" in two.json()["error"]
    empty = client.post(TURNS, files={"file": ("a", b"", "x/y")}, auth=ALEX)
    assert empty.status_code == 422 and "empty" in empty.json()["error"]
    no_text = client.post(TURNS, data={"text": " "}, files={"x": ("a", b"1", "x/y")}, auth=ALEX)
    assert no_text.status_code == 422


def test_a_path_that_names_another_person_is_403(client, channels) -> None:
    """A chat route acts for the person of its path, so only the person who
    signed in may name themselves there. A known person and an unknown one
    get the same answer, so the answer tells nobody who Joshua knows."""
    for who in ("sam", "zed", "Bad_Id"):
        response = client.post(f"/api/v1/chat/{who}/turns", json={"text": "hi"}, auth=ALEX)
        assert response.status_code == 403
        assert response.json() == {"error": "This chat belongs to another person"}
        for tail in ("history", "held", "draft"):
            assert client.get(f"/api/v1/chat/{who}/{tail}", auth=ALEX).status_code == 403
        assert (
            client.post(f"/api/v1/chat/{who}/draft", json={"text": "x"}, auth=ALEX).status_code
            == 403
        )
        assert client.post(f"/api/v1/chat/{who}/held/take", json={}, auth=ALEX).status_code == 403
        assert client.delete(f"/api/v1/chat/{who}/held/h-1", auth=ALEX).status_code == 403
    assert channels.requests == []


def test_a_person_reaches_their_own_chat(client, channels) -> None:
    """Sam signs in and reads Sam's thread; the path of Alex stays closed to Sam."""
    sam = signed_in("sam")
    assert client.get("/api/v1/chat/sam/history", auth=sam).status_code != 403
    assert client.get("/api/v1/chat/alex/history", auth=sam).status_code == 403


@pytest.mark.parametrize(
    ("answer", "status", "message"),
    [
        (httpx.Response(403, json={"reason": "unknown_person"}), 404, "does not know"),
        (httpx.Response(429, json={"reason": "rate_limited"}), 429, "too many"),
        (httpx.Response(503, json={"reason": "core_unavailable"}), 503, "not available"),
        (httpx.Response(503, json={"reason": "pipeline_unavailable"}), 503, "without it"),
        (httpx.Response(401, json={"reason": "unauthorized"}), 502, "not configured"),
        (httpx.Response(503, text="x"), 503, "not available"),
        (httpx.Response(500, text="x"), 502, "refused"),
    ],
)
def test_a_channels_refusal_maps_to_a_status(client, channels, answer, status, message) -> None:
    channels.turn = answer
    response = client.post(TURNS, json={"text": "hi"}, auth=ALEX)
    assert response.status_code == status
    assert message in response.json()["error"]
    assert "reason" in response.json()
    assert "viewer-token" not in response.text


def test_channels_unreachable_is_503(client, channels) -> None:
    channels.unreachable = True
    response = client.post(TURNS, json={"text": "hi"}, auth=ALEX)
    assert response.status_code == 503
    assert response.json() == {"error": "Joshua is unreachable"}
    assert client.get(HISTORY, auth=ALEX).status_code == 503


def test_the_keepalive_goes_out_while_channels_is_silent(client, channels) -> None:
    channels.slow_s = 0.3
    response = client.post(TURNS, json={"text": "hi"}, auth=ALEX)
    assert ": keepalive\n\n" in response.text
    assert "event: done" in response.text


def test_a_failure_after_the_stream_started_is_one_error_frame(client, channels) -> None:
    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'event: delta\ndata: {"text": "a"}\n\n'
            raise httpx.ReadError("cut")

    channels.turn = httpx.Response(200, stream=Broken())
    response = client.post(TURNS, json={"text": "hi"}, auth=ALEX)
    assert response.status_code == 200
    assert 'event: error\ndata: {"message": "the connection to Joshua was lost"}' in response.text


def test_an_error_frame_from_channels_passes_through(client, channels) -> None:
    channels.turn = httpx.Response(200, text='event: error\ndata: {"message": "no"}\n\n')
    response = client.post(TURNS, json={"text": "hi"}, auth=ALEX)
    assert 'event: error\ndata: {"message": "no"}' in response.text


def test_a_cross_site_turn_is_403_and_never_reaches_channels(client, channels) -> None:
    response = client.post(
        TURNS, json={"text": "hi"}, auth=ALEX, headers={"Origin": "https://evil.example"}
    )
    assert response.status_code == 403
    body = response.json()
    assert set(body) == {"error", "reason"}
    assert channels.requests == []


def test_a_turn_from_the_same_origin_passes(client) -> None:
    response = client.post(
        TURNS, json={"text": "hi"}, auth=ALEX, headers={"Origin": "http://testserver"}
    )
    assert response.status_code == 200


def test_the_routes_need_the_sign_in(client, monkeypatch) -> None:
    anonymous = client.post(TURNS, json={"text": "hi"}, auth=bad_cookie())
    assert anonymous.status_code == 401
    assert client.get(HISTORY, auth=bad_cookie()).status_code == 401


# -- workspace ----------------------------------------------------------------


def test_a_json_turn_passes_the_workspace_to_channels(client, channels) -> None:
    response = client.post(TURNS, json={"text": "hi", "workspace": " solar "}, auth=ALEX)
    assert response.status_code == 200
    assert json.loads(channels.bodies[0]) == {"person": "alex", "text": "hi", "workspace": "solar"}


def test_a_multipart_turn_passes_the_workspace_to_channels(client, channels) -> None:
    client.post(
        TURNS,
        data={"text": "look", "workspace": "solar"},
        files={"file": ("a.txt", b"quote", "text/plain")},
        auth=ALEX,
    )
    assert b'name="workspace"' in channels.bodies[0] and b"solar" in channels.bodies[0]


@pytest.mark.parametrize("workspace", ["shared/thanksgiving", "alex/thanksgiving"])
def test_a_two_segment_workspace_ref_passes_to_channels(client, channels, workspace) -> None:
    """A shared workspace is reached by namespace, in a turn and in a read."""
    response = client.post(TURNS, json={"text": "hi", "workspace": workspace}, auth=ALEX)
    assert response.status_code == 200
    assert json.loads(channels.bodies[0])["workspace"] == workspace
    client.get(HISTORY, params={"workspace": workspace}, auth=ALEX)
    assert channels.requests[-1].url.params["workspace"] == workspace


@pytest.mark.parametrize("workspace", ["../x", "a b", 7, "x" * 90, "a/b/c", "shared/"])
def test_a_bad_workspace_is_422_and_never_reaches_channels(client, channels, workspace) -> None:
    response = client.post(TURNS, json={"text": "hi", "workspace": workspace}, auth=ALEX)
    assert response.status_code == 422
    assert response.json()["error"].startswith("workspace:")
    if isinstance(workspace, str):
        assert client.get(HISTORY, params={"workspace": workspace}, auth=ALEX).status_code == 422
    assert channels.requests == []


def test_history_passes_the_workspace(client, channels) -> None:
    client.get(HISTORY + "?workspace=solar", auth=ALEX)
    assert dict(channels.requests[0].url.params) == {
        "person": "alex",
        "limit": "50",
        "workspace": "solar",
    }


# -- history ---------------------------------------------------------------------


def test_history_maps_the_rows(client, channels) -> None:
    channels.transcript = httpx.Response(
        200,
        json={
            "conversation_id": "c1",
            "next_before": 7,
            "messages": [
                {
                    "id": 7,
                    "direction": "in",
                    "text": "[speak-brief] hi",
                    "at": "t1",
                    "status": "ok",
                },
                {
                    "id": 8,
                    "direction": "out",
                    "text": "[speak-brief] kept",
                    "at": "t2",
                    "status": "failed",
                    "meta": {"turn_id": "t-1", "tools": ["search", 3]},
                },
                {"id": 9, "direction": "task", "text": "run", "at": "t3"},
                {"id": 10, "direction": "in", "text": "plain", "at": "t4"},
                {"direction": "in", "text": "no id"},
                "junk",
                {"id": 11, "direction": "in", "text": 5},
            ],
        },
    )
    body = client.get(HISTORY, auth=ALEX).json()
    assert body["nextBefore"] == 7
    rows = {m["id"]: m for m in body["messages"]}
    assert set(rows) == {7, 8, 9, 10, 11}
    assert rows[7] == {
        "id": 7,
        "role": "person",
        "text": "hi",
        "status": "ok",
        "at": "t1",
        "spoken": True,
    }
    assert rows[8]["role"] == "joshua" and rows[8]["text"] == "[speak-brief] kept"
    assert rows[8]["status"] == "failed" and rows[8]["turnId"] == "t-1"
    assert rows[8]["tools"] == ["search"] and "spoken" not in rows[8]
    assert rows[9]["role"] == "system"
    assert "spoken" not in rows[10]
    assert rows[11]["text"] == ""


def test_a_person_row_of_a_shared_thread_names_who_wrote_it(client, channels) -> None:
    """``meta.speaker`` is the name of the person; Joshua's rows never get one."""
    channels.transcript = httpx.Response(
        200,
        json={
            "conversation_id": "c1",
            "next_before": None,
            "messages": [
                {"id": 1, "direction": "in", "text": "hi", "at": "t1", "meta": {"speaker": "Mia"}},
                {"id": 2, "direction": "out", "text": "ok", "at": "t2", "meta": {"speaker": "Mia"}},
                {"id": 3, "direction": "in", "text": "mine", "at": "t3", "meta": {"speaker": ""}},
                {"id": 4, "direction": "in", "text": "alone", "at": "t4"},
            ],
        },
    )
    rows = {m["id"]: m for m in client.get(HISTORY, auth=ALEX).json()["messages"]}
    assert rows[1]["who"] == "Mia"
    assert "who" not in rows[2] and "who" not in rows[3] and "who" not in rows[4]


def test_history_asks_for_the_default_limit_and_passes_the_cursor(client, channels) -> None:
    client.get(HISTORY, auth=ALEX)
    assert dict(channels.requests[0].url.params) == {"person": "alex", "limit": "50"}
    client.get(HISTORY + "?limit=200&before=12", auth=ALEX)
    assert dict(channels.requests[1].url.params) == {
        "person": "alex",
        "limit": "200",
        "before": "12",
    }
    channels.transcript = httpx.Response(200, json={"messages": "x", "next_before": "y"})
    assert client.get(HISTORY + "?limit=&before=", auth=ALEX).json() == {
        "messages": [],
        "nextBefore": None,
        "pending": None,
        "running": None,
    }


@pytest.mark.parametrize(
    "query",
    ["limit=0", "limit=201", "limit=abc", "before=0", "before=-3", "before=x"],
)
def test_history_bounds_are_422(client, channels, query) -> None:
    response = client.get(f"{HISTORY}?{query}", auth=ALEX)
    assert response.status_code == 422
    assert query.split("=")[0] in response.json()["error"]
    assert channels.requests == []


def test_history_refusal_maps(client, channels) -> None:
    channels.transcript = httpx.Response(403, json={"reason": "unknown_person"})
    assert client.get(HISTORY, auth=ALEX).status_code == 404


# -- unconfigured ----------------------------------------------------------------


@pytest.mark.parametrize("missing", ["CHANNELS_URL", "JOSHUA_TOKEN_VIEWER"])
def test_unconfigured_both_routes_are_503_and_readyz_says_so(client, monkeypatch, missing) -> None:
    assert client.get("/readyz").json()["chat"] is True
    monkeypatch.delenv(missing)
    for response in (
        client.post(TURNS, json={"text": "hi"}, auth=ALEX),
        client.get(HISTORY, auth=ALEX),
    ):
        assert response.status_code == 503
        assert response.json() == {"error": "chat is not configured on the Joshua side"}
    assert client.get("/readyz").json()["chat"] is False


def test_unmark_is_exact() -> None:
    assert chat.unmark("[speak-brief]hi") == ("[speak-brief]hi", False)
    assert chat.unmark("[speak-brief]\r\nhi") == ("hi", True)
    assert chat.unmark("[speak-brief] ") == ("", True)


# --- accepted, pending, attachments, and a browser that leaves ----------------


def test_accepted_and_status_frames_pass_through(client, channels) -> None:
    channels.turn = httpx.Response(
        200,
        text='event: accepted\ndata: {"turn_id": "t-1"}\n\n'
        'event: status\ndata: {"state": "queued"}\n\n'
        'event: done\ndata: {"text": "ok"}\n\n',
    )
    text = client.post(TURNS, json={"text": "hi"}, auth=ALEX).text
    assert text.index("event: accepted") < text.index("event: status") < text.index("event: done")
    assert '"state": "queued"' in text


def test_history_gives_the_pending_turn(client, channels) -> None:
    pending = {
        "turn_id": "t-7",
        "state": "queued",
        "since": "2026-03-04T12:00:00+00:00",
        "text": "hi",
    }
    channels.transcript = httpx.Response(200, json={"messages": [], "pending": pending})
    body = client.get(HISTORY, auth=ALEX).json()
    assert body["pending"] == {
        "turnId": "t-7",
        "state": "queued",
        "since": "2026-03-04T12:00:00+00:00",
        "text": "hi",
    }
    channels.transcript = httpx.Response(200, json={"messages": [], "pending": {"state": "x"}})
    assert client.get(HISTORY, auth=ALEX).json()["pending"] is None


def test_history_gives_the_files_of_a_message(client, channels) -> None:
    files = [
        {
            "path": "wiki/attachments/2026/11/a b.jpg",
            "mime": "image/jpeg",
            "name": "IMG_1.jpg",
            "size": 9,
        },
        {
            "path": "people/alex/attachments/2026/11/s.pdf",
            "mime": "application/pdf",
            "name": "s.pdf",
        },
        {"path": "people/sam/attachments/2026/11/t.jpg", "mime": "image/jpeg", "name": "t.jpg"},
        {"path": "wiki/../people/sam/x.jpg", "mime": "image/jpeg", "name": "x.jpg"},
    ]
    row = {
        "id": 3,
        "direction": "in",
        "text": "look",
        "status": "ok",
        "at": "t",
        "meta": {"attachments": files},
    }
    channels.transcript = httpx.Response(200, json={"messages": [row]})
    got = client.get(HISTORY, auth=ALEX).json()["messages"][0]["attachments"]
    assert got[0] == {
        "name": "IMG_1.jpg",
        "mime": "image/jpeg",
        "size": 9,
        "ready": True,
        "url": "/api/v1/files/wiki/attachments/2026/11/a%20b.jpg",
    }
    assert got[1]["url"] == "/api/v1/files/attachments/2026/11/s.pdf"
    # Another person's file and a path that climbs get no address.
    assert "url" not in got[2] and "url" not in got[3]


def test_a_file_that_is_still_in_the_pipeline_is_not_ready(client, channels) -> None:
    """The files of the turn in flight carry the name, the type and the size of
    each file, and no address, and a row core marks as not ready says so: the
    screen shows a placeholder of that size until the file can be served."""
    row = {
        "id": 3,
        "direction": "in",
        "text": "look",
        "status": "ok",
        "at": "t",
        "meta": {
            "attachments": [
                {
                    "path": "people/alex/attachments/2026/11/photo.jpg",
                    "mime": "image/jpeg",
                    "name": "IMG_1.jpg",
                    "size": 9,
                    "ready": False,
                }
            ]
        },
    }
    channels.transcript = httpx.Response(
        200,
        json={
            "messages": [row],
            "pending": {
                "turn_id": "t-1",
                "state": "running",
                "since": "t",
                "text": "look",
                "attachments": [
                    {"name": "IMG_2.jpg", "mime": "image/jpeg", "size": 51234, "ready": False}
                ],
            },
        },
    )
    answer = client.get(HISTORY, auth=ALEX).json()
    assert answer["messages"][0]["attachments"][0]["ready"] is False
    assert answer["pending"]["attachments"] == [
        {"name": "IMG_2.jpg", "mime": "image/jpeg", "size": 51234, "ready": False}
    ]


def test_a_ready_file_is_mapped_to_an_address_of_the_viewer() -> None:
    """The frame of core names the row, the file of it, and the stored path.
    The event of the chat socket names the address the ``img`` tag reads."""
    frame = {
        "message_id": 42,
        "attachment_id": 0,
        "path": "wiki/attachments/2026/11/plant-d7e122.jpg",
        "name": "IMG_1.jpg",
        "mime": "image/jpeg",
        "size": 51234,
    }
    assert chat.map_ready(frame, "alex") == {
        "messageId": 42,
        "attachmentId": 0,
        "name": "IMG_1.jpg",
        "mime": "image/jpeg",
        "size": 51234,
        "url": "/api/v1/files/wiki/attachments/2026/11/plant-d7e122.jpg",
    }
    # A file this person may not read, a frame that names no row, and a frame
    # with no path reach no screen.
    assert chat.map_ready({**frame, "path": "people/sam/attachments/a.jpg"}, "alex") is None
    assert chat.map_ready({**frame, "message_id": None}, "alex") is None
    assert chat.map_ready({"message_id": 42, "attachment_id": 0}, "alex") is None


class _FakeStream:
    """A channels stream that waits for a release before its last frame."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.closed = False

    async def events(self):
        yield "accepted", {"turn_id": "t-1"}
        await self.release.wait()
        yield "done", {"turn_id": "t-1", "text": "late"}

    async def aclose(self) -> None:
        self.closed = True


class _FakeClient:
    settings = viewer_channels.ChatSettings(sse_keepalive_s=5.0)

    def __init__(self) -> None:
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


async def test_a_browser_that_leaves_does_not_stop_the_turn(caplog) -> None:
    import logging

    stream, client = _FakeStream(), _FakeClient()
    relay = chat.Relay(stream, client, "alex", 0.0, 2)
    seen: list[bytes] = []

    async def reader() -> None:
        async for frame in relay.frames():
            seen.append(frame)

    with caplog.at_level(logging.INFO):
        task = asyncio.create_task(reader())
        for _ in range(100):
            if seen:
                break
            await asyncio.sleep(0.01)
        task.cancel()  # the browser went away
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not stream.closed and relay.client_gone
        stream.release.set()
        await asyncio.wait_for(relay.task, 2)
    assert stream.closed and client.closed
    assert relay.status == "ok"
    lines = [r.getMessage() for r in caplog.records]
    assert any("'status': 'client_gone'" in line for line in lines)
    assert any("'status': 'ok'" in line and "'client_gone': True" in line for line in lines)


async def test_a_failed_stream_logs_its_real_status() -> None:
    class Broken(_FakeStream):
        async def events(self):
            yield "accepted", {"turn_id": "t-1"}
            raise httpx.ReadError("gone")

    relay = chat.Relay(Broken(), _FakeClient(), "alex", 0.0, 2)
    frames = [frame async for frame in relay.frames()]
    assert relay.status == "lost"
    assert b"the connection to Joshua was lost" in frames[-1]


# --- the hold -----------------------------------------------------------------

HELD = "/api/v1/chat/alex/held"
HELD_ROW = {"id": "h1", "text": "and one more", "at": "2026-11-14T10:00:00+00:00"}


def test_a_message_written_while_a_turn_runs_is_held(client, channels) -> None:
    channels.held = httpx.Response(200, json={"held": [HELD_ROW]})
    response = client.post(HELD, json={"text": " and one more "}, auth=ALEX)
    assert response.status_code == 200
    assert response.json() == {"held": [HELD_ROW], "dropped": []}
    assert channels.requests[0].url.path == viewer_channels.HELD_PATH
    assert json.loads(channels.bodies[0]) == {"person": "alex", "text": "and one more"}


def test_the_hold_is_listed_for_a_page_that_comes_back(client, channels) -> None:
    channels.held = httpx.Response(200, json={"held": [HELD_ROW, {"id": 7}]})
    response = client.get(HELD, auth=ALEX)
    assert response.status_code == 200
    # A row with no id of its own is dropped.
    assert response.json() == {"held": [HELD_ROW], "dropped": []}
    assert dict(channels.requests[0].url.params) == {"person": "alex"}


def test_take_gives_the_held_messages_as_the_text_of_one_turn(client, channels) -> None:
    rows = [HELD_ROW, {"id": "h2", "text": "and this", "at": "2026-11-14T10:00:05+00:00"}]
    channels.held = httpx.Response(200, json={"text": "and one more\nand this", "held": rows})
    response = client.post(HELD + "/take", json={}, auth=ALEX)
    assert response.status_code == 200
    assert response.json() == {"text": "and one more\nand this", "held": rows, "dropped": []}
    assert channels.requests[0].url.path == viewer_channels.HELD_PATH + "/take"
    assert json.loads(channels.bodies[0]) == {"person": "alex"}


def test_a_held_message_can_be_removed(client, channels) -> None:
    channels.held = httpx.Response(200, json={"held": []})
    response = client.request("DELETE", HELD + "/h1", auth=ALEX)
    assert response.status_code == 200
    assert response.json() == {"held": [], "dropped": []}
    assert channels.requests[0].method == "DELETE"
    assert channels.requests[0].url.path == viewer_channels.HELD_PATH + "/h1"
    assert dict(channels.requests[0].url.params) == {"person": "alex"}


def test_the_hold_reports_what_the_age_limit_dropped(client, channels) -> None:
    dropped = {"id": "h0", "text": "all night", "at": "2026-11-14T02:00:00+00:00"}
    channels.held = httpx.Response(200, json={"held": [], "dropped": [dropped]})
    response = client.get(HELD, auth=ALEX)
    assert response.status_code == 200
    assert response.json() == {"held": [], "dropped": [dropped]}


def test_a_hold_that_is_gone_is_404(client, channels) -> None:
    channels.held = httpx.Response(404, json={"reason": "unknown_hold"})
    response = client.request("DELETE", HELD + "/h1", auth=ALEX)
    assert response.status_code == 404
    assert response.json()["error"] == "that message is not waiting any more"


def test_the_hold_carries_the_workspace(client, channels) -> None:
    channels.held = httpx.Response(200, json={"held": []})
    client.post(HELD, json={"text": "later", "workspace": "solar"}, auth=ALEX)
    client.get(HELD + "?workspace=solar", auth=ALEX)
    assert json.loads(channels.bodies[0]) == {
        "person": "alex",
        "workspace": "solar",
        "text": "later",
    }
    assert dict(channels.requests[1].url.params) == {"person": "alex", "workspace": "solar"}


def test_an_empty_held_message_is_422_and_never_reaches_channels(client, channels) -> None:
    response = client.post(HELD, json={"text": "  "}, auth=ALEX)
    assert response.status_code == 422
    assert response.json()["error"] == "text: must not be empty"
    assert channels.requests == []


HELD_FILES = [{"name": "photo.png", "mime": "image/png"}]
HELD_FILE_ROW = {**HELD_ROW, "attachments": HELD_FILES}


def test_a_held_message_can_carry_a_file(client, channels) -> None:
    channels.held = httpx.Response(200, json={"held": [HELD_FILE_ROW]})
    response = client.post(
        HELD,
        data={"text": "look at this"},
        files={"file": ("photo.png", b"pixels", "image/png")},
        auth=ALEX,
    )
    assert response.status_code == 200
    # The page reads the name and the type of the file, and no stored path.
    assert response.json() == {"held": [HELD_FILE_ROW], "dropped": []}
    assert channels.requests[0].url.path == viewer_channels.HELD_PATH
    assert channels.requests[0].headers["content-type"].startswith("multipart/form-data")
    body = channels.bodies[0]
    assert b"pixels" in body and b'filename="photo.png"' in body and b"look at this" in body


def test_a_held_message_with_a_file_and_no_text_reaches_channels(client, channels) -> None:
    channels.held = httpx.Response(200, json={"held": [HELD_FILE_ROW]})
    response = client.post(HELD, files={"file": ("photo.png", b"pixels", "image/png")}, auth=ALEX)
    assert response.status_code == 200
    assert channels.requests[0].headers["content-type"].startswith("multipart/form-data")


@pytest.mark.parametrize("client", [1024], indirect=True)
def test_a_hold_over_the_limit_or_with_two_files_never_reaches_channels(client, channels) -> None:
    big = client.post(
        HELD, data={"text": "a"}, files={"file": ("a.bin", b"z" * 5000, "x/y")}, auth=ALEX
    )
    assert big.status_code == 413
    assert "the limit is 1 KB" in big.json()["error"]
    two = client.post(
        HELD, files=[("file", ("a", b"1", "x/y")), ("file", ("b", b"2", "x/y"))], auth=ALEX
    )
    assert two.status_code == 422 and "one file" in two.json()["error"]
    assert channels.requests == []


def test_the_take_carries_the_ticket_of_the_files_it_released(client, channels) -> None:
    channels.held = httpx.Response(
        200,
        json={"text": "and one more", "held": [HELD_FILE_ROW], "take_ticket": "9f8e7d"},
    )
    response = client.post(HELD + "/take", json={}, auth=ALEX)
    assert response.status_code == 200
    assert response.json() == {
        "text": "and one more",
        "held": [HELD_FILE_ROW],
        "dropped": [],
        "takeTicket": "9f8e7d",
    }


def test_a_turn_carries_the_ticket_of_a_take_and_never_a_path(client, channels) -> None:
    streamed = client.post(TURNS, json={"text": "look at this", "heldTake": "9f8e7d"}, auth=ALEX)
    assert streamed.status_code == 200
    assert json.loads(channels.bodies[0]) == {
        "person": "alex",
        "text": "look at this",
        "held_take": "9f8e7d",
    }
    bad = client.post(TURNS, json={"text": "look", "heldTake": "../../etc/passwd"}, auth=ALEX)
    assert bad.status_code == 422
    assert bad.json()["error"] == "heldTake: not a ticket of a hold take"
    assert len(channels.requests) == 1


def test_a_cross_site_hold_is_403_and_never_reaches_channels(client, channels) -> None:
    for call in (
        lambda: client.post(
            HELD, json={"text": "hi"}, auth=ALEX, headers={"Origin": "https://evil.example"}
        ),
        lambda: client.post(
            HELD + "/take", json={}, auth=ALEX, headers={"Origin": "https://evil.example"}
        ),
        lambda: client.request(
            "DELETE", HELD + "/h1", auth=ALEX, headers={"Origin": "https://evil.example"}
        ),
    ):
        assert call().status_code == 403
    assert channels.requests == []


def test_the_hold_routes_need_the_sign_in(client) -> None:
    assert client.get(HELD, auth=bad_cookie()).status_code == 401
    assert client.post(HELD, json={"text": "hi"}, auth=bad_cookie()).status_code == 401
    assert client.post(HELD + "/take", json={}, auth=bad_cookie()).status_code == 401
    assert client.request("DELETE", HELD + "/h1", auth=bad_cookie()).status_code == 401


def test_an_unknown_person_has_no_hold(client, channels) -> None:
    assert client.get("/api/v1/chat/nobody/held", auth=ALEX).status_code == 403
    assert channels.requests == []


# --- the draft ----------------------------------------------------------------

DRAFT = "/api/v1/chat/alex/draft"
DRAFT_ROW = {"text": "half a message", "at": "2026-11-14T10:00:00+00:00"}


def test_the_composer_draft_is_read_and_kept(client, channels) -> None:
    channels.draft = httpx.Response(200, json=DRAFT_ROW)
    read = client.get(DRAFT, auth=ALEX)
    saved = client.post(DRAFT, json={"text": "half a message"}, auth=ALEX)
    assert read.status_code == 200
    assert read.json() == DRAFT_ROW
    assert saved.json() == DRAFT_ROW
    assert channels.requests[0].url.path == viewer_channels.DRAFT_PATH
    assert dict(channels.requests[0].url.params) == {"person": "alex"}
    assert json.loads(channels.bodies[1]) == {"person": "alex", "text": "half a message"}


def test_an_empty_composer_clears_the_draft(client, channels) -> None:
    channels.draft = httpx.Response(200, json={"text": "", "at": None})
    response = client.post(DRAFT, json={"text": "   "}, auth=ALEX)
    assert response.status_code == 200
    assert response.json() == {"text": "", "at": ""}
    # Whitespace alone is no draft: core gets the empty text, which clears it.
    assert json.loads(channels.bodies[0]) == {"person": "alex", "text": ""}


def test_the_draft_of_a_workspace_is_its_own(client, channels) -> None:
    channels.draft = httpx.Response(200, json=DRAFT_ROW)
    client.post(DRAFT, json={"text": "later", "workspace": "solar"}, auth=ALEX)
    client.get(DRAFT + "?workspace=solar", auth=ALEX)
    assert json.loads(channels.bodies[0]) == {
        "person": "alex",
        "workspace": "solar",
        "text": "later",
    }
    assert dict(channels.requests[1].url.params) == {"person": "alex", "workspace": "solar"}


def test_a_draft_over_the_cap_is_422_and_never_reaches_channels(client, channels) -> None:
    response = client.post(DRAFT, json={"text": "x" * (chat.MAX_TEXT_CHARS + 1)}, auth=ALEX)
    assert response.status_code == 422
    assert channels.requests == []


def test_a_cross_site_draft_is_403_and_never_reaches_channels(client, channels) -> None:
    response = client.post(
        DRAFT, json={"text": "hi"}, auth=ALEX, headers={"Origin": "https://evil.example"}
    )
    assert response.status_code == 403
    assert channels.requests == []


def test_the_draft_routes_need_the_sign_in(client) -> None:
    assert client.get(DRAFT, auth=bad_cookie()).status_code == 401
    assert client.post(DRAFT, json={"text": "hi"}, auth=bad_cookie()).status_code == 401


def test_an_unknown_person_has_no_draft(client, channels) -> None:
    assert client.get("/api/v1/chat/nobody/draft", auth=ALEX).status_code == 403
    assert channels.requests == []
