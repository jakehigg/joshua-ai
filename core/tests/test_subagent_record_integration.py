"""The SQL of the record of a subagent session, on Postgres.

The rules themselves are in ``store/transcript.py`` and the unit tests of
``test_subagent_record.py`` and ``test_history_tool.py`` cover them with a
fake. These tests prove that the SQL applies the same ones: a session row
reaches only a read that asks for the sessions of its own conversation, the
thread a person scrolls holds none of them, and a tool result loses its text
after its window.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from joshua_core.store.repo import Repo
from joshua_core.store.transcript import (
    PRUNED_RESULT,
    ROLE_ASSISTANT,
    ROLE_BRIEF,
    ROLE_OUTCOME,
    ROLE_TOOL,
    SUB_DIRECTION,
    TOOL_RESULT_DAYS,
)

pytestmark = pytest.mark.integration

MINE = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"
HANDLE = "sub-1a2b3c4d"
T0 = datetime(2026, 3, 10, 14, 0, tzinfo=UTC)
WINDOW = T0 - timedelta(days=1), T0 + timedelta(days=1)


async def _at(repo: Repo, row_id: int, at: datetime) -> int:
    async with repo._pool.connection() as conn:
        await conn.execute("UPDATE transcript SET created_at = %s WHERE id = %s", (at, row_id))
    return row_id


async def _seed(repo: Repo, conversation_id: str = MINE) -> None:
    """One message of the thread, and one whole session beside it."""
    await _at(repo, await repo.add_transcript(conversation_id, "in", "Compare the kettles."), T0)
    rows = [
        (ROLE_BRIEF, "Brief (answer): Compare the two kettles.", ""),
        (ROLE_ASSISTANT, "[tool mcp__internet__fetch {}]", ""),
        (ROLE_TOOL, "mcp__internet__fetch returned: steel, 2.2 kg", "mcp__internet__fetch"),
        (ROLE_OUTCOME, "The session finished and reported.", ""),
    ]
    for n, (role, content, tool) in enumerate(rows):
        row_id = await repo.add_session_message(
            conversation_id,
            HANDLE,
            role,
            content,
            person_id="alex",
            turn_id="t1",
            tool=tool,
        )
        await _at(repo, row_id, T0 + timedelta(seconds=n + 1))


async def test_a_session_row_reaches_only_a_read_of_the_sessions(repo: Repo) -> None:
    await _seed(repo)

    hits = await repo.search_transcript([MINE], "kettles", limit=50, sessions=True)
    assert [h.direction for h in hits] == [SUB_DIRECTION, "in"]
    assert hits[0].handle == HANDLE
    assert hits[0].role == ROLE_BRIEF

    plain = await repo.search_transcript([MINE], "kettles", limit=50)
    assert [h.direction for h in plain] == ["in"]


async def test_a_read_of_the_sessions_gives_the_whole_session(repo: Repo) -> None:
    await _seed(repo)

    page = await repo.read_transcript([MINE], *WINDOW, max_rows=50, max_chars=10_000, sessions=True)
    assert [r.role for r in page.rows] == [
        None,
        ROLE_BRIEF,
        ROLE_ASSISTANT,
        ROLE_TOOL,
        ROLE_OUTCOME,
    ]
    assert {r.handle for r in page.rows if r.handle} == {HANDLE}

    plain = await repo.read_transcript([MINE], *WINDOW, max_rows=50, max_chars=10_000)
    assert [r.direction for r in plain.rows] == ["in"]


async def test_another_conversation_never_reads_these_sessions(repo: Repo) -> None:
    await _seed(repo)

    hits = await repo.search_transcript([OTHER], "kettles", limit=50, sessions=True)
    page = await repo.read_transcript(
        [OTHER], *WINDOW, max_rows=50, max_chars=10_000, sessions=True
    )

    assert hits == []
    assert page.rows == []


async def test_the_thread_a_person_scrolls_holds_no_session_row(repo: Repo) -> None:
    await repo.upsert_person("alex", "Alex")
    await repo.upsert_channel("imessage:+1", "imessage")
    conversation = await repo.get_or_create_conversation("imessage:+1", "alex")
    await _seed(repo, str(conversation.id))

    rows, _ = await repo.transcript_page(str(conversation.id), limit=50)
    tail = await repo.transcript_tail(str(conversation.id))
    unread = await repo.unread_counts("mia", [str(conversation.id)])

    assert [r["direction"] for r in rows] == ["in"]
    assert [r["direction"] for r in tail] == ["in"]
    assert unread == {str(conversation.id): 1}


async def test_a_tool_result_loses_its_text_after_its_window(repo: Repo) -> None:
    await _seed(repo)
    now = T0 + timedelta(days=TOOL_RESULT_DAYS, seconds=30)

    changed = await repo.prune_tool_results(now=now)

    page = await repo.read_transcript([MINE], *WINDOW, max_rows=50, max_chars=10_000, sessions=True)
    by_role = {r.role: r.content for r in page.rows}
    assert changed == 1
    assert by_role[ROLE_TOOL] == PRUNED_RESULT
    assert by_role[ROLE_BRIEF].startswith("Brief (answer):")
    assert by_role[ROLE_OUTCOME] == "The session finished and reported."
    # A second run finds nothing left to drop.
    assert await repo.prune_tool_results(now=now) == 0


async def test_a_tool_result_inside_its_window_is_kept(repo: Repo) -> None:
    await _seed(repo)

    changed = await repo.prune_tool_results(now=T0 + timedelta(days=TOOL_RESULT_DAYS - 1))

    page = await repo.read_transcript([MINE], *WINDOW, max_rows=50, max_chars=10_000, sessions=True)
    by_role = {r.role: r.content for r in page.rows}
    assert changed == 0
    assert by_role[ROLE_TOOL] == "mcp__internet__fetch returned: steel, 2.2 kg"


async def test_the_index_of_the_session_rows_exists(repo: Repo) -> None:
    async with repo._pool.connection() as conn:
        cur = await conn.execute(
            "SELECT indexdef FROM pg_indexes WHERE indexname = 'idx_transcript_sub'"
        )
        row = await cur.fetchone()
    assert row is not None
    assert "created_at" in row["indexdef"]
    assert f"'{SUB_DIRECTION}'" in row["indexdef"]
