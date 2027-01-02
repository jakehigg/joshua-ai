"""Core admin routes for people and operability.

Every ``/admin/*`` route requires an identity in ``ADMIN_CALLERS`` (env, default
``laptop,ci``) — checked on every route with no exception. A missing or invalid
bearer is 401; a valid identity outside the allowlist is 403.

The four roster routes (``/admin/people`` and below) also admit the callers of
``AUTH_CALLERS`` (default ``viewer``). Those callers already set the sign-in
secret of any person, and the viewer serves these routes to the owner alone.

Routes:

- ``GET /admin/people`` / ``POST /admin/people`` — read and extend the roster.
  The handle is optional. An id that is already on the roster is 409 and
  changes nothing: the route adds a person, and never overwrites one.
- ``POST /admin/people/{id}/role`` — change the role of a person (body
  ``{role}``). Only the role changes.
- ``POST /admin/people/{id}/remove`` — mark a person removed, drop their
  handles and their sign-in secret. The data dirs and the transcripts stay.
  A role change, an add, or a remove that would leave no owner is 409.
- ``GET /admin/pool`` — the warm session pool.
- ``POST /admin/sessions/flush`` — drop every pooled session so the next turn
  reconnects with the current gateway toolset.
- ``GET /admin/transcript/{conversation_id}`` — the last rows of a conversation.
- ``POST /admin/kb/reindex`` — reconcile the memory index (body ``{source?,
  person?, full?, background?}``). ``background`` answers 202 at once and runs
  the pass after, for a caller that must not wait.
- ``GET /admin/kb/status`` — per-source indexer state and chunk counts.
- ``GET /admin/kb/events`` — recent retrieval-audit rows (body ``{limit?}``).
- ``POST /admin/reflect`` — run or re-run the nightly reflection for one day
  (body ``{person?, date?}``); re-running a date overwrites that day's post.
- ``GET /admin/journal/status`` — today's journal: entries written, whether the
  day page exists, and the summary of the last nightly run.
- ``POST /admin/turn`` — run one turn as an operator and return the text. The
  reply is never delivered to a channel.
- ``GET /admin/snapshots`` — each configured snapshot and its last outcome:
  the fetch time, ok, the failures, the last error, and the item count. No
  text.
- ``POST /admin/inference/check`` — send one short prompt to each distinct
  server, model, and credential of the ``inference`` jobs, and return the
  outcome of each job. The error text holds no key.
- ``GET``, ``POST /admin/workspace-templates``,
  ``POST /admin/workspace-templates/{name}``,
  ``POST /admin/workspace-templates/{name}/remove`` — the workspace templates
  (``joshua_core.workspace_templates``). The callers of ``AUTH_CALLERS`` reach
  them too, because the viewer serves the Templates page to the owner.
- ``GET /admin/update`` — the running release and the latest release of the
  repository in ``admin.update_repo`` (``{current, latest, url, checked_at,
  error}``). Core keeps the answer for six hours, so a page load makes no call
  to GitHub. It offers no upgrade and runs none. The callers of
  ``AUTH_CALLERS`` read it too, because the viewer serves it to the owner.
"""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from joshua_shared.fleet_auth import (
    DEFAULT_ADMIN_CALLERS,
    authenticate,
    load_fleet_tokens,
    parse_callers,
)
from joshua_shared.log import get_logger

from joshua_core import people, update
from joshua_core.auth_api import AUTH_CALLERS_ENV, DEFAULT_AUTH_CALLERS
from joshua_core.engine import inference as inference_plan
from joshua_core.memory import embed
from joshua_core.memory.sources.snapshots import is_listed, split_items

logger = get_logger("core.admin")


# Transcript tail bounds for ``GET /admin/transcript``.
_DEFAULT_TRANSCRIPT_LIMIT = 40
_MAX_TRANSCRIPT_LIMIT = 500


def _log_background_reindex(task: asyncio.Task[Any]) -> None:
    """Report a background pass. Nobody waits for it, so a failure that is not
    logged here is lost. ``GET /admin/kb/status`` holds the same error."""
    if task.cancelled():
        logger.warning({"message": "background reindex cancelled"})
        return
    error = task.exception()
    if error is not None:
        logger.error({"message": "background reindex failed", "error": str(error)})
    else:
        logger.info({"message": "background reindex done", "results": task.result()})


def _data_dir() -> str:
    return os.environ.get("JOSHUA_DATA_DIR", "/data")


def _parse_limit(raw: str | None) -> int:
    """Clamp the ``limit`` query param to ``[1, _MAX_TRANSCRIPT_LIMIT]``."""
    try:
        value = int(raw) if raw is not None else _DEFAULT_TRANSCRIPT_LIMIT
    except ValueError:
        value = _DEFAULT_TRANSCRIPT_LIMIT
    return max(1, min(value, _MAX_TRANSCRIPT_LIMIT))


def _json_safe(row: dict[str, Any]) -> dict[str, Any]:
    """Return a transcript row with its timestamp rendered as an ISO string."""
    created = row.get("created_at")
    if isinstance(created, datetime):
        row = {**row, "created_at": created.isoformat()}
    return row


def _json_safe_event(row: dict[str, Any]) -> dict[str, Any]:
    """Render a kb_event row for JSON: the timestamp as ISO and the UUID as text."""
    out = dict(row)
    created = out.get("created_at")
    if isinstance(created, datetime):
        out["created_at"] = created.isoformat()
    if out.get("conversation_id") is not None:
        out["conversation_id"] = str(out["conversation_id"])
    return out


def _snapshot_status(snap: Any, row: dict[str, Any] | None, now: datetime) -> dict[str, Any]:
    """One snapshot for ``GET /admin/snapshots``. The text stays out."""
    row = row or {}
    fetched_at = row.get("fetched_at")
    text = row.get("text")
    return {
        "name": snap.name,
        "server": snap.server,
        "tool": snap.tool,
        "scope": snap.scope,
        "every": snap.every,
        "fetched_at": fetched_at.isoformat() if fetched_at else None,
        "ok": bool(row.get("ok")),
        "failures": int(row.get("failures") or 0),
        "last_error": row.get("last_error"),
        "items": len(split_items(text, snap.items)) if text is not None else 0,
        "listed": is_listed(row or None, snap, now),
    }


def authorize_admin(request: Request) -> JSONResponse | None:
    """Return a 401/403 response when the request is not an admin caller, else None."""
    admin_callers = parse_callers(os.environ.get("ADMIN_CALLERS", DEFAULT_ADMIN_CALLERS))
    status, identity = authenticate(
        request.headers.get("authorization"), load_fleet_tokens(), allowed=admin_callers
    )
    if status == 401:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if status == 403:
        return JSONResponse({"error": f"caller {identity} not in ADMIN_CALLERS"}, status_code=403)
    return None


def _authorize_admin_or_auth(request: Request, refusal: str) -> JSONResponse | None:
    """Like ``authorize_admin``, and the callers of ``AUTH_CALLERS`` pass too.

    ``refusal`` says what the identity may not do, for the 403.
    """
    allowed = parse_callers(os.environ.get("ADMIN_CALLERS", DEFAULT_ADMIN_CALLERS)) | parse_callers(
        os.environ.get(AUTH_CALLERS_ENV, DEFAULT_AUTH_CALLERS)
    )
    status, identity = authenticate(
        request.headers.get("authorization"), load_fleet_tokens(), allowed=allowed
    )
    if status == 401:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if status == 403:
        return JSONResponse({"error": f"caller {identity} {refusal}"}, status_code=403)
    return None


def authorize_roster(request: Request) -> JSONResponse | None:
    """Like ``authorize_admin``, and the callers of ``AUTH_CALLERS`` pass too."""
    return _authorize_admin_or_auth(request, "may not change the roster")


def authorize_update(request: Request) -> JSONResponse | None:
    """The guard of ``GET /admin/update``: an admin caller, or one of ``AUTH_CALLERS``.

    The viewer is in ``AUTH_CALLERS``, and it serves the release check to the
    owner alone.
    """
    return _authorize_admin_or_auth(request, "may not read the release check")


def authorize_settings(request: Request) -> JSONResponse | None:
    """The guard of the settings routes: an admin caller, or one of
    ``AUTH_CALLERS``.

    The viewer is in ``AUTH_CALLERS``, and it serves the settings to the owner
    alone, the way it serves the roster (``joshua_core.settings_api``).
    """
    return _authorize_admin_or_auth(request, "may not read or change the settings")


def authorize_templates(request: Request) -> JSONResponse | None:
    """The guard of the workspace template routes: an admin caller, or one of
    ``AUTH_CALLERS``.

    The viewer is in ``AUTH_CALLERS``, and it serves the Templates page to the
    owner alone, the way it serves the roster
    (``joshua_core.workspace_templates``).
    """
    return _authorize_admin_or_auth(request, "may not change the workspace templates")


def _people_error(exc: people.PeopleError) -> JSONResponse:
    """400 for a bad request, 409 for a change that leaves no owner."""
    status = 409 if isinstance(exc, people.LastOwnerError) else 400
    return JSONResponse({"error": str(exc)}, status_code=status)


async def _default_oneshot(**kwargs: Any) -> str:
    """The real check call. Imported lazily so the module loads without the SDK."""
    from joshua_core.engine.agent import run_oneshot

    return await run_oneshot(**kwargs)


def build_admin_router() -> APIRouter:
    router = APIRouter()

    @router.get("/admin/people")
    async def get_people(request: Request):  # type: ignore[no-untyped-def]
        denied = authorize_roster(request)
        if denied is not None:
            return denied
        repo = request.app.state.ctx.repo
        return JSONResponse({"people": await people.roster(repo)})

    @router.post("/admin/people")
    async def post_people(request: Request):  # type: ignore[no-untyped-def]
        denied = authorize_roster(request)
        if denied is not None:
            return denied
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 — a bad body is a 400, not a 500
            body = None
        if not isinstance(body, dict):
            return JSONResponse({"error": "body must be a JSON object"}, status_code=400)
        repo = request.app.state.ctx.repo
        # The route adds a person. An id the roster already holds is 409
        # before any write, so the person who holds it keeps their name, their
        # role, their handles and their secret. An id whose person was removed
        # is free again.
        person_id = str(body.get("id", "")).strip()
        taken = await repo.get_person(person_id)
        if taken is not None and taken.role != "removed":
            return JSONResponse({"error": f"the id {person_id} is taken"}, status_code=409)
        try:
            result = await people.add_person(
                repo,
                _data_dir(),
                person_id=str(body.get("id", "")),
                name=str(body.get("name", "")),
                handle=str(body.get("handle", "")),
                role=str(body.get("role") or "member"),
            )
        except people.PeopleError as exc:
            return _people_error(exc)
        return JSONResponse({"person": result}, status_code=201)

    @router.post("/admin/people/{person_id}/role")
    async def post_person_role(person_id: str, request: Request):  # type: ignore[no-untyped-def]
        denied = authorize_roster(request)
        if denied is not None:
            return denied
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 — a bad body is a 400, not a 500
            body = None
        if not isinstance(body, dict):
            return JSONResponse({"error": "body must be a JSON object"}, status_code=400)
        try:
            result = await people.set_role(
                request.app.state.ctx.repo,
                _data_dir(),
                person_id=person_id,
                role=str(body.get("role") or ""),
            )
        except people.PeopleError as exc:
            return _people_error(exc)
        if result is None:
            return JSONResponse({"error": f"unknown person {person_id}"}, status_code=404)
        return JSONResponse({"person": result})

    @router.post("/admin/people/{person_id}/remove")
    async def post_person_remove(person_id: str, request: Request):  # type: ignore[no-untyped-def]
        denied = authorize_roster(request)
        if denied is not None:
            return denied
        try:
            removed = await people.remove_person(
                request.app.state.ctx.repo, _data_dir(), person_id=person_id
            )
        except people.PeopleError as exc:
            return _people_error(exc)
        if not removed:
            return JSONResponse({"error": f"unknown person {person_id}"}, status_code=404)
        return JSONResponse({"removed": True, "id": person_id})

    @router.get("/admin/pool")
    async def get_pool(request: Request):  # type: ignore[no-untyped-def]
        denied = authorize_admin(request)
        if denied is not None:
            return denied
        manager = request.app.state.ctx.manager
        return JSONResponse(await manager.admin_pool())

    @router.post("/admin/sessions/flush")
    async def flush_sessions(request: Request):  # type: ignore[no-untyped-def]
        denied = authorize_admin(request)
        if denied is not None:
            return denied
        manager = request.app.state.ctx.manager
        flushed = await manager.flush_sessions()
        return JSONResponse({"flushed": flushed})

    @router.get("/admin/transcript/{conversation_id}")
    async def get_transcript(conversation_id: str, request: Request):  # type: ignore[no-untyped-def]
        denied = authorize_admin(request)
        if denied is not None:
            return denied
        repo = request.app.state.ctx.repo
        limit = _parse_limit(request.query_params.get("limit"))
        rows = await repo.transcript_tail(conversation_id, limit)
        return JSONResponse(
            {"conversation_id": conversation_id, "rows": [_json_safe(r) for r in rows]}
        )

    @router.post("/admin/kb/reindex")
    async def kb_reindex(request: Request):  # type: ignore[no-untyped-def]
        denied = authorize_admin(request)
        if denied is not None:
            return denied
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 — a bad body is a 400, not a 500
            body = {}
        if not isinstance(body, dict):
            return JSONResponse({"error": "body must be a JSON object"}, status_code=400)
        indexer = request.app.state.ctx.indexer
        source = str(body["source"]) if body.get("source") else None
        person = str(body["person"]) if body.get("person") else None
        full = bool(body.get("full"))

        if bool(body.get("background")):
            # A full re-embed of a large corpus takes minutes and holds a CPU
            # for all of them. `background` starts the pass and answers at
            # once, so a caller such as the restore script does not wait.
            # `GET /admin/kb/status` reports progress and any error.
            task = asyncio.create_task(indexer.reindex(source=source, person=person, full=full))
            tasks = getattr(request.app.state, "kb_tasks", None)
            if tasks is None:
                tasks = set()
                request.app.state.kb_tasks = tasks
            # Hold a reference. asyncio keeps only a weak one, so a task with
            # no reference can be collected in the middle of the pass.
            tasks.add(task)
            task.add_done_callback(tasks.discard)
            task.add_done_callback(_log_background_reindex)
            return JSONResponse(
                {"started": True, "source": source, "person": person, "full": full},
                status_code=202,
            )

        results = await indexer.reindex(source=source, person=person, full=full)
        return JSONResponse({"results": results})

    @router.get("/admin/kb/status")
    async def kb_status(request: Request):  # type: ignore[no-untyped-def]
        denied = authorize_admin(request)
        if denied is not None:
            return denied
        ctx = request.app.state.ctx
        return JSONResponse(
            {
                "sources": ctx.indexer.status(),
                "stats": await ctx.memory.kb_stats(),
                "embed": embed.is_available(),
            }
        )

    @router.get("/admin/snapshots")
    async def snapshots_status(request: Request):  # type: ignore[no-untyped-def]
        denied = authorize_admin(request)
        if denied is not None:
            return denied
        ctx = request.app.state.ctx
        snaps = ctx.settings.memory.snapshots
        rows = {r["name"]: r for r in await ctx.repo.list_snapshot_results()} if snaps else {}
        now = datetime.now(UTC)
        return JSONResponse(
            {"snapshots": [_snapshot_status(s, rows.get(s.name), now) for s in snaps]}
        )

    @router.get("/admin/kb/events")
    async def kb_events(request: Request):  # type: ignore[no-untyped-def]
        denied = authorize_admin(request)
        if denied is not None:
            return denied
        limit = _parse_limit(request.query_params.get("limit"))
        rows = await request.app.state.ctx.repo.kb_events(limit)
        return JSONResponse({"events": [_json_safe_event(r) for r in rows]})

    @router.get("/admin/journal/status")
    async def journal_status(request: Request):  # type: ignore[no-untyped-def]
        denied = authorize_admin(request)
        if denied is not None:
            return denied
        return JSONResponse(request.app.state.ctx.reflector.journal_status())

    @router.post("/admin/reflect")
    async def post_reflect(request: Request):  # type: ignore[no-untyped-def]
        denied = authorize_admin(request)
        if denied is not None:
            return denied
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 — a bad body is a 400, not a 500
            body = {}
        if not isinstance(body, dict):
            return JSONResponse({"error": "body must be a JSON object"}, status_code=400)
        target_date = None
        raw_date = body.get("date")
        if raw_date:
            try:
                target_date = datetime.strptime(str(raw_date), "%Y-%m-%d").date()
            except ValueError:
                return JSONResponse({"error": "date must be YYYY-MM-DD"}, status_code=400)
        reflector = request.app.state.ctx.reflector
        summary = await reflector.reflect(
            target_date=target_date, person=str(body["person"]) if body.get("person") else None
        )
        return JSONResponse(summary)

    @router.post("/admin/turn")
    async def post_turn(request: Request):  # type: ignore[no-untyped-def]
        denied = authorize_admin(request)
        if denied is not None:
            return denied
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 — a bad body is a 400, not a 500
            body = None
        if not isinstance(body, dict):
            return JSONResponse({"error": "body must be a JSON object"}, status_code=400)
        channel_ref = str(body.get("channel", "")).strip()
        text = str(body.get("text", ""))
        if not channel_ref or not text:
            return JSONResponse({"error": "channel and text are required"}, status_code=400)

        ctx = request.app.state.ctx
        channel = await ctx.repo.resolve_channel(channel_ref)
        if channel is None:
            return JSONResponse({"error": f"unknown channel {channel_ref}"}, status_code=404)

        person_id = str(body.get("person") or "") or channel.default_person_id
        conv_person = None if channel.session_mode == "shared" else person_id
        conversation = await ctx.repo.get_or_create_conversation(channel.id, conv_person)
        framing = body.get("framing")
        result = await ctx.manager.run_turn(
            channel,
            conversation,
            text,
            framing=str(framing) if framing else None,
            person_id=person_id,
            direction="in",
        )
        return JSONResponse({"conversation_id": conversation.id, "text": result.text or ""})

    @router.get("/admin/update")
    async def get_update(request: Request):  # type: ignore[no-untyped-def]
        """The running release and the latest release of ``admin.update_repo``.

        The answer is kept for six hours (``joshua_core.update``), so a load of
        the Admin page makes no call to GitHub.
        """
        denied = authorize_update(request)
        if denied is not None:
            return denied
        store = request.app.state.ctx.repo.settings
        return JSONResponse(await update.answer(store))

    @router.post("/admin/inference/check")
    async def inference_check(request: Request):  # type: ignore[no-untyped-def]
        denied = authorize_admin(request)
        if denied is not None:
            return denied
        ctx = request.app.state.ctx
        oneshot = getattr(ctx, "oneshot", None) or _default_oneshot
        result = await inference_plan.check(
            ctx.settings, oneshot=oneshot, repo=getattr(ctx, "repo", None)
        )
        return JSONResponse(result)

    return router
