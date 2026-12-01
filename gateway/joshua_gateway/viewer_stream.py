"""The hub of the chat socket: it pushes each new row of a thread to its clients.

One chat screen holds one socket (``viewer_api.stream``), and every socket of
one thread is a subscriber of that thread's key here: ``person:<id>`` for the
main chat of a person, ``workspace:<ref>`` for a workspace thread. The turn
route of the viewer (``viewer_api.chat``) is the one publisher: as it relays
the frames of a turn from channels to the browser that sent it, it also
publishes the rows of that turn here, so every other screen of the thread
sees the message and the answer as they arrive and polls for neither.

The event shape is in ``docs/contracts.md``. Every event carries the version,
its type, the chat (the person whose thread it is) and the workspace id, the
turn id, the client that wrote the turn, and the row:

    {"v": 1, "type": "delta", "chat": "alex", "workspace": "w-1",
     "turnId": "t-0a1b2c", "client": "c-7f3", "row": {…}}

A row is the shape of a history row without its id: the transcript gives the
id, and this socket never waits for it. ``message`` carries the person's row,
``delta`` one chunk of Joshua's answer, ``done`` the answer as it stands in
the transcript, and ``error`` the row that failed. ``open`` and ``ping`` carry
no row.

``attachment`` carries no row either. It says that one file of a message is
ready to serve, and it has ``file`` instead:

    {"v": 1, "type": "attachment", "chat": "alex", "workspace": null,
     "turnId": "t-0a1b2c", "client": "c-7f3",
     "row": null,
     "file": {"messageId": 42, "attachmentId": 0, "name": "IMG_1.jpg",
              "mime": "image/jpeg", "size": 51234,
              "url": "/api/v1/files/wiki/attachments/2026/11/plant-d7e122.jpg"}}

A screen that shows a placeholder for that file swaps it for the picture. The
event reaches the screen that wrote the turn too: the placeholder of a sent
file is on that screen as well, after a reload.

``status`` carries no row either. It is the running charm of a workspace
thread: one long job of the workspace has started and has not ended
(``core/joshua_core/workspace_jobs.py``). Core owns the charm and calls no
screen, so the socket of the thread reads it from core and offers this event
when it changes (``viewer_api.stream``). It has ``running``, the charm or null:

    {"v": 1, "type": "status", "chat": "", "workspace": "w-1",
     "turnId": "", "client": "", "row": null,
     "running": {"label": "Joshua is still thinking", "since": "2026-12-01T09:00:00+00:00"}}

A screen of that thread shows the line at the bottom of it until the event
that carries ``null``.

The hub is in this process and holds no history: it forgets an event as soon
as it has offered it. A client that was away reads what it missed from the
history route, so no message is lost, and a client whose queue is full loses
the socket and does the same on the reconnect. A dropped event never touches
the turn, which runs in core.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from joshua_shared.log import get_logger

logger = get_logger("viewer.stream")

# The version of the event shape. A reader that does not know a version
# ignores the event.
EVENT_VERSION = 1

# One slow client holds at most this many events. A client that falls behind
# loses the socket and reads the rows it missed from the history route.
QUEUE_MAX = 256

# The id of the client that sent a turn, as the browser gives it: the writer's
# own screen knows its events by it and shows them once.
CLIENT_HEADER = "X-Joshua-Client"

# The event of the running charm of a thread. It is the one event that carries
# ``running``, and it carries it even when the charm is gone (``null``).
STATUS = "status"


def thread_key(person: str, workspace: str = "") -> str:
    """The key of one thread: a workspace, or the main chat of a person.

    The chat screen names a workspace by its id, so the id is the key of a
    workspace thread. A socket also subscribes to the ref it was opened with
    (``viewer_api.stream``), so a turn that names the workspace by a slug
    reaches the same screens.
    """
    return f"workspace:{workspace}" if workspace else f"person:{person}"


def now_iso() -> str:
    """The time of a row the socket builds, as the history route writes one."""
    return datetime.now(UTC).isoformat()


def event(
    kind: str,
    *,
    person: str,
    workspace: str = "",
    turn_id: str = "",
    client: str = "",
    row: dict[str, Any] | None = None,
    file: dict[str, Any] | None = None,
    running: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One event of the chat socket, in the shape of ``docs/contracts.md``.

    ``file`` is on an ``attachment`` event alone, and no other event carries
    the key. ``running`` is on a :data:`STATUS` event alone, which always
    carries it: ``null`` says that the charm is gone.
    """
    payload: dict[str, Any] = {
        "v": EVENT_VERSION,
        "type": kind,
        "chat": person,
        "workspace": workspace or None,
        "turnId": turn_id,
        "client": client,
        "row": row,
    }
    if file is not None:
        payload["file"] = file
    if kind == STATUS:
        payload["running"] = running
    return payload


class Subscriber:
    """One open socket. It reads the events of every key it holds."""

    def __init__(self, keys: tuple[str, ...]) -> None:
        self.keys = keys
        self._closed = False
        # One slot over the limit, kept for the sentinel of ``close``, so a
        # client that is behind can always be ended.
        self._queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(QUEUE_MAX + 1)

    def offer(self, payload: dict[str, Any]) -> None:
        """Put one event in this client's queue, or end it when it is full."""
        if self._closed:
            return
        if self._queue.qsize() >= QUEUE_MAX:
            logger.info({"message": "chat socket is behind; closing it", "keys": list(self.keys)})
            self.close()
            return
        self._queue.put_nowait(payload)

    def close(self) -> None:
        """End ``events()``. The handler then closes the socket."""
        if self._closed:
            return
        self._closed = True
        self._queue.put_nowait(None)

    async def get(self) -> dict[str, Any] | None:
        """The next event of this client, or None once it is closed."""
        return await self._queue.get()


class Hub:
    """The subscribers of each thread key, and the publish that reaches them."""

    def __init__(self) -> None:
        self._keyed: dict[str, set[Subscriber]] = {}

    def subscribe(self, *keys: str) -> Subscriber:
        subscriber = Subscriber(tuple(keys))
        for key in keys:
            self._keyed.setdefault(key, set()).add(subscriber)
        return subscriber

    def drop(self, subscriber: Subscriber) -> None:
        for key in subscriber.keys:
            clients = self._keyed.get(key)
            if clients is None:
                continue
            clients.discard(subscriber)
            if not clients:
                del self._keyed[key]

    def count(self, key: str) -> int:
        """How many sockets hold ``key``."""
        return len(self._keyed.get(key, ()))

    def publish(self, key: str, payload: dict[str, Any]) -> int:
        """Offer one event to every socket of ``key``. Return how many got it."""
        clients = list(self._keyed.get(key, ()))
        for client in clients:
            client.offer(payload)
        return len(clients)


_HUB = Hub()


def hub() -> Hub:
    """The hub of this process."""
    return _HUB


class ThreadFeed:
    """The publisher of one turn: it maps the frames of the turn to events.

    The turn route builds one for every turn it runs and hands each frame of
    channels to :meth:`frame`. The person's row goes out with ``accepted``,
    when the turn has an id, and Joshua's row follows it chunk by chunk.
    :meth:`ready` carries the file of the message, once it is ready to serve.
    """

    def __init__(self, person: str, who: str, text: str, workspace: str, client: str = "") -> None:
        self.key = thread_key(person, workspace)
        self._person = person
        self._who = who
        self._text = text
        self._workspace = workspace
        self._client = client
        self._turn_id = ""

    def _event(self, kind: str, row: dict[str, Any] | None) -> dict[str, Any]:
        return event(
            kind,
            person=self._person,
            workspace=self._workspace,
            turn_id=self._turn_id,
            client=self._client,
            row=row,
        )

    def _send(self, kind: str, row: dict[str, Any] | None) -> None:
        hub().publish(self.key, self._event(kind, row))

    def ready(self, file: dict[str, Any]) -> None:
        """Publish that one file of this turn's message is ready to serve.

        The turn route maps the frame of channels to the address of the file
        before it calls this, so the event carries an address of the viewer and
        never a stored path.
        """
        hub().publish(
            self.key,
            event(
                "attachment",
                person=self._person,
                workspace=self._workspace,
                turn_id=self._turn_id,
                client=self._client,
                file=file,
            ),
        )

    def frame(self, name: str, data: Any) -> None:
        """Publish what one frame of the turn says. An unknown frame is ignored."""
        body = data if isinstance(data, dict) else {}
        if name == "accepted":
            turn_id = body.get("turn_id")
            self._turn_id = turn_id if isinstance(turn_id, str) else ""
            row: dict[str, Any] = {
                "role": "person",
                "text": self._text,
                "status": "ok",
                "at": now_iso(),
                "turnId": self._turn_id,
            }
            if self._who:
                row["who"] = self._who
            self._send("message", row)
            return
        if not self._turn_id:
            # Nothing has an id yet: channels refused the turn, or the stream
            # broke before the first frame.
            return
        if name == "delta":
            text = body.get("text")
            self._send(
                "delta",
                {
                    "role": "joshua",
                    "text": text if isinstance(text, str) else "",
                    "status": "ok",
                    "at": now_iso(),
                    "turnId": self._turn_id,
                },
            )
        elif name == "done":
            text = body.get("text")
            tools = body.get("tools")
            row = {
                "role": "joshua",
                "text": text if isinstance(text, str) else "",
                "status": "ok",
                "at": now_iso(),
                "turnId": self._turn_id,
            }
            if isinstance(tools, list):
                row["tools"] = [tool for tool in tools if isinstance(tool, str)]
            self._send("done", row)
        elif name == "error":
            message = body.get("message")
            self._send(
                "error",
                {
                    "role": "joshua",
                    "text": "",
                    "status": "failed",
                    "at": now_iso(),
                    "turnId": self._turn_id,
                    "error": message if isinstance(message, str) else "",
                },
            )
