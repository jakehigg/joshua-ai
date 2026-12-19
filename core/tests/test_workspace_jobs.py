"""The running charm of a workspace chat, offline: the start, the end, the
failure, and two jobs at once.

A fake repo stands in for Postgres, with the rules of the SQL: the ref names
the job, so a start of the same ref twice is one job and an end of that ref
ends it whatever kind it names, and the running jobs of a workspace come
oldest first.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from joshua_core import workspace_jobs
from joshua_core.store.models import Workspace, WorkspaceJob

WS_ID = "11111111-1111-1111-1111-111111111111"
START = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)


def _ws() -> Workspace:
    return Workspace(id=WS_ID, slug="solar", title="Solar install", owner="alex")


class JobRepo:
    """``start_workspace_job`` and its neighbours in memory."""

    def __init__(self) -> None:
        self.jobs: list[WorkspaceJob] = []
        # Each row this fake wrote into the thread: (direction, text).
        self.rows: list[tuple[str, str]] = []

    async def start_workspace_job(
        self, workspace_id: str, kind: str, *, ref: str = "", label: str = ""
    ) -> WorkspaceJob:
        if ref:
            for job in self.jobs:
                if job.running and job.ref == ref:
                    return job
        job = WorkspaceJob(
            id=f"j-{len(self.jobs) + 1}",
            workspace_id=workspace_id,
            kind=kind,
            ref=ref,
            label=label,
            started_at=START + timedelta(minutes=len(self.jobs)),
        )
        self.jobs.append(job)
        return job

    async def end_workspace_jobs(
        self,
        workspace_id: str,
        *,
        kind: str = "",
        ref: str = "",
        outcome: str = "done",
        detail: str = "",
    ) -> list[WorkspaceJob]:
        ended: list[WorkspaceJob] = []
        for place, job in enumerate(self.jobs):
            if job.workspace_id != workspace_id or not job.running:
                continue
            if ref:
                if job.ref != ref:
                    continue
            elif kind and job.kind != kind:
                continue
            done = replace(job, ended_at=START + timedelta(hours=1), outcome=outcome, detail=detail)
            self.jobs[place] = done
            ended.append(done)
        return ended

    async def end_stale_workspace_jobs(self, started_before: datetime) -> list[WorkspaceJob]:
        ended: list[WorkspaceJob] = []
        for place, job in enumerate(self.jobs):
            if not job.running or (job.started_at or START) >= started_before:
                continue
            done = replace(job, ended_at=datetime.now(UTC), outcome="done")
            self.jobs[place] = done
            ended.append(done)
        return ended

    async def running_workspace_jobs(self, workspace_id: str) -> list[WorkspaceJob]:
        return [job for job in self.jobs if job.workspace_id == workspace_id and job.running]

    async def workspace_conversation(self, workspace: Workspace) -> Any:
        return SimpleNamespace(id=f"conv-{workspace.id}")

    async def add_transcript(
        self,
        conversation_id: str,
        direction: str,
        content: str,
        status: str = "ok",
        meta: dict[str, Any] | None = None,
    ) -> int:
        self.rows.append((direction, content))
        return len(self.rows)


@pytest.fixture
def repo() -> JobRepo:
    return JobRepo()


async def test_a_started_job_lights_the_charm_with_its_line(repo: JobRepo) -> None:
    job = await workspace_jobs.start(
        repo, _ws(), "developer", ref="task-7", label="Waiting on the developer run"
    )
    assert job.running
    charm = await workspace_jobs.running_charm(repo, _ws())
    assert charm == {"label": "Waiting on the developer run", "since": START.isoformat()}


async def test_a_job_with_no_line_says_that_joshua_is_thinking(repo: JobRepo) -> None:
    await workspace_jobs.start(repo, _ws(), "assignment")
    charm = await workspace_jobs.running_charm(repo, _ws())
    assert charm == {"label": workspace_jobs.RUNNING_LABEL, "since": START.isoformat()}


async def test_no_job_is_no_charm(repo: JobRepo) -> None:
    assert await workspace_jobs.running_charm(repo, _ws()) is None


async def test_the_same_job_twice_is_one_job(repo: JobRepo) -> None:
    first = await workspace_jobs.start(repo, _ws(), "developer", ref="task-7")
    again = await workspace_jobs.start(repo, _ws(), "developer", ref="task-7")
    assert again.id == first.id
    assert len(await repo.running_workspace_jobs(WS_ID)) == 1


async def test_two_jobs_at_once_are_one_charm(repo: JobRepo) -> None:
    # The charm is the oldest running job, so it does not restart as a second
    # job joins it, and it is one charm and not two.
    await workspace_jobs.start(repo, _ws(), "developer", ref="task-7", label="The developer run")
    await workspace_jobs.start(repo, _ws(), "assignment", ref="a-3", label="The assignment")
    assert len(await repo.running_workspace_jobs(WS_ID)) == 2
    charm = await workspace_jobs.running_charm(repo, _ws())
    assert charm == {"label": "The developer run", "since": START.isoformat()}


async def test_the_end_of_one_of_two_jobs_leaves_the_charm(repo: JobRepo) -> None:
    await workspace_jobs.start(repo, _ws(), "developer", ref="task-7", label="The developer run")
    await workspace_jobs.start(repo, _ws(), "assignment", ref="a-3", label="The assignment")
    ended = await workspace_jobs.end(repo, _ws(), kind="developer", ref="task-7")
    assert [job.id for job in ended] == ["j-1"]
    charm = await workspace_jobs.running_charm(repo, _ws())
    assert charm == {"label": "The assignment", "since": (START + timedelta(minutes=1)).isoformat()}


async def test_the_end_of_the_job_takes_the_charm_away(repo: JobRepo) -> None:
    await workspace_jobs.start(repo, _ws(), "developer", ref="task-7")
    ended = await workspace_jobs.end(repo, _ws(), kind="developer", ref="task-7")
    assert [job.outcome for job in ended] == [workspace_jobs.DONE]
    assert await workspace_jobs.running_charm(repo, _ws()) is None
    # A job that has ended already ends nothing, and the thread stays quiet.
    assert await workspace_jobs.end(repo, _ws(), kind="developer", ref="task-7") == []
    assert repo.rows == []


async def test_the_end_of_a_ref_ends_its_row_whatever_kind_it_names(repo: JobRepo) -> None:
    # The pair of tools acts on one row: the ref is the key, so a start and an
    # end that disagree on the kind still end the job the ref names.
    await workspace_jobs.start(repo, _ws(), "agent", ref="task-7")
    ended = await workspace_jobs.end(repo, _ws(), kind="developer", ref="task-7")
    assert [job.ref for job in ended] == ["task-7"]
    assert await workspace_jobs.running_charm(repo, _ws()) is None


async def test_a_second_start_of_a_ref_is_the_same_row(repo: JobRepo) -> None:
    first = await workspace_jobs.start(repo, _ws(), "developer", ref="task-7")
    again = await workspace_jobs.start(repo, _ws(), "agent", ref="task-7")
    assert again.id == first.id
    assert len(await repo.running_workspace_jobs(WS_ID)) == 1


async def test_an_end_of_a_kind_with_no_ref_ends_that_kind_only(repo: JobRepo) -> None:
    await workspace_jobs.start(repo, _ws(), "developer", ref="task-7")
    await workspace_jobs.start(repo, _ws(), "assignment", ref="a-3")
    ended = await workspace_jobs.end(repo, _ws(), kind="assignment")
    assert [job.ref for job in ended] == ["a-3"]
    assert [job.ref for job in await repo.running_workspace_jobs(WS_ID)] == ["task-7"]


async def test_an_end_with_no_kind_and_no_ref_ends_every_job(repo: JobRepo) -> None:
    await workspace_jobs.start(repo, _ws(), "developer", ref="task-7")
    await workspace_jobs.start(repo, _ws(), "agent")
    assert len(await workspace_jobs.end(repo, _ws())) == 2
    assert await workspace_jobs.running_charm(repo, _ws()) is None


async def test_a_failed_job_leaves_a_line_in_the_thread(repo: JobRepo) -> None:
    await workspace_jobs.start(repo, _ws(), "developer", ref="task-7")
    await workspace_jobs.end(
        repo,
        _ws(),
        kind="developer",
        ref="task-7",
        outcome=workspace_jobs.FAILED,
        detail="the branch did not build",
    )
    assert repo.rows == [
        ("inject", workspace_jobs.FAILED_LINE.format(detail="the branch did not build"))
    ]
    assert await workspace_jobs.running_charm(repo, _ws()) is None


async def test_a_failed_job_with_no_reason_says_that_it_gave_none(repo: JobRepo) -> None:
    await workspace_jobs.start(repo, _ws(), "developer")
    await workspace_jobs.end(repo, _ws(), outcome=workspace_jobs.FAILED)
    assert repo.rows == [("inject", workspace_jobs.FAILED_NO_DETAIL)]


async def test_a_thread_that_refuses_the_line_still_ends_the_job(repo: JobRepo) -> None:
    async def refuse(*_: Any, **__: Any) -> Any:
        raise RuntimeError("no conversation")

    repo.workspace_conversation = refuse  # type: ignore[method-assign]
    await workspace_jobs.start(repo, _ws(), "developer")
    assert len(await workspace_jobs.end(repo, _ws(), outcome=workspace_jobs.FAILED)) == 1
    assert await workspace_jobs.running_charm(repo, _ws()) is None


async def test_the_event_of_a_job_ends_it_by_its_ref(repo: JobRepo) -> None:
    await workspace_jobs.start(repo, _ws(), "developer", ref="task-7")
    await workspace_jobs.start(repo, _ws(), "assignment", ref="a-3")
    ended = await workspace_jobs.ended_by_event(repo, _ws(), "developer task task-7 finished")
    assert [job.ref for job in ended] == ["task-7"]
    # The other job still runs, so the chat still carries one charm.
    assert await workspace_jobs.running_charm(repo, _ws()) is not None
    assert await workspace_jobs.ended_by_event(repo, _ws(), "assignment a-3 is done") != []
    assert await workspace_jobs.running_charm(repo, _ws()) is None


async def test_an_event_that_names_no_job_ends_nothing(repo: JobRepo) -> None:
    await workspace_jobs.start(repo, _ws(), "developer", ref="task-7")
    # A job with no ref of its own is never ended by an event either.
    await workspace_jobs.start(repo, _ws(), "agent")
    assert await workspace_jobs.ended_by_event(repo, _ws(), "the build of task-9 failed") == []
    assert await workspace_jobs.ended_by_event(repo, _ws(), "") == []
    assert len(await repo.running_workspace_jobs(WS_ID)) == 2


async def test_the_sweep_ends_a_job_whose_end_never_arrived(repo: JobRepo) -> None:
    # The end of this job was lost, so its row would hold the charm for ever.
    await workspace_jobs.start(repo, _ws(), "developer", ref="task-7")
    # A job that started a moment ago still runs: the sweep leaves it alone.
    fresh = await workspace_jobs.start(repo, _ws(), "assignment", ref="a-3")
    repo.jobs[-1] = replace(fresh, started_at=datetime.now(UTC))
    ended = await workspace_jobs.sweep(repo)
    assert [(job.ref, job.outcome) for job in ended] == [("task-7", workspace_jobs.DONE)]
    assert [job.ref for job in await repo.running_workspace_jobs(WS_ID)] == ["a-3"]
    # The sweep says nothing in the thread: it knows nothing about the work.
    assert repo.rows == []


async def test_the_sweeper_sweeps_at_its_start(repo: JobRepo) -> None:
    await workspace_jobs.start(repo, _ws(), "developer", ref="task-7")
    sweeper = workspace_jobs.JobSweeper(repo, every_s=0.01)
    await sweeper.start()
    try:
        for _ in range(200):
            if not await repo.running_workspace_jobs(WS_ID):
                break
            await asyncio.sleep(0.01)
    finally:
        await sweeper.stop()
    assert await workspace_jobs.running_charm(repo, _ws()) is None


async def test_a_pass_that_fails_does_not_stop_the_sweeper(repo: JobRepo) -> None:
    passes = 0

    async def sometimes(started_before: datetime) -> list[WorkspaceJob]:
        nonlocal passes
        passes += 1
        if passes == 1:
            raise RuntimeError("the store said no")
        return []

    repo.end_stale_workspace_jobs = sometimes  # type: ignore[method-assign]
    sweeper = workspace_jobs.JobSweeper(repo, every_s=0.01)
    await sweeper.start()
    try:
        for _ in range(200):
            if passes > 1:
                break
            await asyncio.sleep(0.01)
    finally:
        await sweeper.stop()
    assert passes > 1


async def test_the_charm_of_a_workspace_in_a_list_says_the_one_line() -> None:
    assert workspace_jobs.charm_if_running(True) == {
        "label": workspace_jobs.RUNNING_LABEL,
        "since": "",
    }
    assert workspace_jobs.charm_if_running(False) is None
