"""The size of one MCP tool result that a workspace turn takes.

A workspace thread runs a project, and a project is read through tools: a file
of a repository, a pipeline log, the check runs of a pull request, a task. One
such result can be most of the context of a session, and the session reads it
again after every reset. ``workspaces.tool_result_max_chars`` is the size of
one result for a turn that comes from a workspace thread
(``X-Joshua-Workspace``); the gateway cuts a longer one in ``proxy.py``, where
every tool call of every upstream and of the builtin servers passes.

The cut is for the workspace thread alone. Every other chat gets the whole
result, because a normal chat does not read a repository turn after turn.

A cut result keeps no structured copy of itself, because that copy is the same
text again, so the tool list of a workspace session declares no output schema
either: a client that validates a result against that schema would otherwise
refuse the cut one.

The note says what a session does with the rest. The whole result is in the
scratch space of the conversation (``tool_result_file``), so ``scratch_read``
and ``scratch_search`` read on from where the cut falls. Asking the tool again
for a smaller part works too, and so does sending the whole reading job to a
subagent, which reads it all in a session of its own and reports the conclusion
(``docs/subagent.md``).
"""

from __future__ import annotations

from typing import Any

from joshua_shared import config
from joshua_shared.log import get_logger

logger = get_logger("gateway.tool_result_cap")

# What the note says after a cut. It names no tool and no path: it is the same
# line for every server.
CUT_NOTE = (
    "[Cut here: the result was {size} characters and a workspace turn takes {limit}. "
    "You cannot read on from here. Read the rest from the scratch file named at the head of "
    "this result with `scratch_read` or `scratch_search`, call the tool again for a smaller "
    "part (one file, one job, one page), or give the whole reading job to a subagent with "
    "this server in its tools: it reads it all in a session of its own and reports back in a "
    "few hundred words.]"
)

# What the note says for the text blocks a cut result has no room for.
DROP_NOTE = (
    "[{dropped} more part(s) of this result are not here: a workspace turn takes "
    "{limit} characters of one result.]"
)


def block_text(block: Any) -> str | None:
    """The text one content block of a result carries, or None for no text.

    A text block carries it directly. A server that answers with a file sends
    an embedded resource instead, and the text of the file is in its
    ``resource``: github's ``get_file_contents`` answers that way, and that
    text is the biggest part of such a result. An image, a binary resource,
    and a resource link carry no text at all.
    """
    text = getattr(block, "text", None)
    if isinstance(text, str):
        return text
    inner = getattr(getattr(block, "resource", None), "text", None)
    return inner if isinstance(inner, str) else None


def workspace_limit() -> int:
    """``workspaces.tool_result_max_chars`` of the current config, or 0.

    Read on each call, so a reload of the config changes the next tool call. A
    config that cannot be read does not cut a result.
    """
    try:
        return config.load().workspaces.tool_result_max_chars
    except Exception as exc:  # noqa: BLE001 — a tool call never fails on this
        logger.warning({"message": "tool result cap unavailable", "error": type(exc).__name__})
        return 0


def cut(text: str, limit: int) -> str | None:
    """``text`` cut to ``limit`` characters with :data:`CUT_NOTE`, or None.

    None means that the text is within the limit, so the caller keeps the
    result it has. A limit of 0 or less cuts nothing.
    """
    if limit <= 0 or len(text) <= limit:
        return None
    note = CUT_NOTE.format(size=len(text), limit=limit)
    return f"{text[:limit]}\n{note}"


def dropped_note(dropped: int, limit: int) -> str:
    """The note for the text blocks a cut result has no room for."""
    return DROP_NOTE.format(dropped=dropped, limit=limit)
