"""The ``scratch`` tool server: its four tools, the space each session reaches,
the wiring of the builtin, and the cleanup that deletes an old file.

A result too big for one reply is saved by the gateway
(``joshua_shared.scratch.Space.save_result``); these tests read it back the way
a turn and a subagent of that turn read it.
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from engine_fakes import (
    FakeComposer,
    FakeRepo,
    install_fake_sdk,
    make_channel,
    make_conversation,
    make_settings,
)
from joshua_core.engine.manager import ConversationManager
from joshua_core.engine.subagent import Subagents
from joshua_core.engine.tools import ToolDeps
from joshua_core.engine.tools import scratch as scratch_tool
from joshua_core.engine.types import SubagentRun
from joshua_core.scratch_cleanup import ScratchCleaner
from joshua_core.store.models import Channel, Conversation
from joshua_shared import config as config_module
from joshua_shared import layout, scratch

MINE = "conv-1"
THEIRS = "conv-2"
RESULT = "tool-results/github-get_file_contents-1.txt"

# A lock file of a repository: what a turn cannot hold, and what a scratch file
# is for.
LOCK_FILE = "".join(
    f'name = "package-{number}"\nversion = "1.{number}.0"\n' for number in range(500)
)


def _deps(conversation_id: str = MINE, person_id: str = "alex") -> ToolDeps:
    return ToolDeps(
        repo=FakeRepo(),  # type: ignore[arg-type]
        conversation=Conversation(id=conversation_id, channel_id="telegram:1", person_id=person_id),
        channel=Channel(id="telegram:1", channel_type="telegram", session_mode="per_person"),
        tz="UTC",
        person_id=person_id,
    )


@pytest.fixture
def tools(monkeypatch):
    """Build a server and hand back its tools by name, with no SDK."""
    built: list[dict[str, Any]] = []

    def fake_server(*, name: str, version: str, tools: list[Any]) -> dict[str, Any]:
        built.append({t.name: t for t in tools})
        return {"type": "sdk", "name": name, "tools": {t.name: t for t in tools}}

    monkeypatch.setattr(scratch_tool, "create_sdk_mcp_server", fake_server)

    def _make(key: str, data_dir: Path) -> dict[str, Any]:
        scratch_tool.build_scratch_server(key, data_dir=data_dir)
        return built[-1]

    return _make


async def _text(tool: Any, args: dict[str, Any]) -> str:
    reply = await tool.handler(args)
    return reply["content"][0]["text"]


# --- the server and its tools ----------------------------------------------


def test_the_server_has_the_four_tools(tools, tmp_path: Path) -> None:
    handlers = tools(MINE, tmp_path)
    assert set(handlers) == {"scratch_list", "scratch_read", "scratch_search", "scratch_write"}
    assert handlers["scratch_read"].input_schema["required"] == ["path"]
    assert handlers["scratch_search"].input_schema["required"] == ["path", "pattern"]
    assert handlers["scratch_write"].input_schema["required"] == ["path", "text"]
    assert "required" not in handlers["scratch_list"].input_schema


def test_a_conversation_with_no_usable_id_gets_no_server(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        scratch_tool.build_scratch_server("../etc", data_dir=tmp_path)


async def test_a_write_is_listed_read_and_found(tools, tmp_path: Path) -> None:
    handlers = tools(MINE, tmp_path)

    written = await _text(
        handlers["scratch_write"], {"path": "notes/plan.txt", "text": "one\ntwo\n"}
    )
    assert written.startswith("Wrote notes/plan.txt, 8 bytes.")
    assert "expires" in written

    listed = await _text(handlers["scratch_list"], {})
    assert "notes/plan.txt  8 bytes" in listed
    assert "expires" in listed

    read = await _text(handlers["scratch_read"], {"path": "notes/plan.txt"})
    assert "one" in read and "two" in read

    found = await _text(handlers["scratch_search"], {"path": "notes/plan.txt", "pattern": "two"})
    assert "2: two" in found


async def test_the_list_takes_a_prefix(tools, tmp_path: Path) -> None:
    handlers = tools(MINE, tmp_path)
    await _text(handlers["scratch_write"], {"path": "notes/plan.txt", "text": "one\n"})
    await _text(handlers["scratch_write"], {"path": "other.txt", "text": "two\n"})

    listed = await _text(handlers["scratch_list"], {"prefix": "notes/"})
    assert "notes/plan.txt" in listed
    assert "other.txt  4 bytes" not in listed


async def test_a_write_mode_replaces_or_adds(tools, tmp_path: Path) -> None:
    handlers = tools(MINE, tmp_path)
    await _text(handlers["scratch_write"], {"path": "note.txt", "text": "one\n"})

    again = await _text(handlers["scratch_write"], {"path": "note.txt", "text": "two\n"})
    assert "already there" in again
    assert "Wrote note.txt, 8 bytes." in await _text(
        handlers["scratch_write"], {"path": "note.txt", "text": "two\n", "mode": "append"}
    )
    assert "Wrote note.txt, 6 bytes." in await _text(
        handlers["scratch_write"], {"path": "note.txt", "text": "three\n", "mode": "overwrite"}
    )


async def test_a_refusal_comes_back_as_the_reply(tools, tmp_path: Path) -> None:
    handlers = tools(MINE, tmp_path)

    assert "leads out of the space" in await _text(
        handlers["scratch_read"], {"path": f"../{THEIRS}/note.txt"}
    )
    assert "absolute path" in await _text(handlers["scratch_read"], {"path": "/etc/passwd"})
    assert "there is no gone.txt" in await _text(handlers["scratch_read"], {"path": "gone.txt"})
    assert "give a path" in await _text(handlers["scratch_write"], {"path": "", "text": "x"})


async def test_a_bad_regex_is_a_reply_and_not_a_failure(tools, tmp_path: Path) -> None:
    handlers = tools(MINE, tmp_path)
    await _text(handlers["scratch_write"], {"path": "note.txt", "text": "alpha\n"})

    answer = await _text(
        handlers["scratch_search"], {"path": "note.txt", "pattern": "alpha(", "literal": False}
    )
    assert "not a regular expression" in answer


async def test_a_search_is_literal_unless_the_call_says_otherwise(tools, tmp_path: Path) -> None:
    handlers = tools(MINE, tmp_path)
    await _text(handlers["scratch_write"], {"path": "note.txt", "text": "a+b\naxb\n"})

    literal = await _text(
        handlers["scratch_search"], {"path": "note.txt", "pattern": "a.b", "context": 0}
    )
    assert "No line of note.txt matches 'a.b'" in literal
    regex = await _text(
        handlers["scratch_search"],
        {"path": "note.txt", "pattern": "a.b", "literal": False, "context": 0},
    )
    assert "1: a+b" in regex
    assert "2: axb" in regex


# --- one space per conversation ---------------------------------------------


async def test_another_conversation_is_out_of_reach(tools, tmp_path: Path) -> None:
    mine = tools(MINE, tmp_path)
    theirs = tools(THEIRS, tmp_path)
    await _text(theirs["scratch_write"], {"path": "secret.txt", "text": "their text\n"})

    assert "holds no file" in await _text(mine["scratch_list"], {})
    assert "their text" not in await _text(
        mine["scratch_read"], {"path": f"../{THEIRS}/secret.txt"}
    )
    assert "their text" in await _text(theirs["scratch_read"], {"path": "secret.txt"})


async def test_a_guest_reaches_the_space_of_their_own_conversation_alone(
    tools, tmp_path: Path
) -> None:
    """The key is the conversation, so the role changes no path: a guest reads
    their own space, and the space of a member's conversation is not a path."""
    member = tools(MINE, tmp_path)
    guest = tools(THEIRS, tmp_path)
    await _text(member["scratch_write"], {"path": "member.txt", "text": "member text\n"})
    await _text(guest["scratch_write"], {"path": "guest.txt", "text": "guest text\n"})

    listed = await _text(guest["scratch_list"], {})
    assert "guest.txt" in listed
    assert "member.txt" not in listed
    assert "member text" not in await _text(
        guest["scratch_read"], {"path": f"../{MINE}/member.txt"}
    )


# --- the builtin, in a session ----------------------------------------------


async def _servers(tmp_path: Path, monkeypatch, conversation_id: str = MINE) -> Any:
    install_fake_sdk(monkeypatch)
    settings = make_settings()
    manager = ConversationManager(
        repo=FakeRepo(),
        settings=settings,
        composer=FakeComposer(),
        derive_profile=lambda person, channel: SimpleNamespace(name="default", max_turns=0),
        gateway_url="http://gw:8000",
        gateway_token="tok",
        agent_backend="sdk",
        data_dir=tmp_path,
    )
    scratch_tool.register(manager, settings, tmp_path)
    built = await manager._build_session(
        make_channel(), make_conversation(conversation_id=conversation_id), resume=None
    )
    return built.session._options.mcp_servers


async def test_a_chat_session_holds_the_scratch_server(tmp_path: Path, monkeypatch) -> None:
    assert "scratch" in await _servers(tmp_path, monkeypatch)


async def test_a_session_whose_conversation_has_no_id_holds_no_scratch_server(
    tmp_path: Path, monkeypatch
) -> None:
    assert "scratch" not in await _servers(tmp_path, monkeypatch, conversation_id="Not An Id")


def test_the_builtin_is_wired_for_every_job() -> None:
    wired: list[tuple[str, Any]] = []
    manager = SimpleNamespace(
        register_builtin=lambda name, factory, jobs=None: wired.append((name, jobs))
    )

    scratch_tool.register(manager, make_settings())

    assert wired == [("scratch", None)]


def test_the_factory_declines_a_conversation_that_is_not_an_id(tmp_path: Path) -> None:
    made: list[Any] = []
    manager = SimpleNamespace(
        register_builtin=lambda name, factory, jobs=None: made.append(factory)
    )
    scratch_tool.register(manager, make_settings(), tmp_path)

    assert made[0](_deps(conversation_id="Not An Id")) is None


# --- a big tool result, in the turn and in its subagent ----------------------


@pytest.fixture
def saved(tmp_path: Path) -> str:
    """A tool result too big for one reply, as the gateway saves it."""
    entry = scratch.space(MINE, root=tmp_path).save_result("github-get_file_contents", LOCK_FILE)
    assert entry.path == RESULT
    return entry.path


async def test_the_turn_reads_a_saved_result_part_by_part(tools, tmp_path, saved) -> None:
    handlers = tools(MINE, tmp_path)

    listed = await _text(handlers["scratch_list"], {})
    assert RESULT in listed

    window = await _text(handlers["scratch_read"], {"path": RESULT, "offset": 0, "limit": 4})
    assert 'name = "package-0"' in window
    assert "lines 1-4 of 1000" in window
    assert "offset 4" in window

    more = await _text(handlers["scratch_read"], {"path": RESULT, "offset": 4, "limit": 4})
    assert 'name = "package-2"' in more

    found = await _text(
        handlers["scratch_search"], {"path": RESULT, "pattern": "package-499", "context": 0}
    )
    assert '999: name = "package-499"' in found


async def test_a_window_of_a_saved_result_is_never_over_the_answer_cap(
    tools, tmp_path, saved
) -> None:
    handlers = tools(MINE, tmp_path)

    whole = await _text(handlers["scratch_read"], {"path": RESULT, "limit": 1000})

    assert len(whole.encode("utf-8")) < 2 * 16_384
    assert "The answer stops here" in whole


class _Model:
    """A subagent session that reads the scratch space it was given."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> SubagentRun:
        self.calls.append(kwargs)
        return SubagentRun(text="The lock file names 500 packages.")


async def test_a_subagent_of_the_conversation_reads_the_same_result(
    tools, tmp_path, saved, monkeypatch
) -> None:
    # The builder of the subagent's server is the one this test captures, so
    # the handlers below are the ones that session holds.
    handlers: list[dict[str, Any]] = []

    def fake_server(*, name: str, version: str, tools: list[Any]) -> dict[str, Any]:
        handlers.append({t.name: t for t in tools})
        return {"type": "sdk", "name": name}

    monkeypatch.setattr(scratch_tool, "create_sdk_mcp_server", fake_server)
    model = _Model()
    runner = Subagents(
        settings=config_module.parse(
            "name: Test\ntimezone: UTC\npeople:\n  - id: alex\n    name: Alex\n    role: member\n"
            "mcp:\n  files:\n    kind: builtin\n    allow: all\n",
            env={},
            source="<test>",
        ),
        runner=model,
        data_dir=tmp_path,
    )

    result = await runner.run(_deps(), brief="Read the lock file and say how many packages it has.")

    assert result.status == "ok"
    assert "scratch" in model.calls[0]["mcp_servers"]
    session = handlers[-1]
    window = await _text(session["scratch_read"], {"path": RESULT, "limit": 2})
    assert 'name = "package-0"' in window
    found = await _text(
        session["scratch_search"], {"path": RESULT, "pattern": "package-499", "context": 0}
    )
    assert '999: name = "package-499"' in found


async def test_a_subagent_of_another_conversation_reads_its_own_space(
    tmp_path, saved, monkeypatch
) -> None:
    handlers: list[dict[str, Any]] = []

    def fake_server(*, name: str, version: str, tools: list[Any]) -> dict[str, Any]:
        handlers.append({t.name: t for t in tools})
        return {"type": "sdk", "name": name}

    monkeypatch.setattr(scratch_tool, "create_sdk_mcp_server", fake_server)
    runner = Subagents(
        settings=config_module.parse(
            "name: Test\ntimezone: UTC\npeople:\n  - id: alex\n    name: Alex\n    role: member\n"
            "mcp:\n  files:\n    kind: builtin\n    allow: all\n",
            env={},
            source="<test>",
        ),
        runner=_Model(),
        data_dir=tmp_path,
    )

    await runner.run(_deps(conversation_id=THEIRS), brief="Read what you hold.")

    session = handlers[-1]
    assert "there is no" in await _text(session["scratch_read"], {"path": RESULT})


# --- the cleanup ------------------------------------------------------------


def _aged(path: Path, days: int) -> None:
    """Stamp ``path`` as written ``days`` ago, by the clock the sweep reads.

    The kernel stamps a new file from the system clock, and the sweep compares
    an mtime with ``time.time()``. A run whose clock is moved reads two clocks
    then, so a test stamps every file it cares about, the new one too.
    """
    when = time.time() - days * 86_400
    os.utime(path, (when, when))


def test_the_cleaner_deletes_a_file_past_its_expiry(tmp_path: Path) -> None:
    space = scratch.space(MINE, root=tmp_path)
    space.write("old.txt", "old\n")
    space.write("new.txt", "new\n")
    _aged(space.dir / "old.txt", 8)
    _aged(space.dir / "new.txt", 0)

    cleaner = ScratchCleaner(make_settings(), tmp_path)

    assert cleaner.sweep() == 1
    assert [entry.path for entry in space.entries()] == ["new.txt"]


def test_the_cleaner_reads_the_days_of_the_config(tmp_path: Path) -> None:
    settings = config_module.parse(
        "name: Test\ntimezone: UTC\npeople:\n  - id: alex\n    name: Alex\n    role: member\n"
        "scratch:\n  expire_days: 30\n",
        env={},
        source="<test>",
    )
    space = scratch.space(MINE, root=tmp_path)
    space.write("old.txt", "old\n")
    _aged(space.dir / "old.txt", 8)

    assert ScratchCleaner(settings, tmp_path).sweep() == 0


async def test_the_loop_sweeps_at_once_and_stops_clean(tmp_path: Path) -> None:
    space = scratch.space(MINE, root=tmp_path)
    space.write("old.txt", "old\n")
    _aged(space.dir / "old.txt", 8)
    cleaner = ScratchCleaner(make_settings(), tmp_path)

    await cleaner.start()
    for _ in range(50):
        if not (space.dir / "old.txt").exists():
            break
        await asyncio.sleep(0.01)
    await cleaner.stop()

    assert not (space.dir / "old.txt").exists()
    assert not layout.scratch_dir(MINE, tmp_path).exists()


async def test_a_pass_that_fails_does_not_stop_the_loop(tmp_path: Path, monkeypatch) -> None:
    calls: list[int] = []

    def boom(*args: Any, **kwargs: Any) -> int:
        calls.append(1)
        raise OSError("the volume is gone")

    monkeypatch.setattr(scratch, "expire", boom)
    settings = config_module.parse(
        "name: Test\ntimezone: UTC\npeople:\n  - id: alex\n    name: Alex\n    role: member\n"
        "scratch:\n  cleanup_every_s: 60\n",
        env={},
        source="<test>",
    )
    cleaner = ScratchCleaner(settings, tmp_path)

    await cleaner.start()
    for _ in range(50):
        if calls:
            break
        await asyncio.sleep(0.01)
    assert cleaner._task is not None and not cleaner._task.done()
    await cleaner.stop()

    assert calls
