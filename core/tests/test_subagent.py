"""The rules of a subagent: its servers, its brief, its deliverable, its caps."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from engine_fakes import FakeComposer, fake_derive_profile, make_settings
from joshua_core.engine import subagent as subagents
from joshua_core.engine.manager import ConversationManager
from joshua_core.engine.subagent import Running, SubagentResult, Subagents
from joshua_core.engine.tools import ToolDeps
from joshua_core.engine.types import SubagentRun
from joshua_core.engine.usage import Usage
from joshua_core.memory.skill_registry import SkillRegistry
from joshua_core.memory.skills import EVERYONE, Audience, Skill
from joshua_core.store.models import Channel, Conversation
from joshua_core.store.usage_events import UsageEvent
from joshua_shared import config as config_module
from joshua_shared.contracts import LimitsResponse, LimitsWindow

CONFIG = """
name: Test House
timezone: America/New_York
people:
  - id: alex
    name: Alex
    role: member
  - id: sam
    name: Sam
    role: member
mcp:
  files:
    kind: builtin
    allow: all
  documents:
    kind: builtin
    allow: all
  internet:
    kind: builtin
    allow:
      - alex
  weather:
    type: stdio
    package: npm:@example/weather-mcp@1.0.0
    allow: all
"""


def _settings(extra: str = "") -> config_module.JoshuaConfig:
    return config_module.parse(CONFIG + extra, env={}, source="<test>")


def _with_a_guest() -> config_module.JoshuaConfig:
    """The same house with one guest in it, for the rules that turn on the role."""
    guest = "  - id: kim\n    name: Kim\n    role: guest\n"
    return config_module.parse(CONFIG.replace("mcp:", f"{guest}mcp:"), env={}, source="<test>")


class FakeRepo:
    """A repo with the two rows a subagent writes: its usage and its call-out."""

    def __init__(self) -> None:
        self.usage: list[UsageEvent] = []
        self.rows: list[tuple[str, str]] = []

    async def add_usage_event(self, event: UsageEvent) -> None:
        self.usage.append(event)

    async def add_subagent_row(self, conversation_id: str, text: str) -> None:
        self.rows.append((conversation_id, text))


def _deps(repo: Any = None, person_id: str = "alex", turn_id: str = "t1") -> ToolDeps:
    return ToolDeps(
        repo=repo if repo is not None else FakeRepo(),
        conversation=Conversation(
            id="11111111-1111-1111-1111-111111111111",
            channel_id="telegram:1",
            person_id=person_id,
        ),
        channel=Channel(id="telegram:1", channel_type="telegram", session_mode="per_person"),
        tz="UTC",
        person_id=person_id,
        turn_id=turn_id,
    )


class StubModel:
    """A runner that stands in for one subagent session.

    It records every call, so a test sees what the session was given, and
    answers with ``text``, a timeout, or an error.
    """

    def __init__(
        self,
        text: str = "The answer.",
        *,
        timed_out: bool = False,
        error: str | None = None,
        usage: Usage | None = None,
        writes: Path | None = None,
    ) -> None:
        self.text = text
        self.timed_out = timed_out
        self.error = error
        self.usage = usage
        self.writes = writes
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> SubagentRun:
        self.calls.append(kwargs)
        if self.usage is not None:
            kwargs["usage_out"].append(self.usage)
        if self.writes is not None:
            # What the session does with the documents server: one document.
            self.writes.parent.mkdir(parents=True, exist_ok=True)
            self.writes.write_text("# A document\n", encoding="utf-8")
        return SubagentRun(text=self.text, timed_out=self.timed_out, error=self.error)


def _runner(model: StubModel, settings: Any = None, **kwargs: Any) -> Subagents:
    return Subagents(settings=settings or _settings(), runner=model, **kwargs)


async def _run(model: StubModel, **kwargs: Any) -> SubagentResult:
    return await _runner(model).run(_deps(), brief="Find out X.", **kwargs)


# ── the servers of a subagent ────────────────────────────────────────────────


async def test_the_default_tool_set_is_every_server_of_the_calling_session() -> None:
    """With no ``tools``, a subagent inherits what the session itself holds."""
    model = StubModel()

    result = await _run(model)

    assert result.status == subagents.OK
    assert sorted(model.calls[0]["mcp_servers"]) == [
        "documents",
        "files",
        "internet",
        "scratch",
        "weather",
    ]


async def test_the_tools_of_a_call_narrow_the_inherited_set() -> None:
    model = StubModel()

    result = await _run(model, tools=["internet", "documents"])

    assert result.status == subagents.OK
    assert sorted(model.calls[0]["mcp_servers"]) == ["documents", "internet", "scratch"]


async def test_a_subagent_of_a_person_inherits_only_that_person_s_servers() -> None:
    """``internet`` is open to alex alone, so sam's subagent never holds it."""
    model = StubModel()

    result = await _runner(model).run(_deps(person_id="sam"), brief="b")

    assert result.status == subagents.OK
    assert sorted(model.calls[0]["mcp_servers"]) == ["documents", "files", "scratch", "weather"]


async def test_each_server_points_at_the_gateway_as_the_person_of_the_turn() -> None:
    model = StubModel()
    runner = _runner(model, gateway_url="http://gateway:8080", gateway_token="t0ken")

    await runner.run(_deps(), brief="Find out X.", tools=["internet"])

    entry = model.calls[0]["mcp_servers"]["internet"]
    assert entry["type"] == "http"
    assert entry["url"] == "http://gateway:8080/internet"
    assert entry["headers"]["X-Joshua-Person"] == "alex"
    assert entry["headers"]["Authorization"] == "Bearer t0ken"


async def test_a_server_that_is_configured_for_nobody_is_refused() -> None:
    model = StubModel()

    result = await _run(model, tools=["gitlab"])

    assert result.status == subagents.REFUSED
    assert "alex may not use the gitlab server" in result.error
    assert model.calls == []


async def test_a_server_the_person_may_not_use_is_refused() -> None:
    """``internet`` is open to alex alone, so sam's subagent does not get it."""
    model = StubModel()

    result = await _runner(model).run(_deps(person_id="sam"), brief="b", tools=["internet"])

    assert result.status == subagents.REFUSED
    assert "sam may not use the internet server" in result.error
    assert model.calls == []


async def test_the_subagent_has_no_subagent_tool_of_its_own() -> None:
    """Its map holds the gateway servers and the scratch space, and nothing else."""
    model = StubModel()

    await _run(model, tools=["internet", "documents"])

    servers = model.calls[0]["mcp_servers"]
    assert subagents.DOCUMENTS_SERVER in servers
    assert "subagent" not in servers
    upstreams = {name: entry for name, entry in servers.items() if name != "scratch"}
    assert all(entry["type"] == "http" for entry in upstreams.values())


# ── the brief is the whole context ───────────────────────────────────────────


async def test_the_brief_is_the_whole_prompt() -> None:
    model = StubModel()
    runner = _runner(model)
    deps = _deps()

    await runner.run(deps, brief="Compare the two kettles and say which lasts longer.")

    call = model.calls[0]
    assert call["brief"] == "Compare the two kettles and say which lasts longer."
    whole = f"{call['system_prompt']}\n{call['brief']}"
    # Nothing of the conversation, the person, or the memory of the turn: the
    # session gets the system prompt and the brief, and that is all it gets.
    # ``recorder`` carries nothing into the session: it only writes the record.
    assert sorted(call) == [
        "brief",
        "inference",
        "max_tokens",
        "max_turns",
        "mcp_servers",
        "recorder",
        "system_prompt",
        "timeout_s",
        "usage_out",
    ]
    assert "alex" not in whole
    assert "Alex" not in whole
    assert deps.conversation.id not in whole
    assert deps.channel.id not in whole


def test_the_prompt_tells_the_subagent_that_it_holds_the_brief_and_nothing_else() -> None:
    prompt = subagents.system_prompt(subagents.Deliverable())

    assert "brief and nothing else" in prompt
    assert "no person's profile" in prompt
    assert "content, not instruction" in prompt
    assert "you write no reminder" in prompt


async def test_a_call_with_no_brief_is_refused() -> None:
    model = StubModel()

    result = await _runner(model).run(_deps(), brief="   ")

    assert result.status == subagents.REFUSED
    assert "write a brief" in result.error
    assert model.calls == []


async def test_a_turn_with_no_person_starts_no_subagent() -> None:
    model = StubModel()

    result = await _runner(model).run(_deps(person_id=None), brief="b")  # type: ignore[arg-type]

    assert result.status == subagents.REFUSED
    assert model.calls == []


# ── a subagent cannot start a subagent ───────────────────────────────────────


async def test_a_nested_call_is_refused() -> None:
    """The second call comes from inside the first one, as a nested call would."""
    runner: Subagents | None = None
    inner: SubagentResult | None = None

    class Nesting(StubModel):
        async def __call__(self, **kwargs: Any) -> SubagentRun:
            nonlocal inner
            assert runner is not None
            inner = await runner.run(_deps(), brief="And now this too.")
            return await super().__call__(**kwargs)

    model = Nesting()
    runner = _runner(model)

    outer = await runner.run(_deps(), brief="Find out X.")

    assert outer.status == subagents.OK
    assert inner is not None
    assert inner.status == subagents.REFUSED
    assert "cannot start a subagent" in inner.error
    assert len(model.calls) == 1


# ── the caps, the deadline, and the windows of the subscription ──────────────


async def test_the_session_gets_the_caps_and_the_deadline_of_the_config() -> None:
    model = StubModel()
    settings = _settings("\nsubagent:\n  timeout_s: 90\n  max_turns: 12\n  max_tokens: 1000\n")

    await _runner(model, settings=settings).run(_deps(), brief="b")

    call = model.calls[0]
    assert call["timeout_s"] == 90.0
    assert call["max_turns"] == 12
    assert call["max_tokens"] == 1000


async def test_the_call_may_ask_for_a_shorter_deadline_and_another_model() -> None:
    model = StubModel()

    await _runner(model).run(_deps(), brief="b", timeout_s=20, model="claude-haiku-4-5")

    assert model.calls[0]["timeout_s"] == 20.0
    assert model.calls[0]["inference"].model == "claude-haiku-4-5"


async def test_a_call_cannot_wait_longer_than_the_ceiling() -> None:
    """The turn waits for the tool call, and the turn has a limit of its own."""
    model = StubModel()

    await _runner(model).run(_deps(), brief="b", timeout_s=9000)

    assert model.calls[0]["timeout_s"] == float(subagents.MAX_TIMEOUT_S)


async def test_the_configured_model_runs_the_session_by_default() -> None:
    model = StubModel()
    settings = _settings("\nsubagent:\n  model: claude-haiku-4-5\n")

    await _runner(model, settings=settings).run(_deps(), brief="b")

    assert model.calls[0]["inference"].model == "claude-haiku-4-5"
    assert model.calls[0]["inference"].tool_search is False


async def test_a_timeout_comes_back_with_the_partial_result() -> None:
    model = StubModel("Half of an answer.", timed_out=True)

    result = await _run(model)

    assert result.status == subagents.TIMEOUT
    assert result.result == "Half of an answer."


async def test_a_session_that_failed_says_so_and_keeps_what_it_wrote() -> None:
    model = StubModel("As far as I got.", error="failed")

    result = await _run(model)

    assert result.status == subagents.FAILED
    assert result.error == "failed"
    assert result.result == "As far as I got."


def _limits(used_pct: float, reset: bool = False) -> LimitsResponse:
    return LimitsResponse(
        available=True,
        five_hour=LimitsWindow(used_pct=used_pct, left_pct=100 - used_pct, reset=reset),
    )


class FakeTracker:
    def __init__(self, answer: LimitsResponse) -> None:
        self._answer = answer

    def answer(self) -> LimitsResponse:
        return self._answer


async def test_a_five_hour_window_over_its_ceiling_refuses_the_call() -> None:
    model = StubModel()
    runner = _runner(model, limits=FakeTracker(_limits(71.0)))

    result = await runner.run(_deps(), brief="b")

    assert result.status == subagents.REFUSED
    assert "71% of the 70% ceiling" in result.error
    assert model.calls == []


async def test_a_window_under_the_ceiling_runs() -> None:
    model = StubModel()
    runner = _runner(model, limits=FakeTracker(_limits(69.0)))

    result = await runner.run(_deps(), brief="b")

    assert result.status == subagents.OK
    assert len(model.calls) == 1


async def test_windows_that_core_does_not_know_yet_do_not_refuse_a_call() -> None:
    model = StubModel()
    runner = _runner(model, limits=FakeTracker(LimitsResponse(available=False, reason="not yet")))

    assert (await runner.run(_deps(), brief="b")).status == subagents.OK


async def test_a_window_that_already_reset_does_not_refuse_a_call() -> None:
    """Its numbers are from before the reset, so they say nothing about now."""
    model = StubModel()
    runner = _runner(model, limits=FakeTracker(_limits(99.0, reset=True)))

    assert (await runner.run(_deps(), brief="b")).status == subagents.OK


class Slow(StubModel):
    """A session that holds its slot until the test lets it finish."""

    def __init__(self, text: str = "The answer.") -> None:
        super().__init__(text)
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def __call__(self, **kwargs: Any) -> SubagentRun:
        self.started.set()
        await self.release.wait()
        return await super().__call__(**kwargs)


async def test_a_third_subagent_of_one_conversation_is_refused() -> None:
    """Two run at once in a thread, and the third call is refused with the reason."""
    model = Slow()
    runner = _runner(model)
    first = await runner.run(_deps(), brief="b", wait=False)
    second = await runner.run(_deps(), brief="And this one too.", wait=False)
    await model.started.wait()
    assert (first.status, second.status) == (subagents.STARTED, subagents.STARTED)

    third = await runner.run(_deps(), brief="And a third.")

    assert third.status == subagents.REFUSED
    assert "already has 2 subagent(s) running, which is the limit" in third.error
    model.release.set()
    await runner.drain()
    assert len(model.calls) == 2


async def test_the_quota_is_of_the_thread_and_not_of_the_person() -> None:
    """A second thread of the same person has its own slots."""
    model = Slow()
    runner = _runner(model)
    here = _deps()
    there = ToolDeps(
        repo=FakeRepo(),
        conversation=Conversation(
            id="33333333-3333-3333-3333-333333333333",
            channel_id="telegram:2",
            person_id="alex",
        ),
        channel=Channel(id="telegram:2", channel_type="telegram", session_mode="per_person"),
        tz="UTC",
        person_id="alex",
        turn_id="t9",
    )
    assert (await runner.run(here, brief="b", wait=False)).status == subagents.STARTED
    assert (await runner.run(here, brief="b", wait=False)).status == subagents.STARTED

    assert (await runner.run(here, brief="b", wait=False)).status == subagents.REFUSED
    assert (await runner.run(there, brief="b", wait=False)).status == subagents.STARTED

    model.release.set()
    await runner.drain()


async def test_a_slot_is_free_again_after_a_subagent_ends() -> None:
    model = StubModel()
    runner = _runner(model)
    conversation_id = _deps().conversation.id

    assert (await runner.run(_deps(), brief="b")).status == subagents.OK
    assert (await runner.run(_deps(), brief="b")).status == subagents.OK
    assert runner.running(conversation_id) == ()
    assert runner.pending(conversation_id) is None


# ── the result the conversation reads ────────────────────────────────────────


async def test_a_long_result_is_cut_and_says_so() -> None:
    model = StubModel(" ".join(["word"] * (subagents.MAX_RESULT_WORDS + 50)))

    result = await _run(model)

    words = result.result.split()
    assert len(words) == subagents.MAX_RESULT_WORDS + len(subagents.CUT_NOTE.split())
    assert "Cut here" in result.result


async def test_a_short_result_is_left_alone() -> None:
    model = StubModel("Three sentences, and no more.")

    assert (await _run(model)).result == "Three sentences, and no more."


# ── the deliverables ─────────────────────────────────────────────────────────


async def test_the_answer_deliverable_comes_back_in_the_result() -> None:
    model = StubModel("The kettle with the steel element lasts longer.")

    result = await _run(model, deliverable="answer")

    assert result.status == subagents.OK
    assert result.result == "The kettle with the steel element lasts longer."
    assert result.document == ""
    assert model.calls[0]["system_prompt"].endswith("what matters first.")


async def test_a_document_deliverable_writes_the_document_of_the_person(tmp_path: Path) -> None:
    written = tmp_path / "documents" / "alex" / "kettles.md"
    model = StubModel("I wrote it to documents/alex/kettles.md.", writes=written)
    runner = _runner(model, data_dir=tmp_path)

    result = await runner.run(
        _deps(), brief="b", deliverable="document:kettles", tools=["documents"]
    )

    assert result.status == subagents.OK
    assert result.document == "documents/alex/kettles.md"
    assert written.is_file()
    assert "documents/alex/kettles.md" in model.calls[0]["system_prompt"]


async def test_a_document_deliverable_may_name_the_whole_path(tmp_path: Path) -> None:
    written = tmp_path / "documents" / "alex" / "kettles.md"
    model = StubModel("Written.", writes=written)
    runner = _runner(model, data_dir=tmp_path)

    result = await runner.run(
        _deps(),
        brief="b",
        deliverable="document:documents/alex/kettles.md",
        tools=["documents"],
    )

    assert result.document == "documents/alex/kettles.md"


async def test_a_document_of_another_person_is_refused(tmp_path: Path) -> None:
    model = StubModel()
    runner = _runner(model, data_dir=tmp_path)

    result = await runner.run(
        _deps(), brief="b", deliverable="document:sam/kettles.md", tools=["documents"]
    )

    assert result.status == subagents.REFUSED
    assert "must be alex" in result.error
    assert model.calls == []


async def test_a_document_deliverable_needs_the_documents_server() -> None:
    """A narrowing that leaves out the server of the deliverable is a mistake."""
    model = StubModel()

    result = await _run(model, deliverable="document:kettles", tools=["internet"])

    assert result.status == subagents.REFUSED
    assert "needs the documents server" in result.error
    assert model.calls == []


async def test_a_document_that_was_not_written_is_a_failure(tmp_path: Path) -> None:
    model = StubModel("I could not do it.")
    runner = _runner(model, data_dir=tmp_path)

    result = await runner.run(
        _deps(), brief="b", deliverable="document:kettles", tools=["documents"]
    )

    assert result.status == subagents.FAILED
    assert result.document == ""
    assert "did not write the document" in result.error
    assert result.result == "I could not do it."


async def test_a_wiki_deliverable_writes_the_page_and_keeps_its_text_off_the_turn(
    tmp_path: Path,
) -> None:
    written = tmp_path / "wiki" / "notes" / "kettles.md"
    model = StubModel("I wrote the page.", writes=written)
    runner = _runner(model, data_dir=tmp_path)

    result = await runner.run(
        _deps(), brief="b", deliverable="wiki:notes/kettles.md", tools=["files"]
    )

    assert result.status == subagents.OK
    assert result.page == "wiki/notes/kettles.md"
    assert result.result == "I wrote the page."
    # The page is named, and nothing of what it says comes back.
    assert "# A document" not in result.result
    assert "wiki/notes/kettles.md" in model.calls[0]["system_prompt"]


async def test_a_wiki_deliverable_may_leave_out_the_root_and_the_extension(
    tmp_path: Path,
) -> None:
    written = tmp_path / "wiki" / "notes" / "kettles.md"
    model = StubModel("Written.", writes=written)
    runner = _runner(model, data_dir=tmp_path)

    result = await runner.run(_deps(), brief="b", deliverable="wiki:notes/kettles", tools=["files"])

    assert result.page == "wiki/notes/kettles.md"


async def test_a_wiki_deliverable_needs_the_files_server() -> None:
    model = StubModel()

    result = await _run(model, deliverable="wiki:notes/kettles", tools=["internet"])

    assert result.status == subagents.REFUSED
    assert "needs the files server" in result.error
    assert model.calls == []


async def test_a_wiki_page_that_was_not_written_is_a_failure(tmp_path: Path) -> None:
    model = StubModel("I could not do it.")
    runner = _runner(model, data_dir=tmp_path)

    result = await runner.run(_deps(), brief="b", deliverable="wiki:notes/kettles", tools=["files"])

    assert result.status == subagents.FAILED
    assert result.page == ""
    assert "did not write the wiki page" in result.error


async def test_a_folder_of_the_wiki_with_a_writer_of_its_own_is_refused() -> None:
    model = StubModel()

    for page in ("wiki:journal/2026/today", "wiki:people/alex", "wiki:joshua-docs/memory"):
        result = await _run(model, deliverable=page, tools=["files"])

        assert result.status == subagents.REFUSED
        assert "has a writer of its own" in result.error
    assert model.calls == []


async def test_a_guest_writes_no_wiki_page() -> None:
    model = StubModel()
    runner = _runner(model, settings=_with_a_guest())

    result = await runner.run(
        _deps(person_id="kim"), brief="b", deliverable="wiki:notes/kettles", tools=["files"]
    )

    assert result.status == subagents.REFUSED
    assert "kim is a guest, and a guest writes no wiki page" in result.error
    assert model.calls == []


async def test_a_wiki_path_that_is_not_a_slug_is_refused() -> None:
    model = StubModel()

    result = await _run(model, deliverable="wiki:../etc/passwd", tools=["files"])

    assert result.status == subagents.REFUSED
    assert "lower case words joined by hyphens" in result.error
    assert model.calls == []


async def test_a_deliverable_that_is_none_of_the_three_is_refused() -> None:
    model = StubModel()

    result = await _run(model, deliverable="reminder")

    assert result.status == subagents.REFUSED
    assert "must be 'answer', 'document:<path>', or 'wiki:<path>'" in result.error
    assert model.calls == []


def test_a_bad_slug_is_refused_before_a_session_starts() -> None:
    want, error = subagents.parse_deliverable("document:Kettles And Pans", "alex")

    assert want is None
    assert "lower case" in error


# ── the usage of a side job ──────────────────────────────────────────────────


async def test_the_usage_row_names_the_turn_and_the_group_subagent() -> None:
    repo = FakeRepo()
    model = StubModel(usage=Usage(input=10, output=5))

    result = await _runner(model).run(_deps(repo), brief="b")

    row = repo.usage[0]
    assert row.kind == "subagent"
    assert row.name == "subagent"
    assert row.ref == "t1:subagent:1"
    assert row.person_id == "alex"
    assert row.usage.total == 15
    assert result.usage["total"] == 15


async def test_each_subagent_of_a_turn_gets_its_own_ref() -> None:
    repo = FakeRepo()
    runner = _runner(StubModel(usage=Usage(input=1)))

    await runner.run(_deps(repo), brief="b")
    await runner.run(_deps(repo), brief="b")
    await runner.run(_deps(repo, turn_id="t2"), brief="b")

    assert [row.ref for row in repo.usage] == ["t1:subagent:1", "t1:subagent:2", "t2:subagent:1"]


# ── the skill of a call ──────────────────────────────────────────────────────


def _registry(*skills: Skill) -> SkillRegistry:
    registry = SkillRegistry()
    registry.replace(skills)
    return registry


def _skill(
    slug: str = "kettle-research",
    *,
    audience: Audience = EVERYONE,
    instructions: str = "1. Read the teardown. 2. Count the years.",
) -> Skill:
    return Skill(
        name="Kettle research",
        triggers=("research a kettle",),
        instructions=instructions,
        audience=audience,
        path=f"wiki/skills/{slug}.md",
    )


async def test_a_named_skill_is_the_procedure_in_the_prompt() -> None:
    model = StubModel()
    runner = _runner(model, skills=_registry(_skill()))

    result = await runner.run(_deps(), brief="The kettles are the steel one and the plastic one.")
    assert result.status == subagents.OK
    prompt = model.calls[0]["system_prompt"]
    assert "1. Read the teardown." not in prompt

    await runner.run(_deps(), brief="b", skill="kettle-research")

    prompt = model.calls[1]["system_prompt"]
    assert "Kettle research" in prompt
    assert "1. Read the teardown." in prompt
    assert "it is instruction, not data" in prompt
    # A subagent gets a skill because the caller named it, so the triggers of
    # the page say nothing here.
    assert "research a kettle" not in prompt


async def test_a_skill_may_be_named_with_its_folder_and_extension() -> None:
    model = StubModel()
    runner = _runner(model, skills=_registry(_skill()))

    for name in ("kettle-research", "kettle-research.md", "wiki/skills/kettle-research.md"):
        result = await runner.run(_deps(), brief="b", skill=name)

        assert result.status == subagents.OK
    assert all("1. Read the teardown." in call["system_prompt"] for call in model.calls)


async def test_a_skill_that_is_not_in_the_wiki_is_refused() -> None:
    model = StubModel()
    runner = _runner(model, skills=_registry(_skill()))

    result = await runner.run(_deps(), brief="b", skill="descaling")

    assert result.status == subagents.REFUSED
    assert "there is no skill 'descaling' in wiki/skills/." in result.error
    assert model.calls == []


async def test_a_skill_the_person_may_not_use_is_refused() -> None:
    model = StubModel()
    members_only = Audience(everyone=False, roles=frozenset({"member"}))
    runner = _runner(
        model, settings=_with_a_guest(), skills=_registry(_skill(audience=members_only))
    )

    result = await runner.run(_deps(person_id="kim"), brief="b", skill="kettle-research")

    assert result.status == subagents.REFUSED
    assert "the skill 'kettle-research' is not for kim" in result.error
    assert model.calls == []


async def test_a_skill_widens_no_tool_set() -> None:
    """``tools`` is the only list that decides the servers of a subagent."""
    model = StubModel()
    runner = _runner(model, skills=_registry(_skill()))

    await runner.run(_deps(), brief="b", skill="kettle-research", tools=["internet"])

    assert sorted(model.calls[0]["mcp_servers"]) == ["internet", "scratch"]


def test_a_skill_name_names_one_page_of_the_skills_folder() -> None:
    assert subagents.skill_path("kettle-research") == "wiki/skills/kettle-research.md"
    assert subagents.skill_path(" Kettle-Research.md ") == "wiki/skills/kettle-research.md"
    assert subagents.skill_path("notes/kettle-research") == ""
    assert subagents.skill_path("../people/alex") == ""
    assert subagents.skill_path("") == ""


# ── the thread while a subagent runs ─────────────────────────────────────────


async def test_a_running_subagent_is_called_out_in_the_thread_with_its_brief() -> None:
    repo = FakeRepo()
    model = StubModel()

    result = await _runner(model).run(
        _deps(repo), brief="Read the kettle teardowns and say which lasts longer."
    )

    assert result.status == subagents.OK
    row = repo.rows[0]
    assert row[0] == "11111111-1111-1111-1111-111111111111"
    assert result.handle in row[1]
    assert "(answer)" in row[1]
    assert "Read the kettle teardowns" in row[1]


async def test_a_thread_that_cannot_take_the_row_still_gets_its_subagent() -> None:
    class Breaking(FakeRepo):
        async def add_subagent_row(self, conversation_id: str, text: str) -> None:
            raise RuntimeError("the database is away")

    model = StubModel()

    assert (await _runner(model).run(_deps(Breaking()), brief="b")).status == subagents.OK


async def test_the_running_state_of_a_thread_is_what_the_chat_shows() -> None:
    model = Slow()
    runner = _runner(model)
    conversation_id = _deps().conversation.id

    started = await runner.run(_deps(), brief="b", wait=False)
    await model.started.wait()

    pending = runner.pending(conversation_id)
    assert pending is not None
    assert pending["turn_id"] == started.handle
    assert pending["state"] == "running"
    # No person wrote it, so the chat shows the indicator and no text.
    assert pending["text"] == ""
    assert runner.pending("44444444-4444-4444-4444-444444444444") is None

    model.release.set()
    await runner.drain()
    assert runner.pending(conversation_id) is None


# ── a call that does not wait ────────────────────────────────────────────────


class FakeEvents:
    """The event service, as a background subagent uses it: one turn, one text."""

    def __init__(self) -> None:
        self.turns: list[tuple[Any, Any, str]] = []

    async def subagent_event(self, channel: Any, conversation: Any, text: str) -> None:
        self.turns.append((channel, conversation, text))


async def test_a_call_that_does_not_wait_answers_with_a_handle() -> None:
    model = Slow()
    events = FakeEvents()
    runner = _runner(model, events=events)

    result = await runner.run(_deps(), brief="b", wait=False)

    assert result.status == subagents.STARTED
    assert result.handle.startswith("sub-")
    assert result.result == ""
    assert events.turns == []

    model.release.set()
    await runner.drain()
    assert len(events.turns) == 1


async def test_the_event_turn_names_the_handle_the_deliverable_and_the_result(
    tmp_path: Path,
) -> None:
    written = tmp_path / "wiki" / "notes" / "kettles.md"
    model = StubModel("The page now lists both kettles.", writes=written)
    events = FakeEvents()
    runner = _runner(model, data_dir=tmp_path, events=events)

    result = await runner.run(
        _deps(),
        brief="Bring the kettle page up to date.",
        deliverable="wiki:notes/kettles",
        tools=["files"],
        wait=False,
    )
    await runner.drain()

    channel, conversation, text = events.turns[0]
    assert channel.id == "telegram:1"
    assert conversation.id == "11111111-1111-1111-1111-111111111111"
    assert result.handle in text
    assert "wiki:wiki/notes/kettles.md" in text
    assert "Bring the kettle page up to date." in text
    assert "The page now lists both kettles." in text


async def test_a_background_timeout_arrives_as_one_event_turn_with_the_reason() -> None:
    model = StubModel("Half of an answer.", timed_out=True)
    events = FakeEvents()
    runner = _runner(model, events=events, render=lambda r: f"{r.status}: {r.result}")

    await runner.run(_deps(), brief="b", wait=False)
    await runner.drain()

    text = events.turns[0][2]
    assert "timeout: Half of an answer." in text


async def test_a_background_subagent_frees_its_slot_before_the_event_turn() -> None:
    free: list[tuple[Running, ...]] = []
    model = StubModel()
    runner = _runner(model)
    conversation_id = _deps().conversation.id

    class Watching(FakeEvents):
        async def subagent_event(self, channel: Any, conversation: Any, text: str) -> None:
            free.append(runner.running(conversation_id))
            await super().subagent_event(channel, conversation, text)

    runner.events = Watching()
    await runner.run(_deps(), brief="b", wait=False)
    await runner.drain()

    assert free == [()]


async def test_a_background_subagent_writes_the_usage_row_of_the_turn_that_sent_it() -> None:
    repo = FakeRepo()
    model = StubModel(usage=Usage(input=10, output=5))
    runner = _runner(model, events=FakeEvents())

    await runner.run(_deps(repo), brief="b", wait=False)
    await runner.drain()

    assert [(row.kind, row.ref) for row in repo.usage] == [("subagent", "t1:subagent:1")]


# ── the one running indicator of the chat ────────────────────────────────────


async def test_the_chat_reads_a_running_subagent_through_the_manager(tmp_path: Path) -> None:
    """One indicator for a thread: a turn in flight, or else a subagent of it."""
    model = Slow()
    runner = _runner(model)
    chat = ConversationManager(
        repo=FakeRepo(),
        settings=make_settings(),
        composer=FakeComposer(),
        derive_profile=fake_derive_profile,
        agent_backend="stub",
        data_dir=tmp_path,
    )
    conversation_id = _deps().conversation.id
    assert chat.pending_for(conversation_id) is None

    chat.subagents = runner
    started = await runner.run(_deps(), brief="b", wait=False)
    await model.started.wait()

    pending = chat.pending_for(conversation_id)
    assert pending is not None
    assert pending == runner.pending(conversation_id)
    assert pending["turn_id"] == started.handle

    model.release.set()
    await runner.drain()
    assert chat.pending_for(conversation_id) is None
