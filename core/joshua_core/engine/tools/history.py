"""In-process ``history`` tool server: the transcript of a person's history.

Two tools, both read-only:

- ``search_history(query, limit?, scope?)`` finds messages by words, newest
  first, with a snippet of each.
- ``read_history(start, end?, cursor?, scope?)`` gives the full messages of a
  time window, oldest first, one page at a time.

Neither tool takes a conversation, a channel, or a person. The scope is every
conversation of the person who talks, across channels and workspaces, and
``history_scope`` holds the rule and the limit of a shared place: a group
channel and a shared workspace read their own rows only. ``scope`` narrows a
read to this conversation (``here``) or to one personal workspace. Each result
names the place it comes from and its time. Times are in ``ToolDeps.tz``; a
time with no offset is read in that zone.

``scope`` ``sessions`` reads one more thing: the record of the subagent
sessions of this conversation, where each line names the session and its role
instead of a speaker. No other scope returns such a row, and no other
conversation reads this one's sessions.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from joshua_core.engine.agent import create_sdk_mcp_server, tool
from joshua_core.engine.tools import ToolDeps
from joshua_core.engine.tools.history_scope import (
    SCOPE_ALL,
    SCOPE_HERE,
    SCOPE_SESSIONS,
    HistoryScope,
    resolve_scope,
)
from joshua_core.store.transcript import (
    UNKNOWN_SOURCE,
    TranscriptHit,
    TranscriptRow,
    is_session,
    session_label,
)

SERVER_NAME = "history"

SEARCH_DEFAULT_LIMIT = 10
SEARCH_MAX_LIMIT = 50
# A search snippet holds at most this many characters.
SNIPPET_CHARS = 300
# One read gives at most this many messages and this many characters of text.
READ_MAX_ROWS = 60
READ_MAX_CHARS = 12_000

_TIME_FORMAT = "%Y-%m-%d %H:%M"


def _reply(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}]}


def parse_time(value: Any, tz: str) -> datetime:
    """Read an ISO date or date and time. A value with no offset is in ``tz``.

    A date alone is the start of that day. Raises ``ValueError`` for a value
    that is not ISO.
    """
    text = str(value or "").strip()
    if not text:
        raise ValueError("a time is required")
    zone = ZoneInfo(tz)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        parsed = datetime.combine(date.fromisoformat(text), time())
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=zone)
    return parsed


def _label(
    direction: str,
    speaker: str | None,
    deps: ToolDeps,
    handle: str | None = None,
    role: str | None = None,
) -> str:
    if is_session(direction):
        return session_label(handle, role)
    if direction == "out":
        return "you"
    return speaker or deps.conversation.person_id or "person"


def _stamp(at: datetime, tz: str) -> str:
    return at.astimezone(ZoneInfo(tz)).strftime(_TIME_FORMAT)


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _source(conversation_id: str, sources: dict[str, str]) -> str:
    return sources.get(str(conversation_id), UNKNOWN_SOURCE)


def format_hits(
    hits: list[TranscriptHit], deps: ToolDeps, scope: HistoryScope, sources: dict[str, str]
) -> str:
    """One line per hit: time, where it was said, who, snippet."""
    if not hits:
        return f"No message in {scope.label} matches."
    lines = [f"{len(hits)} messages, newest first, in {scope.label}. Times are in {deps.tz}."]
    for hit in hits:
        snippet = _one_line(hit.snippet)
        if len(snippet) > SNIPPET_CHARS:
            snippet = snippet[: SNIPPET_CHARS - 3] + "..."
        who = _label(hit.direction, hit.speaker, deps, hit.handle, hit.role)
        where = _source(hit.conversation_id, sources)
        lines.append(f"[{_stamp(hit.created_at, deps.tz)}, {where}] {who}: {snippet}")
    return "\n".join(lines)


def format_rows(
    rows: list[TranscriptRow],
    cursor: str | None,
    deps: ToolDeps,
    scope: HistoryScope,
    sources: dict[str, str],
) -> str:
    """The messages of one page, then what to do for the next page."""
    if not rows:
        return f"No message in {scope.label} in this window."
    lines = [f"{scope.label.capitalize()}. Times are in {deps.tz}."]
    for row in rows:
        who = _label(row.direction, row.speaker, deps, row.handle, row.role)
        cut = " [message cut]" if row.cut else ""
        where = _source(row.conversation_id, sources)
        lines.append(f"[{_stamp(row.created_at, deps.tz)}, {where}] {who}: {row.content}{cut}")
    if cursor is not None:
        lines.append(
            f'[More messages in this window: call read_history again with cursor "{cursor}".]'
        )
    else:
        lines.append("[End of this window.]")
    return "\n".join(lines)


async def do_search_history(
    deps: ToolDeps, *, query: str, limit: Any = None, scope: Any = None
) -> str:
    """Search the person's history. ``limit`` is cut to 1..``SEARCH_MAX_LIMIT``."""
    query = (query or "").strip()
    if not query:
        return "Give words to search for."
    try:
        n = int(limit) if limit else SEARCH_DEFAULT_LIMIT
    except (TypeError, ValueError):
        n = SEARCH_DEFAULT_LIMIT
    n = max(1, min(n, SEARCH_MAX_LIMIT))
    reach = await resolve_scope(deps, str(scope) if scope else None)
    if reach.error:
        return reach.error
    hits = await deps.repo.search_transcript(
        reach.conversation_ids, query, limit=n, sessions=reach.sessions
    )
    sources = await deps.repo.conversation_sources({hit.conversation_id for hit in hits})
    return format_hits(hits, deps, reach, sources)


async def do_read_history(
    deps: ToolDeps,
    *,
    start: Any,
    end: Any = None,
    cursor: Any = None,
    scope: Any = None,
    now: datetime | None = None,
) -> str:
    """Read the person's history from ``start`` to ``end`` (default now)."""
    try:
        start_at = parse_time(start, deps.tz)
        end_at = parse_time(end, deps.tz) if end else (now or datetime.now(UTC))
    except (ValueError, KeyError):
        return "start and end must be ISO times, for example 2026-01-31T18:00."
    if end_at <= start_at:
        return "end must be after start."
    reach = await resolve_scope(deps, str(scope) if scope else None)
    if reach.error:
        return reach.error
    try:
        page = await deps.repo.read_transcript(
            reach.conversation_ids,
            start_at,
            end_at,
            cursor=str(cursor) if cursor else None,
            max_rows=READ_MAX_ROWS,
            max_chars=READ_MAX_CHARS,
            sessions=reach.sessions,
        )
    except ValueError:
        return "The cursor is not valid. Use the cursor from the last read_history result."
    sources = await deps.repo.conversation_sources({row.conversation_id for row in page.rows})
    return format_rows(page.rows, page.cursor, deps, reach, sources)


_SEARCH_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": 'Words to find. "a phrase", or, and -word also work.',
        },
        "limit": {
            "type": "integer",
            "description": f"Maximum results (default {SEARCH_DEFAULT_LIMIT}, "
            f"most {SEARCH_MAX_LIMIT}).",
        },
        "scope": {
            "type": "string",
            "description": (
                f"Where to look: '{SCOPE_ALL}' (the default) is every conversation "
                f"of the person, across channels and workspaces; '{SCOPE_HERE}' is "
                "this conversation only; a workspace slug or id is that workspace "
                f"only; '{SCOPE_SESSIONS}' is the record of the subagent sessions "
                "of this conversation, which no other scope reads. In a group chat "
                "or a shared workspace the read is always that place alone."
            ),
        },
    },
    "required": ["query"],
}

_READ_SCHEMA = {
    "type": "object",
    "properties": {
        "start": {"type": "string", "description": "ISO time; the window starts here."},
        "end": {"type": "string", "description": "ISO time; the window ends here. Default: now."},
        "cursor": {"type": "string", "description": "The cursor from the last result."},
        "scope": {
            "type": "string",
            "description": (
                f"Where to look: '{SCOPE_ALL}' (the default) is every conversation "
                f"of the person, across channels and workspaces; '{SCOPE_HERE}' is "
                "this conversation only; a workspace slug or id is that workspace "
                f"only; '{SCOPE_SESSIONS}' is the record of the subagent sessions "
                "of this conversation, which no other scope reads. In a group chat "
                "or a shared workspace the read is always that place alone."
            ),
        },
    },
    "required": ["start"],
}


def build_history_server(deps: ToolDeps) -> Any:
    """Build the in-process ``history`` MCP server bound to one turn."""

    @tool(
        "search_history",
        "Search the messages of the person's whole history by words, across "
        "channels and workspaces. Gives the time, where it was said, who wrote "
        "it, and a snippet, newest first. Narrow it with 'scope'.",
        _SEARCH_SCHEMA,
    )
    async def search_history(args: dict[str, Any]) -> dict[str, Any]:
        text = await do_search_history(
            deps,
            query=args.get("query", ""),
            limit=args.get("limit"),
            scope=args.get("scope"),
        )
        return _reply(text)

    @tool(
        "read_history",
        "Read the full messages of the person's history for a time window, "
        "across channels and workspaces. Times with no offset are local. A long "
        "window comes in pages: pass the cursor of the last result for the next "
        "page. Narrow it with 'scope'.",
        _READ_SCHEMA,
    )
    async def read_history(args: dict[str, Any]) -> dict[str, Any]:
        text = await do_read_history(
            deps,
            start=args.get("start"),
            end=args.get("end"),
            cursor=args.get("cursor"),
            scope=args.get("scope"),
        )
        return _reply(text)

    return create_sdk_mcp_server(
        name=SERVER_NAME, version="1.0.0", tools=[search_history, read_history]
    )


def register(manager: Any) -> None:
    """Wire the ``history`` builtin into the conversation manager."""
    manager.register_builtin(SERVER_NAME, build_history_server)
