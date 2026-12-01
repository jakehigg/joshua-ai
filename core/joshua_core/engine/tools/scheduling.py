"""In-process ``scheduling`` tool server: schedule and manage a person's tasks.

A scheduled task belongs to a person, not to a channel. ``schedule_task``
writes the owner from the verified person of the turn (``deps.person_id``),
never from the message text, and keeps the channel that made the task as the
delivery channel: where the fired turn goes. So a person makes a task on
Telegram, lists and changes it from the viewer, and the firing still arrives on
Telegram.

``task_scope`` is the one permission check of this server:

- a person with the ``owner`` role manages the tasks of everyone;
- any other person, a member and a guest alike, manages the tasks they own and
  no one else's, on every channel;
- a turn with no verified person manages the tasks of its own conversation
  alone. A scheduled firing of a thread that no person owns, a shared
  workspace for one, is such a turn, so a recurring task there still stops
  itself.

The owner of a task is a person id, and a speaker of a shared room is one of
them: a task that a room's voice speaker makes belongs to that speaker, so the
room manages it and no single human does.

``schedule_task`` takes either a one-time time (``when``/``in_seconds``) or a
recurring ``cron`` expression; the other tools list, cancel, pause, resume, or
update a task by id. Times are read in the configured timezone (``deps.tz``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from joshua_shared.config import is_owner
from joshua_shared.log import get_logger

from joshua_core.engine.agent import create_sdk_mcp_server, tool
from joshua_core.engine.cron import compute_next_cron, now_in, parse_when
from joshua_core.engine.tools import ToolDeps
from joshua_core.store.models import Task
from joshua_core.store.repo import WORKSPACE_CHANNEL_TYPE

logger = get_logger("tools.scheduling")

# A cancelled task leaves the active set the same way a completed one does; the
# status vocabulary has no separate "cancelled" state.
CANCELLED_STATUS = "completed"

# The value of ``delivery`` that means "the channel of this turn".
DELIVERY_HERE = "here"


@dataclass(frozen=True)
class TaskScope:
    """The tasks one turn may read and change.

    ``every`` is the scope of a person with the ``owner`` role. ``owner_id`` is
    the scope of any other person: their own tasks, wherever they made them.
    ``conversation_id`` is the scope of a turn with no verified person.
    """

    every: bool = False
    owner_id: str | None = None
    conversation_id: str | None = None


async def task_scope(deps: ToolDeps) -> TaskScope:
    """Which tasks the turn in ``deps`` manages. The module docstring has the
    rule."""
    person = await deps.repo.get_person(deps.person_id) if deps.person_id else None
    if person is not None and is_owner(person.role):
        return TaskScope(every=True)
    if deps.person_id:
        return TaskScope(owner_id=deps.person_id)
    return TaskScope(conversation_id=deps.conversation.id)


def _reply(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}]}


def _fmt(when: datetime) -> str:
    return when.strftime("%A, %B %d, %Y at %I:%M %p %Z").strip()


def _resolve_time(
    deps: ToolDeps, *, when: str | None, cron: str | None, in_seconds: int | None
) -> tuple[datetime, str | None]:
    """Return ``(next_run_at, cron_expr)`` from the caller's time arguments.

    Raises ``ValueError`` when no time is given or a value cannot be read.
    """
    now = now_in(deps.tz)
    if cron:
        return compute_next_cron(cron, now, deps.tz), cron
    if in_seconds is not None:
        return now + timedelta(seconds=max(0, int(in_seconds))), None
    if when:
        return parse_when(when, deps.tz, now), None
    raise ValueError("give a time: 'when', 'in_seconds', or 'cron'")


async def _delivery_target(deps: ToolDeps, delivery: str) -> str:
    """The channel id that ``delivery`` names. Raises ``ValueError`` for a
    channel the store does not hold."""
    value = (delivery or "").strip()
    if value == DELIVERY_HERE:
        return deps.channel.id
    if await deps.repo.get_channel(value) is not None:
        return value
    raise ValueError(
        f"I know no channel {value}. Say '{DELIVERY_HERE}' for the channel we are "
        "talking on, or give a channel id such as telegram:12345."
    )


async def do_schedule_task(
    deps: ToolDeps,
    *,
    prompt: str,
    when: str | None = None,
    cron: str | None = None,
    in_seconds: int | None = None,
) -> dict[str, Any]:
    """Create a task owned by the person of the turn, delivered to this
    channel."""
    prompt = (prompt or "").strip()
    if not prompt:
        return _reply("I need the instruction to run when the task fires.")
    try:
        next_run_at, cron_expr = _resolve_time(deps, when=when, cron=cron, in_seconds=in_seconds)
    except ValueError as exc:
        return _reply(f"I could not schedule that: {exc}")

    task = await deps.repo.create_task(
        deps.conversation.id,
        prompt,
        next_run_at,
        cron_expr,
        owner_id=deps.person_id,
        delivery_channel_id=deps.channel.id,
    )
    logger.info(
        {
            "message": "task scheduled",
            "task_id": task.id,
            "conversation_id": deps.conversation.id,
            "owner_id": deps.person_id,
            "delivery_channel_id": deps.channel.id,
            "recurring": bool(cron_expr),
        }
    )
    kind = f"Recurring (`{cron_expr}`)" if cron_expr else "One-time"
    return _reply(
        f"{kind} task {task.id} set. Next run: {_fmt(next_run_at)}. It fires on {deps.channel.id}."
    )


def _task_line(task: Task, *, with_owner: bool) -> str:
    cadence = f"cron `{task.cron_expr}`" if task.cron_expr else "one-time"
    who = f"{task.owner_id or 'no owner'}, " if with_owner else ""
    where = f" to {task.delivery_channel_id}" if task.delivery_channel_id else ""
    return (
        f"- {task.id} ({who}{task.status}, {cadence}) next "
        f"{_fmt(task.next_run_at)}{where}: {task.prompt}"
    )


async def do_list_tasks(deps: ToolDeps) -> dict[str, Any]:
    """List the active and paused tasks of the turn's scope."""
    scope = await task_scope(deps)
    if scope.every:
        tasks = await deps.repo.list_tasks()
    elif scope.owner_id:
        tasks = await deps.repo.list_tasks_for_owner(scope.owner_id)
    else:
        tasks = await deps.repo.list_tasks(scope.conversation_id)
    if not tasks:
        return _reply(
            "There is no scheduled task." if scope.every else "You have no scheduled tasks."
        )
    head = "Every scheduled task:" if scope.every else "Your scheduled tasks:"
    lines = [_task_line(task, with_owner=scope.every) for task in tasks]
    return _reply(head + "\n" + "\n".join(lines))


async def _set_status(deps: ToolDeps, task_id: str, status: str) -> bool:
    scope = await task_scope(deps)
    return await deps.repo.set_task_status(
        task_id,
        status,
        scope.conversation_id,
        owner_id=scope.owner_id,
    )


async def do_cancel_task(deps: ToolDeps, *, task_id: str) -> dict[str, Any]:
    ok = await _set_status(deps, task_id, CANCELLED_STATUS)
    return _reply(f"Cancelled task {task_id}." if ok else _not_yours(task_id))


async def do_pause_task(deps: ToolDeps, *, task_id: str) -> dict[str, Any]:
    ok = await _set_status(deps, task_id, "paused")
    return _reply(f"Paused task {task_id}." if ok else _not_yours(task_id))


async def do_resume_task(deps: ToolDeps, *, task_id: str) -> dict[str, Any]:
    ok = await _set_status(deps, task_id, "active")
    return _reply(f"Resumed task {task_id}." if ok else _not_yours(task_id))


async def do_update_task(
    deps: ToolDeps,
    *,
    task_id: str,
    prompt: str | None = None,
    when: str | None = None,
    cron: str | None = None,
    delivery: str | None = None,
) -> dict[str, Any]:
    next_run_at: datetime | None = None
    cron_expr: str | None = None
    delivery_channel_id: str | None = None
    try:
        if cron:
            next_run_at, cron_expr = _resolve_time(deps, when=None, cron=cron, in_seconds=None)
        elif when:
            next_run_at, _ = _resolve_time(deps, when=when, cron=None, in_seconds=None)
            cron_expr = ""  # switching to a one-time time clears the cron schedule
        if delivery:
            delivery_channel_id = await _delivery_target(deps, delivery)
    except ValueError as exc:
        return _reply(f"I could not update that: {exc}")
    new_prompt = prompt.strip() if prompt else None
    if new_prompt is None and next_run_at is None and delivery_channel_id is None:
        return _reply("Tell me what to change: a new prompt, time, cron, or delivery channel.")
    scope = await task_scope(deps)
    ok = await deps.repo.update_task(
        task_id,
        prompt=new_prompt,
        cron_expr=cron_expr,
        next_run_at=next_run_at,
        conversation_id=scope.conversation_id,
        delivery_channel_id=delivery_channel_id,
        owner_id=scope.owner_id,
    )
    return _reply(f"Updated task {task_id}." if ok else _not_yours(task_id))


def _not_yours(task_id: str) -> str:
    return f"I found no task {task_id} that you can manage."


# --- server ----------------------------------------------------------------

_SCHEDULE_SCHEMA = {
    "type": "object",
    "properties": {
        "prompt": {
            "type": "string",
            "description": "The instruction to carry out when the task fires.",
        },
        "when": {
            "type": "string",
            "description": (
                "A one-time time: 'in 30 minutes', '2026-08-27 09:00', '9:00am', "
                "or 'tomorrow 07:30'. Read in the configured timezone."
            ),
        },
        "in_seconds": {
            "type": "integer",
            "description": "A one-time delay in seconds from now.",
        },
        "cron": {
            "type": "string",
            "description": (
                "A five-field cron expression (minute hour day-of-month month "
                "day-of-week) for a recurring task, e.g. '0 18 * * 4'."
            ),
        },
    },
    "required": ["prompt"],
}

_TASK_ID_SCHEMA = {
    "type": "object",
    "properties": {"task_id": {"type": "string", "description": "The task id."}},
    "required": ["task_id"],
}

_UPDATE_SCHEMA = {
    "type": "object",
    "properties": {
        "task_id": {"type": "string", "description": "The task id."},
        "prompt": {"type": "string", "description": "A new instruction."},
        "when": {"type": "string", "description": "A new one-time time."},
        "cron": {"type": "string", "description": "A new cron expression."},
        "delivery": {
            "type": "string",
            "description": (
                "Where the fired turn goes: 'here' for the channel of this "
                "conversation, or a channel id such as 'telegram:12345'."
            ),
        },
    },
    "required": ["task_id"],
}


def build_scheduling_server(deps: ToolDeps) -> Any:
    """Build the in-process ``scheduling`` MCP server bound to one turn."""

    @tool(
        "schedule_task",
        "Schedule an instruction to run later, once or on a cron schedule. Give a "
        "'prompt' and exactly one of 'when', 'in_seconds', or 'cron'. The task "
        "belongs to the person of this turn, and it fires on this channel until "
        "they change the delivery with update_task."
        + (
            " In a workspace the task runs in the workspace, and nothing it writes reaches "
            "the person. Tell it to call send_to_normal_chat if the person should see the result."
            if deps.channel.channel_type == WORKSPACE_CHANNEL_TYPE
            else ""
        ),
        _SCHEDULE_SCHEMA,
    )
    async def schedule_task(args: dict[str, Any]) -> dict[str, Any]:
        return await do_schedule_task(
            deps,
            prompt=args.get("prompt", ""),
            when=args.get("when") or None,
            cron=args.get("cron") or None,
            in_seconds=args.get("in_seconds"),
        )

    @tool(
        "list_tasks",
        "List the scheduled tasks of the person of this turn, from every channel. "
        "A person with the owner role gets the tasks of everyone.",
        {},
    )
    async def list_tasks(_args: dict[str, Any]) -> dict[str, Any]:
        return await do_list_tasks(deps)

    @tool("cancel_task", "Cancel a scheduled task by id.", _TASK_ID_SCHEMA)
    async def cancel_task(args: dict[str, Any]) -> dict[str, Any]:
        return await do_cancel_task(deps, task_id=args.get("task_id", ""))

    @tool(
        "pause_task", "Pause a scheduled task so it does not fire until resumed.", _TASK_ID_SCHEMA
    )
    async def pause_task(args: dict[str, Any]) -> dict[str, Any]:
        return await do_pause_task(deps, task_id=args.get("task_id", ""))

    @tool("resume_task", "Resume a paused task.", _TASK_ID_SCHEMA)
    async def resume_task(args: dict[str, Any]) -> dict[str, Any]:
        return await do_resume_task(deps, task_id=args.get("task_id", ""))

    @tool(
        "update_task",
        "Change a task's prompt, time, cron schedule, or delivery channel.",
        _UPDATE_SCHEMA,
    )
    async def update_task(args: dict[str, Any]) -> dict[str, Any]:
        return await do_update_task(
            deps,
            task_id=args.get("task_id", ""),
            prompt=args.get("prompt") or None,
            when=args.get("when") or None,
            cron=args.get("cron") or None,
            delivery=args.get("delivery") or None,
        )

    return create_sdk_mcp_server(
        name="scheduling",
        version="1.0.0",
        tools=[schedule_task, list_tasks, cancel_task, pause_task, resume_task, update_task],
    )


def register(manager: Any) -> None:
    """Wire the ``scheduling`` builtin into the conversation manager."""
    manager.register_builtin("scheduling", build_scheduling_server)
