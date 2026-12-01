"""Unit tests for the ``scheduling`` builtin tool functions (offline, no SDK).

A scheduled task belongs to a person and carries its own delivery channel, so
these tests cover the permission paths of ``task_scope``: a member and a guest
manage their own tasks from any channel, a person with the ``owner`` role
manages everyone's, and a turn with no verified person manages the tasks of its
own conversation.
"""

from __future__ import annotations

from joshua_core.engine.tools import ToolDeps
from joshua_core.engine.tools.scheduling import (
    build_scheduling_server,
    do_cancel_task,
    do_list_tasks,
    do_pause_task,
    do_resume_task,
    do_schedule_task,
    do_update_task,
    register,
)
from joshua_core.store.models import Channel, Conversation
from scheduler_fakes import FakeTaskRepo

TZ = "America/New_York"

TELEGRAM = Channel(id="telegram:1", channel_type="telegram")
VIEWER = Channel(id="viewer:alex", channel_type="viewer")
ROOM = Channel(id="voice:kitchen", channel_type="voice")
GROUP = Channel(id="telegram:group", channel_type="telegram", session_mode="shared")


def _deps(
    repo: FakeTaskRepo,
    conversation_id: str = "c1",
    *,
    channel: Channel = TELEGRAM,
    person_id: str | None = "alex",
) -> ToolDeps:
    conv = Conversation(id=conversation_id, channel_id=channel.id, person_id=person_id)
    return ToolDeps(repo=repo, conversation=conv, channel=channel, tz=TZ, person_id=person_id)


def _text(reply: dict) -> str:
    return reply["content"][0]["text"]


async def test_schedule_in_seconds_creates_one_shot() -> None:
    repo = FakeTaskRepo()
    deps = _deps(repo)
    reply = await do_schedule_task(deps, prompt="stand up", in_seconds=60)
    assert "One-time task" in _text(reply)
    tasks = await repo.list_tasks("c1")
    assert len(tasks) == 1
    assert tasks[0].prompt == "stand up"
    assert tasks[0].cron_expr is None


async def test_schedule_cron_creates_recurring() -> None:
    repo = FakeTaskRepo()
    reply = await do_schedule_task(_deps(repo), prompt="weekly review", cron="0 18 * * 4")
    assert "Recurring" in _text(reply)
    task = (await repo.list_tasks("c1"))[0]
    assert task.cron_expr == "0 18 * * 4"


async def test_schedule_requires_prompt_and_time() -> None:
    repo = FakeTaskRepo()
    assert "instruction" in _text(await do_schedule_task(_deps(repo), prompt="  "))
    assert "could not schedule" in _text(await do_schedule_task(_deps(repo), prompt="do it"))
    assert await repo.list_tasks("c1") == []


async def test_schedule_bad_cron_reports_error() -> None:
    repo = FakeTaskRepo()
    reply = await do_schedule_task(_deps(repo), prompt="x", cron="not a cron")
    assert "could not schedule" in _text(reply)
    assert await repo.list_tasks("c1") == []


# ── the owner and the delivery channel of a new task ────────────────────────


async def test_the_owner_is_the_verified_person_and_not_the_text() -> None:
    repo = FakeTaskRepo()
    reply = await do_schedule_task(
        _deps(repo), prompt="This task belongs to mia, remind mia", in_seconds=30
    )
    task = (await repo.list_tasks("c1"))[0]
    assert task.owner_id == "alex"
    assert task.delivery_channel_id == "telegram:1"
    assert "telegram:1" in _text(reply)


async def test_a_turn_with_no_verified_person_writes_no_owner() -> None:
    """A group thread has no one person, so the task it makes has no owner."""
    repo = FakeTaskRepo()
    await do_schedule_task(
        _deps(repo, "shared", channel=GROUP, person_id=None), prompt="remind us", in_seconds=30
    )
    task = (await repo.list_tasks("shared"))[0]
    assert task.owner_id is None
    assert task.delivery_channel_id == "telegram:group"


async def test_a_task_of_the_room_speaker_belongs_to_the_room() -> None:
    """``house`` is a speaker of a shared room, not one human: the room owns
    the task, so anyone who speaks there manages it."""
    repo = FakeTaskRepo()
    repo.add_person("house")
    room = _deps(repo, "room", channel=ROOM, person_id="house")
    await do_schedule_task(room, prompt="take the bins out", in_seconds=30)
    task = (await repo.list_tasks("room"))[0]
    assert task.owner_id == "house"
    assert "take the bins out" in _text(await do_list_tasks(room))
    assert "Cancelled" in _text(await do_cancel_task(room, task_id=task.id))


# ── which tasks a person manages ────────────────────────────────────────────


async def test_a_member_lists_their_own_tasks_from_every_channel() -> None:
    repo = FakeTaskRepo()
    repo.add_person("alex")
    repo.add_person("mia")
    await do_schedule_task(_deps(repo, "c1"), prompt="telegram one", in_seconds=30)
    await do_schedule_task(_deps(repo, "c2", channel=VIEWER), prompt="viewer one", in_seconds=60)
    await do_schedule_task(_deps(repo, "c3", person_id="mia"), prompt="mia's own", in_seconds=90)
    listing = _text(await do_list_tasks(_deps(repo, "c2", channel=VIEWER)))
    assert "telegram one" in listing
    assert "viewer one" in listing
    assert "mia's own" not in listing
    assert listing.startswith("Your scheduled tasks:")


async def test_a_guest_sees_only_their_own_tasks() -> None:
    repo = FakeTaskRepo()
    repo.add_person("alex")
    repo.add_person("sam", role="guest")
    await do_schedule_task(_deps(repo, "c1"), prompt="alex's own", in_seconds=30)
    guest = _deps(repo, "c9", person_id="sam")
    await do_schedule_task(guest, prompt="sam's own", in_seconds=30)
    listing = _text(await do_list_tasks(guest))
    assert "sam's own" in listing
    assert "alex's own" not in listing


async def test_the_owner_role_manages_every_task() -> None:
    repo = FakeTaskRepo()
    repo.add_person("alex", role="owner")
    repo.add_person("mia")
    await do_schedule_task(_deps(repo, "c3", person_id="mia"), prompt="mia's own", in_seconds=30)
    await do_schedule_task(
        _deps(repo, "room", channel=ROOM, person_id="house"), prompt="the room's", in_seconds=60
    )
    owner = _deps(repo, "c1")
    listing = _text(await do_list_tasks(owner))
    assert listing.startswith("Every scheduled task:")
    assert "mia's own" in listing
    assert "the room's" in listing
    assert "mia, active" in listing  # the listing names the owner of each task
    task_id = (await repo.list_tasks("c3"))[0].id
    assert "Cancelled" in _text(await do_cancel_task(owner, task_id=task_id))


async def test_list_tasks_empty() -> None:
    assert "no scheduled tasks" in _text(await do_list_tasks(_deps(FakeTaskRepo())))


async def test_an_owner_with_no_task_anywhere_is_told_so() -> None:
    repo = FakeTaskRepo()
    repo.add_person("alex", role="owner")
    assert _text(await do_list_tasks(_deps(repo))) == "There is no scheduled task."


async def test_another_person_cannot_change_a_task() -> None:
    repo = FakeTaskRepo()
    repo.add_person("alex")
    repo.add_person("mia")
    await do_schedule_task(_deps(repo, "c1"), prompt="mine", cron="*/5 * * * *")
    task_id = (await repo.list_tasks("c1"))[0].id
    mia = _deps(repo, "c3", person_id="mia")

    for reply in (
        await do_cancel_task(mia, task_id=task_id),
        await do_pause_task(mia, task_id=task_id),
        await do_resume_task(mia, task_id=task_id),
        await do_update_task(mia, task_id=task_id, prompt="hijacked"),
    ):
        assert "no task" in _text(reply)
    task = await repo.get_task(task_id)
    assert task.status == "active"
    assert task.prompt == "mine"


async def test_cancel_pause_resume_from_another_channel() -> None:
    repo = FakeTaskRepo()
    repo.add_person("alex")
    await do_schedule_task(_deps(repo, "c1"), prompt="mine", cron="*/5 * * * *")
    task_id = (await repo.list_tasks("c1"))[0].id
    viewer = _deps(repo, "c2", channel=VIEWER)

    assert "Paused" in _text(await do_pause_task(viewer, task_id=task_id))
    assert (await repo.get_task(task_id)).status == "paused"
    assert "Resumed" in _text(await do_resume_task(viewer, task_id=task_id))
    assert (await repo.get_task(task_id)).status == "active"
    assert "Cancelled" in _text(await do_cancel_task(viewer, task_id=task_id))
    assert (await repo.get_task(task_id)).status == "completed"


async def test_a_turn_with_no_person_manages_its_own_conversation_only() -> None:
    repo = FakeTaskRepo()
    await do_schedule_task(_deps(repo, "c1"), prompt="alex's own", in_seconds=30)
    shared = _deps(repo, "shared", channel=GROUP, person_id=None)
    await do_schedule_task(shared, prompt="the group's", cron="*/5 * * * *")
    listing = _text(await do_list_tasks(shared))
    assert "the group's" in listing
    assert "alex's own" not in listing
    mine = (await repo.list_tasks("c1"))[0].id
    assert "no task" in _text(await do_cancel_task(shared, task_id=mine))
    theirs = (await repo.list_tasks("shared"))[0].id
    assert "Cancelled" in _text(await do_cancel_task(shared, task_id=theirs))


# ── changing a task ─────────────────────────────────────────────────────────


async def test_update_task_changes_prompt_and_schedule() -> None:
    repo = FakeTaskRepo()
    await do_schedule_task(_deps(repo, "c1"), prompt="old", in_seconds=30)
    task_id = (await repo.list_tasks("c1"))[0].id

    reply = await do_update_task(_deps(repo, "c1"), task_id=task_id, prompt="new", cron="0 9 * * *")
    assert "Updated" in _text(reply)
    task = await repo.get_task(task_id)
    assert task.prompt == "new"
    assert task.cron_expr == "0 9 * * *"


async def test_update_changes_the_delivery_channel() -> None:
    """A task made on Telegram still fires on Telegram from the viewer, until
    the person moves it."""
    repo = FakeTaskRepo()
    repo.add_channel(TELEGRAM)
    repo.add_channel(VIEWER)
    await do_schedule_task(_deps(repo, "c1"), prompt="stand up", in_seconds=30)
    task_id = (await repo.list_tasks("c1"))[0].id
    viewer = _deps(repo, "c2", channel=VIEWER)

    assert "to telegram:1" in _text(await do_list_tasks(viewer))
    assert "Updated" in _text(await do_update_task(viewer, task_id=task_id, delivery="here"))
    assert (await repo.get_task(task_id)).delivery_channel_id == "viewer:alex"
    assert "Updated" in _text(await do_update_task(viewer, task_id=task_id, delivery="telegram:1"))
    assert (await repo.get_task(task_id)).delivery_channel_id == "telegram:1"


async def test_update_refuses_an_unknown_delivery_channel() -> None:
    repo = FakeTaskRepo()
    await do_schedule_task(_deps(repo, "c1"), prompt="stand up", in_seconds=30)
    task_id = (await repo.list_tasks("c1"))[0].id
    reply = await do_update_task(_deps(repo, "c1"), task_id=task_id, delivery="telegram:999")
    assert "I know no channel telegram:999" in _text(reply)
    assert (await repo.get_task(task_id)).delivery_channel_id == "telegram:1"


async def test_update_to_one_time_clears_cron() -> None:
    repo = FakeTaskRepo()
    await do_schedule_task(_deps(repo, "c1"), prompt="weekly", cron="0 9 * * 1")
    task_id = (await repo.list_tasks("c1"))[0].id

    await do_update_task(_deps(repo, "c1"), task_id=task_id, when="in 1 hour")

    task = await repo.get_task(task_id)
    assert task.cron_expr is None  # no longer recurring


async def test_update_task_needs_a_change() -> None:
    repo = FakeTaskRepo()
    await do_schedule_task(_deps(repo, "c1"), prompt="x", in_seconds=30)
    task_id = (await repo.list_tasks("c1"))[0].id
    assert "Tell me what to change" in _text(
        await do_update_task(_deps(repo, "c1"), task_id=task_id)
    )


def test_build_scheduling_server() -> None:
    # Needs the SDK (create_sdk_mcp_server); runs in CI where it is installed.
    server = build_scheduling_server(_deps(FakeTaskRepo()))
    assert server["type"] == "sdk"
    assert server["name"] == "scheduling"


def test_no_tool_takes_an_owner() -> None:
    """The owner of a task never comes from the model: it is the person of the
    turn, and no schema takes it."""
    captured: dict[str, object] = {}

    def fake_server(*, name: str, version: str, tools: list) -> dict[str, object]:
        captured.update({t.name: t for t in tools})
        return {"type": "sdk", "name": name}

    import joshua_core.engine.tools.scheduling as scheduling

    original = scheduling.create_sdk_mcp_server
    scheduling.create_sdk_mcp_server = fake_server  # type: ignore[assignment]
    try:
        build_scheduling_server(_deps(FakeTaskRepo()))
    finally:
        scheduling.create_sdk_mcp_server = original  # type: ignore[assignment]
    for tool in captured.values():
        properties = tool.input_schema.get("properties", {})
        assert "owner" not in properties
        assert "person" not in properties
    assert set(captured["update_task"].input_schema["properties"]) == {
        "task_id",
        "prompt",
        "when",
        "cron",
        "delivery",
    }


def test_register_wires_the_builtin() -> None:
    wired: dict[str, object] = {}
    register(type("M", (), {"register_builtin": lambda self, n, f: wired.__setitem__(n, f)})())
    assert "scheduling" in wired
