"""Where a tool result that is too big for one reply is kept.

A file of a repository, a pipeline log, a lock file: one MCP tool result can be
hundreds of kilobytes, and no reply carries that. The gateway therefore saves
the whole result in the scratch space of the conversation that asked for it,
under `tool-results/<server>-<tool>-<n>.txt`, and puts one note at the head of
the result that names the file. The agent then reads the part it needs with
`scratch_read` or finds a line in it with `scratch_search`
(`core/joshua_core/engine/tools/scratch.py`). It needs no shell for any of it.

``scratch.save_result_over_chars`` is the size from which a result is saved; 0
saves none. The note goes in front of every other block, so it survives both
the cut of a workspace turn (``tool_result_cap``) and the preview that the CLI
keeps of a result it persists itself.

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

logger = get_logger("gateway.tool_result_file")

# The note the model reads at the head of a result that was saved. It names the
# file, the size, and the two tools that read it.
SAVED_NOTE = (
    "[This result is {size} characters, which is too much for one reply, so the whole of it is "
    "in the scratch space of this conversation as {path}. Read a window of it with "
    "`scratch_read`, or find the lines you need with `scratch_search`. Do not ask for a shell.]"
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
    """The text blocks of ``res``, joined as the saved file holds them."""
    texts = [
        block.text
        for block in (getattr(res, "content", None) or [])
        if isinstance(getattr(block, "text", None), str)
    ]
    return "\n\n".join(texts)


def keep(res: Any, conversation: str | None, server: str, tool: str) -> Any:
    """``res`` with the note of its saved copy, or ``res`` as it is.

    The result is saved when a conversation is known and its text crosses
    ``scratch.save_result_over_chars``. Nothing of the result is dropped here:
    the note is one block more, and the cut of a workspace turn is the only
    thing that shortens a result.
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
    note = types.TextContent(type="text", text=SAVED_NOTE.format(size=len(text), path=entry.path))
    blocks = [note, *(getattr(res, "content", None) or [])]
    return res.model_copy(update={"content": blocks})
