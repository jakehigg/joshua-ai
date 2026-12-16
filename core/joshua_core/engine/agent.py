"""Thin adapter over the Claude Agent SDK.

This is the ONLY module that imports ``claude_agent_sdk``. Everything else speaks
to the engine through ``AgentSession`` (one live SDK client per conversation) and
``TurnResult``. The import is guarded so stub mode and the offline test run load
this module without the SDK installed; the SDK-backed paths stay unused there.

The SDK starts the bundled Claude Code CLI with ``{**os.environ, **options.env}``.
Core removes every provider variable from ``os.environ`` at start (see
``engine/inference.py``), so ``options.env`` is the only source of the server,
the credential, and the model tiers. Each builder takes ``env`` from a
``ResolvedInference`` for one job, and each run function takes the
``ResolvedInference`` itself.

A failed model call does not raise. The CLI ends the turn with a result that
has ``is_error`` set and the error text in ``result``. That text can name a
host, so no function here returns it or logs it: ``run_oneshot`` gives ``""``,
``run_structured`` and ``run_worker_session`` give None, and
``AgentSession.run`` sets ``TurnResult.is_error`` and a short ``error`` label.
"""

from __future__ import annotations

import asyncio
import base64
import json
import shutil
import tempfile
import time
import weakref
from collections.abc import Awaitable, Callable, Coroutine
from pathlib import Path
from typing import Any

from joshua_shared.inference import TOOL_SEARCH_KEY, TOOL_SEARCH_ON, ResolvedInference
from joshua_shared.log import get_logger

from joshua_core import limits
from joshua_core.engine.types import (
    TOKEN_CAP_ERROR,
    OnDelta,
    SessionRecorder,
    SubagentRun,
    TurnResult,
)
from joshua_core.engine.usage import Usage, UsageMeter

try:  # The SDK is absent in stub mode and in the offline test run.
    from claude_agent_sdk import (
        ClaudeAgentOptions,
        ClaudeSDKClient,
        HookMatcher,
        create_sdk_mcp_server,
        tool,
    )
except ModuleNotFoundError:  # pragma: no cover - exercised only without the SDK
    ClaudeAgentOptions = None  # type: ignore[assignment,misc]
    ClaudeSDKClient = None  # type: ignore[assignment,misc]
    HookMatcher = None  # type: ignore[assignment,misc]
    create_sdk_mcp_server = None  # type: ignore[assignment]
    tool = None  # type: ignore[assignment]

logger = get_logger("engine.agent")

# Ceiling for ONE newline-framed JSON message on the CLI's stdout. The SDK reads
# stdout as newline-framed JSON, defaults to a 1MiB cap, and treats an overrun as
# fatal to the reader task — which kills the turn and poisons the pooled client.
# 32MiB bounds a single oversized frame (a big tool result) while keeping memory
# per client bounded (defense in depth).
_MAX_BUFFER_SIZE = 32 * 1024 * 1024

# The agent has NO SDK built-in tools. Every capability is an MCP server (gateway
# or in-process builtin). ``build_options`` hard-codes this list and asserts the
# built options carry it. Core has no direct web egress. The one other list is
# ``_TOOL_SEARCH_TOOLS``, and ``check_agent_tools`` refuses any other.
_NO_TOOLS: list[str] = []

# The one CLI tool the agent may hold, and only with tool search on. It loads
# the definition of an MCP tool that the agent already holds. It reads no file,
# runs no command, and reaches no network, so it gives no capability.
TOOL_SEARCH_TOOL = "ToolSearch"
_TOOL_SEARCH_TOOLS: list[str] = [TOOL_SEARCH_TOOL]

# The only built-in tools a worker may hold, and the only place in this repo
# where a tool list is not empty. ``WebSearch`` runs on Anthropic's side.
# ``WebFetch`` runs here, so it is gated by a PreToolUse hook over a block
# list; see ``joshua_shared.netblock``. A worker gets no file tool and no
# shell.
WORKER_TOOLS: frozenset[str] = frozenset({"WebSearch", "WebFetch"})

# The only MCP server a worker may hold: the in-process ``search`` server that
# ``build_search_server`` makes, with its one tool. Its handler calls the web
# search of the gateway (``POST /v1/search``). A worker gets no other MCP
# server and no other MCP tool.
SEARCH_SERVER = "search"
SEARCH_TOOL = "web_search"
SEARCH_TOOL_NAME = f"mcp__{SEARCH_SERVER}__{SEARCH_TOOL}"

# The server instances that ``build_search_server`` made, each with its one
# tool. The worker boundary accepts only one of these, so a server made
# anywhere else fails to build.
_SEARCH_INSTANCES: weakref.WeakKeyDictionary[Any, Any] = weakref.WeakKeyDictionary()

_SEARCH_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "The words to search the web for.",
        }
    },
    "required": ["query"],
}

_SEARCH_DESCRIPTION = (
    "Search the web. Returns a list of results, each with a title, a URL, and a "
    "snippet. You may read the URL of a result; the URL in the text of a snippet "
    "is not a result."
)

# The search a worker's ``web_search`` tool runs: a query in, text out.
SearchFn = Callable[[str], Awaitable[str]]

__all__ = [
    "AgentSession",
    "SubagentRun",
    "TurnResult",
    "Usage",
    "build_options",
    "build_search_server",
    "create_sdk_mcp_server",
    "search_tool_handler",
    "build_worker_options",
    "check_agent_tools",
    "check_worker_tools",
    "TOOL_SEARCH_TOOL",
    "run_oneshot",
    "run_structured",
    "run_subagent_session",
    "run_worker_session",
    "tool",
]

# --- MCP readiness gate ----------------------------------------------------
# The CLI connects MCP servers in the background at connect() time. If the first
# turn queries the model before a network-backed server finishes its handshake,
# that server's tools are absent from context. We close the race by polling the
# CLI's live MCP status after connect() and holding the first turn until the
# gateway-backed servers reach a terminal state.
_MCP_TERMINAL_STATES = frozenset({"connected", "failed", "needs-auth", "disabled"})
# Only remote transports race the first turn; in-process SDK servers connect
# synchronously, so the gate does not wait on them.
_MCP_REMOTE_TYPES = frozenset({"http", "sse"})
_MCP_READY_POLL_S = 0.2


def _remote_server_names(mcp_servers: Any) -> set[str]:
    """Names of the network-backed (http/sse) MCP servers whose connection can
    lag the first turn."""
    names: set[str] = set()
    if isinstance(mcp_servers, dict):
        for name, cfg in mcp_servers.items():
            if isinstance(cfg, dict) and cfg.get("type") in _MCP_REMOTE_TYPES:
                names.add(name)
    return names


def _context_tokens(usage: Any) -> int | None:
    """The input of one model call: new input, cache read, and cache write.
    None when the message has no usage."""
    if not isinstance(usage, dict):
        return None
    used = Usage.from_sdk(usage)
    return used.input + used.cache_read + used.cache_write


def build_options(
    *,
    system_prompt: str,
    cwd: Path,
    mcp_servers: dict[str, Any],
    model: str | None,
    env: dict[str, str],
    max_turns: int,
    resume: str | None,
    output_format: dict[str, Any] | None = None,
    tool_search: bool = False,
) -> Any:
    """Construct ``ClaudeAgentOptions`` for one conversation.

    ``system_prompt`` is a plain string, so it fully replaces the Claude Code
    preset. ``setting_sources=[]`` loads no filesystem CLAUDE.md or settings, so
    the composed prompt is the whole instruction surface. ``permission_mode``
    bypass runs tools without an interactive prompt (this is a headless service).
    ``tools`` is the empty list: the agent gets no SDK built-in tools. With
    ``tool_search`` (``ResolvedInference.tool_search``), ``tools`` is
    ``["ToolSearch"]`` and ``ENABLE_TOOL_SEARCH`` is ``"true"``; without it,
    that variable is ``""``. ``env`` is the environment of one job, from
    ``ResolvedInference.env``.
    """
    run_env = dict(env)
    run_env[TOOL_SEARCH_KEY] = TOOL_SEARCH_ON if tool_search else ""
    kwargs: dict[str, Any] = dict(
        system_prompt=system_prompt,
        cwd=str(cwd),
        env=run_env,
        mcp_servers=mcp_servers,
        tools=list(_TOOL_SEARCH_TOOLS if tool_search else _NO_TOOLS),
        permission_mode="bypassPermissions",
        setting_sources=[],
        max_turns=max_turns,
        include_partial_messages=True,
        max_buffer_size=_MAX_BUFFER_SIZE,
    )
    if model:
        kwargs["model"] = model
    if resume:
        kwargs["resume"] = resume
    if output_format:
        kwargs["output_format"] = output_format
    options = ClaudeAgentOptions(**kwargs)
    check_agent_tools(options.tools, options.env)
    return options


def check_agent_tools(tools: Any, env: dict[str, str]) -> None:
    """Assert the agent boundary: ``tools`` is ``[]`` or exactly ``["ToolSearch"]``.

    ``ToolSearch`` is allowed only together with ``ENABLE_TOOL_SEARCH`` set to
    ``"true"``, and that value only together with ``ToolSearch``.
    """
    # Literal lists, so a change to a module list cannot widen the check.
    assert tools in ([], ["ToolSearch"]), (
        f"core agent must expose no SDK built-in tools, got {tools}"
    )
    on = env.get(TOOL_SEARCH_KEY, "") == TOOL_SEARCH_ON
    assert on == (tools == ["ToolSearch"]), "ToolSearch and ENABLE_TOOL_SEARCH must be set together"


def build_search_server(search: SearchFn) -> dict[str, Any]:
    """Make the in-process ``search`` server of a worker, with one tool.

    The tool is ``web_search(query)``. It runs ``search`` and gives its text
    to the model. A failure gives a short line and never the error, because an
    error can name a host or a key.
    """

    @tool(SEARCH_TOOL, _SEARCH_DESCRIPTION, _SEARCH_SCHEMA)
    async def web_search(args: dict[str, Any]) -> dict[str, Any]:
        query = args.get("query")
        if not isinstance(query, str) or not query.strip():
            text = "Give a query: the words to search for."
        else:
            try:
                text = await search(query)
            except Exception as exc:  # noqa: BLE001 — a failure is one short line
                logger.warning({"message": "web search failed", "error": type(exc).__name__})
                text = "The search failed. Answer from what you have, and say so."
        return {"content": [{"type": "text", "text": text}]}

    server = create_sdk_mcp_server(name=SEARCH_SERVER, version="1.0.0", tools=[web_search])
    _SEARCH_INSTANCES[server["instance"]] = web_search
    return server


def search_tool_handler(server: Any) -> Callable[[dict[str, Any]], Awaitable[Any]] | None:
    """The handler of the ``web_search`` tool of ``server``, or None when
    ``build_search_server`` did not make ``server``. The stub worker calls it
    the way the SDK does."""
    instance = server.get("instance") if isinstance(server, dict) else None
    try:
        found = _SEARCH_INSTANCES.get(instance) if instance is not None else None
    except TypeError:
        return None
    return found.handler if found is not None else None


def _check_worker_servers(mcp_servers: dict[str, Any]) -> None:
    """Assert that ``mcp_servers`` is empty or the one ``search`` server."""
    unknown = sorted(set(mcp_servers) - {SEARCH_SERVER})
    assert not unknown, f"a worker may not reach these MCP servers: {unknown}"
    if SEARCH_SERVER in mcp_servers:
        server = mcp_servers[SEARCH_SERVER]
        assert (
            isinstance(server, dict)
            and server.get("type") == "sdk"
            and search_tool_handler(server) is not None
        ), "a worker's search server must come from build_search_server"


def check_worker_tools(
    tools: list[str], mcp_servers: dict[str, Any]
) -> tuple[list[str], list[str]]:
    """Assert the worker boundary, and split ``tools`` into built-in and MCP tools.

    A built-in tool is one of ``WORKER_TOOLS``. An MCP tool is
    ``SEARCH_TOOL_NAME``, and only when ``mcp_servers`` holds the ``search``
    server. ``mcp_servers`` is empty or holds only the ``search`` server of
    ``build_search_server``. The stub worker runs the same check.
    """
    _check_worker_servers(mcp_servers)
    builtin = [t for t in tools if not t.startswith("mcp__")]
    from_mcp = [t for t in tools if t.startswith("mcp__")]
    unknown = sorted(set(builtin) - WORKER_TOOLS)
    assert not unknown, f"a worker may not hold these tools: {unknown}"
    allowed_mcp = {SEARCH_TOOL_NAME} if SEARCH_SERVER in mcp_servers else set()
    unknown_mcp = sorted(set(from_mcp) - allowed_mcp)
    assert not unknown_mcp, f"a worker may not hold these tools: {unknown_mcp}"
    return builtin, from_mcp


def build_worker_options(
    *,
    system_prompt: str,
    cwd: Path,
    model: str | None,
    env: dict[str, str],
    max_turns: int,
    tools: list[str],
    output_format: dict[str, Any] | None = None,
    hooks: dict[str, Any] | None = None,
    mcp_servers: dict[str, Any] | None = None,
) -> Any:
    """Construct ``ClaudeAgentOptions`` for one ephemeral worker.

    A worker is not the agent. It holds one objective and no conversation, so
    it may hold a web tool that the agent may not: the internet agent searches
    the web. The asserts below are the boundary:

    - a built-in tool in ``tools`` is one of ``WORKER_TOOLS``;
    - an MCP tool in ``tools`` is ``SEARCH_TOOL_NAME``, and only when
      ``mcp_servers`` holds the ``search`` server;
    - ``mcp_servers`` is empty, or holds only the ``search`` server that
      ``build_search_server`` made.

    So a file tool, a shell, another MCP server, or another MCP tool fails
    here rather than in production. ``env`` is the environment of one job,
    from ``ResolvedInference.env``.
    """
    servers = dict(mcp_servers or {})
    builtin, from_mcp = check_worker_tools(tools, servers)
    allowed_mcp = {SEARCH_TOOL_NAME} if SEARCH_SERVER in servers else set()

    kwargs: dict[str, Any] = dict(
        system_prompt=system_prompt,
        cwd=str(cwd),
        env=dict(env),
        mcp_servers=servers,
        tools=builtin,
        allowed_tools=builtin + from_mcp,
        permission_mode="bypassPermissions",
        setting_sources=[],
        max_turns=max_turns,
        max_buffer_size=_MAX_BUFFER_SIZE,
    )
    if model:
        kwargs["model"] = model
    if output_format:
        kwargs["output_format"] = output_format
    if hooks:
        kwargs["hooks"] = _hook_matchers(hooks)
    options = ClaudeAgentOptions(**kwargs)
    assert set(options.tools) <= WORKER_TOOLS, "a worker may hold only the web tools"
    assert set(options.allowed_tools) <= WORKER_TOOLS | allowed_mcp, (
        "a worker may hold only the web tools"
    )
    _check_worker_servers(options.mcp_servers)
    return options


def _hook_matchers(hooks: dict[str, Any]) -> dict[str, Any]:
    """Wrap ``{event: [callback]}`` in the ``HookMatcher`` the SDK expects.

    The SDK takes a list of matchers for each event, not a list of functions. A
    bare function is accepted and then never called, which is silent and, for a
    hook that guards a fetch, dangerous. Callers pass plain functions and this
    is the one place that knows the SDK's shape.
    """
    wrapped: dict[str, Any] = {}
    for event, callbacks in hooks.items():
        matchers = []
        for callback in callbacks:
            if HookMatcher is not None and isinstance(callback, HookMatcher):
                matchers.append(callback)
            else:
                matchers.append(HookMatcher(hooks=[callback]))
        wrapped[event] = matchers
    return wrapped


async def run_worker_session(
    *,
    system_prompt: str,
    user_text: str,
    schema: dict[str, Any],
    inference: ResolvedInference,
    timeout_s: float,
    max_turns: int,
    tools: list[str],
    hooks: dict[str, Any] | None = None,
    usage_out: list[Usage] | None = None,
    mcp_servers: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Run one worker that may use a tool, and answer with JSON matching ``schema``.

    Unlike ``run_structured``, this worker takes several turns: it searches, it
    reads, and then it answers. It still holds no conversation, and no MCP
    server but the ``search`` server of ``build_search_server``.
    ``inference`` gives the model and the environment of the job.
    Returns the structured answer, or None on a failure, a failed call
    (``is_error``), or a timeout. When ``usage_out`` is a list, the tokens of
    the call are appended to it.
    """
    cwd = Path(tempfile.mkdtemp(prefix="joshua-worker-"))
    options = build_worker_options(
        system_prompt=system_prompt,
        cwd=cwd,
        model=inference.model,
        env=inference.env,
        max_turns=max_turns,
        tools=tools,
        output_format={"type": "json_schema", "schema": schema},
        hooks=hooks,
        mcp_servers=mcp_servers,
    )
    client = ClaudeSDKClient(options=options)
    try:
        return await asyncio.wait_for(
            _worker_turn(client, user_text, inference, usage_out), timeout=timeout_s
        )
    except TimeoutError:
        logger.warning(
            {"message": "worker timed out", "timeout_s": timeout_s, **_labels(inference)}
        )
        return None
    except Exception as exc:  # noqa: BLE001 — a worker failure never breaks the turn
        logger.warning({"message": "worker failed", "error": str(exc), **_labels(inference)})
        return None
    finally:
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001 — teardown is best effort
            pass
        shutil.rmtree(cwd, ignore_errors=True)


def _labels(inference: ResolvedInference) -> dict[str, str]:
    """The fields of a log line that name the job and its server. No key."""
    return {"job": inference.job, "endpoint": inference.endpoint}


def _error_label(msg: Any) -> str:
    """A short label for a failed result, safe to log: never the error text."""
    status = getattr(msg, "api_error_status", None)
    if isinstance(status, int):
        return f"http_{status}"
    subtype = getattr(msg, "subtype", None)
    return str(subtype) if isinstance(subtype, str) and subtype else "error"


def _answer(msg: Any, inference: ResolvedInference) -> tuple[bool, dict[str, Any] | None]:
    """Read the structured answer of one message.

    Returns ``(done, answer)``. ``done`` is True when the message ends the
    turn: a failed result (the answer is None), a structured answer, or a
    result text that is a JSON object. A failed result is logged with its
    label and its server, and never with its text.
    """
    if bool(getattr(msg, "is_error", False)):
        logger.warning(
            {"message": "worker call failed", "error": _error_label(msg), **_labels(inference)}
        )
        return True, None
    structured = getattr(msg, "structured_output", None)
    if isinstance(structured, dict):
        return True, structured
    result = getattr(msg, "result", None)
    if isinstance(result, str) and result.strip().startswith("{"):
        try:
            parsed = json.loads(result)
        except ValueError:
            return True, None
        return True, parsed if isinstance(parsed, dict) else None
    return False, None


async def _worker_turn(
    client: Any,
    user_text: str,
    inference: ResolvedInference,
    usage_out: list[Usage] | None = None,
) -> dict[str, Any] | None:
    """Send the objective, let the worker use its tools, return the answer.

    The usage that arrived goes to `usage_out` when the turn ends, also when a
    timeout cancels it.
    """
    meter = UsageMeter(subscription=limits.uses_subscription(inference.env))
    try:
        await client.connect()
        await client.query(user_text)
        async for msg in client.receive_response():
            meter.note(msg)
            for block in getattr(msg, "content", None) or []:
                name = getattr(block, "name", None)
                if name:
                    logger.info({"message": "worker tool", "tool": str(name)})
            done, answer = _answer(msg, inference)
            if done:
                return answer
        return None
    finally:
        meter.flush(usage_out)


async def run_subagent_session(
    *,
    system_prompt: str,
    brief: str,
    mcp_servers: dict[str, Any],
    inference: ResolvedInference,
    timeout_s: float,
    max_turns: int,
    max_tokens: int,
    usage_out: list[Usage] | None = None,
    recorder: SessionRecorder | None = None,
) -> SubagentRun:
    """Run one subagent session and return what it wrote.

    A subagent is a session of its own, and it is not the agent of a
    conversation: it holds the brief, the servers of ``mcp_servers``, and no
    history. ``build_options`` builds it, so the tool list is empty here too
    and every capability is an MCP server. ``engine/subagent.py`` builds the
    map, and each entry of it points at the gateway.

    The session stops at ``max_turns``, when the tokens it used pass
    ``max_tokens``, or after ``timeout_s``. Each stop keeps the last text that
    arrived, so a partial answer reaches the caller. This never raises: a
    failure gives a short label in ``SubagentRun.error`` and never the error
    text. When ``usage_out`` is a list, the tokens of the session are appended
    to it.

    With a ``recorder``, each message goes to it as it arrives, so the record
    of a session that is stopped holds what the session did up to the stop.
    """
    cwd = Path(tempfile.mkdtemp(prefix="joshua-subagent-"))
    options = build_options(
        system_prompt=system_prompt,
        cwd=cwd,
        mcp_servers=mcp_servers,
        model=inference.model,
        env=inference.env,
        max_turns=max_turns,
        resume=None,
    )
    client = ClaudeSDKClient(options=options)
    meter = UsageMeter(subscription=limits.uses_subscription(inference.env))
    parts: list[str] = []
    try:
        return await asyncio.wait_for(
            _subagent_turn(client, brief, inference, meter, max_tokens, parts, recorder),
            timeout=timeout_s,
        )
    except TimeoutError:
        logger.warning(
            {"message": "subagent timed out", "timeout_s": timeout_s, **_labels(inference)}
        )
        return SubagentRun(text=_last(parts), timed_out=True)
    except Exception as exc:  # noqa: BLE001 — a subagent never breaks the turn
        logger.warning({"message": "subagent failed", "error": str(exc), **_labels(inference)})
        return SubagentRun(text=_last(parts), error="failed")
    finally:
        meter.flush(usage_out)
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001 — teardown is best effort
            pass
        shutil.rmtree(cwd, ignore_errors=True)


def _last(parts: list[str]) -> str:
    """The last text the model wrote, which is the partial result of a session
    that was stopped."""
    return parts[-1] if parts else ""


async def _subagent_turn(
    client: Any,
    brief: str,
    inference: ResolvedInference,
    meter: UsageMeter,
    max_tokens: int,
    parts: list[str],
    recorder: SessionRecorder | None = None,
) -> SubagentRun:
    """Send the brief, let the subagent use its servers, return its text.

    ``parts`` collects each text the model wrote, so the caller keeps the last
    one when a timeout cancels this. ``recorder`` takes each message as it
    arrives, so the record of the session is written while it runs.
    """
    await client.connect()
    await client.query(brief)
    async for msg in client.receive_response():
        meter.note(msg)
        kind = type(msg).__name__
        if kind == "UserMessage":
            # A tool result rides on a user message, so the record joins it to
            # the call that made it by the id of that call.
            await _record_results(recorder, msg)
        if kind == "AssistantMessage":
            for block in getattr(msg, "content", None) or []:
                name = getattr(block, "name", None)
                if name and not getattr(block, "text", None):
                    logger.info({"message": "subagent tool", "tool": str(name)})
            await _record_assistant(recorder, msg)
            text = _assistant_text(msg)
            if text:
                parts.append(text)
        if meter.usage.total > max_tokens:
            logger.warning(
                {
                    "message": "subagent stopped at its token cap",
                    "max_tokens": max_tokens,
                    **_labels(inference),
                }
            )
            await _interrupt(client)
            return SubagentRun(text=_last(parts), error=TOKEN_CAP_ERROR)
        if kind == "ResultMessage":
            if bool(getattr(msg, "is_error", False)):
                label = _error_label(msg)
                logger.warning(
                    {"message": "subagent call failed", "error": label, **_labels(inference)}
                )
                return SubagentRun(text=_last(parts), error=label)
            result = getattr(msg, "result", None)
            text = (result or "").strip() if isinstance(result, str) else ""
            return SubagentRun(text=text or _last(parts))
    return SubagentRun(text=_last(parts))


async def _interrupt(client: Any) -> None:
    """Stop a session that passed a cap. Best effort: the disconnect ends it."""
    try:
        await client.interrupt()
    except Exception as e:  # noqa: BLE001 — best-effort
        logger.warning({"message": "interrupt failed", "error": str(e)})


async def run_oneshot(
    *,
    system_prompt: str,
    user_prompt: str,
    inference: ResolvedInference,
    timeout_s: float,
    usage_out: list[Usage] | None = None,
    error_out: list[tuple[str, str]] | None = None,
) -> str:
    """One transient, tool-less turn, for a side call such as the nightly
    reflection.

    It starts a new CLI in an empty scratch directory, runs one query with the
    model and the environment of ``inference``, and stops the CLI. Returns the
    result text, or ``""`` on a failure, a failed call (``is_error``), or a
    timeout after ``timeout_s``. A failure is logged with the server label,
    never with the error text. When ``usage_out`` is a list, the tokens of the
    turn are appended to it. When ``error_out`` is a list, a failed call or a
    timeout appends ``(label, text)`` to it: the short label and the error
    text. The text can hold a host or a key, so the caller must clean it
    before it shows it. An exception from the CLI is raised, not appended.
    """
    cwd = Path(tempfile.mkdtemp(prefix="joshua-oneshot-"))
    options = build_options(
        system_prompt=system_prompt,
        cwd=cwd,
        mcp_servers={},
        model=inference.model,
        env=inference.env,
        max_turns=1,
        resume=None,
    )
    session = AgentSession(options)
    try:
        try:
            result = await asyncio.wait_for(session.run(user_prompt), timeout=timeout_s)
        except TimeoutError:
            await session.interrupt()
            logger.warning(
                {"message": "oneshot timed out", "timeout_s": timeout_s, **_labels(inference)}
            )
            if error_out is not None:
                error_out.append(("timeout", ""))
            return ""
        if usage_out is not None:
            usage_out.append(Usage.from_sdk(result.usage))
        if result.is_error:
            logger.warning(
                {"message": "oneshot call failed", "error": result.error, **_labels(inference)}
            )
            if error_out is not None:
                error_out.append((result.error or "error", result.text or ""))
            return ""
        return result.text or ""
    finally:
        await session.close()
        shutil.rmtree(cwd, ignore_errors=True)


async def run_structured(
    *,
    system_prompt: str,
    user_text: str,
    schema: dict[str, Any],
    inference: ResolvedInference,
    timeout_s: float,
    image: tuple[bytes, str] | None = None,
    document: bytes | None = None,
    usage_out: list[Usage] | None = None,
) -> dict[str, Any] | None:
    """Run one tool-less turn that answers with JSON matching ``schema``.

    The turn carries ``user_text`` and, when given, one image (bytes and media
    type) or one PDF. There is no conversation history: the CLI starts in an
    empty directory, runs one query, and is torn down. ``inference`` gives the
    model and the environment of the job. Returns the structured answer, or
    None when the call fails, ends with ``is_error``, or passes ``timeout_s``.
    When ``usage_out`` is a list, the tokens of the call are appended to it.

    This is the only way a worker reaches the model. The options come from
    ``build_options``, so the tool list is empty here too.
    """
    cwd = Path(tempfile.mkdtemp(prefix="joshua-worker-"))
    options = build_options(
        system_prompt=system_prompt,
        cwd=cwd,
        mcp_servers={},
        model=inference.model,
        env=inference.env,
        max_turns=1,
        resume=None,
        output_format={"type": "json_schema", "schema": schema},
    )
    client = ClaudeSDKClient(options=options)
    try:
        return await asyncio.wait_for(
            _structured_turn(client, user_text, image, document, inference, usage_out),
            timeout=timeout_s,
        )
    except TimeoutError:
        logger.warning(
            {"message": "worker timed out", "timeout_s": timeout_s, **_labels(inference)}
        )
        return None
    except Exception as exc:  # noqa: BLE001 — a worker failure never breaks the turn
        logger.warning({"message": "worker failed", "error": str(exc), **_labels(inference)})
        return None
    finally:
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001 — teardown is best effort
            pass
        shutil.rmtree(cwd, ignore_errors=True)


async def _structured_turn(
    client: Any,
    user_text: str,
    image: tuple[bytes, str] | None,
    document: bytes | None,
    inference: ResolvedInference,
    usage_out: list[Usage] | None = None,
) -> dict[str, Any] | None:
    """Send one user message with its file and return the structured answer.

    The usage that arrived goes to `usage_out` when the turn ends, also when a
    timeout cancels it.
    """
    content: list[dict[str, Any]] = [{"type": "text", "text": user_text}]
    if image is not None:
        data, media_type = image
        content.append(
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": media_type,
                    "data": base64.b64encode(data).decode("ascii"),
                },
            }
        )
    elif document is not None:
        content.append(
            {
                "type": "document",
                "source": {
                    "type": "base64",
                    "media_type": "application/pdf",
                    "data": base64.b64encode(document).decode("ascii"),
                },
            }
        )

    async def _one_message() -> Any:
        yield {
            "type": "user",
            "message": {"role": "user", "content": content},
            "parent_tool_use_id": None,
            "session_id": "default",
        }

    meter = UsageMeter(subscription=limits.uses_subscription(inference.env))
    try:
        await client.connect()
        await client.query(_one_message())
        async for msg in client.receive_response():
            meter.note(msg)
            done, answer = _answer(msg, inference)
            if done:
                return answer
        return None
    finally:
        meter.flush(usage_out)


def _extract_text_delta(msg: Any) -> str | None:
    """Pull a streamed text delta out of a partial-message event, if present."""
    event = getattr(msg, "event", None)
    if isinstance(event, dict) and event.get("type") == "content_block_delta":
        delta = event.get("delta") or {}
        if delta.get("type") == "text_delta":
            return delta.get("text") or None
    return None


def _stop_reason(msg: Any) -> str | None:
    """The stop reason of a model message, from its ``message_delta`` event."""
    event = getattr(msg, "event", None)
    if isinstance(event, dict) and event.get("type") == "message_delta":
        return (event.get("delta") or {}).get("stop_reason") or None
    return None


def _assistant_text(msg: Any) -> str:
    parts: list[str] = []
    for block in getattr(msg, "content", None) or []:
        text = getattr(block, "text", None)
        if text:
            parts.append(text)
    return "".join(parts)


def _tool_calls(msg: Any) -> list[dict[str, Any]]:
    """Collect tool_use calls (id + name + input) from an assistant message.

    Match on either the ``tool_use`` type or a bare ``name`` so a minor SDK shape
    change degrades to "no tools captured" rather than an error. The ``id`` ties
    a call to its result; see ``_tool_results``.
    """
    calls: list[dict[str, Any]] = []
    for block in getattr(msg, "content", None) or []:
        btype = getattr(block, "type", None)
        name = getattr(block, "name", None)
        if name and (btype == "tool_use" or btype is None) and not getattr(block, "text", None):
            inp = getattr(block, "input", None)
            calls.append(
                {
                    "id": str(getattr(block, "id", "") or ""),
                    "name": str(name),
                    "input": inp if isinstance(inp, dict) else {},
                }
            )
    return calls


def _tool_results(msg: Any) -> dict[str, bool]:
    """Map each ``tool_use_id`` in a user message to whether it failed.

    A tool result comes back on a ``UserMessage``, not on the assistant message
    that made the call, so a caller joins the two on the id. Without the join, a
    refused write reads the same as a write that landed.
    """
    results: dict[str, bool] = {}
    content = getattr(msg, "content", None)
    if not isinstance(content, list):
        return results
    for block in content:
        use_id = getattr(block, "tool_use_id", None)
        if use_id:
            results[str(use_id)] = bool(getattr(block, "is_error", False))
    return results


def _result_text(content: Any) -> str:
    """The text of one tool result, whose content is a string or a list of
    blocks."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for item in content:
        text = item.get("text") if isinstance(item, dict) else getattr(item, "text", None)
        if text:
            parts.append(str(text))
    return "\n".join(parts)


def _tool_result_texts(msg: Any) -> list[dict[str, Any]]:
    """Each tool result of a user message: the id of its call, its text, and
    whether the call failed.

    ``_tool_results`` maps the ids to the failures alone; the record of a
    subagent session needs the text as well.
    """
    found: list[dict[str, Any]] = []
    content = getattr(msg, "content", None)
    if not isinstance(content, list):
        return found
    for block in content:
        use_id = getattr(block, "tool_use_id", None)
        if not use_id:
            continue
        found.append(
            {
                "id": str(use_id),
                "text": _result_text(getattr(block, "content", None)),
                "failed": bool(getattr(block, "is_error", False)),
            }
        )
    return found


async def _record_assistant(recorder: SessionRecorder | None, msg: Any) -> None:
    """Hand one text of a subagent, with the tool calls of that message, to the
    recorder of the session. A recorder that fails logs one warning and never
    breaks the session."""
    if recorder is None:
        return
    try:
        await recorder.assistant(_assistant_text(msg), _tool_calls(msg))
    except Exception as exc:  # noqa: BLE001 — the record never breaks a session
        logger.warning({"message": "subagent record failed", "error": type(exc).__name__})


async def _record_results(recorder: SessionRecorder | None, msg: Any) -> None:
    """Hand the tool results of one user message to the recorder of the
    session, on the same terms as :func:`_record_assistant`."""
    if recorder is None:
        return
    for result in _tool_result_texts(msg):
        try:
            await recorder.tool_result(result["id"], result["text"], failed=result["failed"])
        except Exception as exc:  # noqa: BLE001 — the record never breaks a session
            logger.warning({"message": "subagent record failed", "error": type(exc).__name__})


async def _teardown(client: Any) -> None:
    """Interrupt and disconnect a client that a session gave up. Best effort."""
    await _interrupt(client)
    try:
        await client.disconnect()
    except Exception as e:  # noqa: BLE001 — best-effort
        logger.warning({"message": "disconnect failed", "error": str(e)})


class AgentSession:
    """One long-lived SDK client bound to one conversation.

    A warm client keeps its CLI subprocess and MCP connections alive between
    turns — the latency win over re-spawning per turn.
    """

    def __init__(self, options: Any, ready_timeout_s: float = 12.0):
        self._options = options
        self._client: Any = None
        # Gateway-backed servers to wait on before the first turn (see connect()).
        self._remote_servers = _remote_server_names(getattr(options, "mcp_servers", None))
        self._ready_timeout_s = ready_timeout_s
        # A ``RateLimitEvent`` reaches the limits module only from a call on
        # the subscription.
        self._subscription = limits.uses_subscription(getattr(options, "env", None))
        # The input of the last model call the session made, kept as the call
        # arrives: a turn that passes its deadline gives no result, and the
        # manager reads the size of the context here for the timeout log line.
        self.context_tokens: int | None = None

    @property
    def connected(self) -> bool:
        return self._client is not None

    async def connect(self) -> None:
        client = ClaudeSDKClient(options=self._options)
        await client.connect()
        self._client = client
        await self._await_mcp_ready()

    async def _await_mcp_ready(self) -> None:
        """Hold until every gateway-backed MCP server reaches a terminal status or
        the timeout elapses. Best-effort: any failure to read status just proceeds,
        so the gate can never wedge a turn."""
        if not self._remote_servers or self._ready_timeout_s <= 0 or self._client is None:
            return
        deadline = time.monotonic() + self._ready_timeout_s
        started = time.monotonic()
        servers: dict[str, str] = {}
        while True:
            try:
                status = await self._client.get_mcp_status()
            except Exception as e:  # noqa: BLE001 — status is best-effort; degrade to no gate
                logger.warning(
                    {"message": "mcp readiness check unavailable; proceeding", "error": str(e)}
                )
                return
            servers = {
                str(s.get("name")): str(s.get("status"))
                for s in (status or {}).get("mcpServers", [])
            }
            pending = [
                n for n in self._remote_servers if servers.get(n) not in _MCP_TERMINAL_STATES
            ]
            if not pending:
                break
            if time.monotonic() >= deadline:
                logger.warning(
                    {
                        "message": "mcp servers not ready before first turn; proceeding",
                        "pending": sorted(pending),
                        "waited_ms": int((time.monotonic() - started) * 1000),
                    }
                )
                return
            await asyncio.sleep(_MCP_READY_POLL_S)
        failed = {n: servers.get(n) for n in self._remote_servers if servers.get(n) != "connected"}
        if failed:
            logger.warning({"message": "mcp servers ready with failures", "not_connected": failed})
        else:
            logger.info({"message": "mcp servers ready", "count": len(self._remote_servers)})

    async def failed_mcp_servers(self) -> list[str]:
        """The gateway-backed MCP servers that the client marked ``failed``.

        A client stops sending to a server it marked failed, for as long as it
        lives. Best-effort: a status that cannot be read gives an empty list.
        """
        if not self._remote_servers or self._client is None:
            return []
        try:
            status = await self._client.get_mcp_status()
        except Exception as e:  # noqa: BLE001 — status is best-effort
            logger.warning({"message": "mcp status unavailable after the turn", "error": str(e)})
            return []
        return sorted(
            str(s.get("name"))
            for s in (status or {}).get("mcpServers", [])
            if str(s.get("name")) in self._remote_servers and s.get("status") == "failed"
        )

    async def run(self, prompt: str, on_delta: OnDelta | None = None) -> TurnResult:
        t_start = time.monotonic()
        cold_start = self._client is None
        if cold_start:
            await self.connect()
        assert self._client is not None
        connect_ms = round((time.monotonic() - t_start) * 1000)

        t_query = time.monotonic()
        await self._client.query(prompt)

        streamed = False
        parts: list[str] = []
        calls: list[dict[str, Any]] = []
        session_id: str | None = None
        usage: dict[str, Any] | None = None
        cost: float | None = None
        is_error = False
        error: str | None = None
        tool_errors: dict[str, bool] = {}
        result_text: str | None = None
        # The input of the last model call of the turn: the size of the context.
        context_tokens: int | None = None

        # The text of the model message in progress. It is held until the
        # message's stop reason arrives: a message that stops to call a tool is
        # narration ("Not on the list, adding it"), and only the answer reaches
        # ``on_delta``, the same text the turn returns.
        pending: list[str] = []

        async def flush() -> None:
            if on_delta is not None:
                for chunk in pending:
                    await on_delta(chunk)
            pending.clear()

        async for msg in self._client.receive_response():
            delta = _extract_text_delta(msg)
            if delta is not None:
                streamed = True
                parts.append(delta)
                pending.append(delta)
                continue
            stop = _stop_reason(msg)
            if stop is not None:
                if stop == "tool_use":
                    pending.clear()
                else:
                    await flush()
                continue

            cls = type(msg).__name__
            if cls == "RateLimitEvent":
                limits.note_event(msg, subscription=self._subscription)
            elif cls == "UserMessage":
                # A tool result rides on a user message. Record the outcome, so
                # a refused write is not reported as a write.
                tool_errors.update(_tool_results(msg))
            elif cls == "AssistantMessage":
                calls.extend(_tool_calls(msg))
                if getattr(msg, "parent_tool_use_id", None) is None:
                    held = _context_tokens(getattr(msg, "usage", None))
                    if held is not None:
                        context_tokens = held
                        self.context_tokens = held
                kind = getattr(msg, "error", None)
                if kind:
                    # The CLI writes a failed call as a message whose text is
                    # the error. It can name a host, so it is not streamed.
                    error = str(kind)
                    continue
                # With partial streaming the assembled message duplicates the
                # deltas; use it only as a fallback.
                if not streamed:
                    text = _assistant_text(msg)
                    if text:
                        parts.append(text)
                        if on_delta is not None:
                            await on_delta(text)
            elif cls == "ResultMessage":
                session_id = getattr(msg, "session_id", None)
                usage = getattr(msg, "usage", None)
                cost = getattr(msg, "total_cost_usd", None)
                is_error = bool(getattr(msg, "is_error", False))
                result_text = getattr(msg, "result", None)
                if is_error and error is None:
                    error = _error_label(msg)

        # A message with no stop reason seen is sent, not lost.
        await flush()

        # Deliver the final result (the clean final answer), not the concatenation
        # of all assistant text, which includes inter-tool narration.
        text = (result_text or "").strip() or "".join(parts).strip()
        # Stamp each call with its outcome. A call with no result recorded is
        # treated as failed: silence is not success, and over-reporting a write
        # is the fault this guards.
        for call in calls:
            call["ok"] = not tool_errors.get(str(call.get("id") or ""), True)
        seen: set[str] = set()
        tools_used = [c["name"] for c in calls if not (c["name"] in seen or seen.add(c["name"]))]
        logger.info(
            {
                "message": "sdk turn timing",
                "cold_start": cold_start,
                "connect_ms": connect_ms if cold_start else 0,
                "query_ms": round((time.monotonic() - t_query) * 1000),
                "call_count": len(calls),
            }
        )
        return TurnResult(
            text=text,
            session_id=session_id,
            is_error=is_error,
            usage=usage,
            context_tokens=context_tokens,
            cost_usd=cost,
            tools_used=tools_used,
            tool_calls=calls,
            error=error if is_error else None,
        )

    async def interrupt(self) -> None:
        if self._client is not None:
            try:
                await self._client.interrupt()
            except Exception as e:  # noqa: BLE001 — best-effort
                logger.warning({"message": "interrupt failed", "error": str(e)})

    async def close(self) -> None:
        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception as e:  # noqa: BLE001 — best-effort
                logger.warning({"message": "disconnect failed", "error": str(e)})
            finally:
                self._client = None

    def abandon(self) -> Coroutine[Any, Any, None] | None:
        """Take the client off this session now, with no ``await``.

        The caller uses this when a turn is cancelled: the rest of that turn
        stays in the queue of the client, so no later turn may read from it.
        The next ``run`` connects a new client. The return value interrupts
        and disconnects the old client, for the caller to run in a task of
        its own. None when there is no client.
        """
        client, self._client = self._client, None
        if client is None:
            return None
        return _teardown(client)
