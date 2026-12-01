"""Offline tests for the chat socket of the viewer.

Channels and core are each a ``httpx.MockTransport``. The tests cover the
reach rule of every thread (the main chat of a person, a personal workspace, a
shared workspace, a guest, and a core that cannot be asked), the events a turn
pushes to another screen of the same thread, the thread that gets none of
them, and the hub itself.
"""

from __future__ import annotations

import asyncio
import textwrap

import httpx
import pytest
from conftest import bad_cookie, core_stamp, signed_in
from joshua_gateway import viewer, viewer_channels, viewer_stream
from joshua_gateway.viewer_api import stream
from joshua_shared import config
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

ALEX = signed_in("alex")
SAM = signed_in("sam")
GUS = signed_in("gus")
# A person id core allows and the chat routes do not: it starts with a digit.
SEVEN = signed_in("7th")

CONFIG = textwrap.dedent("""\
    name: Test
    timezone: America/New_York
    people:
      - id: alex
        name: Alex
      - id: sam
        name: Sam
      - id: gus
        name: Gus
        role: guest
      - id: 7th
        name: Seven
    viewer:
      enabled: true
      users:
        alex: ${VIEWER_PW_ALEX:-}
        sam: ${VIEWER_PW_SAM:-}
        gus: ${VIEWER_PW_GUS:-}
        7th: ${VIEWER_PW_SEVEN:-}
    """)

FRAMES = (
    'event: accepted\ndata: {"turn_id": "t-1"}\n\n'
    'event: delta\ndata: {"text": "Hel"}\n\n'
    'event: done\ndata: {"turn_id": "t-1", "text": "Hello", "tools": ["recall"]}\n\n'
)
# A turn whose message carries one file: core says that the file is filed and
# ready to serve, with the row it belongs to and the path it is filed under.
FILE_FRAMES = (
    'event: accepted\ndata: {"turn_id": "t-1"}\n\n'
    'event: attachment\ndata: {"message_id": 42, "attachment_id": 0,'
    ' "path": "wiki/attachments/2026/11/plant-d7e122.jpg", "name": "IMG_1.jpg",'
    ' "mime": "image/jpeg", "size": 51234}\n\n'
    'event: done\ndata: {"turn_id": "t-1", "text": "A nice plant"}\n\n'
)
TURNS = "/api/v1/chat/alex/turns"
SOCKET = "/api/v1/chat/alex/stream"

# The workspace core answers with: a shared one, which both people reach.
SHARED = {"id": "w-shared", "slug": "plan", "shared": True, "title": "Plan"}


def cookie(session) -> dict[str, str]:
    """The session cookie as a header: a socket carries it as a page does."""
    return {"Cookie": f"joshua_session={session.token}"}


class Channels:
    """The fake channels: it streams one finished turn, ``frames``."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.frames = FRAMES

    def handler(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.requests.append(request)
        if request.url.path == viewer_channels.TRANSCRIPT_PATH:
            return httpx.Response(200, json={"messages": []})
        return httpx.Response(200, text=self.frames)


class Core:
    """The fake core: it answers the workspace read of the reach rule."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.answer = httpx.Response(200, json=SHARED)
        self.unreachable = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.unreachable:
            raise httpx.ConnectError("no route")
        self.requests.append(request)
        return self.answer


@pytest.fixture
def channels() -> Channels:
    return Channels()


@pytest.fixture
def core() -> Core:
    return Core()


@pytest.fixture
def client(monkeypatch, tmp_path, channels, core) -> TestClient:
    (tmp_path / "data" / "wiki").mkdir(parents=True)
    cfg_path = tmp_path / "joshua.yaml"
    cfg_path.write_text(CONFIG)
    monkeypatch.setenv(config.CONFIG_ENV_VAR, str(cfg_path))
    monkeypatch.setenv("JOSHUA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CHANNELS_URL", "http://channels.test")
    monkeypatch.setenv("CORE_URL", "http://core.test")
    monkeypatch.setenv("JOSHUA_TOKEN_VIEWER", "viewer-token")
    core_stamp(monkeypatch)

    def from_env(env=None):
        return viewer_channels.ChannelsClient(
            "http://channels.test",
            "viewer-token",
            viewer_channels.ChatSettings(),
            transport=httpx.MockTransport(channels.handler),
        )

    monkeypatch.setattr(viewer_channels, "from_env", from_env)
    real = stream.FleetClient

    def fleet(base, token, timeout=15.0, **kwargs):
        return real(base, token, timeout, transport=httpx.MockTransport(core.handler))

    monkeypatch.setattr(stream, "FleetClient", fleet)
    # Each test starts with an empty hub, whatever another test left in it.
    monkeypatch.setattr(viewer_stream, "_HUB", viewer_stream.Hub())
    return TestClient(viewer.build_app())


def refused(client: TestClient, path: str, headers: dict[str, str]) -> int:
    """The close code of a connection the reach rule refuses."""
    with pytest.raises(WebSocketDisconnect) as refusal:  # noqa: PT012 — connect, then close
        with client.websocket_connect(path, headers=headers):
            pass
    return refusal.value.code


def events_of(socket, count: int) -> list[dict]:
    """The next ``count`` events, with ``open`` and ``ping`` left out."""
    found: list[dict] = []
    while len(found) < count:
        payload = socket.receive_json()
        if payload["type"] not in ("open", "ping"):
            found.append(payload)
    return found


# -- the reach rule ---------------------------------------------------------


def test_a_person_reaches_their_own_main_chat(client) -> None:
    with client.websocket_connect(SOCKET, headers=cookie(ALEX)) as socket:
        opened = socket.receive_json()
    assert opened["type"] == "open"
    assert opened["v"] == viewer_stream.EVENT_VERSION
    assert opened["chat"] == "alex"
    assert opened["workspace"] is None
    assert opened["row"] is None


def test_the_main_chat_of_another_person_is_refused(client) -> None:
    """The socket acts for the person of its path, as every chat route does, so
    another id is refused whether Joshua knows it or not."""
    assert refused(client, SOCKET, cookie(SAM)) == stream.NOT_YOURS
    assert refused(client, "/api/v1/chat/zed/stream", cookie(ALEX)) == stream.NOT_YOURS


def test_a_person_the_chat_routes_do_not_know_is_refused(client) -> None:
    """A person whose id the chat routes do not take reaches no thread: the
    history route answers 404 for it, and the socket closes with the same."""
    assert refused(client, "/api/v1/chat/7th/stream", cookie(SEVEN)) == stream.UNKNOWN_PERSON


def test_a_connection_with_no_session_is_refused(client) -> None:
    assert refused(client, SOCKET, cookie(bad_cookie())) == stream.NO_SESSION


def test_a_shared_workspace_is_open_to_each_person_of_it(client, core) -> None:
    """Core says whose a workspace is: the viewer asks it as the person who
    signed in, and a workspace core gives them is open here."""
    with client.websocket_connect(f"{SOCKET}?workspace=w-shared", headers=cookie(ALEX)) as socket:
        opened = socket.receive_json()
    assert opened["workspace"] == "w-shared"
    call = core.requests[0]
    assert call.url.path == "/v1/workspaces/w-shared"
    assert call.url.params["person"] == "alex"
    assert call.headers["authorization"] == "Bearer viewer-token"


def test_a_workspace_that_is_not_the_persons_is_refused(client, core) -> None:
    """A personal workspace belongs to its owner alone, and a shared one to the
    people of it: core answers 404 for anyone else, and the socket closes."""
    core.answer = httpx.Response(404, json={"error": "not found"})
    assert refused(client, f"{SOCKET}?workspace=sam/notes", cookie(ALEX)) == stream.NOT_YOURS
    assert core.requests[0].url.path == "/v1/workspaces/sam/notes"


def test_a_guest_reaches_no_workspace_and_reaches_their_own_chat(client, core) -> None:
    """Workspaces are for members, as the workspace routes have it, so a guest
    is refused before core is asked. Their own main chat is theirs."""
    guest = "/api/v1/chat/gus/stream"
    assert refused(client, f"{guest}?workspace=w-shared", cookie(GUS)) == stream.NOT_YOURS
    assert core.requests == []
    with client.websocket_connect(guest, headers=cookie(GUS)) as socket:
        assert socket.receive_json()["type"] == "open"


def test_a_workspace_value_that_is_not_a_ref_is_refused(client, core) -> None:
    assert refused(client, f"{SOCKET}?workspace=a/b/c", cookie(ALEX)) == stream.BAD_WORKSPACE
    assert core.requests == []


def test_a_core_that_does_not_answer_refuses_the_socket(client, core) -> None:
    """The rule cannot be checked, so the socket closes and the screen polls,
    as a browser with no socket does."""
    core.unreachable = True
    assert refused(client, f"{SOCKET}?workspace=w-shared", cookie(ALEX)) == stream.UNREACHABLE


def test_no_core_url_refuses_a_workspace_socket(client, monkeypatch) -> None:
    monkeypatch.delenv("CORE_URL")
    assert refused(client, f"{SOCKET}?workspace=w-shared", cookie(ALEX)) == stream.UNREACHABLE


# -- the rows of a turn -----------------------------------------------------


def test_a_turn_pushes_its_rows_to_another_screen_of_the_thread(client) -> None:
    """The other screen of the thread sees the message and the answer with no
    call of its own: the person's row, each chunk, and the finished answer."""
    with client.websocket_connect(SOCKET, headers=cookie(ALEX)) as socket:
        answer = client.post(
            TURNS, json={"text": "hello"}, auth=ALEX, headers={"X-Joshua-Client": "screen-one"}
        )
        assert answer.status_code == 200
        message, delta, done = events_of(socket, 3)
    assert message["type"] == "message"
    assert message["chat"] == "alex"
    assert message["workspace"] is None
    assert message["turnId"] == "t-1"
    assert message["client"] == "screen-one"
    assert message["row"]["role"] == "person"
    assert message["row"]["text"] == "hello"
    assert message["row"]["who"] == "Alex"
    assert message["row"]["at"] != ""
    assert delta["type"] == "delta"
    assert delta["row"] == {
        "role": "joshua",
        "text": "Hel",
        "status": "ok",
        "at": delta["row"]["at"],
        "turnId": "t-1",
    }
    assert done["type"] == "done"
    assert done["row"]["text"] == "Hello"
    assert done["row"]["tools"] == ["recall"]
    # A row carries no id: the transcript gives it, and the screen reconciles
    # the live row with the page it reads next.
    assert "id" not in done["row"]


def test_a_file_that_is_ready_reaches_the_screens_of_the_thread(client, channels) -> None:
    """The file of the message is filed and can be served, so every screen of
    the thread hears of it and shows the picture in place of its placeholder,
    with no reload. The event carries an address of the viewer: the frame of
    core names a stored path, and no answer of the viewer does."""
    channels.frames = FILE_FRAMES
    with client.websocket_connect(SOCKET, headers=cookie(ALEX)) as socket:
        answer = client.post(
            TURNS, json={"text": "look"}, auth=ALEX, headers={"X-Joshua-Client": "screen-one"}
        )
        assert answer.status_code == 200
        message, ready, done = events_of(socket, 3)
    assert message["type"] == "message"
    assert ready["type"] == "attachment"
    assert ready["chat"] == "alex"
    assert ready["turnId"] == "t-1"
    assert ready["client"] == "screen-one"
    assert ready["row"] is None
    assert ready["file"] == {
        "messageId": 42,
        "attachmentId": 0,
        "name": "IMG_1.jpg",
        "mime": "image/jpeg",
        "size": 51234,
        "url": "/api/v1/files/wiki/attachments/2026/11/plant-d7e122.jpg",
    }
    assert done["type"] == "done"
    # The stream of the turn leaves the frame out, so the browser reads no path.
    assert "event: attachment" not in answer.text
    assert "wiki/attachments" not in answer.text


def test_the_file_of_another_person_reaches_no_screen(client, channels) -> None:
    """The viewer serves the files of the person who signed in, so a path it
    cannot serve publishes nothing: the screen keeps its placeholder."""
    channels.frames = FILE_FRAMES.replace(
        "wiki/attachments/2026/11/plant-d7e122.jpg",
        "people/sam/attachments/2026/11/plant.jpg",
    )
    with client.websocket_connect(SOCKET, headers=cookie(ALEX)) as socket:
        client.post(TURNS, json={"text": "look"}, auth=ALEX)
        message, done = events_of(socket, 2)
    assert [message["type"], done["type"]] == ["message", "done"]


def test_a_turn_of_a_workspace_reaches_the_screens_of_that_workspace(client) -> None:
    with client.websocket_connect(f"{SOCKET}?workspace=w-shared", headers=cookie(ALEX)) as socket:
        client.post(TURNS, json={"text": "hi", "workspace": "w-shared"}, auth=ALEX)
        (message,) = events_of(socket, 1)
    assert message["workspace"] == "w-shared"
    assert message["row"]["text"] == "hi"


def test_a_screen_that_opened_a_workspace_by_slug_gets_the_rows_of_its_id(client) -> None:
    """The socket holds the ref it was opened with and the id core resolved for
    it, so a turn that names the workspace the other way reaches the screen."""
    with client.websocket_connect(f"{SOCKET}?workspace=plan", headers=cookie(ALEX)) as socket:
        client.post(TURNS, json={"text": "hi", "workspace": "w-shared"}, auth=ALEX)
        (message,) = events_of(socket, 1)
    assert message["row"]["text"] == "hi"


def test_a_screen_of_another_thread_gets_no_rows(client) -> None:
    """A turn of a workspace never reaches the main chat of the person: the
    first event of that screen is the row of its own thread."""
    with client.websocket_connect(SOCKET, headers=cookie(ALEX)) as socket:
        client.post(TURNS, json={"text": "in the workspace", "workspace": "w-shared"}, auth=ALEX)
        client.post(TURNS, json={"text": "in the main chat"}, auth=ALEX)
        (message,) = events_of(socket, 1)
    assert message["row"]["text"] == "in the main chat"


def test_a_turn_with_no_usable_client_id_names_no_screen(client) -> None:
    """The header is the browser's own, so a turn with none, or with a value
    that is not an id, still publishes: every screen then shows the row."""
    with client.websocket_connect(SOCKET, headers=cookie(ALEX)) as socket:
        client.post(TURNS, json={"text": "one"}, auth=ALEX)
        client.post(TURNS, json={"text": "two"}, auth=ALEX, headers={"X-Joshua-Client": "a b c"})
        first, second = events_of(socket, 1) + events_of(socket, 1)
    assert first["client"] == ""
    assert second["client"] == ""


def test_the_socket_leaves_the_hub_when_the_screen_closes_it(client) -> None:
    with client.websocket_connect(SOCKET, headers=cookie(ALEX)) as socket:
        socket.receive_json()
        assert viewer_stream.hub().count("person:alex") == 1
    assert viewer_stream.hub().count("person:alex") == 0


# -- the hub ----------------------------------------------------------------


def test_the_hub_offers_an_event_to_every_socket_of_the_key() -> None:
    hub = viewer_stream.Hub()
    one = hub.subscribe("workspace:w-1", "workspace:plan")
    two = hub.subscribe("workspace:w-1")
    assert hub.publish("workspace:w-1", {"type": "message"}) == 2
    assert hub.publish("workspace:plan", {"type": "message"}) == 1
    assert hub.publish("person:alex", {"type": "message"}) == 0
    hub.drop(one)
    hub.drop(two)
    assert hub.count("workspace:w-1") == 0
    assert hub.count("workspace:plan") == 0


async def test_a_socket_that_falls_behind_is_closed() -> None:
    """A screen that does not read loses the socket after ``QUEUE_MAX`` events,
    and reads the rows it missed from the history route on its reconnect."""
    hub = viewer_stream.Hub()
    subscriber = hub.subscribe("person:alex")
    for _ in range(viewer_stream.QUEUE_MAX + 5):
        hub.publish("person:alex", {"type": "delta"})
    seen = 0
    while await subscriber.get() is not None:
        seen += 1
    assert seen == viewer_stream.QUEUE_MAX


async def test_a_feed_publishes_nothing_before_the_turn_has_an_id(monkeypatch) -> None:
    """A frame that arrives before ``accepted`` names no turn, so the feed
    holds it back: a screen hears of the turn when it has an id."""
    hub = viewer_stream.Hub()
    monkeypatch.setattr(viewer_stream, "_HUB", hub)
    subscriber = hub.subscribe("person:alex")
    feed = viewer_stream.ThreadFeed("alex", "Alex", "hi", "", "screen-one")
    feed.frame("delta", {"text": "x"})
    feed.frame("error", {"message": "gone"})
    feed.frame("accepted", {"turn_id": "t-9"})
    first = await subscriber.get()
    assert first is not None
    assert first["type"] == "message"
    assert first["turnId"] == "t-9"
    subscriber.close()
    assert await subscriber.get() is None


# -- the running charm ------------------------------------------------------


async def test_the_watcher_sends_the_charm_that_changed_and_nothing_else(monkeypatch) -> None:
    """The socket reads the charm of its thread and offers one ``status`` event
    for each change: the same charm twice is one event, a read that core did
    not answer is none, and the charm that has gone is a null ``running``."""
    charm = {"label": "Waiting on the developer run", "since": "2026-01-01T10:00:00+00:00"}
    reads = [charm, dict(charm), stream._UNREAD, None, None]

    async def answers(person: str, reference: str):
        return reads.pop(0) if reads else stream._UNREAD

    monkeypatch.setattr(stream, "_charm", answers)
    monkeypatch.setattr(stream, "CHARM_S", 0.0)
    hub = viewer_stream.Hub()
    subscriber = hub.subscribe("workspace:w-shared")
    watcher = asyncio.create_task(stream._watch_charm(subscriber, "alex", "plan", "w-shared"))
    first = await subscriber.get()
    gone = await subscriber.get()
    watcher.cancel()
    assert first is not None and gone is not None
    assert first["type"] == "status" and first["running"] == charm
    assert first["workspace"] == "w-shared" and first["row"] is None
    assert gone["type"] == "status" and gone["running"] is None


def test_a_workspace_screen_gets_the_charm_of_its_thread(client, core, monkeypatch) -> None:
    """A long job of the workspace runs, so the socket of that thread says so
    with no call of the screen's own."""
    monkeypatch.setattr(stream, "CHARM_S", 0.01)
    core.answer = httpx.Response(200, json={**SHARED, "running": {"label": "Still thinking"}})
    with client.websocket_connect(f"{SOCKET}?workspace=plan", headers=cookie(ALEX)) as socket:
        (status,) = events_of(socket, 1)
    assert status["type"] == "status"
    assert status["running"] == {"label": "Still thinking"}
