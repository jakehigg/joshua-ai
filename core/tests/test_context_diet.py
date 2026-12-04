"""The per-turn context diet: what a turn sends again once its session holds it.

- The workspace block: the whole block on the first turn of a session, then
  only the parts that changed.
- The injection: none in a workspace thread, the snapshot lines only on a
  turn that no person wrote.
- A taught skill: its body once per session, and one line for a phrase that
  only appears in a longer turn.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from joshua_core.engine import workspace as ws
from joshua_core.engine.injection import injection_scope
from joshua_core.engine.manager import TurnCtx
from joshua_core.engine.session_memo import SessionMemo, fingerprint
from joshua_core.engine.taught_skills import taught_skill_context
from joshua_core.memory import embed as embed_module
from joshua_core.memory.skill_registry import SkillRegistry
from joshua_core.memory.skills import KIND_COMMAND, MATCH_PHRASE, Audience, Skill
from joshua_core.workspace_notes import notes_path, write_notes
from test_workspaces_engine import WsRepo, _channel, _conversation, _item, _ws

NOTES = "## Rules\n- Ask before a merge.\n\n## Plan\n- Step one.\n"


def _turn(*, fresh: bool = False, direction: str = "in", channel: Any = None) -> TurnCtx:
    return TurnCtx(
        channel=channel or _channel(),
        conversation=_conversation(),
        text="hello there, what is next?",
        person_id="alex",
        turn_id="t1",
        direction=direction,
        fresh_session=fresh,
    )


async def _settle(ctx: TurnCtx) -> None:
    for step in ctx.after_turn:
        await step()


# --- the memo ------------------------------------------------------------------


async def test_the_memo_records_only_after_the_turn_succeeds() -> None:
    memo = SessionMemo()
    ctx = _turn()
    memo.commit(ctx, {"a": "1"})
    assert memo.seen(_turn()) == {}
    await _settle(ctx)
    assert memo.seen(_turn()) == {"a": "1"}


async def test_a_fresh_session_forgets_the_old_record() -> None:
    memo = SessionMemo()
    ctx = _turn()
    memo.commit(ctx, {"a": "1"})
    await _settle(ctx)

    fresh = _turn(fresh=True)
    assert memo.seen(fresh) == {}
    await _settle(fresh)
    assert memo.seen(_turn()) == {}


def test_the_memo_forgets_one_conversation() -> None:
    memo = SessionMemo()
    memo._sent["c"] = {"a": "1"}
    memo.forget("c")
    assert memo._sent == {}


def test_a_fingerprint_is_stable_and_short() -> None:
    assert fingerprint("x") == fingerprint("x") != fingerprint("y")
    assert len(fingerprint("x")) == 16


# --- the block parts -----------------------------------------------------------


def test_the_notes_split_at_each_heading() -> None:
    parts = ws.notes_sections("intro\n## Rules\n- one\n## Plan\n- two")
    assert [h for h, _ in parts] == ["", "Rules", "Plan"]
    assert parts[1][1] == "## Rules\n- one"
    assert ws.notes_sections("  ") == []


def test_two_notes_sections_with_one_heading_keep_two_keys() -> None:
    keys = [k for k, _ in ws.block_sections(_ws(), [], notes="## A\nx\n## A\ny")]
    assert "notes:A" in keys and "notes:A (2)" in keys


def test_the_whole_block_keeps_its_order() -> None:
    text = ws.render_block(
        _ws(),
        [_item()],
        notes=NOTES,
        unseen=[_item(ref="new", title="New one", seen=False)],
        extra=["Next steps:\n- write it"],
    )
    assert text.index("Notes:") < text.index("## Rules") < text.index("Items (1 of 1)")
    assert text.index("Items (1 of 1)") < text.index("New since your last turn")
    assert text.index("New since your last turn") < text.index("Next steps:")


def _delta(sections, seen, once=()):
    return ws.render_delta(_ws(), sections, seen, list(once), "documents/alex/ws-solar-notes.md")


def test_an_unchanged_block_is_one_line() -> None:
    sections = ws.block_sections(_ws(), [_item()], notes=NOTES)
    text, state = _delta(sections, ws.block_state(sections))
    assert "Nothing in the workspace block changed" in text
    assert "documents/alex/ws-solar-notes.md" in text
    assert "\n" not in text
    assert state == ws.block_state(sections)


def test_an_unchanged_block_still_shows_the_rows_from_normal_chat() -> None:
    sections = ws.block_sections(_ws(), [], notes=NOTES)
    text, _ = _delta(sections, ws.block_state(sections), ["From normal chat:", "- buy panels"])
    assert "Nothing in the workspace block changed" in text
    assert "- buy panels" in text


def test_a_changed_notes_section_is_the_only_one_sent() -> None:
    before = ws.block_sections(_ws(), [_item()], notes=NOTES)
    after = ws.block_sections(_ws(), [_item()], notes=NOTES.replace("Step one", "Step two"))
    text, _ = _delta(after, ws.block_state(before))
    assert 'Changed, notes section "Plan":' in text
    assert "Step two" in text
    assert "Ask before a merge" not in text
    assert 'notes section "Rules"' in text  # named as still current
    assert "Items (1 of 1)" not in text


def test_a_new_item_sends_the_item_list() -> None:
    before = ws.block_sections(_ws(), [_item()], notes=NOTES)
    after = ws.block_sections(_ws(), [_item(), _item(ref="b", title="Permit")], notes=NOTES)
    text, _ = _delta(after, ws.block_state(before))
    assert "Changed, items:" in text and "Permit" in text
    assert "## Rules" not in text


def test_a_removed_section_is_named() -> None:
    before = ws.block_sections(_ws(), [], notes=NOTES)
    after = ws.block_sections(_ws(), [], notes="## Rules\n- Ask before a merge.\n")
    text, _ = _delta(after, ws.block_state(before))
    assert 'Removed, notes section "Plan"' in text


def test_a_changed_goal_sends_the_header_lines() -> None:
    before = ws.block_sections(_ws(), [], notes=NOTES)
    after = ws.block_sections(_ws(goal="Go solar by May"), [], notes=NOTES)
    text, _ = _delta(after, ws.block_state(before))
    assert "Goal: Go solar by May" in text
    assert "## Plan" not in text


def test_a_changed_section_name_is_readable() -> None:
    before = ws.block_sections(_ws(), [], notes="intro\n## Plan\nx", extra=["Jobs:\n- one"])
    after = ws.block_sections(_ws(), [], notes="intro two\n## Plan\nx", extra=["Jobs:\n- two"])
    text, _ = _delta(after, ws.block_state(before))
    assert "Changed, notes introduction:" in text
    assert "Changed, Jobs:" in text


def test_a_lost_part_fingerprint_sends_the_parts_again() -> None:
    sections = ws.block_sections(_ws(), [_item()], notes=NOTES)
    seen = ws.block_state(sections)
    seen[ws.WHOLE_BLOCK_KEY] = "stale"
    text, _ = _delta(sections, seen)
    assert "Nothing in the workspace block changed" not in text


# --- the provider ----------------------------------------------------------------


@pytest.fixture
def notes_dir(tmp_path):
    write_notes(_ws(), NOTES, tmp_path)
    return tmp_path


async def test_the_second_turn_of_a_session_gets_only_a_line(notes_dir) -> None:
    block = ws.WorkspaceBlock(WsRepo(_ws(), [_item()]), str(notes_dir))
    first = _turn(fresh=True)
    full = await block(first)
    assert "## Rules" in full and "Items (1 of 1)" in full
    await _settle(first)

    second = await block(_turn())
    assert "Nothing in the workspace block changed" in second
    assert notes_path(_ws()) in second
    assert "## Rules" not in second


async def test_a_failed_turn_leaves_the_next_turn_the_whole_block(notes_dir) -> None:
    block = ws.WorkspaceBlock(WsRepo(_ws(), [_item()]), str(notes_dir))
    await block(_turn(fresh=True))  # never settled: the turn failed
    assert "## Rules" in await block(_turn())


async def test_an_edit_of_the_notes_sends_that_section(notes_dir) -> None:
    repo = WsRepo(_ws(), [_item()])
    block = ws.WorkspaceBlock(repo, str(notes_dir))
    first = _turn(fresh=True)
    await block(first)
    await _settle(first)

    write_notes(_ws(), NOTES + "- Step three.\n", notes_dir)
    text = await block(_turn())
    assert "Step three" in text and "Ask before a merge" not in text


async def test_a_reset_sends_the_whole_block_again(notes_dir) -> None:
    block = ws.WorkspaceBlock(WsRepo(_ws(), [_item()]), str(notes_dir))
    first = _turn(fresh=True)
    await block(first)
    await _settle(first)
    assert "## Rules" in await block(_turn(fresh=True))


async def test_delta_off_sends_the_whole_block_each_turn(notes_dir) -> None:
    block = ws.WorkspaceBlock(WsRepo(_ws(), [_item()]), str(notes_dir), delta=False)
    first = _turn(fresh=True)
    await block(first)
    await _settle(first)
    assert "## Rules" in await block(_turn())


async def test_the_block_route_still_renders_the_whole_block(notes_dir) -> None:
    block = ws.WorkspaceBlock(WsRepo(_ws(), [_item()]), str(notes_dir))
    first = _turn(fresh=True)
    await block(first)
    await _settle(first)
    assert "## Rules" in await block.render(_ws(), "c", fresh=False)


# --- the injection scope ---------------------------------------------------------


def test_a_workspace_turn_gets_no_injection() -> None:
    ctx = _turn()
    assert injection_scope(ctx, workspaces=False, unattended="snapshots") == "none"
    assert injection_scope(ctx, workspaces=True, unattended="snapshots") == "all"


def test_an_unattended_turn_gets_the_unattended_scope() -> None:
    chat = SimpleNamespace(channel_type="cli")
    for direction in ("task", "inject"):
        ctx = SimpleNamespace(channel=chat, direction=direction)
        assert injection_scope(ctx, workspaces=False, unattended="snapshots") == "snapshots"
        assert injection_scope(ctx, workspaces=False, unattended="none") == "none"
    person = SimpleNamespace(channel=chat, direction="in")
    assert injection_scope(person, workspaces=False, unattended="none") == "all"


# --- the taught skills -----------------------------------------------------------


class _Repo:
    async def add_kb_event(self, **kwargs: Any) -> None:
        return None


class _Store:
    async def kb_search(self, *a: Any, **k: Any) -> list[Any]:
        return []


@pytest.fixture(autouse=True)
def _const_embed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(embed_module, "embed", lambda text, model="": [0.2] * 384)


def _registry(body: str = "Dim the lights. Start the film.") -> SkillRegistry:
    registry = SkillRegistry()
    registry.replace(
        [
            Skill(
                name="Movie",
                triggers=("movie time",),
                instructions=body,
                kind=KIND_COMMAND,
                audience=Audience(),
                match=MATCH_PHRASE,
                path="wiki/skills/movie.md",
            )
        ]
    )
    return registry


def _skill_ctx(text: str, *, fresh: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        person_id="ada",
        conversation=SimpleNamespace(id="c1"),
        turn_id="t1",
        role="member",
        embedding=None,
        fresh_session=fresh,
        after_turn=[],
    )


async def _skills(ctx, memo, *, registry=None, mentioned_body=False, max_chars=0):
    return await taught_skill_context(
        ctx,
        store=_Store(),
        repo=_Repo(),
        registry=registry or _registry(),
        embed_model="m",
        min_sim=0.8,
        max_extra_words=2,
        top_k=3,
        memo=memo,
        mentioned_body=mentioned_body,
        max_chars=max_chars,
    )


async def test_a_skill_body_goes_out_once_per_session() -> None:
    memo = SessionMemo()
    first = _skill_ctx("movie time", fresh=True)
    assert "Start the film" in await _skills(first, memo)
    await _settle(first)

    again = await _skills(_skill_ctx("movie time"), memo)
    assert "Start the film" not in again
    assert "earlier in this session" in again and "wiki/skills/movie.md" in again


async def test_an_edited_skill_goes_out_again() -> None:
    memo = SessionMemo()
    first = _skill_ctx("movie time", fresh=True)
    await _skills(first, memo)
    await _settle(first)
    text = await _skills(_skill_ctx("movie time"), memo, registry=_registry("Pop the corn."))
    assert "Pop the corn" in text


async def test_a_new_session_gets_the_body_again() -> None:
    memo = SessionMemo()
    first = _skill_ctx("movie time", fresh=True)
    await _skills(first, memo)
    await _settle(first)
    assert "Start the film" in await _skills(_skill_ctx("movie time", fresh=True), memo)


async def test_a_mentioned_phrase_gets_a_line() -> None:
    memo = SessionMemo()
    text = await _skills(_skill_ctx("what does the movie time skill do?", fresh=True), memo)
    assert "Start the film" not in text
    assert "read_file: wiki/skills/movie.md" in text
    body = await _skills(
        _skill_ctx("what does the movie time skill do?", fresh=True), memo, mentioned_body=True
    )
    assert "Start the film" in body


async def test_a_long_body_is_cut_and_names_the_page() -> None:
    text = await _skills(
        _skill_ctx("movie time", fresh=True),
        SessionMemo(),
        registry=_registry("x" * 50),
        max_chars=10,
    )
    assert "x" * 10 in text and "x" * 11 not in text
    assert "read_file: wiki/skills/movie.md for the rest" in text


async def test_no_memo_keeps_the_old_behaviour() -> None:
    ctx = _skill_ctx("movie time")
    assert "Start the film" in await _skills(ctx, None)
    assert "Start the film" in await _skills(ctx, None)
