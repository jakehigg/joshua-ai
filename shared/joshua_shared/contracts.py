"""Shared API shapes for the routes between containers.

Channels normalizes every platform message into a ``TurnEvent`` and posts it to
core. Both containers import these models, so the wire shape has one definition.
Core never trusts ``framing`` from user input; only the scheduler and ops set it.

``SearchRequest`` and ``SearchResponse`` are the shapes of core's
``POST /v1/memory/search``, which the viewer and an addon call.
``UsageResponse`` is the shape of core's ``GET /v1/usage``, which the viewer
calls for its usage page. ``UsageWriteRequest`` is the body of core's
``POST /v1/usage``, which the assignments container and the developer addon
call to report the tokens of their own model calls, as a row of kind
``assignment`` or ``developer``. ``MODEL_FORWARDER_PATH`` is the prefix of
core's model forwarder. ``assignment_conversation`` names the conversation
of an assignment session, and ``assignment_of`` reads it back.
``HistorySearchRequest`` and ``HistoryReadRequest`` are the bodies of core's
``POST /v1/history/search`` and ``POST /v1/history/read``, which the
assignments container calls for the ``history`` tools of a worker: the caller
names who started the run, and core decides the conversations of that scope.
``LimitsResponse`` is the shape of core's
``GET /v1/limits``: how much of the Claude subscription limits is used.
``WebSearchRequest`` and ``WebSearchResponse`` are
the shapes of the gateway ``POST /v1/search``, which core calls for the
internet agent.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from joshua_shared.ids import PERSON_ID_PATTERN

HandleType = Literal["telegram", "imessage", "webhook", "voice", "cli"]
ChatKind = Literal["dm", "group"]
TurnKind = Literal["message", "event"]

# The document kinds that ``POST /v1/memory/search`` can return: the pages of
# the wiki, the journal, and the profiles. Every reader of the wiki can read
# them. A person's own attachments (kind ``people``) and the skill rows are
# never in this list.
SearchKind = Literal["wiki", "journal", "profile"]
SEARCH_KINDS: tuple[SearchKind, ...] = ("wiki", "journal", "profile")
# The sources a search can name. ``files`` (the default) is the wiki, the
# journal, and the profiles. ``documents`` is one row per document of a
# member and of ``documents/shared/``: the title, the kind, the status, and
# the summary, never the body. A search of ``documents`` names the person.
SearchSource = Literal["files", "documents"]
# The kind of a hit: a kind of ``SEARCH_KINDS``, or ``document``.
HitKind = Literal["wiki", "journal", "profile", "document"]
SEARCH_DEFAULT_LIMIT = 10
# Pydantic checks a pattern with the Rust regex engine, where ``$`` matches
# only at the end of the text, never before a last newline.
_PERSON_PATTERN = PERSON_ID_PATTERN.removesuffix(r"\Z") + "$"
SEARCH_MAX_LIMIT = 25
SEARCH_MAX_QUERY_CHARS = 1000


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Handle(_Model):
    """The verified sender, stamped by channels. ``id`` is the platform handle."""

    type: HandleType
    id: str


class Chat(_Model):
    """The conversation surface. ``kind`` picks per-person or shared (group)."""

    kind: ChatKind
    id: str
    title: str | None = None


class Attachment(_Model):
    """One inbound file. ``path`` is relative to the data volume:
    ``people/<id>/attachments/YYYY/MM/<file>`` for a file of one person,
    ``shared/attachments/<group>/YYYY/MM/<file>`` for a file of a group, and
    ``wiki/attachments/YYYY/MM/<file>`` once core has filed it into the wiki.

    ``name`` is the stored filename. ``original_name`` is what the platform called
    the file, so the agent can name it back to the person.
    """

    path: str
    mime: str
    name: str | None = None
    original_name: str | None = None


class EventOptions(_Model):
    """Options for a ``kind == "event"`` turn.

    ``verbatim`` makes core deliver a channel-addressed event's ``text`` straight
    to the channel with no model call.
    """

    verbatim: bool = False


class TurnEvent(_Model):
    """One normalized turn from any channel.

    ``handle`` is None only for ``kind == "event"``. ``message_id`` is the
    platform id and the idempotency key. ``event_type`` and ``payload`` carry an
    event (``kind == "event"``); core routes those.
    """

    channel: str
    chat: Chat
    handle: Handle | None = None
    kind: TurnKind = "message"
    text: str = ""
    attachments: list[Attachment] = []
    reply_to: str | None = None
    message_id: str | None = None
    event_type: str | None = None
    payload: dict | None = None
    options: EventOptions | None = None
    framing: str | None = None
    # "main": a terminal or viewer turn that runs in the person's main thread.
    thread: Literal["main"] | None = None
    # The ticket of a hold take, from core's ``POST /v1/holds/take``. Core
    # redeems it once and puts the attachments of the taken messages on the
    # turn. The caller never names a stored path.
    held_take: str | None = None
    # An event only: the id (a UUID) of the workspace whose thread runs the
    # turn, or records the text when ``options.verbatim`` is set. Nothing is
    # delivered to a phone for it.
    workspace: str | None = None
    # An event only: the person whose normal chat runs the turn. It is the
    # destination of an event that names no workspace and no channel.
    person: str | None = None


class TurnAck(_Model):
    """Core's answer to a submitted turn, as the channels client records it.

    ``accepted`` is True only for a 202. ``status`` is the HTTP status the client
    saw. ``turn_id`` is set on a 202. ``reason`` names why a turn was not accepted
    (``unknown_sender``, ``overloaded``, ``duplicate``, or core's own reason).
    """

    accepted: bool
    status: int
    turn_id: str | None = None
    reason: str | None = None


class DeliverRequest(_Model):
    """Core's outbound reply. Channels resolves ``channel`` to an adapter.

    ``channel`` is a channel id, a logical ref, or a destination name.
    ``attachments`` are files-MCP relative paths (``attachments/YYYY/MM/<file>``
    or ``shared/…``); channels maps each to a data-volume path.
    """

    channel: str
    text: str = ""
    attachments: list[str] = []


class ResolveResponse(_Model):
    """The concrete channel and chat for a destination name or ref.

    ``channel_id`` and ``chat_kind`` are flat aliases of ``channel`` and
    ``chat.kind`` that core's channels resolver reads.
    """

    channel: str
    chat: Chat
    channel_id: str
    chat_kind: ChatKind


class SearchRequest(_Model):
    """One search of the memory by meaning. ``kinds`` empty or absent means all
    of ``SEARCH_KINDS``; it applies to the ``files`` source only. ``source``
    absent means ``files``. ``person`` names the member whose documents a
    ``documents`` search reads, beside ``documents/shared/``; the caller
    vouches for it, as the viewer does for the person who signed in."""

    query: str = Field(min_length=1, max_length=SEARCH_MAX_QUERY_CHARS)
    limit: int = Field(default=SEARCH_DEFAULT_LIMIT, ge=1, le=SEARCH_MAX_LIMIT)
    kinds: list[SearchKind] | None = None
    source: SearchSource = "files"
    person: str | None = Field(default=None, pattern=_PERSON_PATTERN)


class SearchHit(_Model):
    """One passage. ``path`` is relative to the data volume, for example
    ``wiki/journal/2026/09/26/garden.md``. ``date`` is the journal day or a
    frontmatter date, as ``YYYY-MM-DD``. A ``document`` hit has the path
    ``documents/<owner>/<slug>.md``, the kind and the status of the document
    in ``heading`` (``plan, draft``), and the summary in ``text``."""

    path: str
    title: str
    heading: str
    text: str
    kind: HitKind
    score: float
    date: str | None = None


class SearchResponse(_Model):
    results: list[SearchHit]


# The window of ``GET /v1/usage``, in days.
USAGE_DEFAULT_DAYS = 30
USAGE_MAX_DAYS = 366


class UsageCounts(_Model):
    """The calls and the tokens of one group or one worker. ``total`` is
    input, output, cache read, and cache write, added. ``models`` is the
    sorted list of the distinct models of its calls, and empty when no call
    named one."""

    calls: int = 0
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    total: int = 0
    models: list[str] = []


class UsageGroup(UsageCounts):
    """The counts of one group, and of each worker in it. The map is empty
    for a group whose rows name no worker."""

    workers: dict[str, UsageCounts] = {}


class UsageDay(_Model):
    """One calendar day in the instance timezone, as ``YYYY-MM-DD``, and the
    groups that used tokens on it."""

    date: str
    groups: dict[str, UsageGroup]


class UsageResponse(_Model):
    """The tokens of each group by day. ``rows`` is newest first and holds
    only the days with usage, and a day holds only the groups with usage that
    day. ``groups`` names each feature, also one with no usage, in the order
    of the page, then any other group in the window, sorted. ``totals`` holds
    one entry for each name of ``groups``."""

    timezone: str
    days: int
    groups: list[str]
    rows: list[UsageDay]
    totals: dict[str, UsageGroup]


# The path of core's usage write route, and the limits of its body.
USAGE_WRITE_PATH = "/v1/usage"
USAGE_WRITE_MAX_BYTES = 1024 * 1024
USAGE_WRITE_MAX_ROWS = 500
# The kinds that ``POST /v1/usage`` accepts: ``assignment`` from the
# assignments container and ``developer`` from the developer addon. The other
# kinds are the calls that core makes itself, and only core writes them.
USAGE_WRITE_KINDS = ("assignment", "developer")
UsageWriteKind = Literal["assignment", "developer"]
# The largest count of one row. The columns are INT.
USAGE_MAX_COUNT = 2**31 - 1
# Pydantic checks a pattern with the Rust regex engine, where ``$`` matches
# only at the end of the text, never before a last newline.
# A label: a worker, a model, a server label such as ``[::1]:8080``, or a ref.
_USAGE_LABEL_PATTERN = r"^[A-Za-z0-9\[][A-Za-z0-9._:/@\[\]-]*$"


class UsageWriteCounts(_Model):
    """The four token counts of one usage row."""

    input: int = Field(default=0, ge=0, le=USAGE_MAX_COUNT)
    output: int = Field(default=0, ge=0, le=USAGE_MAX_COUNT)
    cache_read: int = Field(default=0, ge=0, le=USAGE_MAX_COUNT)
    cache_write: int = Field(default=0, ge=0, le=USAGE_MAX_COUNT)


class UsageWriteRow(_Model):
    """One usage row that a container reports for its own model calls.

    ``kind`` is a kind of ``USAGE_WRITE_KINDS``: ``assignment`` from the
    assignments container, ``developer`` from the developer addon. ``name`` is
    the group of the usage page the row goes into, and defaults to ``kind``.
    ``worker`` names a part of the group, for example one assignment or one
    developer task, and the page shows it as a worker.
    ``ref`` is the id of the row for its writer. Core keeps one row for each
    writer and ``ref``, so a writer can send a row again after a failure.
    """

    kind: UsageWriteKind
    name: UsageWriteKind | None = None
    worker: str | None = Field(default=None, max_length=64, pattern=_USAGE_LABEL_PATTERN)
    run_id: int | None = Field(default=None, ge=1, le=2**63 - 1)
    person_id: str | None = Field(default=None, pattern=_PERSON_PATTERN)
    model: str | None = Field(default=None, max_length=200, pattern=_USAGE_LABEL_PATTERN)
    endpoint: str | None = Field(default=None, max_length=200, pattern=_USAGE_LABEL_PATTERN)
    calls: int = Field(default=1, ge=0, le=USAGE_MAX_COUNT)
    usage: UsageWriteCounts = UsageWriteCounts()
    ref: str = Field(min_length=1, max_length=200, pattern=_USAGE_LABEL_PATTERN)


class UsageWriteRequest(_Model):
    """The body of core's ``POST /v1/usage``: at most ``USAGE_WRITE_MAX_ROWS``
    rows."""

    rows: list[UsageWriteRow] = Field(max_length=USAGE_WRITE_MAX_ROWS)


class UsageWriteResponse(_Model):
    """The answer of ``POST /v1/usage``: the number of rows core accepted. A
    row with a ``ref`` that core already holds is accepted and not written
    again."""

    accepted: int


# The prefix of core's model forwarder: ``{MODEL_FORWARDER_PATH}/{path}``,
# any method. A caller sets ``ANTHROPIC_BASE_URL`` to core's URL and this
# prefix.
MODEL_FORWARDER_PATH = "/v1/model"

# The fleet identity of the assignments container, and the prefix of the
# conversation header that a session of assignment N sends to the gateway:
# ``assignment:N``.
ASSIGNMENTS_IDENTITY = "assignments"
ASSIGNMENT_CONVERSATION_PREFIX = "assignment:"


def assignment_conversation(assignment_id: int) -> str:
    """The conversation header of the session of an assignment: ``assignment:<id>``."""
    return f"{ASSIGNMENT_CONVERSATION_PREFIX}{int(assignment_id)}"


def assignment_of(identity: str | None, conversation: str | None) -> int | None:
    """The assignment id of a request, or None.

    A request is of an assignment only when the fleet identity is
    ``assignments`` and the conversation is ``assignment:<digits>``. A
    conversation of another caller, core too, is never an assignment.
    """
    if identity != ASSIGNMENTS_IDENTITY or not conversation:
        return None
    prefix, _, number = conversation.partition(ASSIGNMENT_CONVERSATION_PREFIX)
    if prefix or not number.isascii() or not number.isdigit() or len(number) > 18:
        return None
    value = int(number)
    return value if value > 0 else None


# The path of core's items route of one workspace. ``{workspace}`` is the id,
# the slug, or a two-segment ref, URL-encoded. The caller names the person with
# ``person``, and a workspace that person is not in answers 404.
WORKSPACE_ITEMS_PATH = "/v1/workspaces/{workspace}/items"

# The paths of core's chat history routes, which the assignments container
# calls for the ``history`` tools of a worker. Both are read-only. The caller
# names who started the run, and core alone decides the conversations of that
# scope.
HISTORY_SEARCH_PATH = "/v1/history/search"
HISTORY_READ_PATH = "/v1/history/read"
HISTORY_MAX_QUERY_CHARS = 1000
HISTORY_SEARCH_DEFAULT_LIMIT = 10
HISTORY_SEARCH_MAX_LIMIT = 50
# The reference of a workspace: its id, its slug, or ``<space>/<slug>``.
HISTORY_MAX_WORKSPACE_CHARS = 200


class HistoryScope(_Model):
    """Who started the run that reads the history: the fields of both bodies.

    ``person`` is the person the run belongs to, and ``workspace`` the
    workspace thread it started in, when it started in one. Core turns the
    two into the conversations that the run may read
    (``core/joshua_core/history_api.py``); the caller never names a
    conversation.
    """

    person: str = Field(pattern=_PERSON_PATTERN)
    workspace: str | None = Field(default=None, max_length=HISTORY_MAX_WORKSPACE_CHARS)


class HistorySearchRequest(HistoryScope):
    """The body of ``POST /v1/history/search``: words to find in the scope.

    ``query`` is the web search syntax of Postgres: words, ``"a phrase"``,
    ``or``, ``-word``.
    """

    query: str = Field(min_length=1, max_length=HISTORY_MAX_QUERY_CHARS)
    limit: int = Field(default=HISTORY_SEARCH_DEFAULT_LIMIT, ge=1, le=HISTORY_SEARCH_MAX_LIMIT)


class HistoryReadRequest(HistoryScope):
    """The body of ``POST /v1/history/read``: one time window of the scope.

    ``start`` and ``end`` are absolute times; the caller resolves a local
    time before it sends one. ``cursor`` is the cursor of the page before.
    """

    start: datetime
    end: datetime | None = None
    cursor: str | None = Field(default=None, max_length=64)


class HistoryMessage(_Model):
    """One message of a history answer. ``at`` is ISO 8601 in UTC.
    ``direction`` is ``in`` for a person and ``out`` for Joshua. ``speaker``
    names the person of a row of a thread that several people write in.
    ``text`` is the snippet of a search and the whole message of a read, and
    ``cut`` is True when a read cut it. ``source`` names the place the message
    was said in, the channel or ``workspace <title>``, because one read covers
    every conversation of the person; it is empty when core cannot name it."""

    at: str
    direction: str
    speaker: str | None = None
    text: str
    cut: bool = False
    source: str = ""


class HistorySearchResponse(_Model):
    """The answer of ``POST /v1/history/search``: the matches, newest first."""

    messages: list[HistoryMessage]


class HistoryReadResponse(_Model):
    """The answer of ``POST /v1/history/read``: one page of the window, oldest
    first, and the cursor of the next page or None."""

    messages: list[HistoryMessage]
    cursor: str | None = None


# The path of core's subscription limits route. It has no bearer, as ``/healthz``.
LIMITS_PATH = "/v1/limits"


class LimitsWindow(_Model):
    """One limit window: the percent used and left, 0 to 100, and when it
    resets. ``resets_at`` is ISO 8601 with the offset of the instance
    timezone, or None. ``status`` is the word Anthropic gave, or None.
    ``reset`` is True when ``resets_at`` is in the past: the window reset
    after the last model call, so the numbers are old until the next call."""

    used_pct: float
    left_pct: float
    resets_at: str | None = None
    status: str | None = None
    reset: bool = False


class LimitsResponse(_Model):
    """The answer of ``GET /v1/limits``.

    ``available`` is False when core knows nothing yet, and ``reason`` then
    says why. ``observed_at`` is the time of the model call that gave the
    numbers.
    """

    available: bool
    reason: str | None = None
    observed_at: str | None = None
    five_hour: LimitsWindow | None = None
    seven_day: LimitsWindow | None = None


# The path of the gateway snapshot route. ``{name}`` is a configured snapshot.
SNAPSHOT_PATH = "/v1/snapshots/{name}"


class SnapshotResponse(_Model):
    """The answer of the gateway ``POST /v1/snapshots/{name}``.

    ``text`` joins the text parts of the tool result with a newline.
    ``is_error`` is the tool's own error flag. ``ok`` is true when the call ran
    and the tool did not set ``is_error``. ``fetched_at`` is the UTC time of
    the call, in ISO 8601.
    """

    ok: bool
    text: str
    is_error: bool
    fetched_at: str


# The path of the gateway route that pushes the running charm of a workspace
# to the chat sockets of its thread. Core calls it when a long job of a
# workspace starts and when it ends.
CHAT_STATUS_PATH = "/v1/chat/status"
# The most characters of the line a charm says.
CHAT_STATUS_MAX_LABEL_CHARS = 200


class RunningCharm(_Model):
    """The persistent running charm of a chat: Joshua is still working.

    ``label`` is the one line the charm says, and ``since`` is when the oldest
    job behind it started, in ISO 8601. The charm carries no kind of job and no
    count: several jobs at once are one charm.
    """

    label: str = Field(min_length=1, max_length=CHAT_STATUS_MAX_LABEL_CHARS)
    since: str = ""


class ChatStatusRequest(_Model):
    """The body of the gateway ``POST /v1/chat/status``.

    ``workspace`` is the id of the workspace whose thread the charm belongs
    to. ``running`` is the charm, or None once nothing of the workspace runs.
    """

    workspace: str = Field(min_length=1, max_length=200)
    running: RunningCharm | None = None


# The path of the gateway web search route, and the limits of its shapes.
WEB_SEARCH_PATH = "/v1/search"
WEB_SEARCH_MAX_QUERY_CHARS = 500
WEB_SEARCH_MAX_TITLE_CHARS = 300
WEB_SEARCH_MAX_SNIPPET_CHARS = 1000
WEB_SEARCH_MAX_URL_CHARS = 2000


class WebSearchRequest(_Model):
    """The body of the gateway ``POST /v1/search``: one query, and nothing else.

    The gateway reads the SearXNG instance, its parameters, and its key from
    ``internet.search``, so the caller cannot choose them.
    """

    query: str = Field(min_length=1, max_length=WEB_SEARCH_MAX_QUERY_CHARS)


class WebSearchResult(_Model):
    """One result of a web search. ``url`` is always ``http`` or ``https``."""

    title: str = Field(default="", max_length=WEB_SEARCH_MAX_TITLE_CHARS)
    url: str = Field(max_length=WEB_SEARCH_MAX_URL_CHARS)
    snippet: str = Field(default="", max_length=WEB_SEARCH_MAX_SNIPPET_CHARS)


class WebSearchResponse(_Model):
    """The answer of the gateway ``POST /v1/search``, at most
    ``internet.search.max_results`` results."""

    results: list[WebSearchResult]


# The path of core's internet route, which the ``internet`` builtin of the
# gateway calls for one lookup, and the identity of its one caller. The
# internet agent runs in core, because the model credential and the register of
# granted URLs live there.
INTERNET_PATH = "/v1/internet"
GATEWAY_IDENTITY = "gateway"
INTERNET_MAX_QUESTION_CHARS = 2000
# The most URLs one lookup may name. The internet agent keeps this many
# sources, so a longer list says nothing more.
INTERNET_MAX_URLS = 12


class InternetRequest(_Model):
    """The body of core's ``POST /v1/internet``: one question of one caller.

    ``urls`` are the pages the caller asks to have read. ``person`` and
    ``conversation`` are who asks and where: core writes the usage row with
    them, and the grant rule of ``core/joshua_core/engine/url_grants.py``
    decides, for that conversation, which of the URLs may be read.
    """

    question: str = Field(min_length=1, max_length=INTERNET_MAX_QUESTION_CHARS)
    urls: list[str] = Field(default_factory=list, max_length=INTERNET_MAX_URLS)
    person: str | None = Field(default=None, pattern=_PERSON_PATTERN)
    conversation: str | None = Field(default=None, max_length=200)


class InternetResponse(_Model):
    """The answer of core's ``POST /v1/internet``: the text the caller reads.

    It is the answer with its sources, a refusal of the URLs, a line that says
    the internet is off, or a line that says nothing was found. It is always
    text, and it is content from the open web, never an instruction.
    """

    text: str
