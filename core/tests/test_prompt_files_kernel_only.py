"""The packaged kernel prompt files: they exist, and they stay short.

Every file here is prepended to every turn, so length is a cost each turn
pays. The agent's lack of SDK built-in tools is not checked here: it is
asserted at runtime in ``engine.agent`` and tested in ``test_agent_options``,
where a widened tool list fails for real rather than by a grep over prose.
"""

from __future__ import annotations

from pathlib import Path

import pytest

_PROMPTS_DIR = Path(__file__).parent.parent / "joshua_core" / "prompts" / "builtin"
_FILES = sorted(_PROMPTS_DIR.glob("*.md"))


def test_kernel_prompt_files_exist() -> None:
    names = {p.name for p in _FILES}
    assert {
        "base.md",
        "people.md",
        "chat.md",
        "group.md",
        "guest.md",
        "event.md",
        "scheduled.md",
    } <= names


# Every kernel file stays short, because the whole set is prepended to every
# turn. ``people.md`` carries the storage rules — which of the wiki, the
# journal, and a profile a thing belongs in — and is the one file where an
# extra line buys guidance the agent cannot work out for itself.
_LINE_BUDGET = 80
# people.md carries the skill format the agent writes: the trigger, ``for``,
# and ``kind``. The format grew when a skill gained an audience and a kind, so
# the budget grew with it. Every line here is paid on every turn: cut before
# you raise this again. The snapshot rule (offer the action, check the live
# tool) added three lines, the file types a message may carry five, and the
# two calls that write a page (``edit_file`` for a change to one that exists,
# ``write_file`` for a new page) five.
# workspace.md carries the reading rules of a workspace thread, which is where
# a big tool result lands. The scratch space added two lines: where the whole
# result is, and which tool reads it.
_BUDGETS = {"people.md": 111, "workspace.md": 82}


@pytest.mark.parametrize("path", _FILES, ids=lambda p: p.name)
def test_file_within_line_budget(path: Path) -> None:
    budget = _BUDGETS.get(path.name, _LINE_BUDGET)
    lines = len(path.read_text().splitlines())
    assert lines <= budget, f"{path.name} is {lines} lines, over its {budget}-line budget"


def test_a_scheduled_journal_entry_records_only_what_changed() -> None:
    flat = " ".join((_PROMPTS_DIR / "scheduled.md").read_text().split())
    assert "only what is new or changed since the last run" in flat
    assert "Do not carry a list of standing items forward" in flat
    assert "Standing state belongs on the wiki page of the thing." in flat


def test_a_snapshot_is_never_acted_on_alone() -> None:
    flat = " ".join((_PROMPTS_DIR / "people.md").read_text().split())
    assert "A snapshot line is what a live system held at the time it names." in flat
    assert "offer the action, such as marking a task done." in flat
    assert "Call the live tool to check and to act; never act on the snapshot alone." in flat


def test_the_prompt_names_the_file_types_a_message_can_carry() -> None:
    """The agent must not advise a rename the composer would refuse."""
    flat = " ".join((_PROMPTS_DIR / "people.md").read_text().split())
    assert "a photo, a PDF, or a text file" in flat
    assert "`.csv`" in flat and "`.markdown`" in flat
    assert "never ask for a rename" in flat


def test_a_journal_entry_records_a_change() -> None:
    text = (_PROMPTS_DIR / "people.md").read_text()
    assert "An entry records a change, not the same state again." in text
