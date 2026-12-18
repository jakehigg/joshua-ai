"""Unit tests for the Scheduler loop (offline: fake repo, manager, deliverer)."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from joshua_core.engine.cron import now_in
from joshua_core.scheduler import Scheduler
from joshua_core.store.models import Channel, Conversation
from joshua_shared.config import VoiceChannel
from scheduler_fakes import FakeDeliverer, FakeManager, FakeTaskRepo, wake

TZ = "America/New_York"


def _wire(repo: FakeTaskRepo, *, last_channel_id: str | None = None) -> None:
    repo.add_channel(Channel(id="telegram:1", channel_type="telegram"))
    if last_channel_id:
        repo.add_channel(Channel(id=last_channel_id, channel_type="telegram"))
    repo.add_conversation(
        Conversation(
            id="c1", channel_id="telegram:1", person_id="alex", last_channel_id=last_channel_id
        )
    )


def _scheduler(repo, manager, deliverer, **kw) -> Scheduler:
    return Scheduler(repo=repo, manager=manager, deliverer=deliverer, tz=TZ, **kw)


async def test_one_shot_fires_delivers_and_completes() -> None:
    repo = FakeTaskRepo()
    _wire(repo)
    manager, deliverer = FakeManager(reply="stand up now"), FakeDeliverer()
    task = await repo.create_task("c1", "remind me", now_in(TZ) - timedelta(seconds=1))

    await wake(_scheduler(repo, manager, deliverer))

    assert deliverer.delivered == [("telegram:1", "stand up now")]
    assert manager.calls[0]["direction"] == "task"
    assert (await repo.get_task(task.id)).status == "completed"


async def test_delivery_targets_last_channel() -> None:
    repo = FakeTaskRepo()
    _wire(repo, last_channel_id="telegram:9")
    manager, deliverer = FakeManager(), FakeDeliverer()
    await repo.create_task("c1", "hi", now_in(TZ) - timedelta(seconds=1))

    await wake(_scheduler(repo, manager, deliverer))

    assert deliverer.delivered[0][0] == "telegram:9"


def _wire_voice(repo: FakeTaskRepo, *, person_id: str | None) -> None:
    repo.add_channel(Channel(id="voice:threads", channel_type="voice"))
    repo.add_conversation(Conversation(id="c1", channel_id="voice:threads", person_id=person_id))


async def test_a_voice_reply_reroutes_to_deliver_via_for_a_person_thread() -> None:
    repo = FakeTaskRepo()
    _wire_voice(repo, person_id="alex")
    manager, deliverer = FakeManager(reply="the chicken is out"), FakeDeliverer()
    await repo.create_task("c1", "remind me", now_in(TZ) - timedelta(seconds=1))

    voice = VoiceChannel(deliver_via="imessage")
    await wake(_scheduler(repo, manager, deliverer, voice=voice))

    assert deliverer.delivered == [("imessage:dm:alex", "the chicken is out")]


async def test_a_voice_reply_on_a_device_thread_is_dropped() -> None:
    repo = FakeTaskRepo()
    _wire_voice(repo, person_id=None)
    manager, deliverer = FakeManager(reply="the chicken is out"), FakeDeliverer()
    task = await repo.create_task("c1", "remind me", now_in(TZ) - timedelta(seconds=1))

    voice = VoiceChannel(deliver_via="imessage")
    await wake(_scheduler(repo, manager, deliverer, voice=voice))

    assert deliverer.delivered == []
    # Settled exactly as a failed delivery settles a one-shot task today.
    assert (await repo.get_task(task.id)).status == "completed"


async def test_a_voice_reply_with_deliver_via_unset_is_dropped() -> None:
    repo = FakeTaskRepo()
    _wire_voice(repo, person_id="alex")
    manager, deliverer = FakeManager(reply="the chicken is out"), FakeDeliverer()
    task = await repo.create_task("c1", "remind me", now_in(TZ) - timedelta(seconds=1))

    await wake(_scheduler(repo, manager, deliverer))  # no voice config wired

    assert deliverer.delivered == []
    assert (await repo.get_task(task.id)).status == "completed"


async def test_ignore_reply_is_not_delivered() -> None:
    repo = FakeTaskRepo()
    _wire(repo)
    manager, deliverer = FakeManager(reply="[IGNORE]"), FakeDeliverer()
    task = await repo.create_task("c1", "quiet task", now_in(TZ) - timedelta(seconds=1))

    await wake(_scheduler(repo, manager, deliverer))

    assert deliverer.delivered == []
    assert (await repo.get_task(task.id)).status == "completed"


async def test_cron_task_rearms() -> None:
    repo = FakeTaskRepo()
    _wire(repo)
    manager, deliverer = FakeManager(), FakeDeliverer()
    task = await repo.create_task(
        "c1", "weekly", now_in(TZ) - timedelta(seconds=1), cron_expr="*/5 * * * *"
    )

    await wake(_scheduler(repo, manager, deliverer))

    reloaded = await repo.get_task(task.id)
    assert reloaded.status == "active"
    assert reloaded.next_run_at > now_in(TZ)


async def test_cron_cancelled_during_turn_stays_cancelled() -> None:
    repo = FakeTaskRepo()
    _wire(repo)
    deliverer = FakeDeliverer()
    task = await repo.create_task(
        "c1", "weekly", now_in(TZ) - timedelta(seconds=1), cron_expr="*/5 * * * *"
    )

    async def cancel_during_turn() -> None:
        # The agent cancels the task from inside the fired turn.
        await repo.set_task_status(task.id, "completed", "c1")

    manager = FakeManager(on_turn=cancel_during_turn)
    await wake(_scheduler(repo, manager, deliverer))

    # reschedule_task saw a non-processing row and returned False.
    assert (await repo.get_task(task.id)).status == "completed"


async def test_failed_turn_reactivates_cron_but_fails_one_shot() -> None:
    repo = FakeTaskRepo()
    _wire(repo)

    async def boom() -> None:
        raise RuntimeError("turn broke")

    manager = FakeManager(on_turn=boom)
    one = await repo.create_task("c1", "once", now_in(TZ) - timedelta(seconds=1))
    rec = await repo.create_task(
        "c1", "again", now_in(TZ) - timedelta(seconds=1), cron_expr="*/5 * * * *"
    )

    await wake(_scheduler(repo, manager, FakeDeliverer()))

    assert (await repo.get_task(one.id)).status == "failed"
    assert (await repo.get_task(rec.id)).status == "active"


async def test_invalid_stored_cron_fails_task_no_reboot_loop() -> None:
    repo = FakeTaskRepo()
    _wire(repo)
    # A row whose cron is somehow invalid must not re-fire on every boot.
    task = await repo.create_task(
        "c1", "broken", now_in(TZ) - timedelta(seconds=1), cron_expr="not a cron"
    )

    await wake(_scheduler(repo, FakeManager(), FakeDeliverer()))

    assert (await repo.get_task(task.id)).status == "failed"


async def test_missing_conversation_is_dropped() -> None:
    repo = FakeTaskRepo()  # no conversation wired
    task = await repo.create_task("gone", "x", now_in(TZ) - timedelta(seconds=1))
    await wake(_scheduler(repo, FakeManager(), FakeDeliverer()))
    assert (await repo.get_task(task.id)).status == "completed"


def test_framing_adds_recurring_note() -> None:
    repo = FakeTaskRepo()
    sched = _scheduler(repo, FakeManager(), FakeDeliverer())

    one_shot = _task(repo, cron=None)
    recurring = _task(repo, cron="*/5 * * * *")
    one_framing = sched._framing_for(one_shot)
    rec_framing = sched._framing_for(recurring)

    assert "scheduled task" in one_framing.lower()
    assert "cancel_task" not in one_framing
    assert "cancel_task" in rec_framing
    assert recurring.id in rec_framing


def _task(repo, *, cron):
    from joshua_core.store.models import Task

    return Task(id="t9", conversation_id="c1", prompt="p", next_run_at=now_in(TZ), cron_expr=cron)


async def test_start_requeues_orphans_and_loop_fires() -> None:
    repo = FakeTaskRepo()
    _wire(repo)
    manager, deliverer = FakeManager(reply="up"), FakeDeliverer()
    # An orphaned 'processing' row from a previous crash, already due.
    task = await repo.create_task("c1", "recover me", now_in(TZ) - timedelta(seconds=1))
    await repo.set_task_status(task.id, "processing")

    sched = _scheduler(repo, manager, deliverer, tick_seconds=1)
    await sched.start()
    try:
        for _ in range(50):
            if deliverer.delivered:
                break
            await asyncio.sleep(0.02)
    finally:
        await sched.stop()

    assert deliverer.delivered == [("telegram:1", "up")]
    assert (await repo.get_task(task.id)).status == "completed"


# --- a one-time task whose time has passed ---------------------------------

WORKSPACE_CHANNEL = "workspace:aa623ede-3331-4637-8fe8-1f4555be55c4"


def _wire_workspace(repo: FakeTaskRepo) -> None:
    repo.add_channel(Channel(id=WORKSPACE_CHANNEL, channel_type="workspace"))
    repo.add_conversation(Conversation(id="w1", channel_id=WORKSPACE_CHANNEL, person_id="jake"))


async def _settled(repo: FakeTaskRepo, task_id: str) -> bool:
    """Wait for the loop to fire a task and settle its row."""
    for _ in range(100):
        task = await repo.get_task(task_id)
        if task is not None and task.status == "completed":
            return True
        await asyncio.sleep(0.02)
    return False


async def test_a_one_time_task_with_a_past_time_fires_on_the_next_wake() -> None:
    repo = FakeTaskRepo()
    _wire(repo)
    manager, deliverer = FakeManager(reply="here it is"), FakeDeliverer()
    # The time passed eight minutes ago: the next wake is the run.
    task = await repo.create_task("c1", "answer the job", now_in(TZ) - timedelta(minutes=8))

    sched = _scheduler(repo, manager, deliverer, tick_seconds=1)
    await sched.start()
    try:
        assert await _settled(repo, task.id)
        # Several more wakes: a completed row is never claimed again.
        await asyncio.sleep(0.1)
    finally:
        await sched.stop()

    assert len(manager.calls) == 1
    assert deliverer.delivered == [("telegram:1", "here it is")]


async def test_a_one_time_task_with_a_past_time_on_a_workspace_fires_once() -> None:
    repo = FakeTaskRepo()
    _wire_workspace(repo)
    manager, deliverer = FakeManager(reply="continuing the job"), FakeDeliverer()
    task = await repo.create_task(
        "w1",
        "call the tool that continues the job",
        now_in(TZ) - timedelta(minutes=8),
        owner_id="jake",
        delivery_channel_id=WORKSPACE_CHANNEL,
    )

    sched = _scheduler(repo, manager, deliverer, tick_seconds=1)
    await sched.start()
    try:
        assert await _settled(repo, task.id)
        await asyncio.sleep(0.1)
    finally:
        await sched.stop()

    assert len(manager.calls) == 1
    assert manager.calls[0]["channel_id"] == WORKSPACE_CHANNEL
    # A workspace thread is transcript-only: the turn ran, nothing was delivered.
    assert deliverer.delivered == []


async def test_a_slow_firing_does_not_stop_the_next_wake() -> None:
    repo = FakeTaskRepo()
    _wire(repo)
    _wire_workspace(repo)
    held = asyncio.Event()

    async def hold() -> None:
        if len(manager.calls) == 1:  # the first turn, the slow one
            await held.wait()

    manager, deliverer = FakeManager(reply="done", on_turn=hold), FakeDeliverer()
    slow = await repo.create_task("w1", "the long one", now_in(TZ) - timedelta(minutes=10))
    sched = _scheduler(repo, manager, deliverer, tick_seconds=1)
    await sched.start()
    try:
        # The slow turn is running; the task behind it comes due now.
        for _ in range(100):
            if manager.calls:
                break
            await asyncio.sleep(0.02)
        later = await repo.create_task("c1", "the quick one", now_in(TZ) - timedelta(seconds=1))

        assert await _settled(repo, later.id)
        assert (await repo.get_task(slow.id)).status == "processing"
        held.set()
        assert await _settled(repo, slow.id)
    finally:
        held.set()
        await sched.stop()

    assert deliverer.delivered == [("telegram:1", "done")]


async def test_each_wake_logs_the_due_count_and_the_task_ids(caplog) -> None:
    repo = FakeTaskRepo()
    _wire(repo)
    task = await repo.create_task("c1", "say it", now_in(TZ) - timedelta(seconds=1))

    with caplog.at_level("INFO"):
        await wake(_scheduler(repo, FakeManager(), FakeDeliverer()))

    wakes = [r for r in caplog.records if r.msg.get("message") == "scheduler wake"]
    assert [(w.msg["due"], w.msg["task_ids"]) for w in wakes] == [(1, [task.id])]
