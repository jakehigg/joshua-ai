"""The read API of the manager: plain JSON routes beside ``/mcp``, for the viewer.

``GET /v1/assignments``, ``GET /v1/assignments/{id}``, ``GET /v1/saved``, and
``GET /v1/saved/{id}`` read the store. The comment routes
(``/v1/assignments/{id}/comments`` and ``/v1/saved/{id}/comments``) read the
comments, add one, edit one, and delete one: the only writes here. A comment
of a run has a ``target``: its definition, its plan, or its report. A saved
assignment has a definition only. A new comment on the plan or the report of
a run that ended goes to the person's conversation as an event
(:meth:`Manager.comment_added`), two minutes after it was written.
``POST /v1/assignments/{id}/comments/live`` is the checkbox "Joshua edits
live" of the person on that run: with it false the timer sends nothing, and
``POST /v1/assignments/{id}/comments/send`` sends the comments that no event
holds as one event, at once. A
comment is written as the person that ``person`` names, on a row of that
person only, and only its author changes it: an edit while it is open
(``PATCH .../comments/{comment_id}``, which keeps the text of the line and
sets ``edited_at``), and a delete while it is open or after Joshua resolved
it, which takes the resolution with it. A new comment and an edited one go on
the line that holds the text of the line the person picked; when no line
holds it, the answer is 409 and nothing is stored. A caller sends its own fleet token,
``Authorization: Bearer <token>``. The bearer must be the
``JOSHUA_TOKEN_<NAME>`` of an identity in ``assignments.read_callers``
(default ``viewer``): the middleware of ``server`` checks it, and a missing
or wrong bearer gets 401. A fleet token is never a bearer of ``/mcp``, and a
bearer of ``/mcp`` is never one here.

The caller names the person in the ``person`` query value, as the gateway
names the person to core. A missing or bad ``person`` is 400. A row of
another person is 404, the same as a row that does not exist, and so is a
deleted draft, with its comments. A list holds only the rows of that person
that are not deleted. No answer holds a token or a bearer.

A re-run names its parent: ``parent_id`` in each item, and ``rerun_of``
(``{"id", "title"}``) and ``lineage`` (each run that shares the root with it,
the oldest first) in a detail.

Each item names the ``workspace`` that started it, or None: the viewer reads
it to say which workspace is working or waiting (``docs/workspaces.md``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from joshua_shared.fleet_auth import identify_bearer
from joshua_shared.log import get_logger
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from joshua_assignments import definition as definition_mod
from joshua_assignments import inbox
from joshua_assignments.comments import (
    LINE_GONE,
    MAX_OPEN_COMMENTS,
    CommentRefused,
    LineGone,
    comment_body,
    comment_view,
    is_open,
    nearest_line,
    new_comment,
    texts,
)
from joshua_assignments.digest import lede, next_step
from joshua_assignments.manager import Manager, may_read, saved_ref
from joshua_assignments.notify import workspace_of
from joshua_assignments.settings import Settings
from joshua_assignments.spec import assignment_title
from joshua_assignments.store import (
    RUN_STATUSES,
    STATES,
    USAGE_FIELDS,
    Parent,
    state,
    statuses_of,
)

logger = get_logger("joshua_assignments.read_api")

READ_PREFIX = "/v1/"
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_CHECKPOINTS = 200
MAX_RUNS = 50
_PERSON_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}\Z")


def read_caller(settings: Settings, callers: list[str], authorization: str | None) -> str | None:
    """The identity in ``callers`` whose fleet token ``authorization`` holds, or None."""
    return identify_bearer(authorization, settings.read_tokens_of(callers))


def _iso(value: Any) -> Any:
    return value.isoformat() if hasattr(value, "isoformat") else value


def item(row: dict[str, Any], names: Mapping[int, str]) -> dict[str, Any]:
    """The short view of one assignment."""
    spec = row.get("spec") or {}
    usage = {name: int(row.get(name) or 0) for name in USAGE_FIELDS}
    return {
        "id": int(row["id"]),
        "title": assignment_title(spec),
        "status": row["status"],
        "state": state(row["status"]),
        "model": str(spec.get("model") or row.get("model") or ""),
        "created_at": _iso(row.get("created_at")),
        "started_at": _iso(row.get("started_at")),
        "finished_at": _iso(row.get("finished_at")),
        "working_s": int(row.get("working_s") or 0),
        "turns": int(row.get("turns") or 0),
        "usage": {**usage, "total": sum(usage.values())},
        "outputs_count": len(row.get("outputs") or []),
        "lede": lede(row.get("report")),
        "next_step": next_step(row.get("plan")),
        "open_question": row.get("open_question"),
        "open_request": row.get("open_request"),
        "asked_at": _iso(row.get("asked_at")),
        "stopped_at_limits": row.get("stopped_at_limits"),
        "saved": saved_ref(row, names),
        "parent_id": row.get("parent_id"),
        # The workspace that started it, so the viewer can say which workspace
        # is working or waiting. None for a run outside a workspace.
        "workspace": workspace_of(row),
    }


def lineage_item(row: Mapping[str, Any]) -> dict[str, Any]:
    """One run of a lineage."""
    return {
        "id": int(row["id"]),
        "title": assignment_title(row.get("spec")),
        "status": row["status"],
        "state": state(row["status"]),
        "parent_id": row.get("parent_id"),
        "created_at": _iso(row.get("created_at")),
        "finished_at": _iso(row.get("finished_at")),
    }


def comments_part(parent: Mapping[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    """``definition``, ``comments``, and ``open_comments`` of a detail.

    ``definition`` is the spec as the text that the line numbers of a
    definition comment count. The comments of every target are in
    ``comments``, and ``open_comments`` counts them all."""
    lines = texts(parent)
    return {
        "definition": definition_mod.render(parent.get("spec") or {}),
        "comments": [comment_view(row, lines) for row in rows],
        "open_comments": sum(1 for row in rows if is_open(row)),
    }


def detail(
    row: dict[str, Any],
    names: Mapping[int, str],
    checkpoints: list[dict[str, Any]],
    comments: list[dict[str, Any]] | None = None,
    lineage: list[dict[str, Any]] | None = None,
    live: bool = True,
) -> dict[str, Any]:
    """The whole view of one assignment. ``checkpoints`` are the newest first,
    ``comments`` the oldest first. ``lineage`` holds the runs that share the
    root with ``row``, the oldest first, as :func:`lineage_item` gives them.
    ``live`` is the checkbox "Joshua edits live" of the person who reads."""
    runs = lineage or []
    parent = next((run for run in runs if run["id"] == row.get("parent_id")), None)
    return {
        **item(row, names),
        "rerun_of": {"id": parent["id"], "title": parent["title"]} if parent else None,
        "lineage": runs,
        "live": live,
        **comments_part(row, comments or []),
        "spec": row.get("spec") or {},
        "plan": row.get("plan"),
        "plan_at": _iso(row.get("plan_at")),
        "report": row.get("report"),
        "report_at": _iso(row.get("report_at")),
        "outputs": row.get("outputs") or [],
        "checkpoints": [{"at": _iso(c.get("at")), "note": c.get("note")} for c in checkpoints],
        "summary": row.get("summary"),
        "follow_ups": row.get("follow_ups"),
        "answer": row.get("answer"),
        "error": row.get("error"),
        "granted_repos": row.get("granted_repos") or [],
        "inbox": inbox.records(row.get("inbox")),
    }


def saved_item(row: dict[str, Any], open_comments: int = 0) -> dict[str, Any]:
    """The view of one saved assignment, with the count of its runs and its newest run."""
    last = row.get("last_run")
    return {
        "open_comments": int(open_comments),
        "id": int(row["id"]),
        "name": row["name"],
        "title": assignment_title(row.get("spec")),
        "spec": row.get("spec") or {},
        "created_at": _iso(row.get("created_at")),
        "updated_at": _iso(row.get("updated_at")),
        "runs": int(row.get("runs") or 0),
        "last_run": (
            {
                "id": int(last["id"]),
                "status": last["status"],
                "finished_at": _iso(last.get("finished_at")),
            }
            if last
            else None
        ),
    }


def _error(status: int, text: str) -> JSONResponse:
    return JSONResponse({"error": text}, status_code=status)


def _person(request: Request) -> str | None:
    person = request.query_params.get("person", "")
    return person if _PERSON_RE.match(person) else None


def _not_found() -> JSONResponse:
    return _error(404, "not found")


def _visible(row: dict[str, Any] | None, person: str) -> bool:
    """True for a row that ``person`` may read (``may_read``: the owner, or a
    person of the shared workspace that started it) and that is not a deleted
    draft."""
    return row is not None and may_read(row, person) and row.get("deleted_at") is None


def _owned(row: dict[str, Any] | None, person: str) -> bool:
    """True for a row of ``person`` that is not a deleted draft: only the
    owner writes a comment on an assignment or deletes one."""
    return _visible(row, person) and row is not None and row["person_id"] == person


class ReadApi:
    """The four routes, over the store of ``manager``."""

    def __init__(self, manager: Manager) -> None:
        self.manager = manager

    async def _names(self, rows: list[dict[str, Any]]) -> dict[int, str]:
        ids = {int(row["saved_id"]) for row in rows if row.get("saved_id") is not None}
        return await self.manager.store.saved_names(ids)

    async def assignments(self, request: Request) -> Response:
        person = _person(request)
        if person is None:
            return _error(400, "person is required: a person id")
        state_name = request.query_params.get("state")
        if state_name is not None and state_name not in STATES:
            return _error(400, f"state is one of {', '.join(STATES)}")
        raw_limit = request.query_params.get("limit", str(DEFAULT_LIMIT))
        try:
            limit = max(1, min(int(raw_limit), MAX_LIMIT))
        except ValueError:
            return _error(400, f"limit is a number from 1 to {MAX_LIMIT}")
        statuses = statuses_of(state_name) if state_name is not None else None
        rows = await self.manager.store.recent(person, limit, None, statuses, shared=True)
        names = await self._names(rows)
        return JSONResponse({"items": [item(row, names) for row in rows]})

    async def assignment(self, request: Request) -> Response:
        person = _person(request)
        if person is None:
            return _error(400, "person is required: a person id")
        store = self.manager.store
        row = await store.get(int(request.path_params["assignment_id"]))
        if not _visible(row, person):
            return _not_found()
        checkpoints = await store.checkpoints(row["id"], MAX_CHECKPOINTS)
        comments = await store.comments(person, Parent("assignment", int(row["id"])))
        lineage = [
            lineage_item(run)
            for run in await store.lineage(int(row["id"]))
            if _visible(run, person)
        ]
        live = await store.comments_live(int(row["id"]), person)
        return JSONResponse(
            detail(row, await self._names([row]), checkpoints, comments, lineage, live)
        )

    async def saved_list(self, request: Request) -> Response:
        person = _person(request)
        if person is None:
            return _error(400, "person is required: a person id")
        store = self.manager.store
        rows = await store.list_saved(person)
        counts = await store.open_comment_counts(person, [int(row["id"]) for row in rows])
        items = [saved_item(row, counts.get(int(row["id"]), 0)) for row in rows]
        return JSONResponse({"items": items})

    async def saved(self, request: Request) -> Response:
        person = _person(request)
        if person is None:
            return _error(400, "person is required: a person id")
        store = self.manager.store
        row = await store.get_saved(int(request.path_params["saved_id"]))
        if row is None or row["person_id"] != person:
            return _not_found()
        runs = await store.recent(person, MAX_RUNS, statuses=RUN_STATUSES, saved_id=row["id"])
        names = {int(row["id"]): row["name"]}
        comments = await store.comments(person, Parent("saved", int(row["id"])))
        part = comments_part({"spec": row.get("spec")}, comments)
        return JSONResponse(
            {
                **saved_item(row, part["open_comments"]),
                **part,
                "runs_list": [item(run, names) for run in runs],
            }
        )

    # --- comments -----------------------------------------------------------

    async def _parent(
        self, request: Request, kind: str, *, write: bool = False
    ) -> tuple[str, Parent, dict[str, Any]] | JSONResponse:
        """The person, the parent, and its row, or the error.

        A row of another person is 404, as a row that does not exist. A person
        of a shared workspace reads the comments of a run that started there,
        and a ``write`` is for the owner only: 403 for them."""
        person = _person(request)
        if person is None:
            return _error(400, "person is required: a person id")
        store = self.manager.store
        if kind == "saved":
            parent = Parent("saved", int(request.path_params["saved_id"]))
            row = await store.get_saved(parent.id)
        else:
            parent = Parent("assignment", int(request.path_params["assignment_id"]))
            row = await store.get(parent.id)
        if not _visible(row, person):
            return _not_found()
        assert row is not None
        if write and not _owned(row, person):
            return _error(403, "only the person who started the assignment changes it")
        if kind == "saved":
            row = {"spec": row.get("spec")}
        return person, parent, row

    async def _comments(self, request: Request, kind: str) -> Response:
        found = await self._parent(request, kind, write=request.method != "GET")
        if isinstance(found, JSONResponse):
            return found
        person, parent, row = found
        lines = texts(row)
        store = self.manager.store
        if request.method == "GET":
            rows = await store.comments(person, parent)
            return JSONResponse({"items": [comment_view(row, lines) for row in rows]})
        try:
            raw = await request.json()
        except ValueError:
            return _error(400, "the body is JSON")
        try:
            fields = new_comment(raw, lines)
        except LineGone as exc:
            # The text changed under the person, and no line holds the text of
            # the line they picked: nothing is stored.
            return _error(409, str(exc))
        except CommentRefused as exc:
            return _error(400, str(exc))
        if len(await store.comments(person, parent, open_only=True)) >= MAX_OPEN_COMMENTS:
            return _error(409, f"a text has at most {MAX_OPEN_COMMENTS} open comments")
        comment = await store.add_comment(person, parent, **fields)
        logger.info(
            {
                "message": "comment stored",
                "comment_id": comment["id"],
                "target": comment["target"],
                "person": person,
                parent.column: parent.id,
            }
        )
        if parent.kind == "assignment":
            await self.manager.comment_added(row, comment)
        return JSONResponse(comment_view(comment, lines), status_code=201)

    async def _one_comment(self, request: Request, kind: str) -> Response:
        """Edit (``PATCH``) or delete (``DELETE``) one comment of the person.

        An edit takes the body alone: the comment keeps its target and its
        ``line_text``, goes on the line that holds that text, and gets
        ``edited_at``. A resolved comment takes no edit, and a delete of one
        takes the resolution with it."""
        found = await self._parent(request, kind, write=True)
        if isinstance(found, JSONResponse):
            return found
        person, parent, row_parent = found
        store = self.manager.store
        comment_id = int(request.path_params["comment_id"])
        row = await store.get_comment(person, comment_id)
        if row is None or row.get(parent.column) != parent.id:
            return _not_found()
        if request.method == "PATCH":
            if not is_open(row):
                return _error(409, "a resolved comment takes no edit")
            try:
                raw = await request.json()
            except ValueError:
                return _error(400, "the body is JSON")
            if not isinstance(raw, dict):
                return _error(400, "the body is an object with body")
            try:
                body = comment_body(raw.get("body"))
            except CommentRefused as exc:
                return _error(400, str(exc))
            lines = texts(row_parent)
            # The edit goes on the line that holds the text of the comment,
            # which a write of the worker may have moved.
            at = nearest_line(
                lines.get(str(row["target"]), []), int(row["line_no"]), row["line_text"]
            )
            if at is None:
                return _error(409, LINE_GONE)
            edited = await store.edit_comment(person, parent, comment_id, body, at)
            if edited is None:
                return _not_found()
            logger.info({"message": "comment edited", "comment_id": comment_id, "person": person})
            return JSONResponse(comment_view(edited, lines))
        if not await store.delete_comment(person, parent, comment_id):
            return _not_found()
        logger.info({"message": "comment deleted", "comment_id": comment_id, "person": person})
        return Response(status_code=204)

    async def _live_body(self, request: Request) -> bool | JSONResponse:
        try:
            raw = await request.json()
        except ValueError:
            return _error(400, "the body is JSON")
        value = raw.get("live") if isinstance(raw, dict) else None
        if not isinstance(value, bool):
            return _error(400, "live is true or false")
        return value

    async def comments_live(self, request: Request) -> Response:
        """``POST .../comments/live``: the checkbox "Joshua edits live" of the
        person on this run.

        The body is ``{"live": true|false}``. With it false the two-minute
        timer sends no comment of this run, and ``comments/send`` alone sends
        them. With it true again, the comments that no event holds start the
        wait of their event."""
        found = await self._parent(request, "assignment", write=True)
        if isinstance(found, JSONResponse):
            return found
        person, parent, _row = found
        value = await self._live_body(request)
        if isinstance(value, JSONResponse):
            return value
        await self.manager.set_comments_live(parent.id, person, value)
        logger.info(
            {
                "message": "comments live",
                "assignment_id": parent.id,
                "person": person,
                "live": value,
            }
        )
        return JSONResponse({"ok": True, "live": value})

    async def comments_send(self, request: Request) -> Response:
        """``POST .../comments/send``: the control "Send my comments to
        Joshua".

        It sends the comments of the run that no event holds as one event, at
        once, whether Joshua edits live or not. ``sent`` is how many comments
        the event held, and 0 when nothing went."""
        found = await self._parent(request, "assignment", write=True)
        if isinstance(found, JSONResponse):
            return found
        person, parent, _row = found
        sent = await self.manager.send_comments(parent.id)
        logger.info(
            {"message": "comments sent", "assignment_id": parent.id, "person": person, "sent": sent}
        )
        return JSONResponse({"ok": True, "sent": sent})

    async def assignment_comments(self, request: Request) -> Response:
        return await self._comments(request, "assignment")

    async def saved_comments(self, request: Request) -> Response:
        return await self._comments(request, "saved")

    async def assignment_comment(self, request: Request) -> Response:
        return await self._one_comment(request, "assignment")

    async def saved_comment(self, request: Request) -> Response:
        return await self._one_comment(request, "saved")
