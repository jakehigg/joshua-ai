"""The running charm of a workspace chat: one line that stays while a job runs.

A long job of a workspace — a developer task, an assignment, anything a job
kind registers — is a row of ``workspace_jobs``, written when it starts and
ended when it ends. While a workspace holds a row that has not ended, its chat
carries one charm: at the bottom of the thread, as the line the person waits
on, and beside the name of the workspace in the rail and the header. The charm
is persistent, so a restart of core and a reload of the page both keep it: the
end of the job is what removes it.

The charm says only that Joshua is still thinking. It carries no kind of job
and no elapsed time, and several jobs at once are one charm, never several.
``kind`` and ``ref`` are on the row for the match of an end and for the log,
and they reach no screen. The ``ref`` is the key of the pair: an end that names
it ends that row whatever kind it carries, so a start and an end that disagree
on the kind still act on one row.

Four things end a job:

- the end call of the job kind, ``POST /v1/workspaces/by-id/{id}/jobs/end``;
- the event a worker posts into the thread, when it names the ref of a running
  job (:func:`ended_by_event`). Every event that reaches a workspace thread is
  read for a ref: the end of a project run, of a single developer task, of an
  assignment, and of a subagent all arrive this way (``joshua_core.events``),
  so the server closes the row and the agent is not the only one who can;
- Joshua, with the ``job_ended`` tool, for a job that reports no ref;
- the sweep (:class:`JobSweeper`), which ends a row that has been open for
  :data:`STALE_AFTER_H` hours, so one lost event holds a charm for hours and
  not for days.

An end with ``failed`` writes one line into the thread that says the job failed
and why, so a failure always gives the person feedback, whatever the turn of
the event does afterwards.

A turn of the thread and a subagent that runs in the background have their own
indicator already (``engine/manager.py`` ``pending_for``), and the chat draws
one element for both: there is no second charm for either.

Every read of the workspace carries the charm as it stands: the thread
(``GET /v1/transcript``) and each workspace route answer ``running``, the
charm or null. An open chat screen gets it over its own chat socket, which
reads the charm of its thread from here and sends what changed: core calls no
screen.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from joshua_shared.log import get_logger

from joshua_core.store.models import Workspace, WorkspaceJob
from joshua_core.store.repo import Repo

logger = get_logger("workspace_jobs")

# The one line the charm says. It names no job and no time: a person reads
# that Joshua has not finished, and the thread says the rest.
RUNNING_LABEL = "Joshua is still thinking"

# The kind of a job: a slug of the job kind that registers it, such as
# ``developer`` or ``assignment``. It is never shown.
KIND_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
# The ref of a job: the id it has in its own service. Anything a service uses
# as an id, within a length.
REF_MAX_CHARS = 200
LABEL_MAX_CHARS = 200
# The reason a failed job gives the person, cut to this length.
DETAIL_MAX_CHARS = 500

DONE = "done"
FAILED = "failed"

# The line the thread gets when a job fails. It says what failed and why.
FAILED_LINE = "A job of this workspace failed: {detail}"
FAILED_NO_DETAIL = "A job of this workspace failed. It gave no reason."

# How long a job may stay open before the sweep ends it. The end of a job is
# what takes the charm off; this is the backstop for an end that never
# arrived, long enough that a job of a working day still holds its charm.
STALE_AFTER_H = 12
# How long the sweep waits between two passes.
SWEEP_EVERY_S = 900.0


def _clean(value: str | None, limit: int) -> str:
    return (value or "").strip()[:limit]


def charm(jobs: list[WorkspaceJob]) -> dict[str, Any] | None:
    """The one charm of ``jobs``, or None when none of them runs.

    ``since`` is the start of the oldest running job, so the charm does not
    restart as a second job joins it. The label is the label of that job, which
    is :data:`RUNNING_LABEL` for a job that asked for none.
    """
    running = [job for job in jobs if job.running]
    if not running:
        return None
    oldest = running[0]
    return {
        "label": oldest.label or RUNNING_LABEL,
        "since": oldest.started_at.isoformat() if oldest.started_at else "",
    }


def charm_if_running(running: bool) -> dict[str, Any] | None:
    """The charm of a workspace in a list, or None when no job of it runs.

    Beside the name of a workspace the charm says the one line and nothing
    else, so the list reads whether a job runs and needs no start stamp.
    """
    return {"label": RUNNING_LABEL, "since": ""} if running else None


async def running_charm(repo: Repo, workspace: Workspace) -> dict[str, Any] | None:
    """The charm of a workspace as it stands in the store, or None."""
    return charm(await repo.running_workspace_jobs(workspace.id))


async def start(
    repo: Repo, workspace: Workspace, kind: str, *, ref: str = "", label: str = ""
) -> WorkspaceJob:
    """Register one long job of ``workspace`` and light the charm.

    A job of the same ref that already runs is that job, whatever kind either
    call gives, so a start that arrives twice leaves one row and one charm.
    """
    job = await repo.start_workspace_job(
        workspace.id,
        _clean(kind, 32),
        ref=_clean(ref, REF_MAX_CHARS),
        label=_clean(label, LABEL_MAX_CHARS) or RUNNING_LABEL,
    )
    logger.info(
        {
            "message": "workspace job started",
            "workspace": workspace.id,
            "kind": job.kind,
            "job": job.id,
        }
    )
    return job


async def end(
    repo: Repo,
    workspace: Workspace,
    *,
    kind: str = "",
    ref: str = "",
    outcome: str = DONE,
    detail: str = "",
) -> list[WorkspaceJob]:
    """End the running jobs of ``workspace`` that match, and return them.

    An empty ``kind`` matches every kind and an empty ``ref`` every ref, so a
    call with neither ends every job of the workspace. With ``outcome``
    ``failed`` the thread gets one line that says that the job failed and why.
    The charm goes when the last running job has ended.
    """
    said = FAILED if outcome == FAILED else DONE
    reason = _clean(detail, DETAIL_MAX_CHARS)
    ended = await repo.end_workspace_jobs(
        workspace.id,
        kind=_clean(kind, 32),
        ref=_clean(ref, REF_MAX_CHARS),
        outcome=said,
        detail=reason,
    )
    if not ended:
        return []
    logger.info(
        {
            "message": "workspace job ended",
            "workspace": workspace.id,
            "outcome": said,
            "jobs": len(ended),
        }
    )
    if said == FAILED:
        await _failed_line(repo, workspace, reason)
    return ended


async def ended_by_event(repo: Repo, workspace: Workspace, text: str) -> list[WorkspaceJob]:
    """End the jobs of ``workspace`` whose ref the event ``text`` names.

    A worker posts an event into the thread when its job finishes, fails, or
    asks the person something, and that event carries the id of the job. The
    job of that ref ends here, so the end event of a job removes the charm with
    no action of the agent. A ref is matched with no regard to case, because a
    service spells an id as it likes. An event that names no running ref ends
    nothing: another job of the workspace may still run, and one charm must not
    go because another job reported.
    """
    body = (text or "").casefold()
    ended: list[WorkspaceJob] = []
    for job in await repo.running_workspace_jobs(workspace.id):
        if job.ref and job.ref.casefold() in body:
            ended += await repo.end_workspace_jobs(workspace.id, ref=job.ref)
    if ended:
        logger.info(
            {
                "message": "workspace jobs ended by their event",
                "workspace": workspace.id,
                "jobs": len(ended),
            }
        )
    return ended


async def sweep(repo: Repo, *, stale_after_h: int = STALE_AFTER_H) -> list[WorkspaceJob]:
    """End every job that has been open for ``stale_after_h`` hours, and return
    them.

    A job of another service ends with an end call or an event, and either one
    can be lost: the service died, its event named no ref, or nobody told core
    at all. The row then holds a charm for as long as it stays open, so the
    sweep closes it on its age, which is all core can tell about a job it does
    not run. The outcome is ``done``: the sweep knows nothing about the work,
    and a failure the person must read comes from the job itself. A job that
    still runs after that long lights its charm again with the next
    ``job_started`` of the same ref.
    """
    cutoff = datetime.now(UTC) - timedelta(hours=stale_after_h)
    ended = await repo.end_stale_workspace_jobs(cutoff)
    if ended:
        logger.info(
            {
                "message": "workspace jobs ended by the sweep",
                "jobs": len(ended),
                "stale_after_h": stale_after_h,
            }
        )
    return ended


class JobSweeper:
    """The loop that runs :func:`sweep`, one per core process.

    It sweeps as soon as it starts, so a deployment that holds rows from jobs
    that are long over loses those charms on the next start of core, and then
    every :data:`SWEEP_EVERY_S` seconds. A pass that fails is one log line and
    never stops the loop.
    """

    def __init__(
        self,
        repo: Repo,
        *,
        stale_after_h: int = STALE_AFTER_H,
        every_s: float = SWEEP_EVERY_S,
    ) -> None:
        self._repo = repo
        self._stale_after_h = stale_after_h
        self._every_s = every_s
        self._task: asyncio.Task[None] | None = None
        self._stopped = asyncio.Event()

    async def start(self) -> None:
        self._stopped.clear()
        self._task = asyncio.create_task(self._loop(), name="workspace-job-sweeper")

    async def stop(self) -> None:
        self._stopped.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        while not self._stopped.is_set():
            try:
                await sweep(self._repo, stale_after_h=self._stale_after_h)
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001 — a bad pass must not kill the loop
                logger.error({"message": "workspace job sweep error", "error": str(exc)})
            try:
                await asyncio.wait_for(self._stopped.wait(), timeout=self._every_s)
            except TimeoutError:
                pass


async def _failed_line(repo: Repo, workspace: Workspace, detail: str) -> None:
    """Write into the thread that a job failed, and why.

    The row is an ``inject`` row, which the chat shows as one quiet system
    line. A thread that cannot take the row still ends its job: the feedback
    is worth a log line and never a failure.
    """
    text = FAILED_LINE.format(detail=detail) if detail else FAILED_NO_DETAIL
    try:
        conversation = await repo.workspace_conversation(workspace)
        await repo.add_transcript(conversation.id, "inject", text, meta={"event": True})
    except Exception as exc:  # noqa: BLE001 — the feedback never fails the end
        logger.warning({"message": "failed job line not written", "error": type(exc).__name__})
