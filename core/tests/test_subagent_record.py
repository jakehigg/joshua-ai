"""The record of a subagent session: the rows it writes, the masking, the prune.

``FakeRecordRepo`` is the in-memory equivalent of ``Repo.add_session_message``
and ``Repo.prune_tool_results``: it keeps the rows the recorder writes and
applies the same rules (``store.transcript``). The SQL of those rules is in
``test_subagent_record_integration.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from joshua_core.engine import subagent as subagents
from joshua_core.engine.subagent import Recorder, SubagentResult, Subagents
from joshua_core.engine.tools import ToolDeps
from joshua_core.engine.types import MAX_TURNS_ERROR, TOKEN_CAP_ERROR, SubagentRun
from joshua_core.store.models import Channel, Conversation
from joshua_core.store.transcript import (
    MASKED,
    PRUNED_RESULT,
    ROLE_ASSISTANT,
    ROLE_BRIEF,
    ROLE_OUTCOME,
    ROLE_TOOL,
    TOOL_RESULT_DAYS,
    is_prunable,
    is_secret_name,
    mask_arguments,
    session_meta,
)
from joshua_shared import config as config_module

CONFIG = """
name: Test House
timezone: America/New_York
people:
  - id: alex
    name: Alex
    role: member
mcp:
  internet:
    kind: builtin
    allow: all
"""

HERE = "11111111-1111-1111-1111-111111111111"
T0 = datetime(2026, 3, 10, 14, 0, tzinfo=UTC)


class FakeRecordRepo:
    """The two writes of a record, and the usage row of the session."""

    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.rows: list[tuple[str, str]] = []
        self.pruned = 0

    async def add_usage_event(self, event: Any) -> None:
        return None

    async def add_subagent_row(self, conversation_id: str, text: str) -> None:
        self.rows.append((conversation_id, text))

    async def add_session_message(
        self,
        conversation_id: str,
        handle: str,
        role: str,
        content: str,
        *,
        person_id: str = "",
        turn_id: str = "",
        tool: str = "",
    ) -> int:
        self.messages.append(
            {
                "conversation_id": conversation_id,
                "content": content,
                "created_at": T0,
                "meta": session_meta(handle, role, person_id=person_id, turn_id=turn_id, tool=tool),
            }
        )
        return len(self.messages)

    async def prune_tool_results(self) -> int:
        self.pruned += 1
        return 0

    def roles(self) -> list[str]:
        return [m["meta"]["role"] for m in self.messages]

    def of_role(self, role: str) -> list[dict[str, Any]]:
        return [m for m in self.messages if m["meta"]["role"] == role]


def _deps(repo: FakeRecordRepo) -> ToolDeps:
    return ToolDeps(
        repo=repo,
        conversation=Conversation(id=HERE, channel_id="telegram:1", person_id="alex"),
        channel=Channel(id="telegram:1", channel_type="telegram", session_mode="per_person"),
        tz="UTC",
        person_id="alex",
        turn_id="t1",
    )


def _settings() -> config_module.JoshuaConfig:
    return config_module.parse(CONFIG, env={}, source="<test>")


class RecordingModel:
    """A runner that drives the recorder as ``run_subagent_session`` does.

    ``calls`` are the tool calls it reports, each with the result that came
    back. ``raises`` makes the session break after it reported them, so a test
    sees what the record kept.
    """

    def __init__(
        self,
        *,
        text: str = "The steel one lasts longer.",
        calls: list[dict[str, Any]] | None = None,
        raises: bool = False,
        run: SubagentRun | None = None,
    ) -> None:
        self.text = text
        self.calls = calls or []
        self.raises = raises
        self.run = run

    async def __call__(self, **kwargs: Any) -> SubagentRun:
        recorder = kwargs["recorder"]
        if self.calls:
            await recorder.assistant("Reading the two pages.", self.calls)
            for call in self.calls:
                await recorder.tool_result(call["id"], f"the result of {call['name']}")
        if self.raises:
            raise RuntimeError("the session broke")
        await recorder.assistant(self.text, [])
        return self.run or SubagentRun(text=self.text)


async def _run(model: Any, repo: FakeRecordRepo) -> SubagentResult:
    runner = Subagents(settings=_settings(), runner=model)
    return await runner.run(_deps(repo), brief="Compare the two kettles.", tools=["internet"])


# ── the rows of one session ──────────────────────────────────────────────────


async def test_a_session_writes_its_messages_as_it_runs() -> None:
    repo = FakeRecordRepo()
    model = RecordingModel(
        calls=[{"id": "c1", "name": "mcp__internet__fetch", "input": {"url": "https://a.example"}}]
    )

    result = await _run(model, repo)

    assert result.status == subagents.OK
    assert repo.roles() == [ROLE_BRIEF, ROLE_ASSISTANT, ROLE_TOOL, ROLE_ASSISTANT, ROLE_OUTCOME]
    # Every row names the session and the thread that sent it.
    assert {m["conversation_id"] for m in repo.messages} == {HERE}
    assert {m["meta"]["handle"] for m in repo.messages} == {result.handle}
    assert {m["meta"]["person_id"] for m in repo.messages} == {"alex"}
    assert {m["meta"]["turn_id"] for m in repo.messages} == {"t1"}
    assert "Compare the two kettles." in repo.of_role(ROLE_BRIEF)[0]["content"]
    assert "mcp__internet__fetch" in repo.of_role(ROLE_ASSISTANT)[0]["content"]
    assert repo.of_role(ROLE_TOOL)[0]["meta"]["tool"] == "mcp__internet__fetch"


async def test_a_session_that_breaks_keeps_what_it_wrote() -> None:
    repo = FakeRecordRepo()
    model = RecordingModel(
        calls=[{"id": "c1", "name": "mcp__internet__fetch", "input": {"url": "https://a.example"}}],
        raises=True,
    )

    result = await _run(model, repo)

    assert result.status == subagents.FAILED
    assert repo.roles() == [ROLE_BRIEF, ROLE_ASSISTANT, ROLE_TOOL, ROLE_OUTCOME]
    assert "Reading the two pages." in repo.of_role(ROLE_ASSISTANT)[0]["content"]


async def test_a_store_that_refuses_a_row_never_breaks_the_session() -> None:
    class Refusing(FakeRecordRepo):
        async def add_session_message(self, *args: Any, **kwargs: Any) -> int:
            raise RuntimeError("no row for you")

    repo = Refusing()

    result = await _run(RecordingModel(), repo)

    assert result.status == subagents.OK
    assert result.result == "The steel one lasts longer."
    assert repo.messages == []


async def test_each_session_runs_the_prune_of_the_tool_results() -> None:
    repo = FakeRecordRepo()

    await _run(RecordingModel(), repo)

    assert repo.pruned == 1


# ── what the record never holds ──────────────────────────────────────────────


def test_a_tool_argument_that_holds_a_credential_is_masked() -> None:
    # Built from parts and plainly fake: a test of the masking needs no value
    # that looks like a real credential.
    fake = "REDACTED-" + "NOT-A-KEY"
    arguments = {
        "url": "https://a.example/items",
        "api_key": fake,
        "token": fake,
        "headers": {"Authorization": f"Bearer {fake}"},
        "keywords": "kettles",
    }

    masked = mask_arguments(arguments)

    assert masked["api_key"] == MASKED
    assert masked["token"] == MASKED
    assert masked["url"] == "https://a.example/items"
    # A name that only looks like one is left alone.
    assert masked["keywords"] == "kettles"
    # A credential inside a nested object goes too.
    assert MASKED in masked["headers"]
    assert fake not in str(masked)


def test_the_names_of_a_credential() -> None:
    assert is_secret_name("token")
    assert is_secret_name("API_KEY")
    assert is_secret_name("private_key")
    assert is_secret_name("password")
    assert is_secret_name("Authorization")
    assert not is_secret_name("url")
    assert not is_secret_name("keywords")


async def test_the_record_of_a_call_holds_the_masked_arguments() -> None:
    repo = FakeRecordRepo()
    fake = "REDACTED-" + "NOT-A-KEY"
    model = RecordingModel(
        calls=[{"id": "c1", "name": "mcp__internet__fetch", "input": {"api_key": fake}}]
    )

    await _run(model, repo)

    written = repo.of_role(ROLE_ASSISTANT)[0]["content"]
    assert MASKED in written
    assert fake not in written


# ── the outcome row ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("result", "says"),
    [
        (SubagentResult(status=subagents.OK), subagents.OUTCOME_DONE),
        (SubagentResult(status=subagents.TIMEOUT), subagents.OUTCOME_TIMEOUT),
        (
            SubagentResult(status=subagents.FAILED, error=TOKEN_CAP_ERROR),
            subagents.OUTCOME_TOKENS,
        ),
        (
            SubagentResult(status=subagents.FAILED, error=MAX_TURNS_ERROR),
            subagents.OUTCOME_TURNS,
        ),
        (SubagentResult(status=subagents.FAILED, error="failed"), "The session failed: failed."),
    ],
)
def test_the_outcome_names_why_the_session_stopped(result: SubagentResult, says: str) -> None:
    assert subagents.outcome_text(result).startswith(says)


def test_the_outcome_names_the_deliverable_and_the_cost() -> None:
    result = SubagentResult(
        status=subagents.OK, document="documents/alex/kettles.md", usage={"total": 1234}
    )

    text = subagents.outcome_text(result)

    assert "documents/alex/kettles.md" in text
    assert "1234 tokens" in text


async def test_the_outcome_row_of_a_session_that_timed_out() -> None:
    repo = FakeRecordRepo()
    model = RecordingModel(run=SubagentRun(text="Half an answer.", timed_out=True))

    await _run(model, repo)

    assert repo.of_role(ROLE_OUTCOME)[0]["content"].startswith(subagents.OUTCOME_TIMEOUT)


# ── how long a tool result stays ─────────────────────────────────────────────


def test_a_tool_result_is_pruned_after_its_window() -> None:
    now = T0 + timedelta(days=30)
    old = now - timedelta(days=TOOL_RESULT_DAYS, minutes=1)
    fresh = now - timedelta(days=TOOL_RESULT_DAYS, minutes=-1)

    assert is_prunable(ROLE_TOOL, old, now)
    assert not is_prunable(ROLE_TOOL, fresh, now)
    # The rest of the record stays as long as the transcript does.
    assert not is_prunable(ROLE_BRIEF, old, now)
    assert not is_prunable(ROLE_ASSISTANT, old, now)
    assert not is_prunable(ROLE_OUTCOME, old, now)


def test_the_note_of_a_pruned_result_names_the_window() -> None:
    assert str(TOOL_RESULT_DAYS) in PRUNED_RESULT


# ── the recorder with no thread ──────────────────────────────────────────────


async def test_a_recorder_with_no_thread_writes_nothing() -> None:
    repo = FakeRecordRepo()
    recorder = Recorder(repo, "", "sub-1a2b3c4d")

    await recorder.brief("Find out X.", "answer")

    assert recorder.on is False
    assert repo.messages == []
