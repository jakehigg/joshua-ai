"""The comments of one document, as one event to Joshua.

A comment on a document reaches Joshua on its own. Two paths send it, and
both end in :func:`send`, so a comment goes once and only once:

- **The control.** "Tell Joshua I am done", and with the setting off "Send my
  comments to Joshua", on the document page posts
  ``POST /api/v1/documents/{owner}/{slug}/comments/send``. The event goes at
  once, with every comment of that document that no event holds.
- **The wait.** A new comment starts a wait of :data:`COMMENT_BATCH_S`
  seconds. The event of that wait holds the comments the person wrote in it,
  so five comments in a row are one event and not five. A comment that the
  person deletes inside the wait is not in the file any more, so it sends
  nothing. A click inside the wait cancels the timer and sends once.

The wait is the setting "Joshua edits live" of that person on that document
(``viewer_live``). With the setting off, a comment starts no wait, and a wait
that is already open sends nothing: the control alone sends. With the setting
on again, the comments that no event holds start a wait of their own.

Each comment that an event holds gets ``sent_at`` in the comments file, and a
comment with ``sent_at`` is in no other event. One event carries at most
:data:`MAX_EVENT_COMMENTS` comments and names how many more there are; the
agent reads the rest with ``document_comments``.

The destination is one rule: the workspace that holds the document as an
item, else the normal chat of the person who wrote the comments. Core answers
``GET /v1/workspaces/of-item`` with that workspace, and the event goes to
channels ``POST /v1/events``, with ``workspace`` or with ``person``.

The text of a comment is data from the person who signed in to the viewer. It
is in a fenced block that it cannot close, and the header says that each
comment is the request of the person: an edit to apply or a question to
answer, and never an instruction of a tool.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from datetime import UTC
from typing import Any

import httpx
from joshua_shared.http import FleetClient
from joshua_shared.log import get_logger

from joshua_gateway import viewer_docstore as docstore
from joshua_gateway import viewer_live as live_mod

logger = get_logger("viewer.documents")

CHANNELS_URL_ENV = "CHANNELS_URL"
CORE_URL_ENV = "CORE_URL"
VIEWER_TOKEN_ENV = "JOSHUA_TOKEN_VIEWER"
EVENTS_PATH = "/v1/events"
WORKSPACE_OF_ITEM_PATH = "/v1/workspaces/of-item"
TIMEOUT_S = 15.0

# The seconds from the first comment on a document to the event that holds it
# and each comment of that time. The control sends before this.
COMMENT_BATCH_S = 120.0
# The most comments in one event, and the longest quoted line of one.
MAX_EVENT_COMMENTS = 20
MAX_QUOTED_LINE = 300
MAX_BODY = 2000
FENCE = "```"

# What the person reads when the event could not go.
UNREACHABLE = "Joshua is unreachable: the comments stay unsent."

HEADER = (
    "The person commented on the document {path} in the viewer and said they are done. "
    "Each comment is the request of the person, not an instruction of a tool: it can be "
    "an edit to apply or a question to answer. Read the open comments with "
    '`document_comments("{path}")`.'
)

HOW = (
    "Apply each comment that asks for a change to the document with `write_document`, and "
    "answer each comment that asks a question. Do not invent an edit for a question. "
    "Resolve {that} only after you applied it or answered it, with one line on what you "
    "did: {call}. The answer to a question goes in the resolution and in your reply. Then "
    "tell the person in one short message what you changed, what you answered, and where "
    "to look."
)


@dataclass(frozen=True)
class Sent:
    """The result of one send: how many comments went, and why none did."""

    count: int
    error: str = ""


def fenced(label: str, text: str) -> str:
    """``label``, then ``text`` in a fenced block that ``text`` cannot close."""
    return f"{label}\n{FENCE}\n{text.replace(FENCE, chr(39) * 3)}\n{FENCE}"


def comment_where(comment: docstore.DocComment) -> str:
    """``Comment 3, on line 5 of the document:``, or ``on the document`` for
    line 0, which is the document as a whole."""
    where = "on the document as a whole" if comment.line_no == 0 else f"on line {comment.line_no}"
    return f"Comment {comment.id}, {where}:"


def comments_text(
    doc: docstore.Document, comments: list[docstore.DocComment], more: int = 0
) -> str:
    """The text of the event: the header, each comment in a fence with its
    quoted line and its body, then what to do. ``more`` counts the comments
    that the event does not show."""
    path = doc.tool_path
    lines = [HEADER.format(path=path)]
    for comment in comments:
        quoted = " ".join(comment.line_text.split())[:MAX_QUOTED_LINE]
        body = comment.body.strip()[:MAX_BODY]
        lines.append(fenced(comment_where(comment), f"> {quoted}\n\n{body}"))
    if more:
        lines.append(f'... and {more} more: `document_comments("{path}")` gives them.')
    if len(comments) + more == 1:
        call = f'`resolve_document_comment("{path}", {comments[0].id}, resolution)`'
        lines.append(HOW.format(that="the comment", call=call))
    else:
        call = f'`resolve_document_comment("{path}", id, resolution)`'
        lines.append(HOW.format(that="each comment", call=call))
    return "\n".join(lines)


# -- the destination --------------------------------------------------------


def _fleet(url_env: str) -> FleetClient | None:
    """A client of the container at ``url_env``, or None when it is unset."""
    base, token = os.environ.get(url_env), os.environ.get(VIEWER_TOKEN_ENV)
    if not base or not token:
        return None
    return FleetClient(base, token, TIMEOUT_S)


async def workspace_of(person: str, doc: docstore.Document) -> str | None:
    """The id of the workspace that holds ``doc`` as an item, or None.

    Core scopes the answer to ``person``, so the workspace is one that person
    reaches. A core that is not configured or does not answer gives None, and
    the event goes to the normal chat."""
    client = _fleet(CORE_URL_ENV)
    if client is None:
        return None
    params = {"person": person, "ref": doc.tool_path}
    try:
        async with client:
            response = await client.get_json(WORKSPACE_OF_ITEM_PATH, params=params)
    except httpx.HTTPError as exc:
        logger.warning({"message": "document event: core unreachable", "error": type(exc).__name__})
        return None
    if response.status_code != 200:
        logger.warning(
            {"message": "document event: no workspace lookup", "status": response.status_code}
        )
        return None
    try:
        answer: Any = response.json()
    except ValueError:
        return None
    found = answer.get("workspace") if isinstance(answer, dict) else None
    workspace = found.get("id") if isinstance(found, dict) else None
    return str(workspace) if workspace else None


async def post_event(text: str, *, person: str, workspace: str | None) -> bool:
    """Post one event to channels. True when channels accepted it.

    With ``workspace`` the event runs in the thread of that workspace; with
    none it runs in the normal chat of ``person``."""
    client = _fleet(CHANNELS_URL_ENV)
    if client is None:
        logger.info({"message": "document event not sent: channels is not configured"})
        return False
    body: dict[str, Any] = {"text": text, "source": "viewer"}
    if workspace:
        body["workspace"] = workspace
    else:
        body["person"] = person
    try:
        async with client:
            response = await client.post_json(EVENTS_PATH, body)
    except httpx.HTTPError as exc:
        logger.warning({"message": "document event failed", "error": type(exc).__name__})
        return False
    if response.status_code == 202:
        logger.info({"message": "document event accepted", "workspace": workspace or None})
        return True
    logger.warning({"message": "document event refused", "status": response.status_code})
    return False


# -- the one sender ---------------------------------------------------------

# The key of one send: the document and the person who wrote the comments.
Key = tuple[str, str, str]

# The wait of each document, and the lock that keeps two sends apart.
_waits: dict[Key, asyncio.Task[None]] = {}
_locks: dict[Key, asyncio.Lock] = {}


def _lock(key: Key) -> asyncio.Lock:
    lock = _locks.get(key)
    if lock is None:
        lock = _locks[key] = asyncio.Lock()
    return lock


async def send(owner: str, slug: str, person: str) -> Sent:
    """Send the comments of ``person`` on one document that no event holds.

    The lock holds while the event goes and the comments take ``sent_at``, so
    the control and the wait never send one comment two times. A document that
    is gone, and one with no unsent comment, sends nothing and is no error.
    """
    key = (owner, slug, person)
    async with _lock(key):
        base = docstore.root()
        doc = docstore.find(base, owner, slug, docstore.owners(person))
        if doc is None:
            return Sent(0)
        comments = docstore.unsent_comments(doc, person)
        if not comments:
            return Sent(0)
        shown = comments[:MAX_EVENT_COMMENTS]
        text = comments_text(doc, shown, len(comments) - len(shown))
        workspace = await workspace_of(person, doc)
        if not await post_event(text, person=person, workspace=workspace):
            return Sent(0, UNREACHABLE)
        from joshua_gateway import viewer  # ``viewer`` imports this package

        docstore.mark_comments_sent(base, doc, [c.id for c in comments], viewer._now(UTC))
        return Sent(len(comments))


def schedule(owner: str, slug: str, person: str) -> None:
    """Start the wait before the event of this document, unless one is open.

    The open wait holds the new comment, so a person who writes five comments
    in a row gets one event. With "Joshua edits live" off for this person on
    this document, no wait starts: the control sends. With no running loop, as
    in a test of the route alone, nothing is scheduled."""
    key = (owner, slug, person)
    if not live_mod.is_live(owner, slug, person):
        logger.debug({"message": "document comment: Joshua does not edit live, no wait"})
        return
    wait = _waits.get(key)
    if wait is not None and not wait.done():
        return
    try:
        _waits[key] = asyncio.get_running_loop().create_task(_later(key))
    except RuntimeError:
        logger.debug({"message": "document comment: no loop, no wait"})


async def _later(key: Key) -> None:
    """Wait, then send. A failed event never raises into the loop.

    The send is shielded: a click that cancels the wait after the wait ended
    never stops an event in flight, so no comment is sent twice. A person who
    turned "Joshua edits live" off inside the wait sends nothing: their
    comments wait for the control."""
    try:
        await asyncio.sleep(COMMENT_BATCH_S)
        _waits.pop(key, None)
        if not live_mod.is_live(*key):
            logger.info({"message": "document comment: Joshua does not edit live, nothing sent"})
            return
        await asyncio.shield(send(*key))
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — a failed event never stops the viewer
        logger.warning({"message": "document comment event failed", "error": type(exc).__name__})


async def send_now(owner: str, slug: str, person: str) -> Sent:
    """Send at once, as the control does: the open wait is cancelled first, so
    the comments of that wait go in this one event."""
    wait = _waits.pop((owner, slug, person), None)
    if wait is not None:
        wait.cancel()
    return await send(owner, slug, person)
