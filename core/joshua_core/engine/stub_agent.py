"""Stub agent backend for offline testing (``AGENT_BACKEND=stub``).

It matches the connect/run/interrupt/close surface of ``AgentSession`` but never
imports the SDK or contacts a model. It streams a deterministic reply so the
whole service — DB, routing, scheduler — runs without the SDK, a Node CLI, or a
network. Real behavior comes from ``AGENT_BACKEND=sdk``.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime
from pathlib import Path

from joshua_shared import layout, wikigit
from joshua_shared.inference import ResolvedInference
from joshua_shared.log import get_logger

from joshua_core.engine.types import OnDelta, TurnResult
from joshua_core.engine.usage import Usage

logger = get_logger("engine.stub")

# A prompt that contains this marker makes the stub echo the MCP server names it
# was built with, so a test can assert which servers a session would open.
ECHO_TOOLS_MARKER = "[[echo-tools]]"

# A prompt that contains this marker makes the stub write a journal entry
# naming the turn speaker, standing in for the SDK agent's
# ``write_journal_entry`` call, so the on-demand journal flow runs end to end
# without the SDK.
JOURNAL_MARKER = "[[journal]]"

# A prompt that contains this marker makes the stub wait until it is cancelled,
# so a test can run the turn time limit.
HANG_MARKER = "[[hang]]"

# The files-MCP-relative attachment paths cited in a turn's attach note:
# ``wiki/attachments/…``, ``people/<id>/attachments/…``, or ``shared/attachments/…``.
_ATTACHMENT_RE = re.compile(r"(?:wiki|shared|people/[a-z0-9][a-z0-9-]{0,31})/attachments/[^\s)]+")


class StubAgentSession:
    def __init__(
        self,
        system_prompt: str,
        cwd: Path,
        conversation_id: str,
        *,
        server_names: list[str] | None = None,
        resume: str | None = None,
        data_dir: Path | str | None = None,
        wiki_git: bool = True,
        inference: ResolvedInference | None = None,
    ):
        self._system_prompt = system_prompt
        self._cwd = cwd
        self._session_id = f"stub-{conversation_id}"
        self._server_names = sorted(server_names or [])
        self._data_dir = Path(data_dir) if data_dir is not None else None
        self._wiki_git = wiki_git
        # The job the manager resolved for this session. A test reads it to see
        # which server and model a turn would use.
        self.inference = inference
        # The resume id the session was built with, after the manager's checks.
        self.resume = resume
        # Set by a test: the next turn fails the way the CLI reports a failed
        # call, with ``is_error`` and the error text in the result.
        self.fail_with: str | None = None
        # The ``error`` label of that failed turn.
        self.fail_error = "http_422"
        # The input of the last model call, as ``AgentSession`` keeps it. A
        # test sets it, so the timeout log line has the size of the context.
        self.context_tokens: int | None = None
        self.interrupted = False
        self.abandoned = False
        # When built with a resume id, fail the first run once so the manager's
        # resume-retry path (rebuild without resume) is exercised offline.
        self._resume = resume
        self._resume_failed = False
        self._connected = False
        # The turn speaker and journal preference, rebound per turn by the manager.
        self._turn_person: str | None = None
        self._journal_mode = "auto"
        # How many journal posts this session has written; a test asserts on it.
        self.journal_writes = 0
        # Every prompt this session was given, in order. A test reads it to see
        # what the manager put in front of the agent.
        self.prompts: list[str] = []
        # The servers to report as failed after a turn; a test sets it.
        self.failed_servers: list[str] = []

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def endpoint(self) -> str | None:
        """The server label of the session, or None with no resolved job."""
        return self.inference.endpoint if self.inference is not None else None

    @property
    def model(self) -> str | None:
        """The model of the session, or None with no resolved job."""
        return self.inference.model if self.inference is not None else None

    async def failed_mcp_servers(self) -> list[str]:
        """The servers this session reports as failed, as ``AgentSession`` does."""
        return sorted(self.failed_servers)

    def set_turn_context(self, person_id: str | None, journal_mode: str = "auto") -> None:
        """Bind the current turn's speaker and journal preference before ``run``."""
        self._turn_person = person_id
        self._journal_mode = journal_mode

    async def connect(self) -> None:
        self._connected = True

    async def run(self, prompt: str, on_delta: OnDelta | None = None) -> TurnResult:
        self.prompts.append(prompt)
        if not self._connected:
            await self.connect()

        if self._resume and not self._resume_failed:
            self._resume_failed = True
            raise RuntimeError(f"stub resume failed for session {self._resume}")

        if HANG_MARKER in prompt:
            await asyncio.Event().wait()

        if self.fail_with is not None:
            text, self.fail_with = self.fail_with, None
            return TurnResult(
                text=text,
                session_id=self._session_id,
                is_error=True,
                usage={"input_tokens": 0, "output_tokens": 0},
                cost_usd=0.0,
                error=self.fail_error,
            )

        if JOURNAL_MARKER in prompt:
            self._write_journal(prompt)

        if ECHO_TOOLS_MARKER in prompt:
            reply = "tools: " + ", ".join(self._server_names)
        else:
            snippet = " ".join(prompt.split())[:120]
            reply = f"(stub) Got it — you said: {snippet}"

        # Stream in a few chunks so the delta path is exercised.
        words = reply.split(" ")
        for i in range(0, len(words), 4):
            chunk = " ".join(words[i : i + 4])
            if i + 4 < len(words):
                chunk += " "
            if on_delta is not None:
                await on_delta(chunk)
            await asyncio.sleep(0)

        return TurnResult(
            text=reply,
            session_id=self._session_id,
            is_error=False,
            usage={"input_tokens": 0, "output_tokens": 0},
            cost_usd=0.0,
        )

    def _write_journal(self, prompt: str) -> None:
        """Write one journal entry naming the turn speaker, under today's folder.

        Mirrors what the SDK agent does through ``write_journal_entry``: place
        the entry under the day's journal folder, name the speaker in
        ``people``, and cite the turn's attachments in the body. Writes
        nothing when there is no resolved speaker (a group turn with no
        sender) or when the speaker turned journaling off.
        """
        if self._turn_person is None or self._data_dir is None:
            return
        if self._journal_mode == "off":
            return

        attachments = _unique(_ATTACHMENT_RE.findall(prompt))
        message = prompt.split("\n\n")[-1].replace(JOURNAL_MARKER, "").strip()

        now = datetime.now().astimezone()
        slug = f"{now:%H%M}-journal"
        entry = layout.journal_entry_path(now.date(), slug, self._data_dir)
        entry.parent.mkdir(parents=True, exist_ok=True)

        lines = [
            "---",
            f"date: {now.date().isoformat()}",
            f"people: [{self._turn_person}]",
            "source: agent",
        ]
        if attachments:
            lines.append(f"attachments: [{', '.join(attachments)}]")
        lines += ["---", "", message or "Journal note."]
        if attachments:
            lines.append("")
            lines.append(f"Photo: {attachments[0]}")
        entry.write_text("\n".join(lines) + "\n")
        self.journal_writes += 1
        if self._wiki_git:
            wiki_root = layout.wiki_root(self._data_dir)
            rel = entry.relative_to(wiki_root).as_posix()
            wikigit.commit(wiki_root, [entry], f"journal: {rel}")

    async def interrupt(self) -> None:
        self.interrupted = True
        logger.info({"message": "stub interrupt"})

    async def close(self) -> None:
        self._connected = False

    def abandon(self) -> None:
        """Give up the session at once, as ``AgentSession.abandon`` does. The stub
        has no client to tear down, so it returns None."""
        self.abandoned = True
        self.interrupted = True
        self._connected = False
        logger.info({"message": "stub abandon"})


def _unique(items: list[str]) -> list[str]:
    """De-duplicate a list, keeping first-seen order."""
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


class StubOneshot:
    """A stand-in for ``agent.run_oneshot`` with no SDK and no network.

    It takes the same arguments and answers ``"ok"``. It keeps each
    ``ResolvedInference`` it was called with in ``calls``, so a test sees how
    many calls a check made. ``fail`` maps a server label to the
    ``(label, text)`` of a failed call, and ``raise_for`` maps a server label
    to an exception to raise. A test sets them.
    """

    def __init__(self) -> None:
        self.calls: list[ResolvedInference] = []
        self.fail: dict[str, tuple[str, str]] = {}
        self.raise_for: dict[str, Exception] = {}

    async def __call__(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        inference: ResolvedInference,
        timeout_s: float,
        usage_out: list[Usage] | None = None,
        error_out: list[tuple[str, str]] | None = None,
    ) -> str:
        self.calls.append(inference)
        if usage_out is not None:
            usage_out.append(Usage(input=3, output=1))
        if inference.endpoint in self.raise_for:
            raise self.raise_for[inference.endpoint]
        if inference.endpoint in self.fail:
            if error_out is not None:
                error_out.append(self.fail[inference.endpoint])
            return ""
        return "ok"


class StubWorker:
    """A stand-in for ``agent.run_worker_session`` with no SDK and no network.

    It takes the same arguments and runs the worker boundary of
    ``agent.check_worker_tools`` first, so a worker that the real builder
    refuses fails here too. When it holds the ``search`` server, it calls the
    real ``web_search`` handler once with the first line of the objective, as
    the SDK does. Then it asks the ``PreToolUse`` hook about each URL of
    ``fetch``, as a ``WebFetch`` call would. It answers with the first result
    URL as its one source, or with no source.

    ``calls`` keeps the tools and the server names of each call,
    ``search_text`` the text the search tool gave, and ``decisions`` the
    ``(url, allowed)`` of each fetch. A test sets ``fetch``.
    """

    def __init__(self, fetch: list[str] | None = None) -> None:
        self.fetch = list(fetch or [])
        self.calls: list[dict[str, object]] = []
        self.search_text: list[str] = []
        self.decisions: list[tuple[str, bool]] = []

    async def __call__(
        self,
        *,
        system_prompt: str,
        user_text: str,
        schema: dict[str, object],
        inference: ResolvedInference,
        timeout_s: float,
        max_turns: int,
        tools: list[str],
        hooks: dict[str, list[object]] | None = None,
        usage_out: list[Usage] | None = None,
        mcp_servers: dict[str, object] | None = None,
    ) -> dict[str, object] | None:
        from joshua_core.engine import agent

        servers = dict(mcp_servers or {})
        agent.check_worker_tools(tools, servers)
        self.calls.append({"tools": list(tools), "servers": sorted(servers)})
        source = ""
        handler = agent.search_tool_handler(servers.get(agent.SEARCH_SERVER))
        if handler is not None and agent.SEARCH_TOOL_NAME in tools:
            result = await handler({"query": user_text.splitlines()[0]})
            text = result["content"][0]["text"]
            self.search_text.append(text)
            match = re.search(r"^\s*URL: (\S+)$", text, re.MULTILINE)
            source = match.group(1) if match else ""
        for url in self.fetch:
            allowed = True
            for hook in (hooks or {}).get("PreToolUse", []):
                payload = {"tool_name": "WebFetch", "tool_input": {"url": url}}
                decision = await hook(payload, "stub", None)  # type: ignore[operator]
                if decision:
                    allowed = False
            self.decisions.append((url, allowed))
        if usage_out is not None:
            usage_out.append(Usage(input=1, output=1))
        return {
            "answer": "The stub worker answered." if source else "The stub worker found nothing.",
            "sources": [{"url": source, "title": "stub"}] if source else [],
            "confidence": "low",
            "disagreements": "",
        }
