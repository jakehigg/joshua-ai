"""The channels → core inbound API: ``POST /v1/turns`` and ``/v1/turns/stream``.

One implementation for every channel. A ``TurnEvent`` resolves to a
(person, channel, conversation) triple, then either runs in the background and
delivers the reply through channels (``/v1/turns``) or runs inline and streams
the reply back over SSE (``/v1/turns/stream``).

``TurnService`` holds the resolution logic, the idempotency cache, and the
background-turn set. The two routes are thin wrappers that authenticate the
caller and call it.

A streamed turn runs in a task of its own, and the HTTP stream only reads
what that task puts on a queue. A client that closes the stream (a phone that
locks, a tab that closes, a proxy that times out) stops the reading and nothing
else: the turn goes on, and its reply lands in the transcript like the reply of
any other turn. The turn is cancelled only when the process shuts down. The
stream tells the client what happens, in these events: ``accepted`` (core has
the turn and it will finish), ``status`` (``queued`` while another turn of the
conversation runs, then ``running``), ``attachment`` (one file of the message
is described, filed, and ready to serve), ``delta``, ``done``, and ``error``.

A turn that passed ``inference.timeout_seconds`` ends with a ``done`` frame
whose text names the limit, and that frame carries ``"timed_out": true``. The
message of the person goes back to the hold of the thread as a dropped
message, so the client reads the words again and one action sends them.

An ``attachment`` event carries ``message_id`` (the transcript row of the
message), ``attachment_id`` (the place of the file in that row, counted from
``0``), and the ``path``, ``name``, ``mime``, and ``size`` of the file. A
client that holds a placeholder for the file shows the picture when it
arrives. Until then the file is in the pipeline: ``pending`` names it with no
path, because the describer renames it and may move it into the wiki.

Nothing on the client's side of the queue can fail the turn: ``put`` swallows
what it cannot deliver, and the engine does the same with the hooks it is
given. Each end of a streamed turn logs its own line with the ``turn_id``:
``client left a running turn`` and ``turn finished after the client left`` when
a client goes, ``stream turn cancelled`` on shutdown, and ``stream turn
failed`` when the turn itself raised.

``/v1/holds`` is the hold of a chat thread: the messages a person wrote while
a turn of that thread was still running. The hold lives here and not in the
page, so a reload or a closed tab never loses a message. ``POST`` adds one,
``GET`` lists them, ``DELETE`` takes one back before it goes, and
``POST /v1/holds/take`` empties the hold and returns its messages joined in
order, one per line, for a client that empties the hold by hand. The hold is a
table of the database (``held_message``), so a restart of core keeps every
waiting message. A workspace thread is one hold whichever way a call names the
workspace: ``_thread_channel`` resolves the ref after ``workspace:``, a slug
or an id, to the channel of that workspace.

**Core drains the hold, not the client.** The end of each turn of a thread
takes the oldest message of that thread's hold and runs it as the next turn,
and the end of that turn takes the next one: the queue empties in the order
the person wrote it, one turn at a time, with no client in the loop. A closed
tab, a phone asleep, and a browser with no socket therefore change nothing,
and the reply of each drained turn lands in the transcript, as the reply of a
turn whose stream the client left does. ``resume_holds`` does the same at
start, for a hold that was waiting when core stopped: no turn of the thread is
left to end, so the start of core drains it. A drained turn delivers to no
channel; the chat screen reads the replies from the transcript.

**A hold with no running turn behind it drains at once.** A client holds a
message because it believes a turn runs, and only core knows whether one does:
``POST /v1/holds`` therefore drains the thread itself when no turn of it runs.
A turn that core ran on its own — an event turn for a worker that finished, a
scheduled turn — is not a turn of the thread that the hold waits for, and
neither is a subagent in the background or the running charm of a long job of a
workspace, so a message that waits for one of those goes now and the session of
the conversation queues it behind the work that runs. A waiting message is
never left for a turn that will not come.

A held message waits as long as the turn of its thread runs, however long that
takes. ``core.hold_max_age_s`` is the age limit of a hold that no running turn
can take any more, and the end of each turn of a thread starts that clock
again. A message past the limit is dropped, and every answer of the hold
routes carries it in ``dropped`` with its full text, once, so the person gets
the words back and one action sends them again. A held message goes with the
next turn or it comes back; it is never lost.

A held message carries the files that came with it: channels lands a file
before it holds the message, and ``POST /v1/holds`` takes the stored
attachments beside the text. A client reads only the name and the type of
each, never a stored path. ``POST /v1/holds/take`` answers with a
``take_ticket`` when a taken message carried a file, and the next turn sends
that ticket as ``held_take``. Core keeps the ticket in memory for
``core.hold_max_age_s``, as long as a hold keeps a message, against the
channel and the person of the take, and redeems it once: an unknown, a used,
or a foreign ticket refuses the turn with ``unknown_hold_take``. The ticket is
the whole path from the browser to a stored file, so a turn can never name an
attachment of its own.

A message that arrives on a channel while a turn of that conversation runs is
folded in the same way: ``accept`` puts it in the fold of its conversation
instead of starting a second turn, and the end of the running turn sends
everything that waited as one turn, in order, one message per line. The fold
is per sender, so a group thread never puts the words of one person in the
mouth of another, and it carries the attachments of each folded message. A
folded message past the age limit is dropped, and the channel is sent the
text of each dropped message, so those words come back too.

``/v1/drafts`` is the other half of a composer: the text a person wrote and
did not send. ``GET`` reads the draft of one thread and person, and ``POST``
keeps it, or clears it with an empty text. A draft is private to its person,
in a shared workspace too, and it is dropped when it was not touched for
``core.draft_max_age_s``. A draft waits for the person; a held message waits
for the turn.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import monotonic
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from joshua_shared.contracts import Attachment, Chat, Handle, TurnEvent
from joshua_shared.fleet_auth import require_identity
from joshua_shared.log import get_logger
from pydantic import BaseModel, ConfigDict, Field

from joshua_core.delivery import Deliverer, is_ignore, workspace_delivery_target
from joshua_core.engine.types import FAILED_REPLY, TIMEOUT_ERROR
from joshua_core.engine.types import Attachment as EngineAttachment
from joshua_core.events import EventService
from joshua_core.store.models import Channel, Conversation, Person
from joshua_core.store.repo import WORKSPACE_CHANNEL_TYPE, Repo

logger = get_logger("turns")

# The prefix of a workspace channel id.
WORKSPACE_PREFIX = f"{WORKSPACE_CHANNEL_TYPE}:"

# Idempotency window: a message_id seen inside this many seconds is a duplicate.
SEEN_TTL_SECONDS = 900

# The reply core delivers when a turn raises. No detail leaks to the channel.
TURN_FAILED = FAILED_REPLY

# How many messages one thread may hold, and how long one of them may be.
# The hold is capped by size, not by time: a message waits as long as the turn
# of its thread runs.
HOLD_MAX = 20
HOLD_MAX_CHARS = 8000
# How long a message may wait once no running turn can take it, when the
# settings say nothing. ``core.hold_max_age_s`` is the setting.
HOLD_MAX_AGE_S = 86400.0

# How long a draft is kept, and how long one may be. ``core.draft_max_age_s``
# is the setting for the age.
DRAFT_MAX_AGE_S = 604800.0
DRAFT_MAX_CHARS = 8000

# What a channel is told about a folded message that waited too long. The text
# of each dropped message follows it, so the words are never lost.
HOLD_DROPPED = (
    "A message that arrived while I was working waited too long, so I did not run it. "
    "Here it is again — send it back to me if it still matters."
)


def dropped_notice(texts: list[str]) -> str:
    """The line a channel gets for the folded messages that waited too long,
    with the text of each one quoted under it."""
    quoted = [
        "\n".join(f"> {line}" for line in text.splitlines() or [""]) for text in texts if text
    ]
    return "\n\n".join([HOLD_DROPPED, *quoted])


class SeenCache:
    """Remember message ids for a short window so a retried post never re-runs.

    ``check_and_add`` marks an id seen and returns whether it was already there.
    Expired ids are purged on each call, so the cache stays small.
    """

    def __init__(self, ttl_seconds: int = SEEN_TTL_SECONDS) -> None:
        self._ttl = ttl_seconds
        self._seen: dict[str, float] = {}

    def _purge(self, now: float) -> None:
        cutoff = now - self._ttl
        for key in [k for k, seen_at in self._seen.items() if seen_at < cutoff]:
            del self._seen[key]

    def check_and_add(self, key: str) -> bool:
        now = monotonic()
        self._purge(now)
        if key in self._seen:
            return True
        self._seen[key] = now
        return False

    async def claim(self, key: str) -> bool:
        """True for the first claim of ``key`` in the window."""
        return not self.check_and_add(key)


class RepoMessageClaims:
    """The message ids of the window, in the database, so they survive a restart.

    A restart of channels re-reads the last minutes of iMessage, and a rollout
    restarts core at the same time, so a cache in memory forgets the messages
    that channels then posts again. A row in ``turn_message_seen`` does not.
    When the database fails, the claim falls back to a cache in memory: a
    message is never dropped because the claim could not be written.
    """

    def __init__(self, repo: Any, ttl_seconds: int = SEEN_TTL_SECONDS) -> None:
        self._repo = repo
        self._ttl = ttl_seconds
        self._fallback = SeenCache(ttl_seconds)

    async def claim(self, key: str) -> bool:
        try:
            return bool(await self._repo.claim_message(key, self._ttl))
        except Exception as exc:  # noqa: BLE001 — a claim never stops a turn
            logger.warning(
                {"message": "message claim fell back to memory", "error": type(exc).__name__}
            )
            return await self._fallback.claim(key)


def message_key(event: TurnEvent) -> str | None:
    """The key of an inbound message: the channel, the chat, and the platform id.

    A Telegram message id is unique only in its chat, so the id alone could
    match a message of another chat.
    """
    if not event.message_id:
        return None
    return f"{event.channel}\x1f{event.chat.id}\x1f{event.message_id}"


@dataclass
class HeldMessage:
    """One message that waits for the running turn of a thread to finish.

    ``attachments`` are the files channels landed for it. They go on the turn
    core runs for the message, and with a take of a client that empties the
    hold by hand, against the ticket of that take.
    ``person`` is who wrote it: the drain of a shared thread runs the message
    as that person's turn, and a client never reads the field.
    """

    id: str
    text: str
    at: str
    attachments: list[Attachment] = field(default_factory=list)
    person: str = ""

    @classmethod
    def of_row(cls, row: dict[str, Any]) -> HeldMessage:
        """One message from its ``held_message`` row."""
        held_at = row["held_at"]
        return cls(
            id=row["id"],
            text=row["text"] or "",
            at=held_at.isoformat() if hasattr(held_at, "isoformat") else str(held_at),
            attachments=[Attachment.model_validate(a) for a in row["attachments"] or []],
            person=row.get("person_id") or "",
        )

    def as_json(self) -> dict[str, Any]:
        """The message as a client reads it: the name and the type of each
        file, and no stored path."""
        answer: dict[str, Any] = {"id": self.id, "text": self.text, "at": self.at}
        if self.attachments:
            answer["attachments"] = [
                {"name": a.name or a.original_name or "", "mime": a.mime} for a in self.attachments
            ]
        return answer


def thread_key(channel: str, person: str) -> str:
    """The key of one thread and one person: the channel and who writes in it.

    It names the draft of that person's composer in the thread. The hold of
    the same pair is a row of ``held_message``, named by the channel and the
    person there, and the two states are kept apart: the hold is what waits
    for the running turn, the draft what is not sent yet.
    """
    return f"{channel}\n{person}"


class HoldStore:
    """The messages a person wrote while a turn of the same thread ran.

    The hold is in the database (``held_message``), one row per waiting
    message, with the channel and the person of the thread, the text, the time
    and the files. A restart of core therefore keeps every waiting message: a
    client reads the hold again, and the next turn of the thread sends it.
    Every client of a thread sees the same list, so a reload, a second tab, or
    a tab that was closed finds the messages again. ``take`` empties the hold
    and gives back what was in it, in order: the caller sends it as one turn,
    and no two callers can send it twice.

    The hold is bounded by size: a thread holds ``max_held`` messages, and
    ``add`` refuses the next one. It is not bounded by the length of a turn. A
    message waits as long as a turn of its thread runs, so every call says
    whether one runs now (``running``), and only a hold that no running turn
    can take any more ages: ``wake`` starts that clock when the last turn of
    the thread ends. A message past ``max_age_s`` is dropped, and ``dropped``
    gives it back with its full text, once, so the person always gets the
    words of a message that was not sent.
    """

    def __init__(
        self,
        repo: Any,
        max_held: int = HOLD_MAX,
        *,
        max_age_s: float = HOLD_MAX_AGE_S,
    ) -> None:
        self._repo = repo
        self._max = max_held
        self._max_age = max_age_s

    async def _purge(self, channel: str, person: str, running: bool) -> None:
        """Drop what waited past ``max_age_s`` with no turn left to take it.

        A turn of the thread runs: nothing is dropped, however long that turn
        takes.
        """
        if running or self._max_age <= 0:
            return
        await self._repo.drop_aged_held_messages(channel, person, self._max_age)

    async def list(self, channel: str, person: str, *, running: bool = False) -> list[HeldMessage]:
        await self._purge(channel, person, running)
        rows = await self._repo.held_messages(channel, person)
        return [HeldMessage.of_row(row) for row in rows]

    async def add(
        self,
        channel: str,
        person: str,
        text: str,
        attachments: list[Attachment] | None = None,
        *,
        running: bool = False,
    ) -> HeldMessage | None:
        """Hold one message. None when the thread already holds ``max_held``."""
        await self._purge(channel, person, running)
        row = await self._repo.hold_message(
            hold_id=uuid4().hex[:12],
            channel=channel,
            person_id=person,
            text=text,
            attachments=[a.model_dump(mode="json") for a in attachments or []],
            max_held=self._max,
        )
        return HeldMessage.of_row(row) if row is not None else None

    async def remove(self, channel: str, person: str, hold_id: str) -> bool:
        """Take one held message back. False when the hold has no such message."""
        return bool(await self._repo.delete_held_message(channel, person, hold_id))

    async def give_back(self, channel: str, person: str, text: str) -> HeldMessage:
        """Give the message of a failed turn back to its thread.

        It is a dropped message of the hold, so ``dropped`` gives it back with
        its full text, once, and the person sends it again with one action. It
        waits for no turn and the size cap does not apply: the message was
        sent once already.
        """
        row = await self._repo.return_held_message(
            hold_id=uuid4().hex[:12],
            channel=channel,
            person_id=person,
            text=text,
        )
        return HeldMessage.of_row(row)

    async def take(self, channel: str, person: str, *, running: bool = False) -> list[HeldMessage]:
        """Empty the hold of a thread and return what was in it, in order."""
        await self._purge(channel, person, running)
        rows = await self._repo.take_held_messages(channel, person)
        return [HeldMessage.of_row(row) for row in rows]

    async def take_next(self, channel: str) -> HeldMessage | None:
        """Take the oldest waiting message of a channel, or None when none waits.

        The message may be of any person who writes in that thread, because a
        shared workspace is one thread of everyone and its queue is one queue.
        The drain runs one message as one turn, so the person gets one reply
        for each message they queued. The take is one statement, so two drains
        never run the same message twice. Nothing ages here: core takes a
        waiting message as soon as a turn of the thread ends.
        """
        row = await self._repo.take_next_held_message(channel)
        return HeldMessage.of_row(row) if row is not None else None

    async def dropped(self, channel: str, person: str) -> list[HeldMessage]:
        """The messages of a thread that waited too long, with their text, once."""
        rows = await self._repo.take_dropped_held_messages(channel, person)
        return [HeldMessage.of_row(row) for row in rows]

    async def wake(self, channel: str, person: str) -> None:
        """A turn of the thread has ended: what waited for it starts its age
        limit now, so a long turn never costs a held message its place."""
        await self._repo.wake_held_messages(channel, person)


def joined(held: list[HeldMessage]) -> str:
    """The held messages as the text of one turn: in order, one per line."""
    return "\n".join(message.text for message in held)


def held_event(event: TurnEvent, message: HeldMessage) -> TurnEvent:
    """One turn from one held message, in the thread of the turn it waited for.

    It carries the text and the files of the message. The idempotency key of
    the turn before it does not carry over.
    """
    return event.model_copy(
        update={
            "text": message.text,
            "attachments": list(message.attachments),
            "message_id": None,
        }
    )


def resume_event(channel: str, person: str) -> TurnEvent:
    """The turn the start of core drains a waiting hold with.

    The hold names the thread by its channel and its person, which is all a
    chat thread is: a workspace channel is that workspace's thread, and every
    other hold is the main thread of the person, where the viewer and the
    terminal write.
    """
    return TurnEvent(
        channel=channel,
        chat=Chat(kind="dm", id=person),
        handle=Handle(type="cli", id=person),
        text="",
        thread=None if channel.startswith(WORKSPACE_PREFIX) else "main",
    )


@dataclass
class TakeTicket:
    """The files of one hold take, waiting for the turn that sends them."""

    channel: str
    person: str
    attachments: list[Attachment]
    # The monotonic clock of the take, for the age limit.
    made_at: float


class TicketStore:
    """The files of each hold take, each against a one-use ticket.

    A take empties the hold and leaves the stored attachments here, against
    the channel and the person of the take. The client gets the ticket and
    sends it with the next turn; it never learns a stored path, so a turn
    cannot name a file of its own. ``redeem`` gives the files once, and only
    to the thread the ticket was made for. A ticket that nothing redeemed
    inside ``max_age_s`` is forgotten, as a held message is.
    """

    def __init__(
        self,
        *,
        max_age_s: float = HOLD_MAX_AGE_S,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._max_age = max_age_s
        self._clock = clock
        self._tickets: dict[str, TakeTicket] = {}

    def _purge(self) -> None:
        if self._max_age <= 0:
            return
        cutoff = self._clock() - self._max_age
        for key in [k for k, t in self._tickets.items() if t.made_at < cutoff]:
            del self._tickets[key]

    def add(self, channel: str, person: str, attachments: list[Attachment]) -> str:
        """Keep the files of one take and return the ticket of them."""
        self._purge()
        ticket = uuid4().hex
        self._tickets[ticket] = TakeTicket(
            channel=channel,
            person=person,
            attachments=list(attachments),
            made_at=self._clock(),
        )
        return ticket

    def redeem(self, ticket: str, channel: str, person: str) -> list[Attachment] | None:
        """The files of a ticket, once. None for an unknown, a used, or a
        foreign ticket; a foreign one is not spent."""
        self._purge()
        held = self._tickets.get(ticket)
        if held is None or held.channel != channel or held.person != person:
            return None
        del self._tickets[ticket]
        return held.attachments


@dataclass
class Draft:
    """The text a person wrote in the composer of a thread and did not send."""

    text: str
    at: str
    # The monotonic clock of the last save, for the age limit.
    saved_at: float = 0.0

    def as_json(self) -> dict[str, str]:
        return {"text": self.text, "at": self.at}


class DraftStore:
    """The unsent text of each composer, by thread and by person.

    A draft waits for the person, where a held message waits for the turn, so
    the two are separate stores. A draft is keyed by the person who wrote it,
    so in a shared workspace one person's draft never reaches another
    person's composer. A draft that was not touched for ``max_age_s`` is
    dropped, so old drafts do not grow without limit. It lives in memory, as
    the hold does, so a restart of core clears it.
    """

    def __init__(
        self,
        *,
        max_age_s: float = DRAFT_MAX_AGE_S,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._max_age = max_age_s
        self._clock = clock
        self._drafts: dict[str, Draft] = {}

    def _purge(self) -> None:
        """Forget every draft that was not touched inside ``max_age_s``."""
        if self._max_age <= 0:
            return
        cutoff = self._clock() - self._max_age
        for key in [k for k, draft in self._drafts.items() if draft.saved_at < cutoff]:
            del self._drafts[key]

    def get(self, key: str) -> Draft | None:
        self._purge()
        return self._drafts.get(key)

    def save(self, key: str, text: str) -> Draft | None:
        """Keep the text of a composer, or forget the draft when it is empty."""
        self._purge()
        if not text:
            self._drafts.pop(key, None)
            return None
        draft = Draft(text=text, at=datetime.now(UTC).isoformat(), saved_at=self._clock())
        self._drafts[key] = draft
        return draft


@dataclass
class Resolution:
    """The routing result for one turn."""

    channel: Channel
    conversation: Conversation
    person: Person | None
    is_group: bool
    speaker: str | None
    # True for a viewer turn on the main thread of another channel: the turn
    # must not move the conversation's last channel.
    pull_only: bool = False


def thread_of(resolution: Resolution) -> tuple[str, str]:
    """The thread of one turn: its channel and the person who wrote it.

    It names the hold that waits for the turn, as the ``/v1/holds`` routes
    name it. The channel is the one of the resolution, because a turn may
    address a workspace by its slug and the thread of that workspace is its
    channel id: the hold of the thread has one name whichever way the turn
    named it.
    """
    return resolution.channel.id, (resolution.person.id if resolution.person else "")


@dataclass
class FoldedMessage:
    """A channel message that waits for the running turn of its conversation."""

    resolution: Resolution
    event: TurnEvent
    # The monotonic clock when the fold took the message, for the age limit.
    held_at: float


class TurnService:
    """Resolve, run, and deliver turns. One instance per process."""

    def __init__(
        self,
        *,
        repo: Repo,
        settings: Any,
        manager: Any,
        deliverer: Deliverer,
        events: EventService | None = None,
        claims: SeenCache | RepoMessageClaims | None = None,
    ) -> None:
        self._repo = repo
        self._settings = settings
        self._manager = manager
        self._deliverer = deliverer
        self._events = events
        self._claims = claims if claims is not None else SeenCache()
        self._max_hold_age = float(settings.core.hold_max_age_s)
        self._holds = HoldStore(repo, max_age_s=self._max_hold_age)
        self._takes = TicketStore(max_age_s=self._max_hold_age)
        self._drafts = DraftStore(max_age_s=float(settings.core.draft_max_age_s))
        # The messages of each conversation that wait for its running turn,
        # and how many turns of a conversation run now.
        self._folded: dict[str, list[FoldedMessage]] = {}
        self._active: dict[str, int] = {}
        # How many turns of each thread — its channel and the person who wrote
        # the turn — run now. The hold of a thread waits for them.
        self._turning: dict[tuple[str, str], int] = {}
        self._background: set[asyncio.Task[Any]] = set()
        # The tasks of streamed turns. A task stays here until it ends, so no
        # one drops it while the client is gone.
        self._streamed: set[asyncio.Task[None]] = set()

    # --- resolution --------------------------------------------------------

    async def resolve(self, event: TurnEvent) -> Resolution | None:
        """Turn an event into a (person, channel, conversation) triple.

        Returns None for an unknown sender — the caller answers 403. A ``cli``
        handle resolves straight to the person whose id equals the handle id. A
        group message from an unknown handle still runs when the group is known,
        attributed to the group's default person (or nobody).
        """
        handle = event.handle
        if handle is None:
            return None
        is_group = event.chat.kind == "group"

        if handle.type == "cli":
            person = await self._repo.get_person(handle.id)
        else:
            person = await self._repo.get_person_by_handle(handle.type, handle.id)

        if person is None:
            if not is_group:
                return None
            group = self._settings.groups_by_chat(handle.type, event.chat.id)
            if group is None:
                return None
            default_person_id = getattr(group, "default_person", None)
            if default_person_id:
                person = await self._repo.get_person(default_person_id)

        if event.channel.startswith(WORKSPACE_PREFIX):
            return await self._resolve_workspace(event, person)

        channel = await self._repo.get_channel(event.channel)
        if channel is None:
            await self._repo.upsert_channel(
                event.channel,
                handle.type,
                display_name=event.chat.title,
                session_mode="shared" if is_group else "per_person",
                default_person_id=(person.id if (not is_group and person) else None),
            )
            channel = await self._repo.get_channel(event.channel)
            assert channel is not None

        conversation_person = None if is_group else (person.id if person else None)
        conversation = None
        pull_only = False
        if event.thread == "main" and handle.type == "cli" and person is not None and not is_group:
            # The viewer joins the person's main thread. Without one, the
            # terminal conversation stays the fallback.
            conversation = await self._repo.main_conversation(person.id)
            pull_only = conversation is not None
        if conversation is None:
            conversation = await self._repo.get_or_create_conversation(
                channel.id, conversation_person
            )

        speaker = None
        if is_group:
            speaker = person.display_name if person else handle.id

        return Resolution(
            channel=channel,
            conversation=conversation,
            person=person,
            is_group=is_group,
            speaker=speaker,
            pull_only=pull_only,
        )

    async def _resolve_workspace(
        self, event: TurnEvent, person: Person | None
    ) -> Resolution | None:
        """Resolve a turn on ``workspace:<id or slug>``.

        The workspace must exist, and the person of the turn must reach it: its
        owner, or a member of a shared one. Any other turn is refused: None,
        and the caller answers 403. A turn never creates a ``workspace:``
        channel. The ``workspaces`` routes create it with the workspace.

        A shared workspace is one thread that several people write in, so the
        turn runs as a group turn and carries the speaker: the message says who
        wrote it, and so does the transcript row.
        """
        if person is None or event.chat.kind == "group":
            return None
        ref = event.channel[len(WORKSPACE_PREFIX) :]
        workspace = await self._repo.find_workspace_for(person.id, ref)
        if workspace is None:
            logger.warning({"message": "workspace turn refused", "reason": "no such workspace"})
            return None
        channel = await self._repo.get_channel(workspace.channel_id)
        if channel is None:
            return None
        conversation = await self._repo.workspace_conversation(workspace)
        speaker = person.display_name if workspace.shared else None
        return Resolution(
            channel=channel,
            conversation=conversation,
            person=person,
            is_group=workspace.shared,
            speaker=speaker,
        )

    # --- run helpers -------------------------------------------------------

    def _engine_attachments(self, event: TurnEvent) -> list[EngineAttachment]:
        return [
            EngineAttachment(
                path=a.path, mime=a.mime, name=a.name or "", original_name=a.original_name
            )
            for a in event.attachments
        ]

    async def _run(
        self, resolution: Resolution, event: TurnEvent, on_delta: Any = None, **extra: Any
    ) -> Any:
        person_id = resolution.person.id if resolution.person else None
        return await self._manager.run_turn(
            resolution.channel,
            resolution.conversation,
            event.text,
            on_delta=on_delta,
            framing=event.framing,
            speaker=resolution.speaker,
            person_id=person_id,
            attachments=self._engine_attachments(event),
            **({"pull_only": True} if resolution.pull_only else {}),
            **extra,
        )

    # --- the hold ----------------------------------------------------------

    async def _thread_channel(self, channel: str, person: str) -> str:
        """The one channel that names a chat thread.

        A client addresses a workspace by its slug or by its id, so the same
        thread arrives under several names. The hold of a thread is one hold,
        and the drain finds it whichever way the turn that ends named the
        workspace, so every call resolves the ref to the channel of the
        workspace. A ref that names no workspace of that person, and every
        other channel, is the thread itself.
        """
        if not channel.startswith(WORKSPACE_PREFIX):
            return channel
        workspace = await self._repo.find_workspace_for(person, channel[len(WORKSPACE_PREFIX) :])
        return workspace.channel_id if workspace is not None else channel

    def _thread_running(self, channel: str, person: str) -> bool:
        """True while a turn of that thread runs: the hold waits for it, and
        no age limit applies to what waits."""
        return bool(self._turning.get((channel, person)))

    async def _hold_answer(self, channel: str, person: str, **extra: Any) -> dict[str, Any]:
        """The hold of a thread as a client reads it: what waits, and what the
        age limit dropped since the last call, each with its full text."""
        running = self._thread_running(channel, person)
        held = [m.as_json() for m in await self._holds.list(channel, person, running=running)]
        dropped = [m.as_json() for m in await self._holds.dropped(channel, person)]
        return {"held": held, "dropped": dropped, **extra}

    async def held(self, channel: str, person: str) -> dict[str, Any]:
        """The messages a thread holds, oldest first, and the dropped ones."""
        return await self._hold_answer(await self._thread_channel(channel, person), person)

    async def hold(
        self,
        channel: str,
        person: str,
        text: str,
        attachments: list[Attachment] | None = None,
    ) -> dict[str, Any] | None:
        """Hold one message of a thread, with the files channels landed for
        it, or None when the hold is full.

        A message held while no turn of the thread runs goes at once: nothing
        is left to end and drain the hold, so the add drains it itself. The
        client decides to hold, and core decides whether anything is there to
        wait for, so a client that holds a message it should have sent — for a
        ``pending`` turn that has ended, for a turn core ran on its own, for the
        running charm of a long job — does not leave it waiting.
        """
        channel = await self._thread_channel(channel, person)
        message = await self._holds.add(
            channel, person, text, attachments, running=self._thread_running(channel, person)
        )
        if message is None:
            return None
        answer = await self._hold_answer(channel, person, message=message.as_json())
        if not self._channel_running(channel):
            self._watch(asyncio.create_task(self._drain_hold(channel)))
        return answer

    async def drop_held(self, channel: str, person: str, hold_id: str) -> dict[str, Any] | None:
        """Take one held message back before it goes, or None when it is gone."""
        channel = await self._thread_channel(channel, person)
        if not await self._holds.remove(channel, person, hold_id):
            return None
        return await self._hold_answer(channel, person)

    async def take_held(self, channel: str, person: str) -> dict[str, Any]:
        """Empty the hold of a thread: the messages and their text as one turn.

        A message that waited past the age limit is not in the text. It is in
        ``dropped``, with its full text, so the person gets the words back and
        one action sends them again.

        When a taken message carried a file, the answer also holds the
        ``take_ticket`` of the files. The next turn sends it as ``held_take``,
        and ``stream`` redeems it once.
        """
        channel = await self._thread_channel(channel, person)
        held = await self._holds.take(
            channel, person, running=self._thread_running(channel, person)
        )
        dropped = [m.as_json() for m in await self._holds.dropped(channel, person)]
        answer: dict[str, Any] = {
            "text": joined(held),
            "held": [m.as_json() for m in held],
            "dropped": dropped,
        }
        attachments = [a for message in held for a in message.attachments]
        if attachments:
            answer["take_ticket"] = self._takes.add(channel, person, attachments)
        return answer

    async def _keep_message(self, thread: tuple[str, str], text: str) -> None:
        """Keep the message of a turn that failed with a reason of its own.

        It goes back to the hold of its thread as a dropped message, so every
        hold answer carries it once with its full text: the person reads the
        words under the reply and sends them again with one action. The write
        never fails the turn — the reply matters more than the row.
        """
        channel, person = thread
        if not person or not text.strip():
            return
        try:
            await self._holds.give_back(channel, person, text)
        except Exception as exc:  # noqa: BLE001 — a row is not worth the reply
            logger.warning(
                {
                    "message": "the message of a failed turn was not kept",
                    "channel": channel,
                    "error": type(exc).__name__,
                }
            )

    # --- the drain of the hold ---------------------------------------------

    async def _drain_hold(self, channel: str) -> None:
        """Run the oldest waiting message of a chat thread as the next turn.

        Core drains, so no client has to: the message runs whether the tab is
        open, asleep, or closed. One message runs as one turn, and the end of
        that turn drains the next, so the queue of the thread empties in the
        order it was written, one turn at a time. The message is run as the
        turn of the person who wrote it, which is their own on a personal
        thread and the right name on a shared workspace.

        A read that fails leaves the hold as it is: the next end of a turn of
        the thread tries again. A message whose person or workspace is gone
        comes back as a dropped message, so the words are never lost.
        """
        if self._channel_running(channel):
            # A turn of the thread runs again. Its end takes the next message,
            # so two turns of one thread never run together.
            return
        try:
            message = await self._holds.take_next(channel)
        except Exception as exc:  # noqa: BLE001 — the hold never fails a turn
            logger.warning(
                {
                    "message": "the hold of a thread was not drained",
                    "channel": channel,
                    "error": type(exc).__name__,
                }
            )
            return
        if message is None:
            return
        event = resume_event(channel, message.person)
        try:
            resolution = await self.resolve(event)
        except Exception as exc:  # noqa: BLE001 — the message goes back below
            logger.warning(
                {
                    "message": "the thread of a held message was not read",
                    "channel": channel,
                    "error": type(exc).__name__,
                }
            )
            resolution = None
        if resolution is None:
            logger.warning({"message": "a held message has no thread any more", "channel": channel})
            await self._keep_message((channel, message.person), message.text)
            return
        logger.info({"message": "a held message runs as the next turn", "channel": channel})
        self._begin_held(resolution, held_event(event, message))

    def _channel_running(self, channel: str) -> bool:
        """True while a turn of that chat thread runs, whoever wrote it.

        A shared workspace is one thread of several people, and it runs one
        turn at a time, so the drain asks about the channel and not about one
        person of it.
        """
        return any(count for (held, _), count in self._turning.items() if held == channel)

    def _begin_held(self, resolution: Resolution, event: TurnEvent) -> None:
        """Run one message of the hold as a turn, counted against its thread."""
        self._enter(resolution.conversation.id, thread_of(resolution))
        self._watch(asyncio.create_task(self._run_held(resolution, event)))

    async def _run_held(self, resolution: Resolution, event: TurnEvent) -> None:
        """Run one message of the hold and keep its reply in the transcript.

        The person wrote the message on a chat screen, and the screen reads the
        reply where it reads the reply of a turn whose stream it left: the
        transcript. The turn delivers to no channel.

        A turn that fails, or that runs past its time limit, gives the words of
        the message back to the hold as a dropped message, so a queued message
        is never lost with the turn that ran it.
        """
        thread = thread_of(resolution)
        try:
            result = await self._run(resolution, event)
            if getattr(result, "error", None) == TIMEOUT_ERROR:
                await self._keep_message(thread, event.text)
        except Exception as exc:  # noqa: BLE001 — the rest of the hold still runs
            logger.error(
                {"message": "held turn failed", "channel": event.channel, "error": str(exc)}
            )
            await self._keep_message(thread, event.text)
        finally:
            self._end_turn(resolution, event)

    async def resume_holds(self) -> None:
        """Drain every hold that was waiting when core stopped.

        No turn of those threads is left to end, so the start of core takes
        their place: each thread runs its oldest message, and the end of that
        turn takes the next one. A read that fails never stops the start of
        core.
        """
        try:
            channels = await self._repo.held_channels()
        except Exception as exc:  # noqa: BLE001 — a hold never stops the start
            logger.warning(
                {"message": "the waiting holds were not read", "error": type(exc).__name__}
            )
            return
        for channel in channels:
            await self._drain_hold(channel)

    # --- the draft of a composer -------------------------------------------

    def draft(self, channel: str, person: str) -> dict[str, Any]:
        """The unsent text of that person's composer in that thread. Empty
        when they have no draft there."""
        draft = self._drafts.get(thread_key(channel, person))
        return draft.as_json() if draft else {"text": "", "at": None}

    def save_draft(self, channel: str, person: str, text: str) -> dict[str, Any]:
        """Keep the unsent text of a composer. An empty text clears the
        draft, as a send does."""
        draft = self._drafts.save(thread_key(channel, person), text)
        return draft.as_json() if draft else {"text": "", "at": None}

    # --- the fold of a channel message -------------------------------------

    def _fold_key(self, resolution: Resolution, event: TurnEvent) -> str:
        """The fold of one sender in one conversation.

        A thread folds the messages of each sender on their own, so a turn
        never puts the words of one person in the mouth of another.
        """
        who = resolution.person.id if resolution.person else ""
        if not who and event.handle is not None:
            who = event.handle.id
        return f"{resolution.conversation.id}\n{who}"

    def _fold(self, resolution: Resolution, event: TurnEvent) -> bool:
        """Put one message in the fold of its conversation.

        False when the fold is full: the message then runs as a turn of its
        own, which core queues behind the running one.
        """
        key = self._fold_key(resolution, event)
        folded = self._folded.setdefault(key, [])
        if len(folded) >= HOLD_MAX:
            return False
        folded.append(FoldedMessage(resolution=resolution, event=event, held_at=monotonic()))
        logger.info(
            {
                "message": "message folded into the next turn",
                "channel": event.channel,
                "waiting": len(folded),
            }
        )
        return True

    @staticmethod
    def _folded_event(batch: list[FoldedMessage]) -> TurnEvent:
        """One turn from the folded messages of a sender: their texts in order,
        one per line, and the attachments of all of them. The idempotency key
        of a single message does not carry over."""
        texts = [m.event.text for m in batch if m.event.text]
        return batch[0].event.model_copy(
            update={
                "text": "\n".join(texts),
                "attachments": [a for m in batch for a in m.event.attachments],
                "message_id": None,
            }
        )

    def _flush_fold(self, conversation_id: str) -> None:
        """Send what arrived while a turn ran, as the next turn.

        A message that waited past ``core.hold_max_age_s`` is dropped instead,
        so a message never runs hours late, and the channel is sent its full
        text back: the person keeps the words and sends them again.
        """
        if self._active.get(conversation_id):
            return
        prefix = f"{conversation_id}\n"
        for key in [k for k in self._folded if k.startswith(prefix)]:
            batch = self._folded.pop(key)
            cutoff = monotonic() - self._max_hold_age if self._max_hold_age > 0 else None
            live = [m for m in batch if cutoff is None or m.held_at >= cutoff]
            old = [m for m in batch if cutoff is not None and m.held_at < cutoff]
            if old:
                logger.info(
                    {
                        "message": "folded message dropped: it waited too long",
                        "channel": batch[0].event.channel,
                        "dropped": len(old),
                    }
                )
                self._tell(batch[0], dropped_notice([m.event.text for m in old]))
            if live:
                self._begin(live[0].resolution, self._folded_event(live))

    def _tell(self, message: FoldedMessage, text: str) -> None:
        """Send one line to the channel of a folded message."""
        target = workspace_delivery_target(
            channel_type=message.resolution.channel.channel_type, target=message.event.channel
        )
        if target is None:
            return
        self._watch(asyncio.create_task(self._deliverer.deliver(target, text)))

    def _begin(self, resolution: Resolution, event: TurnEvent) -> None:
        """Run one turn in the background, counted against its conversation."""
        self._enter(resolution.conversation.id, thread_of(resolution))
        self._watch(asyncio.create_task(self._run_and_deliver(resolution, event)))

    def _watch(self, task: asyncio.Task[Any]) -> None:
        """Keep a reference to a background task until it ends."""
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    def _enter(self, conversation_id: str, thread: tuple[str, str]) -> None:
        """Count one more turn of a conversation, so the next message folds,
        and one more turn of its thread, which the hold of that thread waits
        for."""
        self._active[conversation_id] = self._active.get(conversation_id, 0) + 1
        self._turning[thread] = self._turning.get(thread, 0) + 1

    def _end_turn(self, resolution: Resolution, event: TurnEvent) -> None:
        """One turn has ended: count it out, send what its conversation folded,
        and let the hold of its thread run the next message."""
        self._leave(resolution, event)
        self._flush_fold(resolution.conversation.id)

    def _leave(self, resolution: Resolution, event: TurnEvent) -> None:
        """Count one turn of a conversation out.

        With the last turn of its thread the hold of that thread starts its
        age limit and gives its oldest message to the next turn, because
        nothing else is left to take what waits: until then a held message
        waits as long as the turn it waits for runs.
        """
        conversation_id = resolution.conversation.id
        thread = thread_of(resolution)
        left = self._active.get(conversation_id, 0) - 1
        if left > 0:
            self._active[conversation_id] = left
        else:
            self._active.pop(conversation_id, None)
        turning = self._turning.get(thread, 0) - 1
        if turning > 0:
            self._turning[thread] = turning
            return
        self._turning.pop(thread, None)
        self._watch(asyncio.create_task(self._end_of_thread(resolution, event)))

    async def _end_of_thread(self, resolution: Resolution, event: TurnEvent) -> None:
        """No turn of the thread runs any more: start the age limit of its
        hold, then run what waits in it, oldest message first.

        The clock goes first, so a message that waited through a long turn
        keeps its place and the drain that follows finds it.
        """
        thread = thread_of(resolution)
        await self._wake_hold(thread)
        await self._drain_hold(thread[0])

    async def _wake_hold(self, thread: tuple[str, str]) -> None:
        """Start the age limit of the hold of a thread, now that no turn of it
        runs. A write that fails is logged and never fails a turn."""
        try:
            await self._holds.wake(*thread)
        except Exception as exc:  # noqa: BLE001 — the hold never fails a turn
            logger.warning({"message": "the hold clock was not set", "error": type(exc).__name__})

    # --- POST /v1/turns ----------------------------------------------------

    def _at_capacity(self) -> bool:
        return len(self._background) >= self._settings.core.pool_max * 2

    async def accept(self, event: TurnEvent) -> JSONResponse:
        """Handle ``POST /v1/turns``: idempotency, resolve, 202 + background run.

        A ``kind == "event"`` turn skips sender resolution and goes to the event
        router, which maps a named event to a skill or delivers a channel-addressed
        event.
        """
        if event.kind == "event":
            if self._events is None:
                return JSONResponse({"reason": "events_unavailable"}, status_code=501)
            return await self._events.handle(event)

        key = message_key(event)
        if key is not None and not await self._claims.claim(key):
            logger.info({"message": "duplicate message dropped", "channel": event.channel})
            return JSONResponse({"accepted": False, "reason": "duplicate"}, status_code=200)

        resolution = await self.resolve(event)
        if resolution is None:
            logger.warning(
                {
                    "message": "unknown sender",
                    "channel": event.channel,
                    "handle_type": event.handle.type if event.handle else None,
                }
            )
            return JSONResponse({"reason": "unknown_sender"}, status_code=403)

        # A turn of this conversation runs: the message joins the next turn
        # instead of starting a second one.
        if self._active.get(resolution.conversation.id) and self._fold(resolution, event):
            return JSONResponse({"accepted": True, "folded": True}, status_code=202)

        if self._at_capacity():
            logger.warning({"message": "turn rejected: at capacity", "channel": event.channel})
            return JSONResponse({"accepted": False, "reason": "overloaded"}, status_code=429)

        turn_id = "t-" + resolution.conversation.id.replace("-", "")[:12]
        self._begin(resolution, event)
        return JSONResponse({"accepted": True, "turn_id": turn_id}, status_code=202)

    async def _run_and_deliver(self, resolution: Resolution, event: TurnEvent) -> None:
        try:
            await self._deliver_turn(resolution, event)
        finally:
            self._end_turn(resolution, event)

    async def _deliver_turn(self, resolution: Resolution, event: TurnEvent) -> None:
        try:
            result = await self._run(resolution, event)
        except Exception as exc:  # noqa: BLE001 — any turn failure still answers the channel
            logger.error({"message": "turn failed", "channel": event.channel, "error": str(exc)})
            target = workspace_delivery_target(
                channel_type=resolution.channel.channel_type, target=event.channel
            )
            if target is not None:
                await self._deliverer.deliver(target, TURN_FAILED)
            return
        text = result.text or ""
        target = workspace_delivery_target(
            channel_type=resolution.channel.channel_type, target=event.channel
        )
        if text and not is_ignore(text) and target is not None:
            await self._deliverer.deliver(target, text)

    # --- POST /v1/turns/stream ---------------------------------------------

    async def stream(self, event: TurnEvent) -> StreamingResponse | JSONResponse:
        """Handle ``POST /v1/turns/stream``: resolve, run inline, stream SSE.

        A turn that sends ``held_take`` redeems the ticket of a hold take
        first, and carries the files of the taken messages. An unknown, a
        used, or a ticket of another thread refuses the turn, and no turn
        runs.
        """
        resolution = await self.resolve(event)
        if resolution is None:
            return JSONResponse({"reason": "unknown_sender"}, status_code=403)
        if event.held_take is not None:
            channel, person = thread_of(resolution)
            released = self._takes.redeem(event.held_take, channel, person)
            if released is None:
                return JSONResponse({"reason": "unknown_hold_take"}, status_code=400)
            event.attachments = [*event.attachments, *released]

        turn_id = "t-" + uuid4().hex[:12]
        return StreamingResponse(
            self._sse(resolution, event, turn_id),
            media_type="text/event-stream",
        )

    async def _sse(self, resolution: Resolution, event: TurnEvent, turn_id: str) -> Any:
        """Start the turn in its own task and relay its events until it ends.

        This generator ends when the client leaves: Starlette cancels it, and
        the ``finally`` block marks the client gone. The task is not awaited
        there, and no cancellation reaches it, because it is a separate task
        that ``self._streamed`` holds. It stops writing to the queue and runs to
        the end.
        """
        queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()
        gone = False
        dropped = False
        # A message that arrives on a channel while this turn runs folds into
        # the turn that follows it.
        conversation_id = resolution.conversation.id
        thread = thread_of(resolution)
        self._enter(conversation_id, thread)

        def put(name: str, data: dict[str, Any]) -> None:
            """Offer one event to the reader. It never raises into the turn."""
            nonlocal dropped
            if gone:
                return
            try:
                queue.put_nowait((name, data))
            except Exception as exc:  # noqa: BLE001 — an event is not worth a turn
                if not dropped:
                    dropped = True
                    logger.warning(
                        {
                            "message": "stream event dropped",
                            "turn_id": turn_id,
                            "event": name,
                            "error": str(exc),
                        }
                    )

        async def on_delta(chunk: str) -> None:
            put("delta", {"text": chunk})

        async def on_state(state: str) -> None:
            put("status", {"state": state})

        async def on_attachment(file: dict[str, Any]) -> None:
            put("attachment", file)

        async def run() -> None:
            try:
                result = await self._run(
                    resolution,
                    event,
                    on_delta=on_delta,
                    turn_id=turn_id,
                    on_state=on_state,
                    on_attachment=on_attachment,
                )
                done: dict[str, Any] = {
                    "turn_id": turn_id,
                    "text": result.text or "",
                    "tools": result.tools_used,
                }
                if getattr(result, "error", None) == TIMEOUT_ERROR:
                    # The turn ran past the deadline. Its reply names the
                    # limit, and the words of the person go back to the thread
                    # so one action sends them again.
                    await self._keep_message(thread, event.text)
                    done["timed_out"] = True
                put("done", done)
            except asyncio.CancelledError:
                # Shutdown. The manager has already abandoned the client.
                logger.info(
                    {
                        "message": "stream turn cancelled",
                        "turn_id": turn_id,
                        "channel": event.channel,
                    }
                )
                put("error", {"message": "Joshua is restarting"})
                raise
            except Exception as exc:  # noqa: BLE001 — surface the failure as an SSE error
                logger.error(
                    {
                        "message": "stream turn failed",
                        "turn_id": turn_id,
                        "channel": event.channel,
                        "error": str(exc),
                    }
                )
                put("error", {"message": str(exc)})
            finally:
                self._end_turn(resolution, event)
                if gone:
                    logger.info(
                        {"message": "turn finished after the client left", "turn_id": turn_id}
                    )
                # The queue has no bound, so the sentinel always fits and this
                # never raises back into the turn.
                queue.put_nowait(None)

        task = asyncio.create_task(run(), name=f"stream-turn-{turn_id}")
        self._streamed.add(task)
        task.add_done_callback(self._streamed.discard)
        put("accepted", {"turn_id": turn_id})
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                name, data = item
                yield f"event: {name}\ndata: {json.dumps(data)}\n\n"
        finally:
            if not task.done():
                gone = True
                logger.info({"message": "client left a running turn", "turn_id": turn_id})

    async def drain(self) -> None:
        """Await every in-flight background turn. Called on shutdown.

        A turn that ends sends what its conversation folded as one more turn,
        and runs the oldest message of the hold of its thread as the next one,
        so this waits until no task is left. A task that has finished needs no await: it
        leaves its set on the next turn of the event loop, and waiting on it
        again would never yield.
        """
        while tasks := [t for t in (*self._background, *self._streamed) if not t.done()]:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._events is not None:
            await self._events.drain()


# --- routes ----------------------------------------------------------------


def _service(request: Request) -> TurnService:
    return request.app.state.ctx.turns


class HoldBody(BaseModel):
    """The thread of a hold call, and the message a ``POST`` adds to it.

    ``attachments`` are the files channels landed for the message before it
    posted it, as the attachments of a turn are.
    """

    model_config = ConfigDict(extra="forbid")

    channel: str = Field(min_length=1, max_length=200)
    person: str = Field(min_length=1, max_length=64)
    text: str = Field(default="", max_length=HOLD_MAX_CHARS)
    attachments: list[Attachment] = []


class DraftBody(BaseModel):
    """The composer of a draft call, and the text a ``POST`` keeps for it."""

    model_config = ConfigDict(extra="forbid")

    channel: str = Field(min_length=1, max_length=200)
    person: str = Field(min_length=1, max_length=64)
    text: str = Field(default="", max_length=DRAFT_MAX_CHARS)


def build_router() -> APIRouter:
    """The turns router. ``/v1/turns`` is channels-only; ``/v1/turns/stream``,
    the ``/v1/holds`` routes, and the ``/v1/drafts`` routes also accept
    ``laptop`` for a ``cli`` handle."""
    router = APIRouter()

    @router.post("/v1/turns")
    async def post_turn(  # type: ignore[no-untyped-def]
        event: TurnEvent,
        request: Request,
        _identity: str = Depends(require_identity(["channels"])),
    ):
        return await _service(request).accept(event)

    @router.post("/v1/turns/stream")
    async def post_turn_stream(  # type: ignore[no-untyped-def]
        event: TurnEvent,
        request: Request,
        identity: str = Depends(require_identity(["channels", "laptop"])),
    ):
        if identity == "laptop" and (event.handle is None or event.handle.type != "cli"):
            return JSONResponse({"reason": "forbidden"}, status_code=403)
        return await _service(request).stream(event)

    @router.get("/v1/holds")
    async def get_holds(  # type: ignore[no-untyped-def]
        request: Request,
        channel: str = Query(min_length=1, max_length=200),
        person: str = Query(min_length=1, max_length=64),
        _identity: str = Depends(require_identity(["channels", "laptop"])),
    ):
        return JSONResponse(await _service(request).held(channel, person))

    @router.post("/v1/holds")
    async def post_hold(  # type: ignore[no-untyped-def]
        body: HoldBody,
        request: Request,
        _identity: str = Depends(require_identity(["channels", "laptop"])),
    ):
        text = body.text.strip()
        if not text:
            return JSONResponse({"reason": "bad_request"}, status_code=400)
        answer = await _service(request).hold(body.channel, body.person, text, body.attachments)
        if answer is None:
            return JSONResponse({"reason": "hold_full"}, status_code=429)
        return JSONResponse(answer)

    @router.post("/v1/holds/take")
    async def post_holds_take(  # type: ignore[no-untyped-def]
        body: HoldBody,
        request: Request,
        _identity: str = Depends(require_identity(["channels", "laptop"])),
    ):
        return JSONResponse(await _service(request).take_held(body.channel, body.person))

    @router.delete("/v1/holds/{hold_id}")
    async def delete_hold(  # type: ignore[no-untyped-def]
        hold_id: str,
        request: Request,
        channel: str = Query(min_length=1, max_length=200),
        person: str = Query(min_length=1, max_length=64),
        _identity: str = Depends(require_identity(["channels", "laptop"])),
    ):
        answer = await _service(request).drop_held(channel, person, hold_id)
        if answer is None:
            return JSONResponse({"reason": "unknown_hold"}, status_code=404)
        return JSONResponse(answer)

    @router.get("/v1/drafts")
    async def get_draft(  # type: ignore[no-untyped-def]
        request: Request,
        channel: str = Query(min_length=1, max_length=200),
        person: str = Query(min_length=1, max_length=64),
        _identity: str = Depends(require_identity(["channels", "laptop"])),
    ):
        return JSONResponse(_service(request).draft(channel, person))

    @router.post("/v1/drafts")
    async def post_draft(  # type: ignore[no-untyped-def]
        body: DraftBody,
        request: Request,
        _identity: str = Depends(require_identity(["channels", "laptop"])),
    ):
        return JSONResponse(_service(request).save_draft(body.channel, body.person, body.text))

    return router
