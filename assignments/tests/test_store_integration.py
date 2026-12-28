"""``PgStore`` against a real Postgres: the schema, every method, a restart, and concurrency.

Each test drops the ``assignments`` schema first, so it starts from nothing.
It needs ``DATABASE_URL``.
"""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime

import anyio
import psycopg
import pytest
from joshua_assignments.store import Parent, PgStore

pytestmark = pytest.mark.integration

NOW = datetime(2026, 3, 4, 5, 6, 7, tzinfo=UTC)


@pytest.fixture
async def store():
    url = os.environ["DATABASE_URL"]
    fresh = PgStore(url)
    await fresh.open()
    async with fresh.pool.connection() as conn:
        await conn.execute("DROP SCHEMA assignments CASCADE")
    await fresh.close()
    opened = PgStore(url)
    await opened.open()
    try:
        yield opened
    finally:
        await opened.close()


async def create(store: PgStore, person: str = "alex") -> dict:
    return await store.create(
        person_id=person,
        conversation_id="conv-1",
        spec={"goal": "Audit", "budget": {"five_hour_pct": 70}},
        model="claude-sonnet-5",
    )


async def test_create_get_and_a_restart_finds_the_rows(store) -> None:
    row = await create(store)
    assert row["status"] == "draft"
    assert row["page_path"] is None
    assert row["spec"]["budget"] == {"five_hour_pct": 70}
    await store.add_checkpoint(row["id"], "plan written")
    await store.close()

    again = PgStore(os.environ["DATABASE_URL"])
    await again.open()
    try:
        found = await again.get(row["id"])
        checkpoint = await again.last_checkpoint(row["id"])
    finally:
        await again.close()
    assert found is not None and found["spec"] == row["spec"]
    assert found["conversation_id"] == "conv-1"
    assert checkpoint["note"] == "plan written"
    await store.open()


async def test_update_list_counts_and_the_running_rows(store) -> None:
    a = await create(store)
    b = await create(store)
    c = await create(store, person="mia")
    assert await store.running() == []
    updated = await store.update(
        a["id"],
        status="running",
        started_at=NOW,
        follow_ups=[{"title": "x"}],
        stopped_at_limits=None,
        input=5,
    )
    assert updated["status"] == "running" and updated["follow_ups"] == [{"title": "x"}]
    assert updated["started_at"] == NOW and updated["input"] == 5
    assert (await store.update(a["id"]))["id"] == a["id"]
    assert await store.update(9999, status="done") is None
    assert await store.get(9999) is None
    assert [r["id"] for r in await store.recent("alex", 10)] == [b["id"], a["id"]]
    assert [r["id"] for r in await store.recent(None, 2)] == [c["id"], b["id"]]
    assert [r["id"] for r in await store.recent("alex", 10, "running")] == [a["id"]]
    assert await store.counts() == {"running": 1, "draft": 2}
    assert [r["id"] for r in await store.running()] == [a["id"]]
    model = await store.update(b["id"], model="claude-opus-5")
    assert model["model"] == "claude-opus-5"
    assert await store.last_checkpoint(a["id"]) is None
    assert await store.ping() is True
    with pytest.raises(ValueError):
        await store.update(a["id"], status="finished")


async def test_the_schema_applies_twice(store) -> None:
    await create(store)
    await store.close()
    await store.open()
    assert len(await store.recent(None, 10)) == 1


async def test_slices_count_up_and_a_repeat_is_not_stored(store) -> None:
    row = await create(store)
    assert await store.next_slice_n(row["id"]) == 1
    fields = {
        "usage": {"input": 10, "output": 5, "cache_read": 0, "cache_write": 1},
        "limits_before": {"five_hour": {"used_pct": 20.0, "resets_at": None}},
        "started_at": NOW,
        "ended_at": NOW,
        "reason": "end",
    }
    await store.add_slice(row["id"], n=1, **fields)
    await store.add_slice(row["id"], n=1, **{**fields, "reason": "again"})
    await store.add_slice(row["id"], n=2, **{**fields, "limits_before": None})
    assert await store.next_slice_n(row["id"]) == 3
    async with store.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT n, input, reason, limits_before FROM assignments.slice "
            "WHERE assignment_id = %s ORDER BY n",
            (row["id"],),
        )
        rows = await cur.fetchall()
    assert [(r["n"], r["input"], r["reason"]) for r in rows] == [(1, 10, "end"), (2, 10, "end")]
    assert rows[0]["limits_before"]["five_hour"]["used_pct"] == 20.0
    assert rows[1]["limits_before"] is None


async def test_concurrent_calls_store_every_row_with_no_error(store, caplog) -> None:
    rows = [await create(store, person=f"p{i}") for i in range(4)]
    ids = [row["id"] for row in rows]
    calls = []
    for i in range(24):
        assignment_id = ids[i % len(ids)]
        calls.append(store.add_checkpoint(assignment_id, f"note {i}"))
        calls.append(
            store.add_slice(
                assignment_id,
                n=i // len(ids) + 1,
                usage={"input": i, "output": 1, "cache_read": 0, "cache_write": 0},
                limits_before=None,
                started_at=NOW,
                ended_at=NOW,
                reason="end",
            )
        )
        calls.append(store.update(assignment_id, status="running", working_s=i))
        calls.append(store.get(assignment_id))
        calls.append(store.counts())
        calls.append(store.last_checkpoint(assignment_id))
    with caplog.at_level("WARNING"):
        results = await asyncio.gather(*calls, return_exceptions=True)
    assert [r for r in results if isinstance(r, BaseException)] == []
    assert "psycopg" not in caplog.text
    async with store.pool.connection() as conn:
        cur = await conn.execute("SELECT note FROM assignments.checkpoint")
        notes = {r["note"] for r in await cur.fetchall()}
        cur = await conn.execute("SELECT assignment_id, n FROM assignments.slice")
        slices = {(r["assignment_id"], r["n"]) for r in await cur.fetchall()}
    assert notes == {f"note {i}" for i in range(24)}
    assert slices == {(assignment_id, n) for assignment_id in ids for n in range(1, 7)}
    assert await store.counts() == {"running": 4}
    assert [await store.next_slice_n(assignment_id) for assignment_id in ids] == [7] * 4


async def test_a_cancelled_caller_leaves_a_clean_connection(store, caplog) -> None:
    row = await create(store)
    blocker = await psycopg.AsyncConnection.connect(os.environ["DATABASE_URL"])
    try:
        await blocker.execute("BEGIN")
        await blocker.execute(
            "SELECT 1 FROM assignments.assignment WHERE id = %s FOR UPDATE", (row["id"],)
        )
        with caplog.at_level("WARNING"):
            with anyio.move_on_after(0.3) as scope:
                await store.update(row["id"], summary="kept")
            await blocker.rollback()
            await store.close()
    finally:
        await blocker.close()
    assert scope.cancelled_caught
    assert "another command is already in progress" not in caplog.text
    assert "psycopg" not in caplog.text
    await store.open()
    assert (await store.get(row["id"]))["summary"] == "kept"


async def test_the_plan_the_outputs_and_the_report(store) -> None:
    row = await create(store)
    assert row["plan"] is None and row["report"] is None and row["outputs"] is None
    assert await store.read_plan(row["id"]) is None
    await store.write_plan(row["id"], "# Plan\n1. [ ] Clone.")
    await store.write_plan(row["id"], "# Plan\n1. [x] Clone.")
    assert await store.read_plan(row["id"]) == "# Plan\n1. [x] Clone."
    assert await store.read_plan(9999) is None
    assert await store.add_output(row["id"], "issue", "ops#1", "First") == 1
    assert await store.add_output(row["id"], "k" * 99, "r" * 999, "t" * 999) == 2
    assert await store.add_output(9999, "issue", "x", "y") == 0
    await store.write_report(row["id"], "# Audit\n## What was asked")
    found = await store.get(row["id"])
    assert found["plan_at"] is not None and found["report_at"] is not None
    assert found["report"] == "# Audit\n## What was asked"
    first, second = found["outputs"]
    assert (first["kind"], first["ref"], first["title"]) == ("issue", "ops#1", "First")
    assert datetime.fromisoformat(first["at"]).tzinfo is not None
    assert [len(second[f]) for f in ("kind", "ref", "title")] == [40, 500, 200]
    assert found["page_path"] is None


async def test_recent_filters_by_a_set_of_statuses(store) -> None:
    a = await create(store)
    b = await create(store)
    c = await create(store)
    await store.update(a["id"], status="waiting")
    await store.update(b["id"], status="done")
    ids = [r["id"] for r in await store.recent("alex", 10, None, ["running", "waiting"])]
    assert ids == [a["id"]]
    ids = [r["id"] for r in await store.recent("alex", 10, "draft", ["draft", "done"])]
    assert ids == [c["id"]]


async def test_recent_with_shared_holds_the_runs_of_a_shared_workspace(store) -> None:
    own = await create(store, "mia")

    async def run_of(people: list[str]) -> dict:
        return await store.create(
            person_id="alex",
            conversation_id=None,
            spec={"goal": "G", "workspace": "w", "workspace_people": people},
            model="claude-sonnet-5",
        )

    shared = await run_of(["alex", "mia"])
    await run_of(["alex", "jo"])
    ids = [r["id"] for r in await store.recent("mia", 10, shared=True)]
    assert ids == [shared["id"], own["id"]]
    # Without shared, only the rows of the person.
    assert [r["id"] for r in await store.recent("mia", 10)] == [own["id"]]


async def test_the_new_columns_are_added_to_an_older_table(store) -> None:
    row = await create(store)
    async with store.pool.connection() as conn:
        for column in ("plan", "plan_at", "report", "report_at", "outputs"):
            await conn.execute(f"ALTER TABLE assignments.assignment DROP COLUMN {column}")
    await store.close()
    await store.open()
    await store.write_report(row["id"], "# R")
    assert (await store.get(row["id"]))["report"] == "# R"


async def test_saved_assignments_their_runs_and_a_delete(store) -> None:
    first = await store.put_saved("alex", "docs", {"goal": "Clean"})
    again = await store.put_saved("alex", "docs", {"goal": "Clean the docs"})
    other = await store.put_saved("mia", "docs", {"goal": "Mia"})
    assert first["created"] is True and again["created"] is False
    assert again["id"] == first["id"] != other["id"]
    assert again["updated_at"] >= first["updated_at"]
    found = await store.find_saved("alex", "docs")
    assert found["spec"] == {"goal": "Clean the docs"}
    assert (found["runs"], found["last_run"]) == (0, None)
    assert await store.find_saved("alex", "nothing") is None

    run_a = await store.create(
        person_id="alex",
        conversation_id=None,
        spec={"goal": "g"},
        model="m",
        status="running",
        saved_id=first["id"],
    )
    run_b = await store.create(
        person_id="alex", conversation_id=None, spec={"goal": "g"}, model="m", saved_id=first["id"]
    )
    await store.update(run_b["id"], status="done", finished_at=NOW)
    # A run of another person never counts, even with the same saved id.
    await store.create(
        person_id="mia", conversation_id=None, spec={"goal": "g"}, model="m", saved_id=first["id"]
    )
    got = await store.get_saved(first["id"])
    assert got["runs"] == 2
    assert got["last_run"] == {"id": run_b["id"], "status": "done", "finished_at": NOW}
    assert [s["name"] for s in await store.list_saved("alex")] == ["docs"]
    assert await store.saved_names([first["id"], other["id"], 9999]) == {
        first["id"]: "docs",
        other["id"]: "docs",
    }
    assert await store.saved_names([]) == {}

    assert await store.delete_saved("mia", "nothing") is False
    assert await store.delete_saved("alex", "docs") is True
    assert await store.get_saved(first["id"]) is None
    assert (await store.get(run_a["id"]))["saved_id"] is None


async def test_the_checkpoints_newest_first_and_the_runs_of_a_saved_assignment(store) -> None:
    row = await create(store)
    for n in range(3):
        await store.add_checkpoint(row["id"], f"step {n}")
    notes = [c["note"] for c in await store.checkpoints(row["id"], 2)]
    assert notes == ["step 2", "step 1"]
    assert await store.checkpoints(9999, 5) == []
    saved = await store.put_saved("alex", "docs", {"goal": "g"})
    runs = [
        await store.create(
            person_id="alex",
            conversation_id=None,
            spec={"goal": "g"},
            model="m",
            saved_id=saved["id"],
        )
        for _ in range(3)
    ]
    ids = [r["id"] for r in await store.recent("alex", 2, saved_id=saved["id"])]
    assert ids == [runs[2]["id"], runs[1]["id"]]


async def test_comments_on_a_saved_assignment_and_a_run(store) -> None:
    from joshua_assignments.store import Parent

    saved = await store.put_saved("alex", "docs", {"goal": "g"})
    run = await create(store)
    on_saved = Parent("saved", saved["id"])
    on_run = Parent("assignment", run["id"])
    fields = {"target": "definition", "line_no": 2, "line_text": "goal: |-", "body": "Shorter."}
    first = await store.add_comment("alex", on_saved, **fields)
    second = await store.add_comment("alex", on_saved, **{**fields, "line_no": 1})
    third = await store.add_comment("alex", on_run, **fields)
    assert first["saved_id"] == saved["id"] and first["assignment_id"] is None
    assert third["assignment_id"] == run["id"] and third["saved_id"] is None
    assert [c["id"] for c in await store.comments("alex", on_saved)] == [first["id"], second["id"]]
    assert await store.comments("mia", on_saved) == []
    assert await store.get_comment("mia", first["id"]) is None
    assert (await store.get_comment("alex", first["id"]))["body"] == "Shorter."
    assert await store.open_comment_counts("alex", [saved["id"]]) == {saved["id"]: 2}
    assert await store.open_comment_counts("alex", []) == {}

    assert await store.resolve_comment("mia", first["id"], "x") is None
    resolved = await store.resolve_comment("alex", first["id"], "Done.")
    assert resolved["resolution"] == "Done." and resolved["resolved_at"] is not None
    assert await store.resolve_comment("alex", first["id"], "again") is None
    assert [c["id"] for c in await store.comments("alex", on_saved, open_only=True)] == [
        second["id"]
    ]
    assert await store.open_comment_counts("alex", [saved["id"]]) == {saved["id"]: 1}

    assert await store.delete_comment("mia", on_saved, first["id"]) is False
    assert await store.delete_comment("alex", on_run, first["id"]) is False
    assert await store.delete_comment("alex", on_saved, first["id"]) is True
    assert await store.get_comment("alex", first["id"]) is None
    assert [c["id"] for c in await store.comments("alex", on_saved)] == [second["id"]]
    assert await store.open_comment_counts("alex", [saved["id"]]) == {saved["id"]: 1}
    assert await store.delete_comment("mia", on_saved, second["id"]) is False

    assert await store.delete_saved("alex", "docs")
    assert await store.get_comment("alex", second["id"]) is None
    assert await store.open_comment_counts("alex", [saved["id"]]) == {}
    assert [c["id"] for c in await store.comments("alex", on_run)] == [third["id"]]
    assert await store.delete_comment("alex", on_run, third["id"]) is True
    assert await store.comments("alex", on_run) == []


async def test_the_unsent_comments_on_a_plan_or_a_report(store) -> None:
    run = await create(store)
    other = await create(store)
    saved = await store.put_saved("alex", "docs", {"goal": "g"})
    on_run = Parent("assignment", run["id"])
    fields = {"line_no": 1, "line_text": "# Docs", "body": "Keep it."}
    report = await store.add_comment("alex", on_run, target="report", **fields)
    plan = await store.add_comment("alex", on_run, target="plan", **fields)
    await store.add_comment("alex", on_run, target="definition", **fields)
    await store.add_comment("alex", Parent("saved", saved["id"]), target="definition", **fields)
    elsewhere = await store.add_comment(
        "alex", Parent("assignment", other["id"]), target="report", **fields
    )
    resolved = await store.add_comment("alex", on_run, target="report", **fields)
    await store.resolve_comment("alex", resolved["id"], "Done.")
    assert report["sent_at"] is None
    assert [c["id"] for c in await store.unsent_comments(run["id"])] == [report["id"], plan["id"]]
    assert [c["id"] for c in await store.unsent_comments()] == [
        report["id"],
        plan["id"],
        elsewhere["id"],
    ]
    await store.mark_comments_sent([report["id"], plan["id"]])
    await store.mark_comments_sent([])
    assert await store.unsent_comments(run["id"]) == []
    assert (await store.get_comment("alex", report["id"]))["sent_at"] is not None


async def test_joshua_edits_live_is_on_until_a_person_sets_it_off(store) -> None:
    """The checkbox of one person on one run. On is the default, each person
    keeps their own value, and a run that is gone takes its rows with it."""
    run = await create(store)
    other = await create(store, person="mia")
    assert await store.comments_live(run["id"], "alex") is True
    await store.set_comments_live(run["id"], "alex", False)
    await store.set_comments_live(other["id"], "mia", True)
    assert await store.comments_live(run["id"], "alex") is False
    assert await store.comments_live(run["id"], "mia") is True
    assert await store.comments_live(other["id"], "mia") is True
    await store.set_comments_live(run["id"], "alex", True)
    assert await store.comments_live(run["id"], "alex") is True
    async with store.pool.connection() as conn:
        await conn.execute("DELETE FROM assignments.assignment WHERE id = %s", (run["id"],))
        cur = await conn.execute("SELECT assignment_id FROM assignments.comment_live")
        left = [r["assignment_id"] for r in await cur.fetchall()]
    assert left == [other["id"]]


async def test_a_write_moves_the_open_comments_of_the_text_it_writes(store) -> None:
    """A write of the plan, the report or the spec puts each open comment on
    the line that holds its text, in the transaction of the write."""
    run = await create(store)
    parent = Parent("assignment", run["id"])
    await store.write_plan(run["id"], "# Plan\nmilk\neggs\n")
    plan = await store.add_comment(
        "alex", parent, target="plan", line_no=3, line_text="eggs", body="More."
    )
    done = await store.add_comment(
        "alex", parent, target="plan", line_no=2, line_text="milk", body="Less."
    )
    await store.resolve_comment("alex", done["id"], "Done.")
    spec = await store.add_comment(
        "alex", parent, target="definition", line_no=1, line_text="goal: Audit", body="Shorter."
    )
    await store.write_plan(run["id"], "# Plan\na\nb\nmilk\neggs\n")
    assert (await store.get_comment("alex", plan["id"]))["line_no"] == 5
    # A resolved comment does not move, and neither does a comment on another text.
    assert (await store.get_comment("alex", done["id"]))["line_no"] == 2
    assert (await store.get_comment("alex", spec["id"]))["line_no"] == 1

    await store.write_report(run["id"], "# Docs\nIt is clean.\n")
    report = await store.add_comment(
        "alex", parent, target="report", line_no=2, line_text="It is clean.", body="Good."
    )
    await store.write_report(run["id"], "# Docs\n\nIt is clean.\n")
    assert (await store.get_comment("alex", report["id"]))["line_no"] == 3

    await store.update(run["id"], spec={"goal": "Audit", "title": "Docs"})
    assert (await store.get_comment("alex", spec["id"]))["line_no"] == 2


async def test_a_write_of_a_saved_spec_and_an_edit_place_a_comment(store) -> None:
    saved = await store.put_saved("alex", "docs", {"goal": "Audit"})
    parent = Parent("saved", saved["id"])
    made = await store.add_comment(
        "alex", parent, target="definition", line_no=1, line_text="goal: Audit", body="Shorter."
    )
    await store.put_saved("alex", "docs", {"goal": "Audit", "title": "Docs"})
    assert (await store.get_comment("alex", made["id"]))["line_no"] == 2
    edited = await store.edit_comment("alex", parent, made["id"], "Much shorter.", 2)
    assert (edited["line_no"], edited["body"]) == (2, "Much shorter.")
    # With no line, the edit leaves the line of the comment as it is.
    kept = await store.edit_comment("alex", parent, made["id"], "Shorter still.")
    assert kept["line_no"] == 2


async def test_a_comment_needs_exactly_one_parent(store) -> None:
    run = await create(store)
    saved = await store.put_saved("alex", "docs", {"goal": "g"})
    async with store.pool.connection() as conn:
        for saved_id, assignment_id in ((None, None), (saved["id"], run["id"])):
            with pytest.raises(psycopg.errors.CheckViolation):
                await conn.execute(
                    "INSERT INTO assignments.comment (person_id, saved_id, assignment_id, "
                    "target, line_no, line_text, body) VALUES ('alex', %s, %s, 'definition', "
                    "1, 'x', 'y')",
                    (saved_id, assignment_id),
                )


async def test_create_takes_a_status(store) -> None:
    row = await store.create(
        person_id="alex", conversation_id=None, spec={"goal": "x"}, model="m", status="running"
    )
    assert row["status"] == "running"
    with pytest.raises(ValueError):
        await store.create(
            person_id="alex", conversation_id=None, spec={"goal": "x"}, model="m", status="queued"
        )


async def test_a_queued_row_of_an_earlier_release_becomes_a_draft(store) -> None:
    row = await create(store)
    async with store.pool.connection() as conn:
        await conn.execute(
            "UPDATE assignments.assignment SET status = 'queued' WHERE id = %s", (row["id"],)
        )
        await conn.execute(
            "ALTER TABLE assignments.assignment ALTER COLUMN status SET DEFAULT 'queued'"
        )
    await store.close()
    await store.open()
    assert (await store.get(row["id"]))["status"] == "draft"
    # The migration runs at each start and changes nothing more.
    await store.close()
    await store.open()
    assert await store.counts() == {"draft": 1}
    async with store.pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO assignments.assignment (person_id, spec, model) "
            "VALUES ('alex', '{}', 'm') RETURNING status"
        )
        assert (await cur.fetchone())["status"] == "draft"


async def test_only_a_draft_that_never_ran_is_deleted_and_it_comes_back(store) -> None:
    draft = await create(store)
    ran = await create(store)
    done = await create(store)
    await store.update(ran["id"], started_at=NOW)
    await store.update(done["id"], status="done", started_at=NOW)
    await store.add_comment(
        "alex",
        Parent("assignment", draft["id"]),
        target="definition",
        line_no=1,
        line_text="goal: Audit",
        body="Shorter.",
    )
    assert await store.delete_draft(draft["id"]) is True
    # A delete only hides the draft: the row and its comment stay.
    hidden = await store.get(draft["id"])
    assert hidden is not None and hidden["deleted_at"] is not None
    assert len(await store.comments("alex", Parent("assignment", draft["id"]))) == 1
    assert draft["id"] not in [r["id"] for r in await store.recent("alex", 10)]
    assert (await store.counts()).get("draft", 0) == 1  # only the row that ran
    assert await store.delete_draft(draft["id"]) is False
    assert await store.restore_draft(ran["id"]) is None
    back = await store.restore_draft(draft["id"])
    assert back is not None and back["deleted_at"] is None and back["status"] == "draft"
    assert await store.restore_draft(draft["id"]) is None
    assert draft["id"] in [r["id"] for r in await store.recent("alex", 10)]
    assert await store.delete_draft(ran["id"]) is False
    assert await store.delete_draft(done["id"]) is False
    assert await store.get(done["id"]) is not None


async def test_a_draft_is_not_a_run_of_its_saved_assignment(store) -> None:
    saved = await store.put_saved("alex", "docs", {"goal": "Docs"})
    draft = await store.create(
        person_id="alex",
        conversation_id=None,
        spec={"goal": "Docs"},
        model="m",
        saved_id=saved["id"],
    )
    found = await store.get_saved(saved["id"])
    assert found["runs"] == 0 and found["last_run"] is None
    await store.update(draft["id"], status="running")
    found = await store.get_saved(saved["id"])
    assert found["runs"] == 1 and found["last_run"]["id"] == draft["id"]


async def test_the_request_the_grants_and_the_inbox_are_stored(store) -> None:
    row = await create(store)
    assert row["open_request"] is None and row["granted_repos"] is None and row["inbox"] is None
    request = {"kind": "repo", "ref": "gitlab.example.net/infra/screen", "reason": "To read it."}
    files = [{"name": "manual.md", "bytes": 12, "at": NOW.isoformat()}]
    await store.update(
        row["id"],
        open_request=request,
        granted_repos=["gitlab.example.net/infra/screen"],
        inbox=files,
    )
    found = await store.get(row["id"])
    assert found["open_request"] == request
    assert found["granted_repos"] == ["gitlab.example.net/infra/screen"]
    assert found["inbox"] == files
    await store.update(row["id"], open_request=None)
    assert (await store.get(row["id"]))["open_request"] is None
    async with store.pool.connection() as conn:
        for column in ("open_request", "granted_repos", "inbox"):
            await conn.execute(f"ALTER TABLE assignments.assignment DROP COLUMN {column}")
    await store.close()
    await store.open()
    assert (await store.get(row["id"]))["inbox"] is None


async def test_a_git_grant_is_found_by_its_digest_and_a_new_one_replaces_it(store) -> None:
    row = await create(store)
    other = await create(store, "mia")
    await store.put_git_grant(row["id"], "a" * 64)
    await store.put_git_grant(other["id"], "b" * 64)
    assert await store.git_grant_owner("a" * 64) == row["id"]
    assert await store.git_grant_owner("b" * 64) == other["id"]
    # A new session of the same assignment forgets the secret of the old one.
    await store.put_git_grant(row["id"], "c" * 64)
    assert await store.git_grant_owner("a" * 64) is None
    assert await store.git_grant_owner("c" * 64) == row["id"]
    await store.clear_git_grants(row["id"])
    assert await store.git_grant_owner("c" * 64) is None
    assert await store.git_grant_owner("b" * 64) == other["id"]
    # The proxy reads the table without applying the schema.
    reader = PgStore(os.environ["DATABASE_URL"], apply_schema=False)
    await reader.open()
    try:
        assert await reader.git_grant_owner("b" * 64) == other["id"]
    finally:
        await reader.close()


async def test_the_lineage_of_a_run_and_its_reruns(store) -> None:
    root = await create(store)
    second = await store.create(
        person_id="alex",
        conversation_id=None,
        spec={"goal": "Audit"},
        model="m",
        status="running",
        parent_id=root["id"],
    )
    third = await store.create(
        person_id="alex",
        conversation_id=None,
        spec={"goal": "Audit"},
        model="m",
        status="running",
        parent_id=second["id"],
    )
    other = await create(store)
    assert second["parent_id"] == root["id"] and root["parent_id"] is None
    expected = [root["id"], second["id"], third["id"]]
    for one in (root, second, third):
        rows = await store.lineage(one["id"])
        assert [row["id"] for row in rows] == expected
        assert rows[0]["spec"] == root["spec"] and rows[1]["parent_id"] == root["id"]
    assert [row["id"] for row in await store.lineage(other["id"])] == [other["id"]]
    assert await store.lineage(999999) == []


async def test_a_resolution_stores_applied(store) -> None:
    run = await create(store)
    parent = Parent("assignment", run["id"])
    made = await store.add_comment(
        "alex", parent, target="definition", line_no=1, line_text="x", body="Shorter."
    )
    assert made["applied"] is None
    resolved = await store.resolve_comment("alex", made["id"], "Done.", ["task 78"])
    assert resolved["applied"] == ["task 78"]


async def test_a_batch_of_resolutions_is_one_transaction(store) -> None:
    run = await create(store)
    parent = Parent("assignment", run["id"])
    fields = {"target": "definition", "line_no": 1, "line_text": "x"}
    made = [
        await store.add_comment("alex", parent, body=f"Change {n}.", **fields) for n in (1, 2, 3)
    ]
    ids = [comment["id"] for comment in made]
    # An id that is no open comment of the person resolves none of them.
    batch = [(ids[0], "Done.", ["task 78"]), (max(ids) + 1, "Done.", ["task 79"])]
    assert await store.resolve_comments("alex", batch) is None
    assert [(await store.get_comment("alex", cid))["resolved_at"] for cid in ids] == [None] * 3
    assert await store.resolve_comments("mia", [(ids[0], "Done.", ["task 78"])]) is None

    rows, still_open = await store.resolve_comments(
        "alex", [(cid, f"Did {cid}.", ["task 78"]) for cid in ids[:2]]
    )
    assert [row["id"] for row in rows] == ids[:2]
    assert [row["resolution"] for row in rows] == [f"Did {cid}." for cid in ids[:2]]
    assert [row["applied"] for row in rows] == [["task 78"]] * 2
    assert still_open == 1
    assert await store.resolve_comments("alex", [(ids[1], "Again.", ["task 78"])]) is None
