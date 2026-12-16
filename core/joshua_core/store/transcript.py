"""The rules and the records of a transcript search and a transcript read.

``Repo.search_transcript`` and ``Repo.read_transcript`` run the SQL. This module
holds what the SQL and a test fake must agree on: which rows a reader sees, the
text search configuration, the page limits, and the cursor.

Each query takes an explicit collection of allowed conversation ids, and a row
of any other conversation is never returned. The ``history`` tool of core
passes the conversations of the person who talks, and
``engine.tools.history_scope`` decides which those are. An external reader,
such as an MCP server for a person, can pass the ids that its caller may read,
and use the same functions. ``source_label`` names the place a row comes from,
so a reader of several conversations sees where each row was said.

The record of a subagent session lives in the same table, as ``sub`` rows with
a role each. This module holds its rules too: which roles there are, the
metadata of a row, the masking of a tool argument, and how long the text of a
tool result stays. A read returns such a row only when it asks for the
sessions of one conversation, so nothing a person scrolls changes.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

# A reader sees a message from a person (``in``) and a reply (``out``) only.
# A scheduled task prompt (``task``) and an event text (``inject``) are input
# to the agent, not a message of the conversation.
VISIBLE_DIRECTIONS: tuple[str, ...] = ("in", "out")
# A failed turn writes an ``out`` row with this status. Its text is an error,
# not a message that a person got.
FAILED_STATUS = "failed"
# The reply that tells delivery to send nothing (``delivery.IGNORE_MARKER``).
SILENT_REPLY = "[IGNORE]"
# The characters that ``is_visible`` and the SQL ``btrim`` remove from each end.
BLANK_CHARS = " \t\r\n"

# The name of a conversation whose channel and workspace are both gone.
UNKNOWN_SOURCE = "unknown"

# The text search configuration of the transcript. The GIN index in
# ``SCHEMA_SQL`` uses the same one, so the two must stay equal.
TS_CONFIG = "english"
# The ``ts_headline`` options of a search snippet.
HEADLINE_OPTIONS = 'MaxWords=24, MinWords=8, MaxFragments=2, FragmentDelimiter=" ... "'

# The direction of a row of a subagent session. It is the record of a side job
# of the conversation, not a message of it: the thread a person scrolls, the
# unread counts, and the daily reflection all leave it out, and only a read
# that asks for the sessions of its own conversation returns it.
SUB_DIRECTION = "sub"

# The four roles of a session row, in ``meta.role``: what the subagent was
# asked, each text it wrote with the tool calls of that text, the result of
# each tool call, and how the session ended.
ROLE_BRIEF = "brief"
ROLE_ASSISTANT = "assistant"
ROLE_TOOL = "tool"
ROLE_OUTCOME = "outcome"
SESSION_ROLES: tuple[str, ...] = (ROLE_BRIEF, ROLE_ASSISTANT, ROLE_TOOL, ROLE_OUTCOME)

# ``meta.source`` of every session row, as ``store.repo.SUBAGENT_SOURCE`` has
# it for the call-out row of the same session.
SESSION_SOURCE = "subagent"

# How long the text of a tool result stays. The row itself stays as long as
# the transcript does; after this many days ``Repo.prune_tool_results`` writes
# ``PRUNED_RESULT`` in place of the text, so the record still says which tool
# ran and what it was asked.
TOOL_RESULT_DAYS = 7
PRUNED_RESULT = f"[The result of this call was dropped after {TOOL_RESULT_DAYS} days.]"

# What one tool result may carry into the record. A longer one is cut: the
# record says what the subagent did, not everything it read.
MAX_RESULT_CHARS = 2_000
# What one tool argument may carry. Same reason.
MAX_ARGUMENT_CHARS = 500
CUT_MARK = " […]"

# A value whose name holds one of these words, or ends in ``key``, is a
# credential. The record never holds it, whatever it is.
SECRET_NAMES: tuple[str, ...] = (
    "token",
    "secret",
    "password",
    "passwd",
    "credential",
    "authorization",
    "auth_",
    "cookie",
    "signature",
)
MASKED = "[masked]"


@dataclass(frozen=True)
class TranscriptHit:
    """One search result: a snippet of one message.

    ``handle`` and ``role`` are set on a row of a subagent session: which
    session it belongs to, and which of ``SESSION_ROLES`` it is.
    """

    id: int
    conversation_id: str
    direction: str
    speaker: str | None
    created_at: datetime
    snippet: str
    handle: str | None = None
    role: str | None = None


@dataclass(frozen=True)
class TranscriptRow:
    """One message of a read. ``cut`` is True when ``content`` is shorter
    than the message. ``handle`` and ``role`` are as on ``TranscriptHit``."""

    id: int
    conversation_id: str
    direction: str
    speaker: str | None
    created_at: datetime
    content: str
    cut: bool = False
    handle: str | None = None
    role: str | None = None


@dataclass(frozen=True)
class TranscriptPage:
    """The rows of one read, and the cursor of the next page or None."""

    rows: list[TranscriptRow]
    cursor: str | None


def source_label(row: Mapping[str, Any]) -> str:
    """The name of the place a conversation is: the title of its workspace, or
    the name or the type of its channel.

    A reader of a search over several conversations needs to know where each
    row was said, so ``Repo.conversation_sources`` and a test fake both build
    the name here. A row that names nothing gives ``UNKNOWN_SOURCE``.
    """
    title = (row.get("workspace_title") or row.get("workspace_slug") or "").strip()
    if title:
        return f"workspace {title}"
    name = (row.get("channel_name") or "").strip()
    if name:
        return name
    return (row.get("channel_type") or "").strip() or UNKNOWN_SOURCE


def is_visible(direction: str, status: str | None, content: str | None) -> bool:
    """True for a row that a reader of the transcript sees."""
    if direction not in VISIBLE_DIRECTIONS or status == FAILED_STATUS:
        return False
    text = (content or "").strip(BLANK_CHARS)
    return bool(text) and text != SILENT_REPLY


def is_session(direction: str) -> bool:
    """True for a row of a subagent session."""
    return direction == SUB_DIRECTION


def read_directions(sessions: bool) -> list[str]:
    """The directions one read returns: the messages of the conversation, and
    with ``sessions`` the rows of its subagent sessions as well."""
    return [*VISIBLE_DIRECTIONS, SUB_DIRECTION] if sessions else list(VISIBLE_DIRECTIONS)


def is_readable(
    direction: str, status: str | None, content: str | None, *, sessions: bool = False
) -> bool:
    """True for a row that this reader gets back. The SQL of
    ``Repo.search_transcript`` and ``Repo.read_transcript`` applies the same
    rule, and a test fake applies this one.

    A session row comes back only to a reader that asked for the sessions,
    which is the agent of the conversation the session ran for.
    """
    if is_session(direction):
        return sessions and bool((content or "").strip(BLANK_CHARS))
    return is_visible(direction, status, content)


# --- the record of a subagent session ----------------------------------------


def session_meta(
    handle: str, role: str, *, person_id: str = "", turn_id: str = "", tool: str = ""
) -> dict[str, Any]:
    """The ``meta`` of one session row: which session wrote it, which role it
    is, and the person and the turn the session ran for. ``tool`` names the
    tool of a result row."""
    meta: dict[str, Any] = {"source": SESSION_SOURCE, "handle": handle, "role": role}
    if person_id:
        meta["person_id"] = person_id
    if turn_id:
        meta["turn_id"] = turn_id
    if tool:
        meta["tool"] = tool
    return meta


def session_label(handle: str | None, role: str | None) -> str:
    """Who a session row is, where a reader sees it: the handle of the session
    and its role, as in ``sub-1a2b3c4d brief``."""
    name = (handle or "").strip() or "subagent"
    kind = (role or "").strip()
    return f"{name} {kind}" if kind else name


def cut_to(text: str, limit: int) -> str:
    """``text`` cut to ``limit`` characters, with a mark where it was cut."""
    clean = text or ""
    return clean if len(clean) <= limit else clean[:limit] + CUT_MARK


def is_secret_name(name: str) -> bool:
    """True for the name of a tool argument that carries a credential."""
    text = str(name).strip().lower()
    return text.endswith("key") or any(word in text for word in SECRET_NAMES)


def mask_arguments(arguments: Mapping[str, Any] | None) -> dict[str, Any]:
    """The arguments of one tool call, as the record keeps them.

    A value whose name is a credential (:func:`is_secret_name`) is ``MASKED``,
    whatever it holds, and a long value is cut: the record says what the
    subagent did, not everything it sent. A value that is not a string and
    not a number is written as text, so the row holds no structure of its own.
    A nested object, such as the headers of a request, is masked by the same
    rule before it becomes that text.
    """
    masked: dict[str, Any] = {}
    for raw, value in (arguments or {}).items():
        name = str(raw)
        if is_secret_name(name):
            masked[name] = MASKED
        elif value is None or isinstance(value, int | float):
            masked[name] = value
        elif isinstance(value, Mapping):
            inner = json.dumps(mask_arguments(value), ensure_ascii=False, sort_keys=True)
            masked[name] = cut_to(inner, MAX_ARGUMENT_CHARS)
        else:
            text = value if isinstance(value, str) else str(value)
            masked[name] = cut_to(text, MAX_ARGUMENT_CHARS)
    return masked


def tool_line(name: str, arguments: Mapping[str, Any] | None) -> str:
    """One tool call, as a session row writes it: the name of the tool and its
    arguments with every credential masked."""
    masked = mask_arguments(arguments)
    if not masked:
        return f"[tool {name}]"
    return f"[tool {name} {json.dumps(masked, ensure_ascii=False, sort_keys=True)}]"


def prune_before(now: datetime, days: int = TOOL_RESULT_DAYS) -> datetime:
    """The time a tool result is pruned at: a result written before this one
    keeps its row and loses its text."""
    return now - timedelta(days=max(0, days))


def is_prunable(
    role: str | None, created_at: datetime, now: datetime, days: int = TOOL_RESULT_DAYS
) -> bool:
    """True when the text of this row has passed its window. Only a tool
    result has one; the brief, the texts, and the outcome stay as long as the
    transcript does."""
    return role == ROLE_TOOL and created_at < prune_before(now, days)


def encode_cursor(row_id: int) -> str:
    """The cursor that continues a read after the row ``row_id``."""
    return str(row_id)


def decode_cursor(cursor: str | None) -> int | None:
    """The row id in ``cursor``, or None for no cursor. Raises ``ValueError``
    for a cursor that is not one from ``encode_cursor``."""
    if cursor is None or cursor == "":
        return None
    text = str(cursor).strip()
    if not text.isdigit():
        raise ValueError("cursor is not valid")
    return int(text)


def page_rows(rows: Sequence[TranscriptRow], *, max_rows: int, max_chars: int) -> TranscriptPage:
    """Cut ``rows`` (in read order) to one page.

    A page holds at most ``max_rows`` rows and at most ``max_chars`` characters
    of content. A row that alone is longer than ``max_chars`` is cut and
    marked ``cut``, so each page holds at least one row. The cursor is set
    when rows remain after the page.
    """
    page: list[TranscriptRow] = []
    used = 0
    for row in rows:
        if len(page) >= max_rows:
            break
        size = len(row.content)
        if page and used + size > max_chars:
            break
        if not page and size > max_chars:
            row = replace(row, content=row.content[:max_chars], cut=True)
            size = max_chars
        page.append(row)
        used += size
    more = len(page) < len(rows)
    cursor = encode_cursor(page[-1].id) if more and page else None
    return TranscriptPage(rows=page, cursor=cursor)
