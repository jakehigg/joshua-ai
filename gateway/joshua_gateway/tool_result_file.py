"""Where a tool result that is too big for one reply is kept.

A file of a repository, a pipeline log, a lock file: one MCP tool result can be
hundreds of kilobytes, and no reply carries that. The gateway therefore saves
the whole result in the scratch space of the conversation that asked for it,
under `tool-results/<server>-<tool>-<n>.txt`, and puts one note at the head of
the result that names the file. The agent then reads the part it needs with
`scratch_read` or finds a line in it with `scratch_search`, the scratch tools of
core. It needs no shell for any of it.

``scratch.save_result_over_chars`` is the size from which a result is saved; 0
saves none. The note goes in front of every other block, and the reply keeps
that much of the text behind it and no more: the runtime of a session replaces
a tool result that is too big for it, note and all, with a message about a file
of its own that the agent cannot read. What the model gets is therefore the
note, the head of the result, and every block that carries no text.

The conversation comes from ``X-Joshua-Conversation``, which only a caller of
``gateway.person_header_callers`` may send, so no tool argument and no upstream
can name another conversation's space. A save that cannot be done — a cap, a
bad conversation id, a full volume — is one log line, and the result goes on as
it is.
"""

from __future__ import annotations

from typing import Any

import mcp_types as types
from joshua_shared import config, scratch
from joshua_shared.log import get_logger

from joshua_gateway import tool_result_cap

logger = get_logger("gateway.tool_result_file")

# The note the model reads at the head of a result that was saved. It names the
# file, the size, how much of the text is in the reply, and the two tools that
# read the rest.
SAVED_NOTE = (
    "[This result is {size} characters, which is too much for one reply, so the whole of it is "
    "in the scratch space of this conversation as {path} and only the first {kept} characters "
    "are below. Read a window of the file with `scratch_read`, or find the lines you need with "
    "`scratch_search`. Do not ask for a shell.]"
)


def save_limit() -> int:
    """``scratch.save_result_over_chars`` of the current config, or 0.

    Read on each call, so a reload of the config changes the next tool call. A
    config that cannot be read saves nothing.
    """
    try:
        return config.load().scratch.save_result_over_chars
    except Exception as exc:  # noqa: BLE001 — a tool call never fails on this
        logger.warning({"message": "scratch save limit unavailable", "error": type(exc).__name__})
        return 0


def result_text(res: Any) -> str:
    """The text of ``res``, joined as the saved file holds it.

    Every block that carries text counts, a file in an embedded resource
    included (``tool_result_cap.block_text``): such a resource is how a server
    answers with a file, and it is the biggest part of the results this module
    is for.
    """
    texts = [
        text
        for text in (
            tool_result_cap.block_text(block) for block in (getattr(res, "content", None) or [])
        )
        if text is not None
    ]
    return "\n\n".join(texts)


def keep(res: Any, conversation: str | None, server: str, tool: str) -> Any:
    """``res`` with the note of its saved copy and the head of its text, or
    ``res`` as it is.

    The result is saved when a conversation is known and its text crosses
    ``scratch.save_result_over_chars``. The reply then holds the note, that
    many characters of the text, and every block that carries no text; the
    structured copy goes, because it is the same text again. The whole of it is
    in the file, which is what the scratch tools read.
    """
    limit = save_limit()
    if not conversation or limit <= 0:
        return res
    text = result_text(res)
    if len(text) <= limit:
        return res
    try:
        entry = scratch.space(conversation).save_result(f"{server}-{tool}", text)
    except (ValueError, scratch.ScratchError, OSError) as exc:
        logger.warning(
            {
                "message": "tool result not saved to the scratch space",
                "server": server,
                "tool": tool,
                "error": str(exc),
            }
        )
        return res
    logger.info(
        {
            "message": "tool result saved to the scratch space",
            "server": server,
            "tool": tool,
            "path": entry.path,
            "size": entry.size,
        }
    )
    note = types.TextContent(
        type="text", text=SAVED_NOTE.format(size=len(text), path=entry.path, kept=limit)
    )
    head = types.TextContent(type="text", text=text[:limit])
    rest = [
        block
        for block in (getattr(res, "content", None) or [])
        if tool_result_cap.block_text(block) is None
    ]
    return res.model_copy(update={"content": [note, head, *rest], "structured_content": None})
