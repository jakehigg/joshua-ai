"""What a context provider already put in front of a session.

The text of a context provider joins the prompt of the turn, and the prompt
stays in the SDK session until the session ends. A provider that sends the
same text on every turn pays for it once per turn, and every copy counts
against the context cap. A ``SessionMemo`` lets a provider send a piece once
per session and only a short line, or nothing, after that.

The memo is a map from a conversation to a dict of ``key -> fingerprint``. It
follows the session, not the process:

- A turn with ``fresh_session`` (a first turn, a reset, the context cap, a
  daily rollover) starts from an empty dict, so the provider sends everything.
- A restart of core empties the memo, so the first turn after it sends
  everything again. That costs one full turn and needs no stored state.
- The provider commits the new dict with ``commit``, which runs only after the
  turn succeeded. A failed turn commits nothing, and the next turn sends again
  what the failed one sent.
"""

from __future__ import annotations

import hashlib
from typing import Any


def fingerprint(text: str) -> str:
    """A short, stable hash of ``text``."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class SessionMemo:
    """One provider's record of what each session already holds."""

    def __init__(self) -> None:
        self._sent: dict[str, dict[str, str]] = {}

    def seen(self, ctx: Any) -> dict[str, str]:
        """A copy of what the session of ``ctx`` already holds, empty for a
        fresh session or a conversation this process has not served."""
        if getattr(ctx, "fresh_session", False):
            # A new session holds nothing: forget the record of the old one,
            # also when the provider sends nothing on this turn.
            self.commit(ctx, {})
            return {}
        return dict(self._sent.get(ctx.conversation.id, {}))

    def commit(self, ctx: Any, state: dict[str, str]) -> None:
        """Record ``state`` for the session of ``ctx`` once the turn succeeds."""
        conversation_id = ctx.conversation.id
        after_turn = getattr(ctx, "after_turn", None)
        if after_turn is None:
            return

        async def done() -> None:
            self._sent[conversation_id] = state

        after_turn.append(done)

    def forget(self, conversation_id: str) -> None:
        """Drop the record of one conversation."""
        self._sent.pop(conversation_id, None)
