"""The chat socket of the viewer: the rows of a thread, as they arrive.

``GET /api/v1/chat/<person>/stream`` is a WebSocket. A chat screen opens one
for the thread it shows — the main chat of the person, or the workspace of the
``workspace`` query value — and the viewer pushes each new row of that thread
down it: the message of another person, and Joshua's answer chunk by chunk.
``viewer_stream`` has the hub and the event shape, and ``docs/contracts.md``
has the shape as a reference.

**The reach rule, on connect.** The socket carries no body and no token: the
credential is the session cookie, as on every other route of the viewer, and
the path must name the person who signed in. A thread is then reachable when:

- the main chat of a person: that person alone;
- a personal workspace: its owner alone;
- a shared workspace: each person of it.

The viewer asks core for the workspace as the signed-in person
(``GET /v1/workspaces/<ref>``), so the rule of a workspace is core's own: a
workspace that is neither theirs nor shared with them is not found, and this
route refuses the connection. A refusal closes the socket before it is
accepted, with a close code that says why:

| Code | Why |
|---|---|
| 4401 | nobody is signed in |
| 4403 | the chat of another person, or a workspace this person does not reach |
| 4404 | ``joshua.yaml`` does not know the person |
| 4422 | the ``workspace`` value is not a workspace ref |
| 4503 | the workspace could not be checked: no ``CORE_URL``, no token, or core did not answer |

A client that is refused falls back to the polling path of the history route,
which is the path of every browser with no socket.

A socket that is accepted gets one ``open`` event, then the events of its
thread, and a ``ping`` every ``PING_S`` seconds, so a proxy with a read
timeout keeps it open and a client with no event knows the line is dead. The
server reads nothing from the client: a frame from the browser is ignored, and
a close ends the socket.

**The running charm.** A workspace thread also carries one ``status`` event
whenever the running charm of the workspace changes: the line that says that
Joshua is still working on a long job, and ``null`` once the job has ended
(``core/joshua_core/workspace_jobs.py``). Core owns the charm and calls no
screen, so the socket reads it from core every :data:`CHARM_S` seconds and
sends what changed, down this one socket. A read that does not answer leaves
the charm as the screen has it.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from typing import Any

import httpx
from joshua_shared.config import Person, is_member
from joshua_shared.http import FleetClient
from joshua_shared.log import get_logger
from starlette.websockets import WebSocket, WebSocketDisconnect

from joshua_gateway import viewer_stream
from joshua_gateway.viewer_api.chat import WORKSPACE_REF, _known
from joshua_gateway.viewer_api.workspaces import (
    CORE_PATH,
    CORE_URL_ENV,
    TIMEOUT_S,
    VIEWER_TOKEN_ENV,
)

logger = get_logger("viewer.stream")

# A ``ping`` event goes out after this long with nothing to send.
PING_S = 25.0

# How long a workspace socket waits between two reads of the running charm of
# its thread. A job starts and ends in core, which calls no screen, so this is
# how late the charm of an open screen can be.
CHARM_S = 5.0

# The charm of a read that core did not answer. It is neither a charm nor the
# absence of one, so the socket sends nothing and asks again.
_UNREAD = object()

NO_SESSION = 4401
NOT_YOURS = 4403
UNKNOWN_PERSON = 4404
BAD_WORKSPACE = 4422
UNREACHABLE = 4503


async def _workspace(person: str, reference: str) -> dict[str, Any] | int:
    """The workspace ``reference`` names for ``person``, as core answers it.

    An int is the close code of a refusal: core did not give that person the
    workspace, or it could not be asked. The screen then polls, as a browser
    with no socket does.
    """
    base, token = os.environ.get(CORE_URL_ENV), os.environ.get(VIEWER_TOKEN_ENV)
    if not base or not token:
        return UNREACHABLE
    try:
        async with FleetClient(base, token, TIMEOUT_S) as client:
            response = await client.request(
                "GET", f"{CORE_PATH}/{reference}", params={"person": person}
            )
    except httpx.HTTPError as exc:
        logger.warning({"message": "chat socket: core unreachable", "error": type(exc).__name__})
        return UNREACHABLE
    if response.status_code != 200:
        return NOT_YOURS
    try:
        answer: Any = response.json()
    except ValueError:
        return UNREACHABLE
    return answer if isinstance(answer, dict) else UNREACHABLE


async def _workspace_id(person: str, reference: str) -> str | int:
    """The id of the workspace ``reference`` names for ``person``, or a code."""
    answer = await _workspace(person, reference)
    if isinstance(answer, int):
        return answer
    found = answer.get("id")
    return found if isinstance(found, str) and found else UNREACHABLE


async def _charm(person: str, reference: str) -> Any:
    """The running charm of a workspace, None when none runs, or :data:`_UNREAD`."""
    answer = await _workspace(person, reference)
    if isinstance(answer, int):
        return _UNREAD
    found = answer.get("running")
    return found if isinstance(found, dict) else None


async def _watch_charm(
    subscriber: viewer_stream.Subscriber, person: str, reference: str, workspace: str
) -> None:
    """Read the running charm of one workspace and send what changed.

    The loop offers the ``status`` event to this socket alone, so each screen
    of the thread reads its own charm and a read that failed costs no other
    screen anything. It starts with the charm unknown, so the first read sends
    what it finds, the charm of the thread or the absence of one.
    """
    last: Any = _UNREAD
    while True:
        await asyncio.sleep(CHARM_S)
        found = await _charm(person, reference)
        if found is _UNREAD or found == last:
            continue
        last = found
        subscriber.offer(
            viewer_stream.event(
                viewer_stream.STATUS, person=person, workspace=workspace, running=found
            )
        )


async def _keys(socket: WebSocket, person: Person) -> tuple[str, ...] | int:
    """The thread keys this socket may read, or the close code that refuses it.

    A workspace socket holds two keys: the id of the workspace, which the chat
    screen sends and a turn carries, and the ref it was opened with, so a turn
    that names the workspace by a slug reaches this screen too.
    """
    who = socket.path_params["person"]
    if who != person.id:
        logger.warning({"message": "chat socket refused: another person", "person": person.id})
        return NOT_YOURS
    if not _known(who):
        return UNKNOWN_PERSON
    reference = socket.query_params.get("workspace", "")
    if not reference:
        return (viewer_stream.thread_key(who),)
    if not WORKSPACE_REF.fullmatch(reference.strip()):
        return BAD_WORKSPACE
    reference = reference.strip()
    if not is_member(person.role):
        return NOT_YOURS
    found = await _workspace_id(who, reference)
    if isinstance(found, int):
        return found
    keys = {viewer_stream.thread_key(who, found), viewer_stream.thread_key(who, reference)}
    return tuple(sorted(keys))


async def _until_closed(socket: WebSocket) -> None:
    """Wait for the browser to go. Every frame it sends is ignored."""
    with contextlib.suppress(WebSocketDisconnect):
        while True:
            await socket.receive()


async def _push(
    socket: WebSocket, subscriber: viewer_stream.Subscriber, ping: dict[str, Any]
) -> None:
    """Send the events of the thread, with a ``ping`` while it is silent."""
    while True:
        try:
            payload = await asyncio.wait_for(subscriber.get(), PING_S)
        except TimeoutError:
            await socket.send_json(ping)
            continue
        if payload is None:
            return
        await socket.send_json(payload)


async def stream(socket: WebSocket) -> None:
    """Push the rows of one thread to one chat screen.

    The handler is not behind ``viewer._require_auth``, which wraps an HTTP
    handler: it authenticates the connection itself, with the same cookie and
    the same anonymous rule as every page.
    """
    from joshua_gateway.viewer import _authenticate  # ``viewer`` imports this package

    person = await _authenticate(socket)
    if person is None:
        await socket.close(NO_SESSION)
        return
    keys = await _keys(socket, person)
    if isinstance(keys, int):
        await socket.close(keys)
        return
    await socket.accept()
    workspace = socket.query_params.get("workspace", "").strip()
    opened = viewer_stream.event("open", person=person.id, workspace=workspace)
    subscriber = viewer_stream.hub().subscribe(*keys)
    logger.info({"message": "chat socket open", "person": person.id, "keys": list(keys)})
    await socket.send_json(opened)
    leaving = asyncio.create_task(_until_closed(socket), name="viewer-stream-reader")
    pushing = asyncio.create_task(
        _push(socket, subscriber, {**opened, "type": "ping"}), name="viewer-stream-push"
    )
    # Only a workspace thread has a running charm: the main chat of a person
    # holds no job of its own.
    watching = (
        [
            asyncio.create_task(
                _watch_charm(subscriber, person.id, workspace, workspace),
                name="viewer-stream-charm",
            )
        ]
        if workspace
        else []
    )
    try:
        await asyncio.wait({leaving, pushing}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        subscriber.close()
        viewer_stream.hub().drop(subscriber)
        for task in (leaving, pushing, *watching):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        with contextlib.suppress(Exception):
            await socket.close()
        logger.info({"message": "chat socket closed", "person": person.id})
