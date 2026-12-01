"""The running charm of a workspace chat: one line that stays while a job runs.

A long job of a workspace — a developer task, an assignment, anything a job
kind registers — is a row of ``workspace_jobs``, written when it starts and
ended when it ends. While a workspace holds a row that has not ended, its chat
carries one charm: at the bottom of the thread, as the line the person waits
on, and beside the name of the workspace in the rail and the header. The charm
is persistent, so a restart of core and a reload of the page both keep it, and
it has no timeout: the end of the job is what removes it.

The charm says only that Joshua is still thinking. It carries no kind of job
and no elapsed time, and several jobs at once are one charm, never several.
``kind`` and ``ref`` are on the row for the match of an end and for the log,
and they reach no screen.

Three things end a job:

- the end call of the job kind, ``POST /v1/workspaces/by-id/{id}/jobs/end``;
- the event a worker posts into the thread, when it names the ref of a running
  job (:func:`ended_by_event`);
- Joshua, with the ``job_ended`` tool, for a job that reports no ref.

An end with ``failed`` writes one line into the thread that says the job failed
and why, so a failure always gives the person feedback, whatever the turn of
the event does afterwards.

A turn of the thread and a subagent that runs in the background have their own
indicator already (``engine/manager.py`` ``pending_for``), and the chat draws
one element for both: there is no second charm for either.

The charm reaches an open chat screen over the chat socket of the viewer: core
calls the gateway's ``POST /v1/chat/status`` on each start and each end
(:func:`announce`), and the gateway publishes it to every socket of that
thread. The call is best-effort: a gateway that is away leaves the charm to
the next read of the thread, and never fails a job.
"""

from __future__ import annotations

import os
import re
from typing import Any

import httpx
from joshua_shared.contracts import CHAT_STATUS_PATH
from joshua_shared.http import FleetClient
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

# How long the push of the charm to the viewer may take. It is one line on a
# socket, so a gateway that does not answer quickly is a gateway that is away.
PUSH_TIMEOUT_S = 2.0

GATEWAY_URL_ENV = "GATEWAY_URL"
CORE_TOKEN_ENV = "JOSHUA_TOKEN_CORE"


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

    A job of the same kind and ref that already runs is that job, so a start
    that arrives twice leaves one row and one charm.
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
    await announce(repo, workspace)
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
    await announce(repo, workspace)
    return ended


async def ended_by_event(repo: Repo, workspace: Workspace, text: str) -> list[WorkspaceJob]:
    """End the jobs of ``workspace`` whose ref the event ``text`` names.

    A worker posts an event into the thread when its job finishes, fails, or
    asks the person something, and that event carries the id of the job. The
    job of that ref ends here, so the end event of a job removes the charm with
    no action of the agent. An event that names no running ref ends nothing:
    another job of the workspace may still run, and one charm must not go
    because another job reported.
    """
    body = text or ""
    ended: list[WorkspaceJob] = []
    for job in await repo.running_workspace_jobs(workspace.id):
        if job.ref and job.ref in body:
            ended += await repo.end_workspace_jobs(workspace.id, kind=job.kind, ref=job.ref)
    if ended:
        logger.info(
            {
                "message": "workspace jobs ended by their event",
                "workspace": workspace.id,
                "jobs": len(ended),
            }
        )
        await announce(repo, workspace)
    return ended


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


async def announce(repo: Repo, workspace: Workspace) -> None:
    """Push the charm of ``workspace`` to the chat screens of its thread.

    The gateway holds the chat sockets, so core tells it the charm as it
    stands. Nothing here raises: with no gateway address, no token, or no
    answer, the charm is what the next read of the thread says.
    """
    base = os.environ.get(GATEWAY_URL_ENV, "").strip()
    token = os.environ.get(CORE_TOKEN_ENV, "").strip()
    if not base or not token:
        return
    body: dict[str, Any] = {
        "workspace": workspace.id,
        "running": await running_charm(repo, workspace),
    }
    try:
        async with FleetClient(base, token, PUSH_TIMEOUT_S) as client:
            await client.request("POST", CHAT_STATUS_PATH, json=body)
    except httpx.HTTPError as exc:
        logger.info({"message": "charm not pushed", "error": type(exc).__name__})
