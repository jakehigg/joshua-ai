"""Which conversations a history read reaches, and the privacy rule of a place.

A person's conversation is spread over the viewer, iMessage, Telegram, the
voice of a room, and many workspaces, so a search of one channel answers the
wrong question. The default scope of the ``history`` tools is therefore every
conversation the person who talks takes part in. One rule limits it, and it is
the rule of the place the turn runs in:

- a **shared place**, a group channel or a shared workspace, holds other
  people's words. A read there returns the rows of that place alone and never
  reaches the person's private history;
- a **private place**, a one-to-one channel or a personal workspace, reaches
  every one-to-one channel and personal workspace of that person, and no
  shared place.

So a shared place never leaks a private conversation, and a private place
never leaks a shared one. A caller can narrow the scope with the ``scope``
argument: ``here`` for the current conversation, or the slug or the id of one
personal workspace of the person.

``sessions`` is the one scope that reads the record of the subagent sessions
(``store/transcript.py``), and it reads this conversation alone, because the
session of a side job belongs to the thread that sent it. Every other scope
reads the messages only, so a session row reaches no other read.

``Repo.person_conversation_ids`` is the set of a person's private
conversations, and it leaves out a shared workspace thread already. The store
query takes the ids this module returns and nothing else, so a row of any
other conversation is never read.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# Scope: every conversation of the person (the default), this conversation,
# and the record of the subagent sessions of this conversation.
SCOPE_ALL = "all"
SCOPE_HERE = "here"
SCOPE_SESSIONS = "sessions"

# The ``session_mode`` of a shared place: a group channel, and the channel of a
# shared workspace (``store/db.py``, ``Repo.create_workspace``).
SHARED_SESSION_MODE = "shared"

# What the answer calls each scope.
HERE_LABEL = "this conversation"
SHARED_LABEL = "this shared conversation"
SESSIONS_LABEL = "the subagent sessions of this conversation"

# Why a read in a shared place does not widen.
SHARED_REFUSAL = (
    "This is a shared place, so I read the messages of this conversation only. "
    "Ask me in your own chat with me to search your whole history."
)
# Why a read in a private place does not reach a shared workspace.
SHARED_WORKSPACE_REFUSAL = (
    "A shared workspace holds other people's words, so I do not read it from "
    "here. Ask me inside that workspace."
)


@dataclass(frozen=True)
class HistoryScope:
    """The conversations of one read, what to call them, and a refusal.

    ``conversation_ids`` is empty when nothing can be read. ``error`` is the
    one sentence that says why, or None when the scope is simply empty.
    ``sessions`` is True for the one scope that reads the record of the
    subagent sessions, and it names this conversation alone.
    """

    conversation_ids: list[str]
    label: str
    error: str | None = None
    sessions: bool = False


def is_shared_place(channel: Any) -> bool:
    """True for a channel whose thread several people write in: a group
    channel, or the channel of a shared workspace."""
    return getattr(channel, "session_mode", "") == SHARED_SESSION_MODE


async def resolve_scope(deps: Any, scope: str | None) -> HistoryScope:
    """The conversations the turn in ``deps`` may read, for ``scope``."""
    asked = (scope or SCOPE_ALL).strip() or SCOPE_ALL
    here = str(deps.conversation.id)

    if asked == SCOPE_SESSIONS:
        # The record of a subagent session belongs to the thread that sent it,
        # so this scope is one conversation: another chat of the same person
        # and a group chat both find nothing of it.
        return HistoryScope([here], SESSIONS_LABEL, sessions=True)

    if is_shared_place(deps.channel):
        if asked in (SCOPE_ALL, SCOPE_HERE):
            return HistoryScope([here], SHARED_LABEL)
        return HistoryScope([], SHARED_LABEL, error=SHARED_REFUSAL)

    if asked == SCOPE_HERE:
        return HistoryScope([here], HERE_LABEL)

    person_id = deps.person_id or deps.conversation.person_id
    if not person_id:
        # No verified person, so there is no person's history to widen to.
        return HistoryScope([here], HERE_LABEL)

    if asked != SCOPE_ALL:
        return await _workspace_scope(deps, person_id, asked)

    ids = await deps.repo.person_conversation_ids(person_id)
    if here not in ids:
        ids = [*ids, here]
    return HistoryScope(ids, f"every conversation of {person_id}")


async def _workspace_scope(deps: Any, person_id: str, ref: str) -> HistoryScope:
    """The thread of one personal workspace of ``person_id``."""
    workspace = await deps.repo.find_workspace_for(person_id, ref)
    if workspace is None:
        return HistoryScope([], ref, error=f'I found no workspace "{ref}".')
    label = f"workspace {workspace.slug}"
    if workspace.shared:
        return HistoryScope([], label, error=SHARED_WORKSPACE_REFUSAL)
    # The read never creates a conversation: a workspace nobody has written in
    # has no thread, and the answer holds no message.
    found = await deps.repo.find_conversation(workspace.channel_id, workspace.owner)
    return HistoryScope([str(found.id)] if found is not None else [], label)
