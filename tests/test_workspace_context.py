"""The turns a workspace thread runs between two resets, measured.

Two things are pinned here. First, the functions of
``scripts/measure_workspace_context.py``, which an operator runs over the
transcript meta of a real instance. Second, a reproduction of the busy
workspace that was measured: the same tool results, the same context cap, the
numbers of the session before this change and after it.

The reproduction is arithmetic, not a session: a turn adds the size of its tool
results to the context, and the thread resets when the context passes
``workspaces.context_cap``. The sizes are the ones measured in the 0.4.1
workspace, in characters of one call:

- ``read_file`` of the files server, one whole page: 56000
- ``get_file_contents`` of a git host: 18000
- ``pull_request_read``, the check runs of a pull request: 9000
- ``get_job_logs`` of a pipeline: 22000
- a task tool that echoes the whole task: 6000

Four characters is one token, which is the usual rate for English and for
code, and the base is the prompt, the workspace block, the question and the
reply of one turn.
"""

from __future__ import annotations

import json
from typing import Any

import measure_workspace_context as measure
import pytest
from joshua_shared import config

BASE = """
name: Test
timezone: America/New_York
people:
  - id: alex
    name: Alex
"""


def _settings(extra: str = ""):
    return config.parse(BASE + extra, {}, source="test.yaml")


# ── the functions of the script ──────────────────────────────────────────────


def _row(context: int, tools: list[str] | None = None, conversation: str = "c1") -> str:
    meta: dict[str, Any] = {"turn_id": "t", "context_tokens": context, "tools": tools or []}
    return json.dumps({"conversation": conversation, "at": "2026-11-01T09:00:00Z", "meta": meta})


def test_a_row_with_no_context_size_is_skipped() -> None:
    lines = [
        _row(100),
        json.dumps({"conversation": "c1", "meta": {"turn_id": "t"}}),
        json.dumps({"conversation": "c1", "meta": None}),
        "",
    ]

    assert [row["context_tokens"] for row in measure.turns(lines)] == [100]


def test_the_rows_are_grouped_by_thread() -> None:
    lines = [_row(1, conversation="a"), _row(2, conversation="b"), _row(3, conversation="a")]

    by_thread = measure.threads(list(measure.turns(lines)))

    assert sorted(by_thread) == ["a", "b"]
    assert [row["context_tokens"] for row in by_thread["a"]] == [1, 3]


def test_a_session_ends_on_the_turn_that_passed_the_cap() -> None:
    rows = [{"context_tokens": n, "tools": []} for n in (50, 90, 160, 40, 170, 60)]

    assert measure.sessions(rows, 150) == [3, 2]


def test_a_thread_that_never_reached_the_cap_reports_no_session() -> None:
    rows = [{"context_tokens": n, "tools": []} for n in (50, 90)]

    assert measure.sessions(rows, 150) == []
    assert measure.median_turns({"c1": rows}, 150) is None


def test_the_median_is_over_every_thread() -> None:
    short = [{"context_tokens": n, "tools": []} for n in (200, 200)]
    long = [{"context_tokens": n, "tools": []} for n in (10, 20, 30, 200)]

    # Two sessions of one turn in the first thread, one of four in the second.
    assert measure.median_turns({"a": short, "b": long}, 150) == 1


def test_the_share_of_a_tool_is_its_part_of_the_growth() -> None:
    rows = [
        {"context_tokens": 100, "tools": ["read_file"]},
        {"context_tokens": 200, "tools": ["read_file", "get_job_logs"]},
    ]

    shares = dict(measure.tool_shares({"c1": rows}, 1000))

    assert shares["read_file"] == pytest.approx(0.75)
    assert shares["get_job_logs"] == pytest.approx(0.25)


def test_a_turn_with_no_tool_is_named_as_such() -> None:
    rows = [{"context_tokens": 100, "tools": []}]

    assert measure.tool_shares({"c1": rows}, 1000) == [("(no tool)", 1.0)]


def test_the_growth_of_the_first_turn_after_a_reset_is_its_own() -> None:
    """A reset starts from nothing, so the next turn is not a drop of context."""
    rows = [
        {"context_tokens": 200, "tools": ["read_file"]},
        {"context_tokens": 50, "tools": ["get_job_logs"]},
    ]

    shares = dict(measure.tool_shares({"c1": rows}, 150))

    assert shares["read_file"] == pytest.approx(0.8)
    assert shares["get_job_logs"] == pytest.approx(0.2)


def test_the_report_names_the_median_and_the_shares() -> None:
    rows = list(measure.turns([_row(100, ["read_file"]), _row(200, ["read_file"])]))

    text = measure.report(rows, 150, skipped=2)

    assert "turns with a context size: 2 in 1 thread(s)" in text
    assert "turns with none (skipped): 2" in text
    assert "median turns between two resets: 2" in text
    assert "  read_file: 100.0%" in text


def test_the_report_says_when_no_thread_reached_the_cap() -> None:
    rows = list(measure.turns([_row(100, ["read_file"])]))

    assert "no thread reached the cap" in measure.report(rows, 150, skipped=0)


def test_the_command_reads_a_file_and_prints_the_report(tmp_path, capsys) -> None:
    path = tmp_path / "turns.jsonl"
    path.write_text(f"{_row(100, ['read_file'])}\n{_row(900, ['read_file'])}\n", encoding="utf-8")

    assert measure.main([str(path), "--cap", "800"]) == 0
    assert "median turns between two resets: 2" in capsys.readouterr().out


def test_the_default_cap_of_the_script_is_the_one_of_the_config() -> None:
    assert measure.DEFAULT_CAP == _settings().workspaces.context_cap


# ── the reproduction: before and after ───────────────────────────────────────

CHARS_PER_TOKEN = 4
# The prompt, the workspace block, the question and the reply of one turn.
BASE_TOKENS = 20_000

# One busy turn of the measured workspace: the tool, and the characters of one
# result.
BUSY_TURN = {
    "read_file": 56_000,
    "get_file_contents": 18_000,
    "pull_request_read": 9_000,
    "get_job_logs": 22_000,
    "set_task_done": 6_000,
}

# What a subagent reports instead of the reading: 400 words
# (``subagent.MAX_RESULT_WORDS``) of about six characters and a space.
SUBAGENT_REPORT = 400 * 7


def _turns_of(results: dict[str, int], cap: int, turns: int = 400) -> list[str]:
    """``turns`` rows of one thread that reads ``results`` every turn."""
    lines: list[str] = []
    context = BASE_TOKENS
    for _ in range(turns):
        context += sum(results.values()) // CHARS_PER_TOKEN
        lines.append(_row(context, sorted(results)))
        if context > cap:
            context = BASE_TOKENS
    return lines


def _median(results: dict[str, int], cap: int) -> float | None:
    rows = list(measure.turns(_turns_of(results, cap)))
    return measure.median_turns(measure.threads(rows), cap)


def _capped(results: dict[str, int], limit: int) -> dict[str, int]:
    """Each result as a workspace turn takes it, with the gateway cut on."""
    return {tool: min(size, limit) if limit else size for tool, size in results.items()}


def test_the_busy_workspace_ran_about_five_turns_before_a_reset() -> None:
    """The number measured in the 0.4.1 workspace, which this change answers."""
    cap = _settings().workspaces.context_cap

    assert _median(BUSY_TURN, cap) == 5


def test_the_cut_alone_does_not_double_the_turns() -> None:
    """Option 2 on its own: every result cut, and the thread still reads it all."""
    settings = _settings()
    cut = _capped(BUSY_TURN, settings.workspaces.tool_result_max_chars)

    turns = _median(cut, settings.workspaces.context_cap)

    assert turns == 8
    assert turns < 2 * 5


def test_a_reading_that_goes_to_a_subagent_doubles_the_turns_and_more() -> None:
    """Option 1: the reading of the files, the pull request and the logs goes to
    a subagent, and the thread keeps the conclusion. What is left is the task
    tool and the report."""
    settings = _settings()
    limit = settings.workspaces.tool_result_max_chars
    with_subagent = {
        "subagent": SUBAGENT_REPORT,
        "set_task_done": min(BUSY_TURN["set_task_done"], limit),
    }

    turns = _median(with_subagent, settings.workspaces.context_cap)

    assert turns == 60
    assert turns >= 2 * 5


def test_the_share_of_the_context_per_tool_before_the_change() -> None:
    """Where the context of the measured workspace went. The whole growth of a
    turn is tool results: the prompt and the workspace block are paid once a
    session, and the question and the reply are a few hundred tokens."""
    total = sum(BUSY_TURN.values())
    share = {tool: size / total for tool, size in BUSY_TURN.items()}

    assert share["read_file"] == pytest.approx(0.505, abs=0.001)
    assert share["get_job_logs"] == pytest.approx(0.198, abs=0.001)
    assert share["get_file_contents"] == pytest.approx(0.162, abs=0.001)
    assert share["pull_request_read"] == pytest.approx(0.081, abs=0.001)
    assert share["set_task_done"] == pytest.approx(0.054, abs=0.001)
