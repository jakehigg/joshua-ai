"""MCP filtering-proxy logic.

Connects to a real upstream MCP server (stdio/http/sse) and builds a low-level MCP
``Server`` whose handlers forward every request to that upstream, but filter
``tools/list`` to an allowlist and reject a filtered-out tool at call time (the MCP
framework does not, so the gateway enforces it). A ``builtin`` upstream runs
in-process (the files MCP) over an in-memory transport, so the same filter, policy,
and call-log path applies to it. Only this module, ``upstream.py``, and
``files_mcp`` import the ``mcp`` package.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any, Protocol

import mcp_types as types
from joshua_shared.log import get_logger
from mcp import ClientSession
from mcp.client._memory import InMemoryTransport
from mcp.client.sse import sse_client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel import Server
from mcp.shared._httpx_utils import create_mcp_http_client
from mcp.shared.exceptions import MCPError
from pydantic import ValidationError

from joshua_gateway import tool_result_cap, tool_result_file
from joshua_gateway.catalog import ServerSpec, permits
from joshua_gateway.observability import (
    conversation_ctx,
    group_ctx,
    person_ctx,
    workspace_ctx,
    workspace_people_ctx,
)
from joshua_gateway.repo_check import NO_CHECK, CallCheck
from joshua_gateway.workspace_items import WORKSPACE_META_KEY, WORKSPACE_PEOPLE_META_KEY

log = get_logger("gateway.proxy")

OnCall = Callable[[str, float, str, str | None], None]
# ``(tool, reason)`` of a tool result that is a refusal.
OnRefusal = Callable[[str, str], None]
# ``(tool, arguments, result, workspace)`` of a successful call from a workspace.
OnWorkspaceResult = Callable[[str, dict[str, Any], Any, str], None]
# ``(tool, arguments, workspace)`` of a call from a workspace, before it runs.
# The answer refuses the call, warns about it, or does neither.
BeforeWorkspaceCall = Callable[[str, dict[str, Any], str], Awaitable[CallCheck]]

# A reason of a refusal is a fixed word, such as ``busy``. Any other text in
# ``reason`` is logged as :data:`OTHER_REASON`, so a log line never holds text
# of an upstream.
_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}\Z")
OTHER_REASON = "other"
# The longest text result that the refusal check reads as JSON.
_REFUSAL_TEXT_MAX = 64 * 1024

# The only variables a stdio child inherits from the gateway. It never sees a
# fleet token, another entry's credential, or the database URL: the child's
# environment is this base plus the entry's own ``env`` block.
CHILD_BASE_VARS = ("PATH", "HOME", "LANG")

# A stderr line longer than this is truncated in the log.
_STDERR_LINE_MAX = 500
# Enough for a long startup banner; a child that writes more than this without a
# newline is not writing lines, so the buffer is dropped rather than grown.
_STDERR_BUFFER_MAX = 64 * 1024


def child_env(cfg: dict[str, Any]) -> dict[str, str]:
    """The environment for a stdio child: a minimal base plus the entry's ``env``.

    ``path_prepend`` puts the entry's own install directories ahead of the image
    PATH, so a package server runs its own executable and not another entry's.
    """
    env = {name: os.environ[name] for name in CHILD_BASE_VARS if name in os.environ}
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    prepend = [str(p) for p in cfg.get("path_prepend") or []]
    if prepend:
        env["PATH"] = os.pathsep.join([*prepend, env["PATH"]])
    env.update(cfg.get("env") or {})
    return env


class _StderrProtocol(asyncio.Protocol):
    """Turn a child's stderr bytes into one log record per line."""

    def __init__(self, name: str):
        self.name = name
        self._buffer = b""

    def data_received(self, data: bytes) -> None:
        self._buffer += data
        *lines, self._buffer = self._buffer.split(b"\n")
        for line in lines:
            self._emit(line)
        if len(self._buffer) > _STDERR_BUFFER_MAX:
            self._emit(self._buffer)
            self._buffer = b""

    def connection_lost(self, exc: Exception | None) -> None:
        if self._buffer:  # a last line with no newline
            self._emit(self._buffer)
            self._buffer = b""

    def _emit(self, raw: bytes) -> None:
        text = raw.decode("utf-8", "replace").rstrip()
        if text:
            log.info(
                {"message": "upstream stderr", "server": self.name, "line": text[:_STDERR_LINE_MAX]}
            )


@asynccontextmanager
async def stderr_to_log(name: str):
    """Yield a write end for a child's stderr; each line reaches the gateway log.

    The reader is an event-loop transport, not a thread, so closing it releases
    the pipe at once and a child that never exits cannot leak a blocked reader.
    The log formatter redacts a bearer and a credential prefix, so a server that
    prints its own configuration does not leak it.

    An event loop that cannot read a pipe falls back to the gateway's own stderr,
    which is where a stdio child's stderr went before.
    """
    read_fd, write_fd = os.pipe()
    loop = asyncio.get_running_loop()
    try:
        transport, _ = await loop.connect_read_pipe(
            lambda: _StderrProtocol(name), os.fdopen(read_fd, "rb", 0)
        )
    except NotImplementedError:  # pragma: no cover — not POSIX
        os.close(read_fd)
        os.close(write_fd)
        yield sys.stderr
        return
    try:
        with os.fdopen(write_fd, "w", buffering=1) as errlog:
            yield errlog
    finally:
        transport.close()


@asynccontextmanager
async def upstream_streams(cfg: dict[str, Any], name: str = "upstream"):
    """Open read/write streams to an upstream MCP server by transport type."""
    typ = cfg.get("type", "stdio")
    if typ == "builtin":
        from joshua_gateway.files_mcp.server import build_builtin_server

        server = build_builtin_server(cfg["builtin"], cfg.get("options", {}))
        async with InMemoryTransport(server) as (read, write):
            yield read, write
    elif typ == "stdio":
        params = StdioServerParameters(
            command=cfg["command"],
            args=cfg.get("args", []),
            env=child_env(cfg),
            cwd=cfg.get("cwd"),
        )
        async with stderr_to_log(name) as errlog:
            async with stdio_client(params, errlog=errlog) as (read, write):
                yield read, write
    elif typ in ("http", "streamable-http"):
        headers = cfg.get("headers")
        async with AsyncExitStack() as stack:
            http_client = await stack.enter_async_context(create_mcp_http_client(headers=headers))
            read, write = await stack.enter_async_context(
                streamable_http_client(cfg["url"], http_client=http_client)
            )
            yield read, write
    elif typ == "sse":
        async with sse_client(cfg["url"], headers=cfg.get("headers")) as (read, write):
            yield read, write
    else:
        raise ValueError(f"unknown upstream type: {typ}")


class UpstreamUnavailableError(Exception):
    """The upstream has no live session for this call. The message is for core."""


class UpstreamLink(Protocol):
    """What the downstream server needs from its upstream (``Upstream``)."""

    label: str
    spec: ServerSpec

    async def forward(
        self, fn: Callable[[ClientSession], Awaitable[Any]], *, repeatable: bool
    ) -> Any: ...


def _list_error(label: str, exc: Exception) -> MCPError:
    """The JSON-RPC error for a failed list or read.

    The upstream's own error code is not passed on. A protocol code such as
    ``INVALID_REQUEST`` would tell core that its request was malformed, and on
    the 2026-07-28 wire it becomes HTTP 400, so the client marks the whole
    server failed. ``INTERNAL_ERROR`` says the server could not do it now.
    """
    return MCPError(code=types.INTERNAL_ERROR, message=f"upstream {label}: {exc}")


def _tool_error(text: str) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=True)


def _refusal_result(payload: dict[str, Any]) -> types.CallToolResult:
    """A refusal in the house style (``{"status": "rejected", ...}``) as a tool
    result. It is not an error: the call was not tried, and the model reads the
    reason as it reads a refusal of the server itself."""
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(payload))],
        structured_content=payload,
    )


def with_warning(res: Any, line: str) -> Any:
    """``res`` with ``line`` as one more text block at its end.

    The warning is the last thing added to a result, after the cut, so it is
    never the part that does not fit.
    """
    blocks = [*(getattr(res, "content", None) or []), types.TextContent(type="text", text=line)]
    return res.model_copy(update={"content": blocks})


def refusal_reason(res: Any) -> str | None:
    """The ``reason`` of a tool result that is a refusal in the house style
    (``{"status": "rejected", "reason": ...}``), else None.

    The result holds the reply as structured content, or as one text block of
    JSON. A reason that is not a fixed word is :data:`OTHER_REASON`."""
    data = getattr(res, "structured_content", None)
    if data is None:
        content = getattr(res, "content", None) or []
        text = getattr(content[0], "text", None) if len(content) == 1 else None
        if isinstance(text, str) and text.startswith("{") and len(text) <= _REFUSAL_TEXT_MAX:
            try:
                data = json.loads(text)
            except ValueError:
                return None
    if not isinstance(data, dict) or data.get("status") != "rejected":
        return None
    reason = data.get("reason")
    if reason is None:
        return None
    return reason if isinstance(reason, str) and _REASON_RE.match(reason) else OTHER_REASON


def cap_result(res: Any, limit: int) -> Any:
    """``res`` with its text cut to ``limit`` characters in all, or ``res``.

    The limit is over the text of one result together, the text of a file in an
    embedded resource included (``tool_result_cap.block_text``): a block that
    crosses it is cut with :data:`tool_result_cap.CUT_NOTE` and becomes a text
    block, and a block after it is dropped for one note that says how many there
    were. A block that carries no text, an image or a resource link, passes
    through whole. A result that was cut keeps no structured copy of itself,
    because that copy is the same text again. ``tool_result_cap`` says why a
    workspace turn has a limit.

    A limit of 0 or less cuts nothing, so the result passes through whole.
    """
    if limit <= 0:
        return res
    blocks: list[Any] = []
    budget, dropped, was_cut = limit, 0, False
    for block in getattr(res, "content", None) or []:
        text = tool_result_cap.block_text(block)
        if text is None:
            blocks.append(block)
            continue
        if budget <= 0:
            dropped += 1
            continue
        shorter = tool_result_cap.cut(text, budget)
        if shorter is None:
            budget -= len(text)
            blocks.append(block)
            continue
        was_cut = True
        budget = 0
        blocks.append(types.TextContent(type="text", text=shorter))
    if not was_cut and not dropped:
        return res
    if dropped:
        note = tool_result_cap.dropped_note(dropped, limit)
        blocks.append(types.TextContent(type="text", text=note))
    return res.model_copy(update={"content": blocks, "structured_content": None})


def _results_may_be_cut() -> bool:
    """True when a result of this request may come back shortened.

    A shortened result keeps no structured copy of itself, so the tool list of
    such a request declares no output schema either: a client that validates a
    result against that schema would otherwise refuse the shortened one. Two
    things shorten a result: the cut of a workspace turn
    (``tool_result_cap``), and the head of a result that was saved in the
    scratch space of its conversation (``tool_result_file``).
    """
    if workspace_ctx.get() and tool_result_cap.workspace_limit() > 0:
        return True
    return bool(conversation_ctx.get()) and tool_result_file.save_limit() > 0


def build_upstream_server(
    name: str,
    link: UpstreamLink,
    caps: Any,
    on_call: OnCall | None = None,
    on_refusal: OnRefusal | None = None,
    on_workspace_result: OnWorkspaceResult | None = None,
    before_workspace_call: BeforeWorkspaceCall | None = None,
) -> Server:
    """Build a low-level ``Server`` that forwards to the live session of ``link``.

    The server registers the handlers for the capabilities in ``caps``. Each
    handler reads the upstream session per call through ``link.forward``, so
    one server outlives an upstream reconnect. ``tools/list`` and call-time
    checks run the spec's tool filter and per-person rule against the request
    person (read from ``person_ctx``) and group (``group_ctx``); a tool they may not use is hidden
    from the list and rejected at call time.

    A failed ``tools/call`` is a tool result with ``is_error`` set, never a
    JSON-RPC error, so the client keeps the server and the model reads the
    message. ``on_call`` is invoked once per tool call with ``(tool,
    duration_ms, status, error)`` for the call log; status is ``"success"``,
    ``"error"`` or ``"denied"``. ``on_refusal`` is invoked with ``(tool,
    reason)`` for a result that is a refusal (:func:`refusal_reason`).

    A result whose text crosses ``scratch.save_result_over_chars`` is saved
    whole in the scratch space of the conversation of the call
    (``tool_result_file``), and the reply holds the note that names the file
    and the tools that read it, plus that many characters of the text. The save
    comes before the cut, so the copy holds the whole result.

    A call from a workspace thread (``workspace_ctx``) is sent upstream with
    ``_meta["joshua/workspace"]`` set to the workspace id (and, for a shared
    workspace, ``_meta["joshua/workspace_people"]`` set to its people), and a call that
    succeeds is handed to ``on_workspace_result``. A call from any other chat
    carries no such key. The result of a call from a workspace is cut to
    ``workspaces.tool_result_max_chars`` characters by :func:`cap_result`,
    after every hook has read it whole. A shortened result keeps no structured
    copy, so a request whose results may be shortened is listed with no output
    schema either (:func:`_results_may_be_cut`): a client that validates a
    result against that schema would otherwise refuse the shortened one.

    ``before_workspace_call`` is asked about a call from a workspace before it
    is sent: it refuses the call, which gives a refusal result and no call at
    all, or gives one warning line that the reply carries at its end
    (``repo_check``).
    """

    async def forward(fn: Callable[[ClientSession], Awaitable[Any]]) -> Any:
        try:
            return await link.forward(fn, repeatable=True)
        except ValidationError:
            raise  # a schema mismatch, reported as it is
        except Exception as exc:
            raise _list_error(link.label, exc) from exc

    async def on_list_tools(ctx, params):
        person, group = person_ctx.get(), group_ctx.get()
        result = await forward(lambda session: session.list_tools())
        tools = [t for t in result.tools if permits(link.spec, t.name, person, group)]
        if _results_may_be_cut():
            tools = [t.model_copy(update={"output_schema": None}) for t in tools]
        return types.ListToolsResult(tools=tools)

    async def on_call_tool(ctx, params):
        tool = params.name
        person, group = person_ctx.get(), group_ctx.get()
        # Enforce the filter at CALL time, not just in tools/list. A consumer that
        # knows a filtered-out name could otherwise call it directly.
        if not permits(link.spec, tool, person, group):
            if on_call is not None:
                on_call(tool, 0.0, "denied", "tool not permitted")
            return _tool_error(f"tool not permitted: {tool}")
        workspace = workspace_ctx.get()
        checked = NO_CHECK
        if workspace and before_workspace_call is not None:
            try:
                checked = await before_workspace_call(tool, params.arguments or {}, workspace)
            except Exception as exc:  # noqa: BLE001 — a check never fails a tool call
                log.warning({"message": "call check failed", "error": type(exc).__name__})
        if checked.refusal is not None:
            if on_call is not None:
                on_call(tool, 0.0, "denied", str(checked.refusal.get("reason") or "refused"))
            return _refusal_result(checked.refusal)
        start = time.perf_counter()
        meta: dict[str, Any] | None = None
        if workspace:
            meta = {WORKSPACE_META_KEY: workspace}
            people = workspace_people_ctx.get()
            if people:
                meta[WORKSPACE_PEOPLE_META_KEY] = list(people)
        try:
            res = await link.forward(
                lambda session: session.call_tool(tool, params.arguments or {}, meta=meta),
                repeatable=False,
            )
        except ValidationError:
            raise
        except Exception as exc:
            if isinstance(exc, UpstreamUnavailableError):
                text = str(exc)
            else:
                text = f"upstream {link.label} failed the call: {exc}"
            if on_call is not None:
                on_call(tool, (time.perf_counter() - start) * 1000, "error", text)
            return _tool_error(text)
        duration_ms = (time.perf_counter() - start) * 1000
        if on_call is not None:
            status = "error" if res.is_error else "success"
            on_call(tool, duration_ms, status, "tool error" if res.is_error else None)
        if on_refusal is not None:
            reason = refusal_reason(res)
            if reason is not None:
                on_refusal(tool, reason)
        if workspace and on_workspace_result is not None and not res.is_error:
            try:
                on_workspace_result(tool, params.arguments or {}, res, workspace)
            except Exception as exc:  # noqa: BLE001 — recording never fails a tool call
                log.warning({"message": "workspace items hook failed", "error": type(exc).__name__})
        # A result too big for one reply is saved whole in the scratch space of
        # this conversation, and the note in front of it says how to read it.
        # This comes before the cut, so the copy holds the whole result.
        res = tool_result_file.keep(res, conversation_ctx.get(), link.label, tool)
        if not workspace:
            return res
        # The cut comes after the call log, the refusal check, and the items of
        # the workspace, so each of them reads the whole result. The warning
        # goes on after the cut, so the cut never drops it.
        limit = tool_result_cap.workspace_limit()
        capped = cap_result(res, limit)
        if capped is not res:
            log.info(
                {
                    "message": "tool result cut for a workspace turn",
                    "server": link.label,
                    "tool": tool,
                    "limit": limit,
                }
            )
        return with_warning(capped, checked.warning) if checked.warning else capped

    async def on_list_resources(ctx, params):
        return await forward(lambda session: session.list_resources())

    async def on_read_resource(ctx, params):
        return await forward(lambda session: session.read_resource(str(params.uri)))

    async def on_list_prompts(ctx, params):
        return await forward(lambda session: session.list_prompts())

    async def on_get_prompt(ctx, params):
        return await forward(lambda session: session.get_prompt(params.name, params.arguments))

    handlers: dict[str, Any] = {}
    if caps and caps.tools:
        handlers["on_list_tools"] = on_list_tools
        handlers["on_call_tool"] = on_call_tool
    if caps and caps.resources:
        handlers["on_list_resources"] = on_list_resources
        handlers["on_read_resource"] = on_read_resource
    if caps and caps.prompts:
        handlers["on_list_prompts"] = on_list_prompts
        handlers["on_get_prompt"] = on_get_prompt
    return Server(name, **handlers)
