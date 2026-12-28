"""The store of the assignments: schema ``assignments`` in the shared Postgres.

One SQL constant, applied at start with ``CREATE SCHEMA IF NOT EXISTS``,
``CREATE TABLE IF NOT EXISTS``, and ``ADD COLUMN IF NOT EXISTS``. It is
additive only: a release never removes a table or a column. The schema keeps
the tables of this container apart from the tables of core in the same
database.

``Store`` is the protocol the manager and the git proxy use. ``PgStore`` is
the Postgres store. It takes a connection from a pool for each operation, as core does,
so two operations never share a connection. A cancelled caller does not stop
an operation: the operation runs to its end in a task of its own and gives
its connection back clean. Every method is safe to call concurrently.

A write of a text that takes comments (the definition, the plan, or the
report) moves the open comments on it in the same transaction, so a comment
stays on the line that the person picked: see :func:`comment_moves` and
:mod:`joshua_shared.lineanchor`.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Awaitable, Callable, Collection, Coroutine, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Concatenate, Literal, Protocol

from joshua_shared import lineanchor
from joshua_shared.log import get_logger
from psycopg import AsyncConnection, Rollback
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from joshua_assignments import definition as definition_mod

logger = get_logger("joshua_assignments.store")

# How long ``close`` waits for the operations that are still running.
CLOSE_WAIT_S = 10.0

STATUSES = (
    "draft",
    "running",
    "waiting",
    "paused_limits",
    "done",
    "failed",
    "cancelled",
    "budget_exceeded",
    "time_exceeded",
)
# An assignment that waits for an answer. It holds no session and no slot.
PARKED = frozenset({"waiting", "paused_limits"})
# An assignment that ended. Only ``extend_assignment`` starts one of
# ``RESUMABLE`` again; nothing starts the others.
FINISHED = frozenset({"done", "failed", "cancelled", "budget_exceeded", "time_exceeded"})
# An ended assignment that ``extend_assignment`` resumes when it raises a cap.
RESUMABLE = frozenset({"budget_exceeded", "time_exceeded"})
# An ended assignment whose scratch stays for ``assignments.keep_failed_work``.
KEEP_SCRATCH = frozenset({"failed", *RESUMABLE})
# A stored assignment that has not run. Only ``start_assignment`` runs it.
DRAFT = "draft"
# Every status of a run: each one but ``draft``.
RUN_STATUSES = tuple(status for status in STATUSES if status != DRAFT)
# What a person sees: three states. ``state`` maps each status to one.
STATES = ("draft", "in_progress", "completed")
IN_PROGRESS = frozenset({"running", *PARKED})
USAGE_FIELDS = ("input", "output", "cache_read", "cache_write")
JSON_FIELDS = frozenset(
    {"spec", "stopped_at_limits", "follow_ups", "outputs", "open_request", "granted_repos", "inbox"}
)
# The most runs that ``lineage`` gives.
MAX_LINEAGE = 50
# The kinds of a request of a worker: ``request_resource(kind, ref, reason)``,
# each with the word that a person reads.
REQUEST_KINDS = ("repo", "file", "info")
REQUEST_LABELS = {"repo": "repository", "file": "file", "info": "question"}
# The caps of one output. ``add_output`` cuts each field to its cap.
MAX_OUTPUT_KIND = 40
MAX_OUTPUT_REF = 500
MAX_OUTPUT_TITLE = 200
# The targets of a comment, and the caps of one comment.
# ``definition`` is the spec as YAML; ``plan`` and ``report`` are the texts of a run.
COMMENT_TARGETS = ("definition", "plan", "report")
# The targets whose comments on an ended run go to the person's conversation.
EVENT_TARGETS = ("plan", "report")
MAX_COMMENT_BODY = 2000
MAX_COMMENT_RESOLUTION = 300
# The most references in ``applied`` of one resolution, and the longest one.
MAX_APPLIED = 20
MAX_APPLIED_REF = 500
# The columns ``update`` may set.
UPDATABLE = frozenset(
    {
        "spec",
        "model",
        "status",
        "session_id",
        *USAGE_FIELDS,
        "turns",
        "started_at",
        "finished_at",
        "working_s",
        "stopped_at_limits",
        "open_question",
        "open_request",
        "asked_at",
        "answer",
        "summary",
        "follow_ups",
        "error",
        "granted_repos",
        "inbox",
    }
)

SCHEMA_SQL = """
CREATE SCHEMA IF NOT EXISTS assignments;

CREATE TABLE IF NOT EXISTS assignments.assignment (
    id                BIGSERIAL PRIMARY KEY,
    person_id         TEXT NOT NULL,
    conversation_id   TEXT,
    spec              JSONB NOT NULL,
    -- draft, running, waiting, paused_limits, done, failed, cancelled,
    -- budget_exceeded, time_exceeded. The code checks the value, so a new
    -- status needs no change here. ``create`` always gives the status.
    status            TEXT NOT NULL DEFAULT 'draft',
    model             TEXT NOT NULL,
    session_id        TEXT,
    -- No longer written. A row from an earlier release keeps its value.
    page_path         TEXT,
    input             BIGINT NOT NULL DEFAULT 0,
    output            BIGINT NOT NULL DEFAULT 0,
    cache_read        BIGINT NOT NULL DEFAULT 0,
    cache_write       BIGINT NOT NULL DEFAULT 0,
    turns             INT NOT NULL DEFAULT 0,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at        TIMESTAMPTZ,
    finished_at       TIMESTAMPTZ,
    working_s         INT NOT NULL DEFAULT 0,
    stopped_at_limits JSONB,
    open_question     TEXT,
    asked_at          TIMESTAMPTZ,
    answer            TEXT,
    summary           TEXT,
    follow_ups        JSONB,
    error             TEXT
);
-- The plan of the worker (Markdown, replaced whole), the report (Markdown),
-- and the outputs: a list of {"kind", "ref", "title", "at"}.
ALTER TABLE assignments.assignment ADD COLUMN IF NOT EXISTS plan TEXT;
ALTER TABLE assignments.assignment ADD COLUMN IF NOT EXISTS plan_at TIMESTAMPTZ;
ALTER TABLE assignments.assignment ADD COLUMN IF NOT EXISTS report TEXT;
ALTER TABLE assignments.assignment ADD COLUMN IF NOT EXISTS report_at TIMESTAMPTZ;
ALTER TABLE assignments.assignment ADD COLUMN IF NOT EXISTS outputs JSONB;
-- The open request of a worker, {"kind", "ref", "reason"}, beside its text in
-- open_question; the repositories that Joshua granted, a list; and the files
-- that Joshua put in inbox/ of the scratch, a list of {"name", "bytes", "at"}.
ALTER TABLE assignments.assignment ADD COLUMN IF NOT EXISTS open_request JSONB;
ALTER TABLE assignments.assignment ADD COLUMN IF NOT EXISTS granted_repos JSONB;
ALTER TABLE assignments.assignment ADD COLUMN IF NOT EXISTS inbox JSONB;
-- When ``delete_assignment`` removed the draft from view, or NULL. A row
-- with a value is in no list and not in the read API, and
-- ``restore_assignment`` clears it.
ALTER TABLE assignments.assignment ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_assignment_person
    ON assignments.assignment (person_id, id DESC);
-- The run that this run is a re-run of (``start_assignment(rerun=N)``), or
-- NULL. The runs that share a root are the lineage of an assignment.
ALTER TABLE assignments.assignment ADD COLUMN IF NOT EXISTS parent_id BIGINT
    REFERENCES assignments.assignment(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS idx_assignment_parent
    ON assignments.assignment (parent_id) WHERE parent_id IS NOT NULL;

-- A saved assignment: a spec with a name and no run, started by name.
CREATE TABLE IF NOT EXISTS assignments.saved (
    id          BIGSERIAL PRIMARY KEY,
    person_id   TEXT NOT NULL,
    name        TEXT NOT NULL,
    spec        JSONB NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (person_id, name)
);
-- The saved assignment that a run started from, or NULL.
ALTER TABLE assignments.assignment ADD COLUMN IF NOT EXISTS saved_id BIGINT
    REFERENCES assignments.saved(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS idx_assignment_saved
    ON assignments.assignment (saved_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_assignment_status
    ON assignments.assignment (status, id);
-- There is no queue. A row that waited in the queue of an earlier release
-- is a draft: it runs only when it is started.
ALTER TABLE assignments.assignment ALTER COLUMN status SET DEFAULT 'draft';
UPDATE assignments.assignment SET status = 'draft' WHERE status = 'queued';

-- A comment of a person on one line of a definition: of a saved assignment
-- or of a run, never both. ``line_text`` is the line as it was, so a reader
-- can see when the line changed. Joshua resolves a comment with one line.
CREATE TABLE IF NOT EXISTS assignments.comment (
    id            BIGSERIAL PRIMARY KEY,
    person_id     TEXT NOT NULL,
    saved_id      BIGINT REFERENCES assignments.saved(id) ON DELETE CASCADE,
    assignment_id BIGINT REFERENCES assignments.assignment(id) ON DELETE CASCADE,
    target        TEXT NOT NULL,
    line_no       INT NOT NULL,
    line_text     TEXT NOT NULL,
    body          TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at   TIMESTAMPTZ,
    resolution    TEXT,
    CONSTRAINT comment_one_parent CHECK ((saved_id IS NULL) <> (assignment_id IS NULL))
);
-- ``sent_at``: when the manager sent the comment to Joshua as an event. Only a
-- comment on the plan or the report of an ended run is sent.
ALTER TABLE assignments.comment ADD COLUMN IF NOT EXISTS sent_at TIMESTAMPTZ;
-- ``applied``: what the resolution changed, a list of references (a document
-- path, ``task N``, an issue URL, ``assignment N``, or ``saved <name>``).
ALTER TABLE assignments.comment ADD COLUMN IF NOT EXISTS applied JSONB;
-- ``edited_at``: when the author wrote the body of the comment again. NULL
-- until then, so a reader knows that the text changed after it was written.
ALTER TABLE assignments.comment ADD COLUMN IF NOT EXISTS edited_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_comment_saved
    ON assignments.comment (saved_id, id) WHERE saved_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_comment_assignment
    ON assignments.comment (assignment_id, id) WHERE assignment_id IS NOT NULL;

-- "Joshua edits live" of one person on one run: whether the container sends
-- their comments two minutes after each one. On is the default, so a row is
-- here only once the person set the checkbox.
CREATE TABLE IF NOT EXISTS assignments.comment_live (
    assignment_id BIGINT NOT NULL REFERENCES assignments.assignment(id) ON DELETE CASCADE,
    person_id     TEXT NOT NULL,
    live          BOOLEAN NOT NULL,
    PRIMARY KEY (assignment_id, person_id)
);

CREATE TABLE IF NOT EXISTS assignments.checkpoint (
    id            BIGSERIAL PRIMARY KEY,
    assignment_id BIGINT NOT NULL REFERENCES assignments.assignment(id) ON DELETE CASCADE,
    at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    note          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_checkpoint_assignment
    ON assignments.checkpoint (assignment_id, id DESC);

-- The secret of the session of a running assignment, for the git proxy. The
-- runner writes one row when a session starts and removes it when the session
-- stops; the proxy, in its own container, reads it. The column holds the
-- SHA-256 of the secret, in hex, so the secret itself is in the database of
-- neither process. A row of an assignment that is gone goes with it.
CREATE TABLE IF NOT EXISTS assignments.git_grant (
    secret_sha256 TEXT PRIMARY KEY,
    assignment_id BIGINT NOT NULL REFERENCES assignments.assignment(id) ON DELETE CASCADE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_git_grant_assignment
    ON assignments.git_grant (assignment_id);

-- One row for each slice of model turns.
CREATE TABLE IF NOT EXISTS assignments.slice (
    id            BIGSERIAL PRIMARY KEY,
    assignment_id BIGINT NOT NULL REFERENCES assignments.assignment(id) ON DELETE CASCADE,
    n             INT NOT NULL,
    input         BIGINT NOT NULL DEFAULT 0,
    output        BIGINT NOT NULL DEFAULT 0,
    cache_read    BIGINT NOT NULL DEFAULT 0,
    cache_write   BIGINT NOT NULL DEFAULT 0,
    limits_before JSONB,
    started_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at      TIMESTAMPTZ,
    reason        TEXT,
    UNIQUE (assignment_id, n)
);
"""


# A saved assignment with the count of its runs and its newest run. A run
# counts only when it belongs to the person of the saved assignment. A draft
# is not a run.
SAVED_SELECT = """
SELECT s.*, COALESCE(r.runs, 0) AS runs,
       l.id AS last_run_id, l.status AS last_run_status, l.finished_at AS last_run_finished_at
FROM assignments.saved s
LEFT JOIN LATERAL (
    SELECT count(*) AS runs FROM assignments.assignment a
    WHERE a.saved_id = s.id AND a.person_id = s.person_id AND a.status <> 'draft'
) r ON true
LEFT JOIN LATERAL (
    SELECT a.id, a.status, a.finished_at FROM assignments.assignment a
    WHERE a.saved_id = s.id AND a.person_id = s.person_id AND a.status <> 'draft'
    ORDER BY a.id DESC LIMIT 1
) l ON true
WHERE {where}
ORDER BY s.id DESC
"""


def saved_row(row: dict[str, Any]) -> dict[str, Any]:
    """A row of ``SAVED_SELECT`` with ``runs`` an int and ``last_run`` a dict or None."""
    last_id = row.pop("last_run_id", None)
    last_status = row.pop("last_run_status", None)
    last_finished = row.pop("last_run_finished_at", None)
    row["runs"] = int(row.get("runs") or 0)
    row["last_run"] = (
        {"id": int(last_id), "status": last_status, "finished_at": last_finished}
        if last_id is not None
        else None
    )
    return row


@dataclass(frozen=True)
class Parent:
    """What a comment belongs to: a saved assignment or a run, by its id."""

    kind: Literal["saved", "assignment"]
    id: int

    @property
    def column(self) -> str:
        return "saved_id" if self.kind == "saved" else "assignment_id"


class Store(Protocol):
    """What the manager needs from a store. Each row is a dict of its columns."""

    async def open(self) -> None: ...

    async def close(self) -> None: ...

    async def ping(self) -> bool: ...

    async def create(
        self,
        *,
        person_id: str,
        conversation_id: str | None,
        spec: dict[str, Any],
        model: str,
        status: str = DRAFT,
        saved_id: int | None = None,
        parent_id: int | None = None,
    ) -> dict[str, Any]: ...

    async def get(self, assignment_id: int) -> dict[str, Any] | None: ...

    async def lineage(self, assignment_id: int) -> list[dict[str, Any]]: ...

    async def recent(
        self,
        person_id: str | None,
        limit: int,
        status: str | None = None,
        statuses: Collection[str] | None = None,
        saved_id: int | None = None,
        shared: bool = False,
    ) -> list[dict[str, Any]]: ...

    async def update(self, assignment_id: int, **fields: Any) -> dict[str, Any] | None: ...

    async def delete_draft(self, assignment_id: int) -> bool: ...

    async def restore_draft(self, assignment_id: int) -> dict[str, Any] | None: ...

    async def add_checkpoint(self, assignment_id: int, note: str) -> None: ...

    async def last_checkpoint(self, assignment_id: int) -> dict[str, Any] | None: ...

    async def checkpoints(self, assignment_id: int, limit: int) -> list[dict[str, Any]]: ...

    async def write_plan(self, assignment_id: int, markdown: str) -> None: ...

    async def read_plan(self, assignment_id: int) -> str | None: ...

    async def add_output(self, assignment_id: int, kind: str, ref: str, title: str) -> int: ...

    async def write_report(self, assignment_id: int, markdown: str) -> None: ...

    async def put_git_grant(self, assignment_id: int, secret_sha256: str) -> None: ...

    async def clear_git_grants(self, assignment_id: int) -> None: ...

    async def git_grant_owner(self, secret_sha256: str) -> int | None: ...

    async def put_saved(
        self, person_id: str, name: str, spec: dict[str, Any]
    ) -> dict[str, Any]: ...

    async def find_saved(self, person_id: str, name: str) -> dict[str, Any] | None: ...

    async def get_saved(self, saved_id: int) -> dict[str, Any] | None: ...

    async def list_saved(self, person_id: str) -> list[dict[str, Any]]: ...

    async def delete_saved(self, person_id: str, name: str) -> bool: ...

    async def saved_names(self, saved_ids: Collection[int]) -> dict[int, str]: ...

    async def add_comment(
        self,
        person_id: str,
        parent: Parent,
        *,
        target: str,
        line_no: int,
        line_text: str,
        body: str,
    ) -> dict[str, Any]: ...

    async def comments(
        self, person_id: str, parent: Parent, *, open_only: bool = False
    ) -> list[dict[str, Any]]: ...

    async def get_comment(self, person_id: str, comment_id: int) -> dict[str, Any] | None: ...

    async def edit_comment(
        self,
        person_id: str,
        parent: Parent,
        comment_id: int,
        body: str,
        line_no: int | None = None,
    ) -> dict[str, Any] | None: ...

    async def delete_comment(self, person_id: str, parent: Parent, comment_id: int) -> bool: ...

    async def resolve_comment(
        self,
        person_id: str,
        comment_id: int,
        resolution: str,
        applied: list[str] | None = None,
    ) -> dict[str, Any] | None: ...

    async def resolve_comments(
        self, person_id: str, items: Sequence[tuple[int, str, list[str]]]
    ) -> tuple[list[dict[str, Any]], int] | None: ...

    async def open_comment_counts(
        self, person_id: str, saved_ids: Collection[int]
    ) -> dict[int, int]: ...

    async def unsent_comments(self, assignment_id: int | None = None) -> list[dict[str, Any]]: ...

    async def mark_comments_sent(self, comment_ids: Collection[int]) -> None: ...

    async def comments_live(self, assignment_id: int, person_id: str) -> bool: ...

    async def set_comments_live(self, assignment_id: int, person_id: str, live: bool) -> None: ...

    async def counts(self) -> dict[str, int]: ...

    async def running(self) -> list[dict[str, Any]]: ...

    async def next_slice_n(self, assignment_id: int) -> int: ...

    async def add_slice(
        self,
        assignment_id: int,
        *,
        n: int,
        usage: dict[str, int],
        limits_before: dict[str, Any] | None,
        started_at: datetime,
        ended_at: datetime,
        reason: str,
    ) -> None: ...


def state(status: str) -> str:
    """The state that a person sees for ``status``: draft, in_progress, or completed."""
    if status == DRAFT:
        return "draft"
    if status in IN_PROGRESS:
        return "in_progress"
    return "completed"


def statuses_of(state_name: str) -> tuple[str, ...]:
    """The statuses of one state, in the order of ``STATUSES``."""
    return tuple(status for status in STATUSES if state(status) == state_name)


def request_question(kind: str, ref: str, reason: str) -> str:
    """The text of a request in ``open_question``. A question (``info``) is its own text."""
    reason_line = f"\nReason: {reason}" if reason else ""
    if kind == "info":
        return f"{ref}{reason_line}"
    return f"Requests a {REQUEST_LABELS[kind]}: {ref}{reason_line}"


def output_record(kind: str, ref: str, title: str) -> tuple[str, str, str]:
    """``kind``, ``ref``, and ``title``, each stripped and cut to its cap."""
    return (
        kind.strip()[:MAX_OUTPUT_KIND],
        ref.strip()[:MAX_OUTPUT_REF],
        title.strip()[:MAX_OUTPUT_TITLE],
    )


def text_lines(text: str | None) -> list[str]:
    """The lines of a plan or a report, as the viewer counts them."""
    return text.replace("\r\n", "\n").split("\n") if text else []


def comment_moves(
    rows: Iterable[Mapping[str, Any]], old: Sequence[str], new: Sequence[str]
) -> dict[int, int]:
    """The line each comment of ``rows`` goes on after a write, by its id.

    The write changed ``old`` into ``new``. A comment whose line still holds
    its ``line_text`` keeps its line and is not in the answer; so is a
    resolved comment, which never moves. A comment whose text is on no line
    goes where the line diff maps its old line, and it stays stale
    (:mod:`joshua_shared.lineanchor`).
    """
    out: dict[int, int] = {}
    for row in rows:
        if row.get("resolved_at") is not None:
            continue
        line_no = int(row["line_no"])
        at = lineanchor.moved(old, new, line_no, str(row["line_text"]))
        if at != line_no:
            out[int(row["id"])] = at
    return out


def check_fields(fields: dict[str, Any]) -> None:
    """Raise ValueError for a column ``update`` may not set, or a status that is not known."""
    unknown = set(fields) - UPDATABLE
    if unknown:
        raise ValueError(f"cannot update {', '.join(sorted(unknown))}")
    if "status" in fields and fields["status"] not in STATUSES:
        raise ValueError(f"unknown status {fields['status']!r}")


def _settle(task: asyncio.Task[Any]) -> None:
    """Log the error of an operation whose caller was cancelled, so it is not lost."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning({"message": "a store operation failed", "error": type(exc).__name__})


def shielded[**P, R](
    method: Callable[Concatenate[PgStore, P], Coroutine[Any, Any, R]],
) -> Callable[Concatenate[PgStore, P], Awaitable[R]]:
    """Run a store method in its own task, so a cancelled caller does not stop it.

    psycopg cancels a query when its task is cancelled. When the task is
    cancelled again during that cleanup (an anyio cancel scope cancels at
    each await, and the SDK can cancel a tool call two times), the connection
    stays busy. The rollback then fails with "another command is already in
    progress", and the pool discards the connection. The caller still gets
    the cancellation at once.
    """

    @functools.wraps(method)
    async def run(self: PgStore, *args: P.args, **kwargs: P.kwargs) -> R:
        task = asyncio.ensure_future(method(self, *args, **kwargs))
        self._running.add(task)
        task.add_done_callback(self._running.discard)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            task.add_done_callback(_settle)
            raise

    return run


class PgStore:
    """The store in the shared Postgres, through an async connection pool.

    ``apply_schema`` False opens the pool and leaves the schema alone, for a
    second process on the same database: the manager owns the schema, and the
    git proxy only reads a grant.
    """

    def __init__(
        self,
        database_url: str,
        *,
        min_size: int = 1,
        max_size: int = 5,
        apply_schema: bool = True,
    ) -> None:
        self._url = database_url
        self._min_size = min_size
        self._max_size = max_size
        self._apply_schema = apply_schema
        self.pool: AsyncConnectionPool | None = None
        self._running: set[asyncio.Task[Any]] = set()

    async def open(self) -> None:
        """Open the pool and, unless ``apply_schema`` is False, apply the schema."""
        self.pool = AsyncConnectionPool(
            self._url,
            min_size=self._min_size,
            max_size=self._max_size,
            open=False,
            kwargs={"row_factory": dict_row, "autocommit": True},
        )
        await self.pool.open(wait=True, timeout=30)
        if not self._apply_schema:
            return
        async with self.pool.connection() as conn:
            await conn.execute(SCHEMA_SQL)
        logger.info({"message": "assignments schema verified"})

    async def close(self) -> None:
        """Wait for the running operations, then close the pool."""
        if self._running:
            await asyncio.wait(set(self._running), timeout=CLOSE_WAIT_S)
        if self.pool is not None:
            await self.pool.close()
            self.pool = None

    def _pool(self) -> AsyncConnectionPool:
        if self.pool is None:
            raise RuntimeError("the store is not open")
        return self.pool

    @shielded
    async def ping(self) -> bool:
        try:
            async with self._pool().connection() as conn:
                await conn.execute("SELECT 1")
        except Exception:  # any failure means not ready
            return False
        return True

    @shielded
    async def create(
        self,
        *,
        person_id: str,
        conversation_id: str | None,
        spec: dict[str, Any],
        model: str,
        status: str = DRAFT,
        saved_id: int | None = None,
        parent_id: int | None = None,
    ) -> dict[str, Any]:
        check_fields({"status": status})
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                "INSERT INTO assignments.assignment "
                "(person_id, conversation_id, spec, model, status, saved_id, parent_id) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *",
                (person_id, conversation_id, Jsonb(spec), model, status, saved_id, parent_id),
            )
            created = await cur.fetchone()
        assert created is not None
        return dict(created)

    @shielded
    async def get(self, assignment_id: int) -> dict[str, Any] | None:
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                "SELECT * FROM assignments.assignment WHERE id = %s", (assignment_id,)
            )
            row = await cur.fetchone()
        return dict(row) if row else None

    @shielded
    async def lineage(self, assignment_id: int) -> list[dict[str, Any]]:
        """The runs that share a root with ``assignment_id``, the oldest first.

        The root is the first run up the ``parent_id`` chain that has no
        parent. Each row has ``id``, ``person_id``, ``parent_id``, ``spec``,
        ``status``, ``created_at``, ``finished_at``, and ``deleted_at``. At
        most :data:`MAX_LINEAGE` rows; none for an id that does not exist."""
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                "WITH RECURSIVE up AS ("
                " SELECT id, parent_id FROM assignments.assignment WHERE id = %s"
                " UNION ALL SELECT a.id, a.parent_id FROM assignments.assignment a"
                " JOIN up ON a.id = up.parent_id"
                "), down AS ("
                " SELECT a.id FROM assignments.assignment a"
                " WHERE a.id = (SELECT id FROM up WHERE parent_id IS NULL LIMIT 1)"
                " UNION ALL SELECT a.id FROM assignments.assignment a"
                " JOIN down ON a.parent_id = down.id"
                ") SELECT a.id, a.person_id, a.parent_id, a.spec, a.status, a.created_at,"
                " a.finished_at, a.deleted_at FROM assignments.assignment a"
                " WHERE a.id IN (SELECT id FROM down) ORDER BY a.id LIMIT %s",
                (assignment_id, MAX_LINEAGE),
            )
            rows = await cur.fetchall()
        return [dict(row) for row in rows]

    @shielded
    async def recent(
        self,
        person_id: str | None,
        limit: int,
        status: str | None = None,
        statuses: Collection[str] | None = None,
        saved_id: int | None = None,
        shared: bool = False,
    ) -> list[dict[str, Any]]:
        """The newest rows that are not deleted. ``status``, ``statuses``, and
        ``saved_id`` filter, and all apply. With ``shared``, the rows of
        ``person_id`` also hold the runs of a shared workspace that names
        that person in ``workspace_people``."""
        clauses: list[str] = ["deleted_at IS NULL"]
        params: list[Any] = []
        if person_id is not None and shared:
            clauses.append("(person_id = %s OR spec->'workspace_people' ? %s)")
            params.extend([person_id, person_id])
        elif person_id is not None:
            clauses.append("person_id = %s")
            params.append(person_id)
        if status is not None:
            clauses.append("status = %s")
            params.append(status)
        if statuses is not None:
            clauses.append("status = ANY(%s)")
            params.append(list(statuses))
        if saved_id is not None:
            clauses.append("saved_id = %s")
            params.append(saved_id)
        where = f"WHERE {' AND '.join(clauses)} "
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                f"SELECT * FROM assignments.assignment {where}ORDER BY id DESC LIMIT %s",
                (*params, limit),
            )
            rows = await cur.fetchall()
        return [dict(row) for row in rows]

    @shielded
    async def update(self, assignment_id: int, **fields: Any) -> dict[str, Any] | None:
        """Set the columns of ``fields`` on one assignment and give the row.

        A new ``spec`` is a write of the definition, so the open comments on
        the definition move with their lines in the same transaction."""
        check_fields(fields)
        if not fields:
            return await self.get(assignment_id)
        names = sorted(fields)
        sets = ", ".join(f"{name} = %s" for name in names)
        values = [
            Jsonb(fields[n]) if n in JSON_FIELDS and fields[n] is not None else fields[n]
            for n in names
        ]
        async with self._pool().connection() as conn, conn.transaction():
            old = await self._text_before(conn, assignment_id, "spec") if "spec" in fields else None
            cur = await conn.execute(
                f"UPDATE assignments.assignment SET {sets} WHERE id = %s RETURNING *",
                (*values, assignment_id),
            )
            row = await cur.fetchone()
            if row is not None and "spec" in fields:
                await self._move_comments(
                    conn,
                    Parent("assignment", assignment_id),
                    "definition",
                    definition_mod.lines(old),
                    definition_mod.lines(row.get("spec")),
                )
        return dict(row) if row else None

    @shielded
    async def delete_draft(self, assignment_id: int) -> bool:
        """Remove one draft that never ran from view: set ``deleted_at``. False
        when there is no such draft.

        The row and its comments stay, so ``restore_draft`` can bring it back.
        A row that ran is never deleted."""
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                "UPDATE assignments.assignment SET deleted_at = now() WHERE id = %s "
                "AND status = 'draft' AND started_at IS NULL AND deleted_at IS NULL "
                "RETURNING id",
                (assignment_id,),
            )
            row = await cur.fetchone()
        return row is not None

    @shielded
    async def restore_draft(self, assignment_id: int) -> dict[str, Any] | None:
        """Bring back one deleted draft: clear ``deleted_at``. None when there is none."""
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                "UPDATE assignments.assignment SET deleted_at = NULL WHERE id = %s "
                "AND status = 'draft' AND deleted_at IS NOT NULL RETURNING *",
                (assignment_id,),
            )
            row = await cur.fetchone()
        return dict(row) if row else None

    @shielded
    async def add_checkpoint(self, assignment_id: int, note: str) -> None:
        async with self._pool().connection() as conn:
            await conn.execute(
                "INSERT INTO assignments.checkpoint (assignment_id, note) VALUES (%s, %s)",
                (assignment_id, note),
            )

    @shielded
    async def last_checkpoint(self, assignment_id: int) -> dict[str, Any] | None:
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                "SELECT at, note FROM assignments.checkpoint WHERE assignment_id = %s "
                "ORDER BY id DESC LIMIT 1",
                (assignment_id,),
            )
            row = await cur.fetchone()
        return dict(row) if row else None

    @shielded
    async def checkpoints(self, assignment_id: int, limit: int) -> list[dict[str, Any]]:
        """The newest ``limit`` checkpoints of an assignment, the newest first."""
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                "SELECT at, note FROM assignments.checkpoint WHERE assignment_id = %s "
                "ORDER BY id DESC LIMIT %s",
                (assignment_id, limit),
            )
            rows = await cur.fetchall()
        return [dict(row) for row in rows]

    async def _text_before(
        self, conn: AsyncConnection[Any], assignment_id: int, column: str
    ) -> Any:
        """The value of one column of an assignment, locked for the write that
        follows. ``column`` is ``spec``, ``plan``, or ``report``."""
        cur = await conn.execute(
            f"SELECT {column} FROM assignments.assignment WHERE id = %s FOR UPDATE",
            (assignment_id,),
        )
        row = await cur.fetchone()
        return row[column] if row else None

    async def _move_comments(
        self,
        conn: AsyncConnection[Any],
        parent: Parent,
        target: str,
        old: Sequence[str],
        new: Sequence[str],
    ) -> None:
        """Move the open comments on ``target`` of ``parent`` onto the lines
        that hold their text, in the transaction of the write.

        ``old`` and ``new`` are the lines of the text before and after the
        write. A resolved comment never moves."""
        cur = await conn.execute(
            f"SELECT id, line_no, line_text, resolved_at FROM assignments.comment "
            f"WHERE {parent.column} = %s AND target = %s AND resolved_at IS NULL FOR UPDATE",
            (parent.id, target),
        )
        rows = await cur.fetchall()
        for comment_id, line_no in comment_moves(rows, old, new).items():
            await conn.execute(
                "UPDATE assignments.comment SET line_no = %s WHERE id = %s",
                (line_no, comment_id),
            )

    @shielded
    async def write_plan(self, assignment_id: int, markdown: str) -> None:
        """Replace the plan of the assignment. The open comments on the plan
        move with their lines."""
        async with self._pool().connection() as conn, conn.transaction():
            old = await self._text_before(conn, assignment_id, "plan")
            await conn.execute(
                "UPDATE assignments.assignment SET plan = %s, plan_at = now() WHERE id = %s",
                (markdown, assignment_id),
            )
            await self._move_comments(
                conn,
                Parent("assignment", assignment_id),
                "plan",
                text_lines(old),
                text_lines(markdown),
            )

    @shielded
    async def read_plan(self, assignment_id: int) -> str | None:
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                "SELECT plan FROM assignments.assignment WHERE id = %s", (assignment_id,)
            )
            row = await cur.fetchone()
        return row["plan"] if row else None

    @shielded
    async def add_output(self, assignment_id: int, kind: str, ref: str, title: str) -> int:
        """Append one output to the list. Returns the number of outputs, 0 for no row."""
        kind, ref, title = output_record(kind, ref, title)
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                "UPDATE assignments.assignment SET outputs = COALESCE(outputs, '[]'::jsonb) || "
                "jsonb_build_array(jsonb_build_object("
                "'kind', %s::text, 'ref', %s::text, 'title', %s::text, 'at', now())) "
                "WHERE id = %s RETURNING jsonb_array_length(outputs) AS n",
                (kind, ref, title, assignment_id),
            )
            row = await cur.fetchone()
        return int(row["n"]) if row else 0

    @shielded
    async def write_report(self, assignment_id: int, markdown: str) -> None:
        """Replace the report of the assignment. The open comments on the
        report move with their lines."""
        async with self._pool().connection() as conn, conn.transaction():
            old = await self._text_before(conn, assignment_id, "report")
            await conn.execute(
                "UPDATE assignments.assignment SET report = %s, report_at = now() WHERE id = %s",
                (markdown, assignment_id),
            )
            await self._move_comments(
                conn,
                Parent("assignment", assignment_id),
                "report",
                text_lines(old),
                text_lines(markdown),
            )

    @shielded
    async def put_git_grant(self, assignment_id: int, secret_sha256: str) -> None:
        """Store the secret of the session of an assignment. It replaces an older one.

        ``secret_sha256`` is the SHA-256 of the secret, in hex; the secret
        itself is never stored (see ``git_proxy``).
        """
        async with self._pool().connection() as conn:
            async with conn.transaction():
                await conn.execute(
                    "DELETE FROM assignments.git_grant WHERE assignment_id = %s", (assignment_id,)
                )
                await conn.execute(
                    "INSERT INTO assignments.git_grant (secret_sha256, assignment_id) "
                    "VALUES (%s, %s)",
                    (secret_sha256, assignment_id),
                )

    @shielded
    async def clear_git_grants(self, assignment_id: int) -> None:
        """Remove every secret of an assignment. The session can then clone nothing."""
        async with self._pool().connection() as conn:
            await conn.execute(
                "DELETE FROM assignments.git_grant WHERE assignment_id = %s", (assignment_id,)
            )

    @shielded
    async def git_grant_owner(self, secret_sha256: str) -> int | None:
        """The assignment of a stored secret, or None."""
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                "SELECT assignment_id FROM assignments.git_grant WHERE secret_sha256 = %s",
                (secret_sha256,),
            )
            row = await cur.fetchone()
        return int(row["assignment_id"]) if row else None

    @shielded
    async def put_saved(self, person_id: str, name: str, spec: dict[str, Any]) -> dict[str, Any]:
        """Create the saved assignment ``name`` of the person, or replace its spec.

        The row has ``created``: True for a new saved assignment, False for a
        replaced one. A replaced spec is a write of the definition, so the
        open comments on it move with their lines.
        """
        async with self._pool().connection() as conn, conn.transaction():
            cur = await conn.execute(
                "SELECT spec FROM assignments.saved WHERE person_id = %s AND name = %s FOR UPDATE",
                (person_id, name),
            )
            before = await cur.fetchone()
            cur = await conn.execute(
                "INSERT INTO assignments.saved (person_id, name, spec) VALUES (%s, %s, %s) "
                "ON CONFLICT (person_id, name) DO UPDATE "
                "SET spec = EXCLUDED.spec, updated_at = now() "
                "RETURNING *, (xmax = 0) AS created",
                (person_id, name, Jsonb(spec)),
            )
            row = await cur.fetchone()
            assert row is not None
            if before is not None:
                await self._move_comments(
                    conn,
                    Parent("saved", int(row["id"])),
                    "definition",
                    definition_mod.lines(before["spec"]),
                    definition_mod.lines(row.get("spec")),
                )
        return dict(row)

    @shielded
    async def find_saved(self, person_id: str, name: str) -> dict[str, Any] | None:
        """The saved assignment ``name`` of the person, with its runs, or None."""
        return await self._one_saved("s.person_id = %s AND s.name = %s", (person_id, name))

    @shielded
    async def get_saved(self, saved_id: int) -> dict[str, Any] | None:
        """One saved assignment, with its runs, or None."""
        return await self._one_saved("s.id = %s", (saved_id,))

    async def _one_saved(self, where: str, params: tuple[Any, ...]) -> dict[str, Any] | None:
        rows = await self._saved_rows(where, params)
        return rows[0] if rows else None

    async def _saved_rows(self, where: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        async with self._pool().connection() as conn:
            cur = await conn.execute(SAVED_SELECT.format(where=where), params)
            rows = await cur.fetchall()
        return [saved_row(dict(row)) for row in rows]

    @shielded
    async def list_saved(self, person_id: str) -> list[dict[str, Any]]:
        """The saved assignments of the person, the newest first, each with its runs."""
        return await self._saved_rows("s.person_id = %s", (person_id,))

    @shielded
    async def delete_saved(self, person_id: str, name: str) -> bool:
        """Delete one saved assignment. Its runs stay, with no saved assignment."""
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                "DELETE FROM assignments.saved WHERE person_id = %s AND name = %s RETURNING id",
                (person_id, name),
            )
            row = await cur.fetchone()
        return row is not None

    @shielded
    async def saved_names(self, saved_ids: Collection[int]) -> dict[int, str]:
        """The name of each saved assignment in ``saved_ids`` that exists."""
        if not saved_ids:
            return {}
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                "SELECT id, name FROM assignments.saved WHERE id = ANY(%s)",
                (list(saved_ids),),
            )
            rows = await cur.fetchall()
        return {int(row["id"]): row["name"] for row in rows}

    @shielded
    async def add_comment(
        self,
        person_id: str,
        parent: Parent,
        *,
        target: str,
        line_no: int,
        line_text: str,
        body: str,
    ) -> dict[str, Any]:
        """Store one comment of the person on a line of the definition of ``parent``."""
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                f"INSERT INTO assignments.comment (person_id, {parent.column}, target, "
                "line_no, line_text, body) VALUES (%s, %s, %s, %s, %s, %s) RETURNING *",
                (person_id, parent.id, target, line_no, line_text, body),
            )
            row = await cur.fetchone()
        assert row is not None
        return dict(row)

    @shielded
    async def comments(
        self, person_id: str, parent: Parent, *, open_only: bool = False
    ) -> list[dict[str, Any]]:
        """The comments of the person on ``parent``, the oldest first."""
        where = " AND resolved_at IS NULL" if open_only else ""
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                f"SELECT * FROM assignments.comment WHERE person_id = %s "
                f"AND {parent.column} = %s{where} ORDER BY id",
                (person_id, parent.id),
            )
            rows = await cur.fetchall()
        return [dict(row) for row in rows]

    @shielded
    async def get_comment(self, person_id: str, comment_id: int) -> dict[str, Any] | None:
        """One comment of the person, or None. A comment of another person is None."""
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                "SELECT * FROM assignments.comment WHERE id = %s AND person_id = %s",
                (comment_id, person_id),
            )
            row = await cur.fetchone()
        return dict(row) if row else None

    @shielded
    async def edit_comment(
        self,
        person_id: str,
        parent: Parent,
        comment_id: int,
        body: str,
        line_no: int | None = None,
    ) -> dict[str, Any] | None:
        """Write ``body`` into one open comment of the person on ``parent``.

        The comment keeps its id, its target, and its ``line_text``, and gets
        ``edited_at``. It keeps its line as well, unless ``line_no`` says
        where the text of its line is now. None when there is no such open
        comment."""
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                f"UPDATE assignments.comment SET body = %s, edited_at = now(), "
                f"line_no = COALESCE(%s::int, line_no) "
                f"WHERE id = %s AND person_id = %s AND {parent.column} = %s "
                "AND resolved_at IS NULL RETURNING *",
                (body, line_no, comment_id, person_id, parent.id),
            )
            row = await cur.fetchone()
        return dict(row) if row else None

    @shielded
    async def delete_comment(self, person_id: str, parent: Parent, comment_id: int) -> bool:
        """Delete one comment of the person on ``parent``. A resolved comment
        goes with its resolution. False when there is no such comment."""
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                f"DELETE FROM assignments.comment WHERE id = %s AND person_id = %s "
                f"AND {parent.column} = %s RETURNING id",
                (comment_id, person_id, parent.id),
            )
            row = await cur.fetchone()
        return row is not None

    @shielded
    async def resolve_comment(
        self,
        person_id: str,
        comment_id: int,
        resolution: str,
        applied: list[str] | None = None,
    ) -> dict[str, Any] | None:
        """Mark one open comment of the person resolved, with what the
        resolution changed (``applied``). None when there is none."""
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                "UPDATE assignments.comment SET resolved_at = now(), resolution = %s, "
                "applied = %s WHERE id = %s AND person_id = %s AND resolved_at IS NULL "
                "RETURNING *",
                (
                    resolution,
                    Jsonb(applied) if applied is not None else None,
                    comment_id,
                    person_id,
                ),
            )
            row = await cur.fetchone()
        return dict(row) if row else None

    @shielded
    async def resolve_comments(
        self, person_id: str, items: Sequence[tuple[int, str, list[str]]]
    ) -> tuple[list[dict[str, Any]], int] | None:
        """Mark every open comment of ``items`` resolved in one transaction.

        Each item is the id of a comment, its resolution, and what the
        resolution changed (``applied``). The answer is the resolved rows and
        the number of comments of the person that are still open. None when
        one of them is not an open comment of the person: then the
        transaction rolls back and nothing is resolved.
        """
        rows: list[dict[str, Any]] = []
        # The pool is in autocommit, so the block of the transaction is what
        # makes the updates one unit. ``left`` stays None when it rolled back.
        left: dict[str, Any] | None = None
        async with self._pool().connection() as conn, conn.transaction() as tx:
            for comment_id, resolution, applied in items:
                cur = await conn.execute(
                    "UPDATE assignments.comment SET resolved_at = now(), resolution = %s, "
                    "applied = %s WHERE id = %s AND person_id = %s AND resolved_at IS NULL "
                    "RETURNING *",
                    (resolution, Jsonb(applied), comment_id, person_id),
                )
                row = await cur.fetchone()
                if row is None:
                    raise Rollback(tx)
                rows.append(dict(row))
            cur = await conn.execute(
                "SELECT count(*) AS n FROM assignments.comment "
                "WHERE person_id = %s AND resolved_at IS NULL",
                (person_id,),
            )
            left = await cur.fetchone()
        if left is None:
            return None
        return rows, int(left["n"])

    @shielded
    async def open_comment_counts(
        self, person_id: str, saved_ids: Collection[int]
    ) -> dict[int, int]:
        """The number of open comments of the person on each saved assignment that has one."""
        if not saved_ids:
            return {}
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                "SELECT saved_id, count(*) AS n FROM assignments.comment "
                "WHERE person_id = %s AND saved_id = ANY(%s) AND resolved_at IS NULL "
                "GROUP BY saved_id",
                (person_id, list(saved_ids)),
            )
            rows = await cur.fetchall()
        return {int(row["saved_id"]): int(row["n"]) for row in rows}

    @shielded
    async def unsent_comments(self, assignment_id: int | None = None) -> list[dict[str, Any]]:
        """The open comments on a plan or a report that no event holds yet, the
        oldest first: of the run ``assignment_id``, or of every run for None."""
        where = "" if assignment_id is None else " AND assignment_id = %s"
        params: tuple[Any, ...] = (list(EVENT_TARGETS),)
        if assignment_id is not None:
            params += (assignment_id,)
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                "SELECT * FROM assignments.comment WHERE assignment_id IS NOT NULL "
                "AND target = ANY(%s) AND sent_at IS NULL AND resolved_at IS NULL"
                f"{where} ORDER BY id",
                params,
            )
            rows = await cur.fetchall()
        return [dict(row) for row in rows]

    @shielded
    async def mark_comments_sent(self, comment_ids: Collection[int]) -> None:
        """Set ``sent_at`` of each comment of ``comment_ids``."""
        if not comment_ids:
            return
        async with self._pool().connection() as conn:
            await conn.execute(
                "UPDATE assignments.comment SET sent_at = now() WHERE id = ANY(%s)",
                (list(comment_ids),),
            )

    @shielded
    async def comments_live(self, assignment_id: int, person_id: str) -> bool:
        """True while Joshua edits live for ``person_id`` on this run.

        On is the default, so a run that the person never set is live."""
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                "SELECT live FROM assignments.comment_live "
                "WHERE assignment_id = %s AND person_id = %s",
                (assignment_id, person_id),
            )
            row = await cur.fetchone()
        return True if row is None else bool(row["live"])

    @shielded
    async def set_comments_live(self, assignment_id: int, person_id: str, live: bool) -> None:
        """Keep the setting of ``person_id`` on this run, in its one row."""
        async with self._pool().connection() as conn:
            await conn.execute(
                "INSERT INTO assignments.comment_live (assignment_id, person_id, live) "
                "VALUES (%s, %s, %s) ON CONFLICT (assignment_id, person_id) "
                "DO UPDATE SET live = EXCLUDED.live",
                (assignment_id, person_id, live),
            )

    @shielded
    async def counts(self) -> dict[str, int]:
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                "SELECT status, count(*) AS n FROM assignments.assignment "
                "WHERE deleted_at IS NULL GROUP BY status"
            )
            rows = await cur.fetchall()
        return {row["status"]: int(row["n"]) for row in rows}

    @shielded
    async def running(self) -> list[dict[str, Any]]:
        """The ``running`` assignments, the oldest first."""
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                "SELECT * FROM assignments.assignment WHERE status = 'running' ORDER BY id"
            )
            rows = await cur.fetchall()
        return [dict(row) for row in rows]

    @shielded
    async def next_slice_n(self, assignment_id: int) -> int:
        """The number of the next slice of an assignment: 1 for the first."""
        async with self._pool().connection() as conn:
            cur = await conn.execute(
                "SELECT COALESCE(MAX(n), 0) + 1 AS n FROM assignments.slice "
                "WHERE assignment_id = %s",
                (assignment_id,),
            )
            row = await cur.fetchone()
        return int(row["n"]) if row else 1

    @shielded
    async def add_slice(
        self,
        assignment_id: int,
        *,
        n: int,
        usage: dict[str, int],
        limits_before: dict[str, Any] | None,
        started_at: datetime,
        ended_at: datetime,
        reason: str,
    ) -> None:
        """Store one slice. A slice with the same number is not stored again."""
        async with self._pool().connection() as conn:
            await conn.execute(
                "INSERT INTO assignments.slice (assignment_id, n, input, output, cache_read, "
                "cache_write, limits_before, started_at, ended_at, reason) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (assignment_id, n) DO NOTHING",
                (
                    assignment_id,
                    n,
                    *(int(usage.get(name, 0)) for name in USAGE_FIELDS),
                    Jsonb(limits_before) if limits_before is not None else None,
                    started_at,
                    ended_at,
                    reason,
                ),
            )
