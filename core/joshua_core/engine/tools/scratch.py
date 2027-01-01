"""In-process ``scratch`` tool server: the working files of one conversation.

Four tools, over the scratch folder of the conversation that calls them:

- ``scratch_list(prefix?)``: each file, its size, when it was written, and when
  it expires.
- ``scratch_read(path, offset?, limit?, unit?)``: one window of a file, with
  the length of the whole and the offset of the next window.
- ``scratch_search(path, pattern, literal?, context?, max_matches?)``: the
  lines that match, with their numbers and the lines around them.
- ``scratch_write(path, text, mode?)``: UTF-8 text, so the agent keeps a note
  or hands a long text to a subagent.

The folder is ``<data>/scratch/<conversation id>``, and the server closes over
that id from ``ToolDeps``: no argument of a tool names a conversation, so a
session reaches its own space and no other one, whatever the role of the person
is. A subagent of the conversation gets a server over the same folder
(``engine/subagent.py``), so a big result a turn saved is readable by the
session it sends to read it.

``joshua_shared.scratch`` holds every path check, every cap, and the text of
every refusal; this module is the tool surface over it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from joshua_shared import scratch
from joshua_shared.config import JoshuaConfig

from joshua_core.engine.agent import create_sdk_mcp_server, tool
from joshua_core.engine.tools import ToolDeps

SERVER_NAME = "scratch"

_PATH_DESC = "The file, relative to your scratch space, as scratch_list gives it."

_LIST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "prefix": {
            "type": "string",
            "description": "Only the files whose path starts with this, such as 'tool-results/'.",
        }
    },
}

_READ_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "description": _PATH_DESC},
        "offset": {
            "type": "integer",
            "description": "Where the window starts: the line number counted from 0, or the byte.",
        },
        "limit": {
            "type": "integer",
            "description": "How many lines or bytes to read. Each answer has a cap of its own.",
        },
        "unit": {
            "type": "string",
            "enum": list(scratch.READ_UNITS),
            "description": "Read by 'lines' (the default) or by 'bytes'.",
        },
    },
    "required": ["path"],
}

_SEARCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "description": _PATH_DESC},
        "pattern": {
            "type": "string",
            "description": "What to find. A plain string, unless you set literal to false.",
        },
        "literal": {
            "type": "boolean",
            "description": "True (the default) finds the string itself; false reads it as a regex.",
        },
        "context": {
            "type": "integer",
            "description": f"Lines to show around a match (default {scratch.CONTEXT_DEFAULT}, "
            f"most {scratch.CONTEXT_MAX}).",
        },
        "max_matches": {
            "type": "integer",
            "description": f"Matches to report (default {scratch.MATCHES_DEFAULT}, "
            f"most {scratch.MATCHES_MAX}).",
        },
    },
    "required": ["path", "pattern"],
}

_WRITE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": "Where to write, relative to your scratch space.",
        },
        "text": {"type": "string", "description": "The text of the file. UTF-8 text only."},
        "mode": {
            "type": "string",
            "enum": list(scratch.WRITE_MODES),
            "description": "'create' (the default) writes a new file, 'overwrite' replaces one, "
            "'append' adds to the end of one.",
        },
    },
    "required": ["path", "text"],
}


def _reply(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}]}


def _number(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def do_list(space: scratch.Space, *, prefix: Any = None) -> str:
    """The files of the space, or the reason the call gives none."""
    try:
        return space.listing(str(prefix) if prefix else None)
    except scratch.ScratchError as exc:
        return str(exc)


def do_read(
    space: scratch.Space, *, path: Any, offset: Any = None, limit: Any = None, unit: Any = None
) -> str:
    """One window of a file, or the reason the call gives none."""
    try:
        return space.read(
            str(path or ""),
            offset=_number(offset),
            limit=_number(limit),
            unit=str(unit or scratch.LINES),
        )
    except scratch.ScratchError as exc:
        return str(exc)


def do_search(
    space: scratch.Space,
    *,
    path: Any,
    pattern: Any,
    literal: Any = True,
    context: Any = None,
    max_matches: Any = None,
) -> str:
    """The matching lines of a file, or the reason the call gives none."""
    try:
        return space.search(
            str(path or ""),
            str(pattern or ""),
            literal=literal is not False,
            context=_number(context, scratch.CONTEXT_DEFAULT),
            max_matches=_number(max_matches, scratch.MATCHES_DEFAULT),
        )
    except scratch.ScratchError as exc:
        return str(exc)


def do_write(space: scratch.Space, *, path: Any, text: Any, mode: Any = None) -> str:
    """Write a file, and say what it now is, or why nothing was written."""
    try:
        entry = space.write(str(path or ""), str(text or ""), str(mode or scratch.CREATE))
    except scratch.ScratchError as exc:
        return str(exc)
    return f"Wrote {entry.path}, {entry.size} bytes. It expires {entry.expires:%Y-%m-%d %H:%M} UTC."


def build_scratch_server(
    key: str, *, data_dir: Path | str | None = None, settings: JoshuaConfig | None = None
) -> Any:
    """Build the in-process ``scratch`` MCP server over the space of ``key``.

    ``key`` is the id of the conversation, and it comes from the session, never
    from a tool argument. A key that is not an id raises ``ValueError``, so no
    server reaches a folder of its own making.
    """
    space = scratch.space(key, root=data_dir, settings=settings)

    @tool(
        "scratch_list",
        "List the files in the scratch space of this conversation: a tool result that was "
        "too big for one reply, and anything you wrote yourself. Gives the path, the size, "
        "and when each one expires.",
        _LIST_SCHEMA,
    )
    async def scratch_list(args: dict[str, Any]) -> dict[str, Any]:
        return _reply(do_list(space, prefix=args.get("prefix")))

    @tool(
        "scratch_read",
        "Read one window of a file in your scratch space: the lines from 'offset', or the "
        "bytes with unit 'bytes'. The answer says how long the whole file is and the offset "
        "of the next window, so you read a big result part by part.",
        _READ_SCHEMA,
    )
    async def scratch_read(args: dict[str, Any]) -> dict[str, Any]:
        return _reply(
            do_read(
                space,
                path=args.get("path"),
                offset=args.get("offset"),
                limit=args.get("limit"),
                unit=args.get("unit"),
            )
        )

    @tool(
        "scratch_search",
        "Find the lines of a file in your scratch space that hold a string, with their line "
        "numbers and the lines around them. Use this before scratch_read on a big file: it "
        "tells you which window to read.",
        _SEARCH_SCHEMA,
    )
    async def scratch_search(args: dict[str, Any]) -> dict[str, Any]:
        return _reply(
            do_search(
                space,
                path=args.get("path"),
                pattern=args.get("pattern"),
                literal=args.get("literal", True),
                context=args.get("context"),
                max_matches=args.get("max_matches"),
            )
        )

    @tool(
        "scratch_write",
        "Write a UTF-8 text file in your scratch space: a note of what you found, or a long "
        "text for a subagent to read. The space is this conversation's alone, and nothing in "
        "it reaches the wiki, the journal, or your memory.",
        _WRITE_SCHEMA,
    )
    async def scratch_write(args: dict[str, Any]) -> dict[str, Any]:
        return _reply(
            do_write(space, path=args.get("path"), text=args.get("text"), mode=args.get("mode"))
        )

    return create_sdk_mcp_server(
        name=SERVER_NAME,
        version="1.0.0",
        tools=[scratch_list, scratch_read, scratch_search, scratch_write],
    )


def register(manager: Any, settings: JoshuaConfig, data_dir: Path | str | None = None) -> None:
    """Wire the ``scratch`` builtin for every job of a turn.

    The factory declines for a conversation whose id is not an id, so a session
    that somehow has no conversation simply holds no scratch server.
    """

    def factory(deps: ToolDeps) -> Any:
        try:
            return build_scratch_server(deps.conversation.id, data_dir=data_dir, settings=settings)
        except ValueError:
            return None

    manager.register_builtin(SERVER_NAME, factory)
