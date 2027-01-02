"""Frozen dataclasses that mirror the store rows.

Stdlib only, so they import without psycopg. Every field maps to a column. A
person's workspace is ``/data/people/<id>``, and the prompt profile comes from
the role and the chat kind.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any


@dataclass(frozen=True)
class Channel:
    """An addressable endpoint core can hear from or speak to.

    ``id`` is namespaced, e.g. ``telegram:123456789``.
    """

    id: str
    channel_type: str
    display_name: str | None = None
    default_person_id: str | None = None
    config: dict[str, Any] = field(default_factory=dict)
    # 'per_person' (DMs) or 'shared' (group chats, speaker-labelled).
    session_mode: str = "per_person"
    created_at: datetime | None = None


@dataclass(frozen=True)
class Person:
    """A member, an owner, or a guest. The roster mirrors ``people``."""

    id: str
    display_name: str
    role: str = "member"  # member | owner | guest
    created_at: datetime | None = None


@dataclass(frozen=True)
class Conversation:
    """One (channel, person) thread. Carries the SDK session for resume.

    ``person_id`` is None for unidentified turns.
    """

    id: str
    channel_id: str
    person_id: str | None
    sdk_session_id: str | None = None
    last_active_at: datetime | None = None
    # Most recent physical channel a turn ran on; the scheduler delivers here.
    last_channel_id: str | None = None
    # Date the current SDK session started; the phase 4 daily rollover reads it.
    session_started_on: date | None = None
    # The server label the SDK session ran on. None is ``anthropic``. A session
    # from another server is not resumed.
    inference_endpoint: str | None = None


@dataclass(frozen=True)
class ConversationRead:
    """What one person has read of one conversation.

    ``last_read_turn_id`` is the id of the newest transcript row they have
    seen; the rows after it are their unread ones. A shared workspace holds one
    row for each of its people, so each of them has a mark of their own.
    """

    person_id: str
    conversation_id: str
    last_read_turn_id: int = 0
    last_read_at: datetime | None = None


@dataclass(frozen=True)
class Task:
    """An agent-schedulable task. One live row per task.

    ``owner_id`` is whose task it is: the person of the turn that made it. It
    can name a speaker of a shared room as well as one human.
    ``conversation_id`` is the thread the fired turn runs in, and
    ``delivery_channel_id`` is where the reply goes; None falls back to the
    channel of the conversation.
    """

    id: str
    conversation_id: str
    prompt: str
    next_run_at: datetime
    owner_id: str | None = None
    delivery_channel_id: str | None = None
    cron_expr: str | None = None
    status: str = "active"  # active | paused | completed | failed | processing
    last_run_at: datetime | None = None
    last_error: str | None = None
    created_at: datetime | None = None


# The kinds of item a workspace links to.
WORKSPACE_ITEM_KINDS = (
    "document",
    "artifact",
    "plan",
    "wiki",
    "tasks_project",
    "task",
    "assignment",
    "developer_task",
    "pr",
    "link",
    "file",
    "repo",
)
# The state of a ``repo`` item: the work still touches the repository, or it
# does not any more.
WORKSPACE_REPO_STATES = ("live", "retired")
WORKSPACE_REPO_LIVE = "live"
WORKSPACE_NOTIFY = ("none", "questions", "questions+finishes")
WORKSPACE_STATUSES = ("active", "paused", "archived")


@dataclass(frozen=True)
class WorkspaceTemplate:
    """The whole setup of a new workspace, as an admin writes it.

    A person picks a template in the new workspace dialog and the workspace
    starts with this setup (``joshua_core.workspace_templates``). ``name`` is
    short and unique, and a workspace keeps it in its ``template`` column. A
    repository and the notes may hold the placeholder ``{person}``, which
    becomes the id of the person who makes the workspace. ``notify`` is None
    for "the default of the instance", and ``agent``, ``title`` and ``notes``
    are empty for "none".
    """

    id: str
    name: str
    description: str = ""
    agent: str = ""
    servers: tuple[str, ...] = ()
    repositories: tuple[str, ...] = ()
    notes: str = ""
    notify: str | None = None
    title: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True)
class Workspace:
    """One place in Chat for a large piece of work. The thread of a workspace is
    the conversation of the channel ``workspace:<id>``."""

    id: str
    slug: str
    title: str
    owner: str
    goal: str = ""
    # The notes a workspace held before they became a document. Only the
    # migration of ``joshua_core.workspace_notes`` reads it; the notes of a
    # workspace are the body of its notes document.
    notes: str = ""
    servers: tuple[str, ...] = ()
    # None keeps the model of the chat job.
    model: str | None = None
    notify: str = "none"
    # The agent of this workspace: the slug of a ``wiki/agents/<slug>.md`` file
    # of kind ``workspace`` (``joshua_core.agents``), or ``""`` for none. It
    # sets the words and the tools of the thread.
    agent: str = ""
    status: str = "active"
    # The name of the template this workspace was made from, or ``""``. The
    # workspace holds a copy of that setup, so a later change of the template
    # leaves it as it is, and a delete of the template leaves this name.
    template: str = ""
    # A shared workspace is one thread that several people write in. ``members``
    # holds the ids beside the owner, and they never change after the create.
    shared: bool = False
    members: tuple[str, ...] = ()
    created_at: datetime | None = None
    updated_at: datetime | None = None
    # When something last happened in the thread: every transcript row of it
    # stamps this, whoever wrote it. ``updated_at`` is the last edit of the
    # row, so the list of the threads orders by this one.
    last_activity_at: datetime | None = None
    # When the workspace was closed, and None while it is not: the change of
    # the status to ``archived`` stamps it, and a change away from ``archived``
    # clears it (store/repo.py).
    archived_at: datetime | None = None

    @property
    def channel_id(self) -> str:
        return f"workspace:{self.id}"

    @property
    def people(self) -> tuple[str, ...]:
        """Everyone who reaches this workspace: the owner, then the members."""
        return (self.owner, *self.members)


@dataclass(frozen=True)
class WorkspaceJob:
    """One long job of a workspace: the row behind the running charm of its chat.

    A job is written when it starts and ended when it ends
    (``joshua_core.workspace_jobs``), so the charm survives a restart of core.
    ``kind`` says what kind of job it is, for the match of an end and for the
    log, and it never reaches a screen. ``ref`` is the id of the job in its own
    service, or ``""``. ``label`` is the line the charm says. ``outcome`` is
    ``done`` or ``failed`` once it has ended, and ``detail`` says why a job
    failed.
    """

    id: str
    workspace_id: str
    kind: str
    ref: str = ""
    label: str = ""
    started_at: datetime | None = None
    ended_at: datetime | None = None
    outcome: str | None = None
    detail: str = ""

    @property
    def running(self) -> bool:
        return self.ended_at is None


@dataclass(frozen=True)
class WorkspaceItem:
    """One link of a workspace: a document, a plan, a page, an outside link.

    A ``repo`` item is a repository of the work: ``ref`` is the address,
    ``title`` the role it plays ("core", "cluster config"), and ``state``
    whether it is ``live`` or ``retired``. The developer tools of a workspace
    are checked against these items.
    """

    id: str
    workspace_id: str
    kind: str
    ref: str
    title: str
    url: str | None = None
    added_by: str = "agent"
    added_at: datetime | None = None
    pinned: bool = False
    # False for an item that came from normal chat and that the workspace has
    # not yet seen in its block.
    seen: bool = True
    # What this item is to the workspace, when it is not just a link: ``notes``
    # marks the notes document (``joshua_core.workspace_notes``). None for
    # every other item.
    role: str | None = None
    # ``live`` or ``retired`` for a ``repo`` item. None for every other one.
    state: str | None = None
