"""Data-access layer. All SQL lives here; callers take and return dataclasses.

The resolution primitives (``get_channel``, ``get_person_by_handle``,
``get_or_create_conversation``) turn a platform event into a
(channel, person, conversation) triple. This module owns the storage; the
channel adapters own the platform-specific policy.

Three tables have their SQL elsewhere, and ``Repo`` holds each as an attribute.
``settings`` encrypts a secret value, so its four methods live beside that
encryption, in ``store/settings.py`` (``repo.settings``).
``push_subscriptions`` lives beside the sender that writes its failures, in
``store/push.py`` (``repo.push_subscriptions``), and ``notify_prefs`` beside
the modes it holds, in ``store/notify.py`` (``repo.notify_prefs``).
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import unquote
from uuid import UUID, uuid4

import psycopg
from joshua_shared.log import get_logger
from psycopg.types.json import Json

from joshua_core.store.db import Database
from joshua_core.store.models import (
    Channel,
    Conversation,
    ConversationRead,
    Person,
    Task,
    Workspace,
    WorkspaceItem,
    WorkspaceJob,
    WorkspaceTemplate,
)
from joshua_core.store.notify import NotifyStore
from joshua_core.store.push import PushStore
from joshua_core.store.settings import SettingsStore
from joshua_core.store.transcript import (
    BLANK_CHARS,
    FAILED_STATUS,
    HEADLINE_OPTIONS,
    MAX_RESULT_CHARS,
    PRUNED_RESULT,
    ROLE_TOOL,
    SILENT_REPLY,
    SUB_DIRECTION,
    TOOL_RESULT_DAYS,
    TS_CONFIG,
    TranscriptHit,
    TranscriptPage,
    TranscriptRow,
    cut_to,
    decode_cursor,
    page_rows,
    prune_before,
    read_directions,
    session_meta,
    source_label,
)
from joshua_core.store.usage_events import UsageEvent

logger = get_logger("store.repo")

# The most rows one ``transcript_page`` call returns.
TRANSCRIPT_PAGE_MAX = 200

# The channel type of a workspace thread. Its channel id is ``workspace:<id>``.
WORKSPACE_CHANNEL_TYPE = "workspace"
# The ``meta.source`` of a transcript row that normal chat wrote into a
# workspace thread. ``meta.seen`` is False until a block has shown the row.
FROM_CHAT_SOURCE = "normal_chat"
# The ``meta.source`` of the row that holds the text of a push notification,
# written into the conversation the notification came from.
NOTIFICATION_SOURCE = "notification"
# The ``meta.source`` of the row that says a subagent of this thread is
# running, with its brief. No turn runs for it.
SUBAGENT_SOURCE = "subagent"
# The columns that ``update_workspace`` may change. The notes are not one of
# them: they live in the notes document (``joshua_core.workspace_notes``), and
# the ``notes`` column holds only what a workspace had before that document,
# which the migration copies into it.
WORKSPACE_FIELDS = ("title", "goal", "servers", "model", "notify", "agent", "status")
# The columns that ``update_workspace_template`` may change. The name is one of
# them: an admin renames a template, and a workspace keeps the name it was made
# with (``joshua_core.workspace_templates``).
WORKSPACE_TEMPLATE_FIELDS = (
    "name",
    "description",
    "agent",
    "servers",
    "repositories",
    "notes",
    "notify",
    "title",
)
_SLUG_MAX = 48
# The namespace of a shared workspace in a link and in a ref: a shared one is
# ``shared/<slug>``, a personal one ``<owner>/<slug>``. No person may hold this
# id, so the two namespaces never collide.
SHARED_NAMESPACE = "shared"


# Slugs that a route of /v1/workspaces uses.
RESERVED_SLUGS = frozenset({"options", "templates"})


# The id of the only row of ``auth_import_marker``: the one-time import of the
# viewer passwords into ``auth_secret``.
AUTH_IMPORT_MARKER_ID = "viewer_passwords"


class SlugTaken(Exception):
    """A shared workspace already holds this slug. The slug of a shared
    workspace is one for everyone, so the create fails instead of adding a
    number."""

    def __init__(self, slug: str) -> None:
        super().__init__(f"the slug {slug} is taken")
        self.slug = slug


def slugify(title: str) -> str:
    """A lower-case slug of ``title``: letters and digits, joined by ``-``."""
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:_SLUG_MAX].strip("-")
    slug = slug or "workspace"
    # ``options`` and ``templates`` are routes of /v1/workspaces, so no
    # workspace may take either name.
    return f"{slug}-1" if slug in RESERVED_SLUGS else slug


def _channel(row: dict[str, Any]) -> Channel:
    return Channel(
        id=row["id"],
        channel_type=row["channel_type"],
        display_name=row.get("display_name"),
        default_person_id=row.get("default_person_id"),
        config=row.get("config") or {},
        session_mode=row.get("session_mode") or "per_person",
        created_at=row.get("created_at"),
    )


def _person(row: dict[str, Any]) -> Person:
    return Person(
        id=row["id"],
        display_name=row["display_name"],
        role=row.get("role") or "member",
        created_at=row.get("created_at"),
    )


def _conversation(row: dict[str, Any]) -> Conversation:
    return Conversation(
        id=str(row["id"]),
        channel_id=row["channel_id"],
        person_id=row.get("person_id"),
        sdk_session_id=row.get("sdk_session_id"),
        last_active_at=row.get("last_active_at"),
        last_channel_id=row.get("last_channel_id"),
        session_started_on=row.get("session_started_on"),
        inference_endpoint=row.get("inference_endpoint"),
    )


def _conversation_read(row: dict[str, Any]) -> ConversationRead:
    return ConversationRead(
        person_id=row["person_id"],
        conversation_id=str(row["conversation_id"]),
        last_read_turn_id=int(row.get("last_read_turn_id") or 0),
        last_read_at=row.get("last_read_at"),
    )


def _task(row: dict[str, Any]) -> Task:
    return Task(
        id=str(row["id"]),
        conversation_id=str(row["conversation_id"]),
        prompt=row["prompt"],
        next_run_at=row["next_run_at"],
        owner_id=row.get("owner_id"),
        delivery_channel_id=row.get("delivery_channel_id"),
        cron_expr=row.get("cron_expr"),
        status=row.get("status") or "active",
        last_run_at=row.get("last_run_at"),
        last_error=row.get("last_error"),
        created_at=row.get("created_at"),
    )


def _workspace_template(row: dict[str, Any]) -> WorkspaceTemplate:
    return WorkspaceTemplate(
        id=str(row["id"]),
        name=row["name"],
        description=row.get("description") or "",
        agent=row.get("agent") or "",
        servers=tuple(row.get("servers") or ()),
        repositories=tuple(row.get("repositories") or ()),
        notes=row.get("notes") or "",
        notify=row.get("notify") or None,
        title=row.get("title") or "",
        created_at=row.get("created_at"),
        updated_at=row.get("updated_at"),
    )


def _workspace(row: dict[str, Any]) -> Workspace:
    return Workspace(
        id=str(row["id"]),
        slug=row["slug"],
        title=row["title"],
        owner=row["owner"],
        goal=row.get("goal") or "",
        notes=row.get("notes") or "",
        servers=tuple(row.get("servers") or ()),
        model=row.get("model"),
        notify=row.get("notify") or "none",
        agent=row.get("agent") or "",
        status=row.get("status") or "active",
        template=row.get("template") or "",
        shared=bool(row.get("shared")),
        members=tuple(row.get("members") or ()),
        created_at=row.get("created_at"),
        updated_at=row.get("updated_at"),
        last_activity_at=row.get("last_activity_at"),
        archived_at=row.get("archived_at"),
    )


# The sort key of a job row that carries no start time, which no stored row
# does: it stands before every other one.
_OLDEST = datetime(1970, 1, 1, tzinfo=UTC)


def _workspace_job(row: dict[str, Any]) -> WorkspaceJob:
    return WorkspaceJob(
        id=str(row["id"]),
        workspace_id=str(row["workspace_id"]),
        kind=row["kind"],
        ref=row.get("ref") or "",
        label=row.get("label") or "",
        started_at=row.get("started_at"),
        ended_at=row.get("ended_at"),
        outcome=row.get("outcome") or None,
        detail=row.get("detail") or "",
    )


def _workspace_item(row: dict[str, Any]) -> WorkspaceItem:
    return WorkspaceItem(
        id=str(row["id"]),
        workspace_id=str(row["workspace_id"]),
        kind=row["kind"],
        ref=row["ref"],
        title=row.get("title") or "",
        url=row.get("url"),
        added_by=row.get("added_by") or "agent",
        added_at=row.get("added_at"),
        pinned=bool(row.get("pinned")),
        seen=bool(row.get("seen", True)),
        role=row.get("role") or None,
        state=row.get("state") or None,
    )


class Repo:
    def __init__(self, db: Database):
        self._db = db
        # The settings table, with its own SQL and its encryption.
        self.settings = SettingsStore(db)
        # The push subscriptions, with their own SQL beside the sender.
        self.push_subscriptions = PushStore(db)
        # When Joshua may notify one person of one workspace.
        self.notify_prefs = NotifyStore(db)

    @property
    def _pool(self):
        assert self._db.pool is not None, "Database not connected"
        return self._db.pool

    # --- channels ----------------------------------------------------------

    async def get_channel(self, channel_id: str) -> Channel | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM channels WHERE id = %s", (channel_id,))
            row = await cur.fetchone()
        return _channel(row) if row else None

    async def _find_channels(
        self,
        *,
        channel_type: str,
        session_mode: str,
        default_person_id: str | None = None,
    ) -> list[Channel]:
        sql = "SELECT * FROM channels WHERE channel_type = %s AND session_mode = %s"
        args: list[Any] = [channel_type, session_mode]
        if default_person_id is not None:
            sql += " AND default_person_id = %s"
            args.append(default_person_id)
        sql += " ORDER BY id"
        async with self._pool.connection() as conn:
            cur = await conn.execute(sql, tuple(args))
            rows = await cur.fetchall()
        return [_channel(r) for r in rows]

    async def resolve_channel(self, ref: str) -> Channel | None:
        """Resolve a channel reference to a live Channel row.

        The DB is the source of truth for channels (real ones auto-create on
        first inbound), so config and tools never hardcode platform chat ids.
        Accepts a literal id or a logical reference:

          - literal id            e.g. ``telegram:-1001234567890``
          - ``<type>:group``      the shared (group) channel of that type
          - ``<type>:dm:<person>``  that person's per-person channel of that type

        Returns ``None`` if nothing matches.
        """
        # 1) Literal id.
        ch = await self.get_channel(ref)
        if ch is not None:
            return ch

        # 2) Logical forms.
        parts = ref.split(":")
        if len(parts) == 2 and parts[1] == "group":
            matches = await self._find_channels(channel_type=parts[0], session_mode="shared")
            if len(matches) > 1:
                logger.warning(
                    {
                        "message": "ambiguous group ref; using first by id",
                        "ref": ref,
                        "candidates": [c.id for c in matches],
                    }
                )
            return matches[0] if matches else None
        if len(parts) == 3 and parts[1] == "dm":
            matches = await self._find_channels(
                channel_type=parts[0], session_mode="per_person", default_person_id=parts[2]
            )
            if len(matches) > 1:
                logger.warning(
                    {
                        "message": "ambiguous dm ref; using first by id",
                        "ref": ref,
                        "candidates": [c.id for c in matches],
                    }
                )
            return matches[0] if matches else None
        return None

    async def upsert_channel(
        self,
        channel_id: str,
        channel_type: str,
        display_name: str | None = None,
        default_person_id: str | None = None,
        config: dict[str, Any] | None = None,
        session_mode: str = "per_person",
    ) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                """
                INSERT INTO channels (id, channel_type, display_name,
                                      default_person_id, config, session_mode)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    channel_type = EXCLUDED.channel_type,
                    display_name = EXCLUDED.display_name,
                    default_person_id = EXCLUDED.default_person_id,
                    config = EXCLUDED.config,
                    session_mode = EXCLUDED.session_mode
                """,
                (
                    channel_id,
                    channel_type,
                    display_name,
                    default_person_id,
                    Json(config or {}),
                    session_mode,
                ),
            )

    # --- people ------------------------------------------------------------

    async def get_person(self, person_id: str) -> Person | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM people WHERE id = %s", (person_id,))
            row = await cur.fetchone()
        return _person(row) if row else None

    async def list_people(self) -> list[Person]:
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM people ORDER BY id")
            rows = await cur.fetchall()
        return [_person(r) for r in rows]

    async def upsert_person(self, person_id: str, display_name: str, role: str = "member") -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                """
                INSERT INTO people (id, display_name, role)
                VALUES (%s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    display_name = EXCLUDED.display_name,
                    role = EXCLUDED.role
                """,
                (person_id, display_name, role),
            )

    async def get_person_by_handle(self, channel_type: str, handle: str) -> Person | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT p.* FROM people p
                JOIN person_handles h ON h.person_id = p.id
                WHERE h.channel_type = %s AND h.handle = %s
                """,
                (channel_type, handle),
            )
            row = await cur.fetchone()
        return _person(row) if row else None

    async def list_person_handles(self, channel_type: str) -> list[tuple[str, str]]:
        """All (handle, person_id) pairs for a channel type."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "SELECT handle, person_id FROM person_handles "
                "WHERE channel_type = %s ORDER BY handle",
                (channel_type,),
            )
            rows = await cur.fetchall()
        return [(r["handle"], r["person_id"]) for r in rows]

    async def upsert_person_handle(self, channel_type: str, handle: str, person_id: str) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                """
                INSERT INTO person_handles (channel_type, handle, person_id)
                VALUES (%s, %s, %s)
                ON CONFLICT (channel_type, handle) DO UPDATE SET person_id = EXCLUDED.person_id
                """,
                (channel_type, handle, person_id),
            )

    async def handles_for_person(self, person_id: str) -> list[tuple[str, str]]:
        """All (channel_type, handle) pairs for a person, ordered."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "SELECT channel_type, handle FROM person_handles "
                "WHERE person_id = %s ORDER BY channel_type, handle",
                (person_id,),
            )
            rows = await cur.fetchall()
        return [(r["channel_type"], r["handle"]) for r in rows]

    async def remove_person(self, person_id: str) -> bool:
        """Mark a person ``removed`` and drop their handles. Keeps the row and its
        transcripts. Returns False when no such person exists."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "UPDATE people SET role = 'removed' WHERE id = %s", (person_id,)
            )
            if cur.rowcount == 0:
                return False
            await conn.execute("DELETE FROM person_handles WHERE person_id = %s", (person_id,))
        return True

    # --- auth secrets ------------------------------------------------------

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[psycopg.AsyncConnection]:
        """One connection and one transaction, for a caller that writes several
        rows all or none.

        Pass the connection to each method that takes ``conn``; a method called
        without one takes its own connection and commits on its own. An error
        inside the block rolls the whole block back.
        """
        async with self._pool.connection() as conn, conn.transaction():
            yield conn

    @asynccontextmanager
    async def _connection(
        self, conn: psycopg.AsyncConnection | None
    ) -> AsyncIterator[psycopg.AsyncConnection]:
        """The caller's connection, or one of our own."""
        if conn is not None:
            yield conn
            return
        async with self._pool.connection() as own:
            yield own

    async def get_auth_secret(
        self, person_id: str, *, conn: psycopg.AsyncConnection | None = None
    ) -> str | None:
        """The bcrypt hash of a person's secret, or None when they have none.

        This is the one method that reads a hash. Nothing puts it in an answer:
        ``joshua_core.auth_api`` compares it and returns a boolean.
        """
        async with self._connection(conn) as c:
            cur = await c.execute(
                "SELECT secret_hash FROM auth_secret WHERE person_id = %s", (person_id,)
            )
            row = await cur.fetchone()
        return row["secret_hash"] if row else None

    async def set_auth_secret(
        self, person_id: str, secret_hash: str, *, conn: psycopg.AsyncConnection | None = None
    ) -> None:
        """Store the hash of a person's secret, and bump ``updated_at``."""
        async with self._connection(conn) as c:
            await c.execute(
                """
                INSERT INTO auth_secret (person_id, secret_hash)
                VALUES (%s, %s)
                ON CONFLICT (person_id) DO UPDATE SET
                    secret_hash = EXCLUDED.secret_hash,
                    updated_at = now()
                """,
                (person_id, secret_hash),
            )

    async def delete_auth_secret(self, person_id: str) -> bool:
        """Drop a person's secret. False when they had none."""
        async with self._pool.connection() as conn:
            cur = await conn.execute("DELETE FROM auth_secret WHERE person_id = %s", (person_id,))
        return cur.rowcount > 0

    async def list_auth_person_ids(self) -> list[str]:
        """The ids of the people who have a secret, ordered. A person with no
        secret is absent."""
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT person_id FROM auth_secret ORDER BY person_id")
            rows = await cur.fetchall()
        return [r["person_id"] for r in rows]

    async def get_auth_updated_at(self, person_id: str) -> datetime | None:
        """When a person's secret last changed, or None when they have none.

        The viewer stamps its session cookie with this time, so a changed
        secret signs out every cookie that carries the old one.
        """
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "SELECT updated_at FROM auth_secret WHERE person_id = %s", (person_id,)
            )
            row = await cur.fetchone()
        return row["updated_at"] if row else None

    async def get_auth_import_marker(
        self, *, conn: psycopg.AsyncConnection | None = None
    ) -> dict[str, Any] | None:
        """The marker row of the one-time import of the secrets, or None when
        the import has not run."""
        async with self._connection(conn) as c:
            cur = await c.execute(
                "SELECT * FROM auth_import_marker WHERE id = %s", (AUTH_IMPORT_MARKER_ID,)
            )
            return await cur.fetchone()

    async def set_auth_import_marker(
        self, rows_written: int, *, conn: psycopg.AsyncConnection | None = None
    ) -> None:
        """Mark the one-time import done, with the number of rows it wrote."""
        async with self._connection(conn) as c:
            await c.execute(
                """
                INSERT INTO auth_import_marker (id, rows_written)
                VALUES (%s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    done_at = now(),
                    rows_written = EXCLUDED.rows_written
                """,
                (AUTH_IMPORT_MARKER_ID, rows_written),
            )

    # --- inbound message ids ----------------------------------------------

    async def claim_message(
        self, key: str, ttl_seconds: int, *, conn: psycopg.AsyncConnection | None = None
    ) -> bool:
        """Claim an inbound message for one turn. True for the first claim.

        A claim of the same key inside ``ttl_seconds`` is False: the message
        already started a turn. The rows are in the database, so the answer
        holds across a restart of core. Expired rows are deleted first, so an
        old key can be claimed again and the table stays small.
        """
        async with self._connection(conn) as c:
            await c.execute(
                "DELETE FROM turn_message_seen WHERE seen_at < now() - make_interval(secs => %s)",
                (ttl_seconds,),
            )
            cur = await c.execute(
                """
                INSERT INTO turn_message_seen (key) VALUES (%s)
                ON CONFLICT (key) DO NOTHING
                RETURNING key
                """,
                (key,),
            )
            return await cur.fetchone() is not None

    # --- the hold of a chat thread -----------------------------------------

    async def hold_message(
        self,
        *,
        hold_id: str,
        channel: str,
        person_id: str,
        text: str,
        attachments: list[dict[str, Any]] | None = None,
        max_held: int,
    ) -> dict[str, Any] | None:
        """Write one waiting message of a thread, or None when the thread
        already holds ``max_held`` of them.

        The count and the insert are one statement, so two calls at once
        cannot take the same last place.
        """
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                INSERT INTO held_message (id, channel, person_id, text, attachments)
                SELECT %s, %s, %s, %s, %s
                WHERE (
                    SELECT count(*) FROM held_message
                    WHERE channel = %s AND person_id = %s AND state = 'waiting'
                ) < %s
                RETURNING *
                """,
                (
                    hold_id,
                    channel,
                    person_id,
                    text,
                    Json(attachments or []),
                    channel,
                    person_id,
                    max_held,
                ),
            )
            return await cur.fetchone()

    async def return_held_message(
        self,
        *,
        hold_id: str,
        channel: str,
        person_id: str,
        text: str,
    ) -> dict[str, Any]:
        """Give the message of a failed turn back to its thread, as a dropped
        message of the hold.

        It waits for no turn: a client reads it once, with its full text, and
        one action sends it again. The size cap of the hold does not apply,
        because the message was sent once already.
        """
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                INSERT INTO held_message (id, channel, person_id, text, state)
                VALUES (%s, %s, %s, %s, 'dropped')
                RETURNING *
                """,
                (hold_id, channel, person_id, text),
            )
            row = await cur.fetchone()
            assert row is not None
            return row

    async def held_messages(self, channel: str, person_id: str) -> list[dict[str, Any]]:
        """The messages a thread holds, oldest first."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT * FROM held_message
                WHERE channel = %s AND person_id = %s AND state = 'waiting'
                ORDER BY held_at, id
                """,
                (channel, person_id),
            )
            return list(await cur.fetchall())

    async def delete_held_message(self, channel: str, person_id: str, hold_id: str) -> bool:
        """Take one waiting message of a thread back, before it goes. False
        when the hold has no such message."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                DELETE FROM held_message
                WHERE id = %s AND channel = %s AND person_id = %s AND state = 'waiting'
                RETURNING id
                """,
                (hold_id, channel, person_id),
            )
            return await cur.fetchone() is not None

    async def take_held_messages(self, channel: str, person_id: str) -> list[dict[str, Any]]:
        """Empty the hold of a thread and return what was in it, oldest first.

        The delete and the read are one statement, so two callers never send
        the same held message twice.
        """
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                DELETE FROM held_message
                WHERE channel = %s AND person_id = %s AND state = 'waiting'
                RETURNING *
                """,
                (channel, person_id),
            )
            rows = list(await cur.fetchall())
        return sorted(rows, key=lambda row: (row["held_at"], row["id"]))

    async def take_next_held_message(self, channel: str) -> dict[str, Any] | None:
        """Take the oldest waiting message of a chat thread, or None when none
        waits.

        The message may be of any person who writes in that thread: a shared
        workspace is one thread of everyone, and its queue is one queue. The
        drain of a thread calls this at the end of each of its turns. The
        delete and the read are one statement, so two drains never run the same
        message twice.
        """
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                DELETE FROM held_message WHERE id = (
                    SELECT id FROM held_message
                    WHERE channel = %s AND state = 'waiting'
                    ORDER BY held_at, id
                    LIMIT 1
                    FOR UPDATE SKIP LOCKED
                )
                RETURNING *
                """,
                (channel,),
            )
            return await cur.fetchone()

    async def held_channels(self) -> list[str]:
        """Every chat thread with a waiting message, by channel.

        The start of core reads it to drain a hold that was waiting when core
        stopped: no turn of that thread is left to end.
        """
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT DISTINCT channel FROM held_message
                WHERE state = 'waiting'
                ORDER BY channel
                """
            )
            return [row["channel"] for row in await cur.fetchall()]

    async def drop_aged_held_messages(self, channel: str, person_id: str, max_age_s: float) -> int:
        """Mark dropped every waiting message of a thread whose age limit ran
        out, and return how many. A dropped row keeps its full text until a
        client reads it."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                UPDATE held_message SET state = 'dropped'
                WHERE channel = %s AND person_id = %s AND state = 'waiting'
                  AND waiting_since < now() - make_interval(secs => %s)
                """,
                (channel, person_id, max_age_s),
            )
            return cur.rowcount

    async def take_dropped_held_messages(
        self, channel: str, person_id: str
    ) -> list[dict[str, Any]]:
        """The dropped messages of a thread, oldest first, once: the read
        deletes them, so a client is told of each one time, with its text."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                DELETE FROM held_message
                WHERE channel = %s AND person_id = %s AND state = 'dropped'
                RETURNING *
                """,
                (channel, person_id),
            )
            rows = list(await cur.fetchall())
        return sorted(rows, key=lambda row: (row["held_at"], row["id"]))

    async def wake_held_messages(self, channel: str, person_id: str) -> None:
        """Start the age limit of the hold of a thread again: a turn of that
        thread has ended, so what waited for it now waits for the next one."""
        async with self._pool.connection() as conn:
            await conn.execute(
                """
                UPDATE held_message SET waiting_since = now()
                WHERE channel = %s AND person_id = %s AND state = 'waiting'
                """,
                (channel, person_id),
            )

    # --- conversations -----------------------------------------------------

    async def _select_conversation(
        self, channel_id: str, person_id: str | None
    ) -> dict[str, Any] | None:
        async with self._pool.connection() as conn:
            if person_id is None:
                cur = await conn.execute(
                    "SELECT * FROM conversations WHERE channel_id = %s AND person_id IS NULL",
                    (channel_id,),
                )
            else:
                cur = await conn.execute(
                    "SELECT * FROM conversations WHERE channel_id = %s AND person_id = %s",
                    (channel_id, person_id),
                )
            return await cur.fetchone()

    async def get_or_create_conversation(
        self, channel_id: str, person_id: str | None
    ) -> Conversation:
        row = await self._select_conversation(channel_id, person_id)
        if row:
            return _conversation(row)
        try:
            async with self._pool.connection() as conn:
                cur = await conn.execute(
                    """
                    INSERT INTO conversations (channel_id, person_id)
                    VALUES (%s, %s)
                    RETURNING *
                    """,
                    (channel_id, person_id),
                )
                row = await cur.fetchone()
            return _conversation(row)
        except psycopg.errors.UniqueViolation:
            # Concurrent create lost the race — re-read the winner.
            row = await self._select_conversation(channel_id, person_id)
            assert row is not None
            return _conversation(row)

    async def find_conversation(
        self, channel_id: str, person_id: str | None
    ) -> Conversation | None:
        """The conversation for ``(channel_id, person_id)``, or None. It never
        creates one. A None ``person_id`` finds the channel's group conversation."""
        row = await self._select_conversation(channel_id, person_id)
        return _conversation(row) if row else None

    async def person_conversation_ids(self, person_id: str) -> list[str]:
        """The ids of the conversations of one person: their own threads.

        A thread of a shared workspace is one thread of several people and
        belongs to none of them: it has no ``person_id``, and the join on
        ``workspaces`` leaves it out a second time, so it is never in a
        person's scope. ``history_api`` reads this for the scope of a worker.
        """
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT c.id FROM conversations c
                LEFT JOIN workspaces w ON c.channel_id = 'workspace:' || w.id::text
                WHERE c.person_id = %s AND NOT COALESCE(w.shared, false)
                ORDER BY c.id
                """,
                (person_id,),
            )
            rows = await cur.fetchall()
        return [str(row["id"]) for row in rows]

    async def get_conversation(self, conversation_id: str) -> Conversation | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "SELECT * FROM conversations WHERE id = %s", (conversation_id,)
            )
            row = await cur.fetchone()
        return _conversation(row) if row else None

    async def set_sdk_session(
        self,
        conversation_id: str,
        session_id: str,
        last_channel_id: str | None = None,
        inference_endpoint: str | None = None,
    ) -> None:
        """Store the SDK session of a conversation and the server it ran on."""
        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE conversations SET sdk_session_id = %s, last_active_at = now(), "
                "last_channel_id = COALESCE(%s, last_channel_id), "
                "inference_endpoint = %s WHERE id = %s",
                (session_id, last_channel_id, inference_endpoint, conversation_id),
            )

    async def touch_conversation(
        self, conversation_id: str, last_channel_id: str | None = None
    ) -> None:
        if last_channel_id is not None:
            async with self._pool.connection() as conn:
                await conn.execute(
                    "UPDATE conversations SET last_active_at = now(), "
                    "last_channel_id = %s WHERE id = %s",
                    (last_channel_id, conversation_id),
                )
            return
        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE conversations SET last_active_at = now() WHERE id = %s",
                (conversation_id,),
            )

    async def rollover_sessions(self, today: date) -> int:
        """Drop the SDK session of every conversation not started on ``today``.

        Sets ``sdk_session_id = NULL`` and ``session_started_on = today`` for each
        conversation whose ``session_started_on`` is before ``today`` or never
        stamped. The next turn starts a fresh SDK session; continuity comes from
        the profile and recent posts in the system prompt. A workspace
        conversation is skipped: its block and its context cap give it
        continuity. Returns the row count.
        """
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "UPDATE conversations SET sdk_session_id = NULL, session_started_on = %s "
                "WHERE (session_started_on IS NULL OR session_started_on < %s) "
                "AND channel_id NOT LIKE 'workspace:%%'",
                (today, today),
            )
            return cur.rowcount

    # --- read state --------------------------------------------------------

    async def conversation_read(
        self, person_id: str, conversation_id: str
    ) -> ConversationRead | None:
        """What this person has read of this conversation, or None when they
        have read nothing of it."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "SELECT * FROM conversation_reads WHERE person_id = %s AND conversation_id = %s",
                (person_id, conversation_id),
            )
            row = await cur.fetchone()
        return _conversation_read(row) if row else None

    async def mark_conversation_read(
        self, person_id: str, conversation_id: str, last_read_turn_id: int
    ) -> ConversationRead:
        """Mark this conversation read up to ``last_read_turn_id`` (the id of a
        transcript row) for this person, and return the row.

        The mark never moves back: a smaller id than the stored one leaves it
        where it is and only stamps the time. A shared workspace holds one row
        for each of its people, so one person reading the thread leaves the
        others' marks alone.
        """
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                INSERT INTO conversation_reads (person_id, conversation_id, last_read_turn_id)
                VALUES (%s, %s, %s)
                ON CONFLICT (person_id, conversation_id) DO UPDATE
                SET last_read_turn_id = GREATEST(
                        conversation_reads.last_read_turn_id, EXCLUDED.last_read_turn_id
                    ),
                    last_read_at = now()
                RETURNING *
                """,
                (person_id, conversation_id, max(0, last_read_turn_id)),
            )
            row = await cur.fetchone()
        assert row is not None
        return _conversation_read(row)

    async def unread_counts(
        self, person_id: str, conversation_ids: Collection[str]
    ) -> dict[str, int]:
        """How many rows of each of these conversations this person has not
        read: the rows after their ``last_read_turn_id``, and every row of a
        conversation they have read nothing of. A conversation with nothing
        unread is not in the answer.

        A row this person wrote is never counted: the count is what somebody
        else said, Joshua or another person of a shared thread. The author of
        an incoming row is its ``meta.speaker``, the person who wrote it, and
        the person of the conversation when the row carries no speaker, as a
        thread of one person has one writer.

        The rows counted are the ones a thread shows, as ``transcript_page``
        gives them: a reply that says nothing and the record of a subagent
        session are both left out.
        """
        ids = [str(i) for i in conversation_ids]
        if not ids:
            return {}
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT t.conversation_id AS conversation_id, count(*) AS unread
                FROM transcript t
                JOIN conversations c ON c.id = t.conversation_id
                LEFT JOIN people me ON me.id = %s
                LEFT JOIN conversation_reads r
                    ON r.conversation_id = t.conversation_id AND r.person_id = %s
                WHERE t.conversation_id = ANY(%s::uuid[])
                  AND t.id > COALESCE(r.last_read_turn_id, 0)
                  AND t.direction <> %s
                  AND NOT (t.direction = 'out' AND btrim(t.content, %s) IN ('', %s))
                  AND NOT (
                      t.direction = 'in'
                      AND (CASE
                              WHEN t.meta->>'speaker' IS NULL THEN c.person_id = me.id
                              ELSE t.meta->>'speaker' = me.display_name
                           END) IS TRUE
                  )
                GROUP BY t.conversation_id
                """,
                (person_id, person_id, ids, SUB_DIRECTION, BLANK_CHARS, SILENT_REPLY),
            )
            rows = await cur.fetchall()
        return {str(r["conversation_id"]): int(r["unread"]) for r in rows}

    # --- tasks -------------------------------------------------------------

    async def create_task(
        self,
        conversation_id: str,
        prompt: str,
        next_run_at: datetime,
        cron_expr: str | None = None,
        *,
        owner_id: str | None = None,
        delivery_channel_id: str | None = None,
    ) -> Task:
        """Write one task. ``owner_id`` is whose task it is, and
        ``delivery_channel_id`` is where the fired turn goes."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                INSERT INTO tasks
                    (conversation_id, prompt, cron_expr, next_run_at, owner_id,
                     delivery_channel_id)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING *
                """,
                (
                    conversation_id,
                    prompt,
                    cron_expr,
                    next_run_at,
                    owner_id,
                    delivery_channel_id,
                ),
            )
            row = await cur.fetchone()
        return _task(row)

    async def get_task(self, task_id: str) -> Task | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM tasks WHERE id = %s", (task_id,))
            row = await cur.fetchone()
        return _task(row) if row else None

    async def list_tasks(
        self, conversation_id: str | None = None, include_inactive: bool = False
    ) -> list[Task]:
        clauses = []
        params: list[Any] = []
        if conversation_id:
            clauses.append("conversation_id = %s")
            params.append(conversation_id)
        if not include_inactive:
            clauses.append("status IN ('active', 'paused')")
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        async with self._pool.connection() as conn:
            cur = await conn.execute(f"SELECT * FROM tasks{where} ORDER BY next_run_at", params)
            rows = await cur.fetchall()
        return [_task(r) for r in rows]

    async def list_tasks_for_owner(self, owner_id: str | None) -> list[Task]:
        """The active and paused tasks of one owner, on every channel.

        A task belongs to the person who made it and not to the channel, so
        this is the task list a person sees wherever they talk. None gives the
        tasks that no person owns, such as a task of a group thread.
        """
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT * FROM tasks
                WHERE owner_id IS NOT DISTINCT FROM %s
                  AND status IN ('active', 'paused')
                ORDER BY next_run_at
                """,
                (owner_id,),
            )
            rows = await cur.fetchall()
        return [_task(r) for r in rows]

    # --- snapshots ---------------------------------------------------------

    async def list_snapshot_results(self) -> list[dict[str, Any]]:
        """Every ``snapshot_result`` row, by name."""
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM snapshot_result ORDER BY name")
            return list(await cur.fetchall())

    async def get_snapshot_result(self, name: str) -> dict[str, Any] | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM snapshot_result WHERE name = %s", (name,))
            return await cur.fetchone()

    async def save_snapshot_success(
        self, name: str, person_id: str | None, fetched_at: datetime, text: str, sha256: str
    ) -> None:
        """Keep a good output: replace the text and clear the failures."""
        async with self._pool.connection() as conn:
            await conn.execute(
                """
                INSERT INTO snapshot_result
                    (name, person_id, fetched_at, ok, text, sha256, failures, last_error)
                VALUES (%s, %s, %s, TRUE, %s, %s, 0, NULL)
                ON CONFLICT (name) DO UPDATE SET
                    person_id = EXCLUDED.person_id, fetched_at = EXCLUDED.fetched_at,
                    ok = TRUE, text = EXCLUDED.text, sha256 = EXCLUDED.sha256,
                    failures = 0, last_error = NULL
                """,
                (name, person_id, fetched_at, text, sha256),
            )

    async def save_snapshot_failure(self, name: str, person_id: str | None, error: str) -> int:
        """Count one failed call and keep the last good text. Returns the
        failures in a row."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                INSERT INTO snapshot_result (name, person_id, ok, failures, last_error)
                VALUES (%s, %s, FALSE, 1, %s)
                ON CONFLICT (name) DO UPDATE SET
                    ok = FALSE, failures = snapshot_result.failures + 1,
                    last_error = EXCLUDED.last_error
                RETURNING failures
                """,
                (name, person_id, error),
            )
            row = await cur.fetchone()
        return int(row["failures"]) if row else 1

    async def claim_due_tasks(self, now: datetime, limit: int = 25) -> list[Task]:
        """Atomically grab due tasks so a slow turn can't double-fire.

        Marks claimed rows 'processing' under SKIP LOCKED; the scheduler resets
        them to active/completed after running.
        """
        async with self._pool.connection() as conn:
            async with conn.transaction():
                cur = await conn.execute(
                    """
                    SELECT * FROM tasks
                    WHERE status = 'active' AND next_run_at <= %s
                    ORDER BY next_run_at
                    LIMIT %s
                    FOR UPDATE SKIP LOCKED
                    """,
                    (now, limit),
                )
                rows = await cur.fetchall()
                if rows:
                    ids = [r["id"] for r in rows]
                    await conn.execute(
                        "UPDATE tasks SET status = 'processing' WHERE id = ANY(%s)",
                        (ids,),
                    )
        return [_task(r) for r in rows]

    async def reschedule_task(
        self, task_id: str, next_run_at: datetime, error: str | None = None
    ) -> bool:
        """Re-arm a recurring task for its next run.

        Only rescheduled if the task is still 'processing' — if the agent moved
        it out of that state during the run (cancel -> 'completed', pause ->
        'paused'), that change is durable. Returns True if the row was
        rescheduled.
        """
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                UPDATE tasks
                SET status = 'active', next_run_at = %s, last_run_at = now(), last_error = %s
                WHERE id = %s AND status = 'processing'
                """,
                (next_run_at, error[:2000] if error else None, task_id),
            )
            return cur.rowcount > 0

    async def reset_processing(self) -> int:
        """Re-queue tasks stuck in 'processing' (e.g. process died mid-run)."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "UPDATE tasks SET status = 'active' WHERE status = 'processing'"
            )
            return cur.rowcount

    async def complete_task(self, task_id: str) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE tasks SET status = 'completed', last_run_at = now() WHERE id = %s",
                (task_id,),
            )

    async def fail_task(self, task_id: str, error: str, reactivate: bool) -> None:
        status = "active" if reactivate else "failed"
        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE tasks SET status = %s, last_run_at = now(), last_error = %s WHERE id = %s",
                (status, error[:2000], task_id),
            )

    async def set_task_status(
        self,
        task_id: str,
        status: str,
        conversation_id: str | None = None,
        *,
        owner_id: str | None = None,
    ) -> bool:
        """Set a task's status, optionally only if it belongs to an owner or a
        conversation.

        The agent-facing tools pass the scope of the turn: ``owner_id`` for the
        person who talks, so they change their own tasks from any channel, and
        ``conversation_id`` for a turn with no person. Both None changes the
        task whoever owns it, which only a person with the ``owner`` role may
        ask for.
        """
        clauses = ["id = %s"]
        params: list[Any] = [status, task_id]
        if owner_id:
            clauses.append("owner_id = %s")
            params.append(owner_id)
        if conversation_id:
            clauses.append("conversation_id = %s")
            params.append(conversation_id)
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                f"UPDATE tasks SET status = %s WHERE {' AND '.join(clauses)}", params
            )
            return cur.rowcount > 0

    async def update_task(
        self,
        task_id: str,
        prompt: str | None = None,
        cron_expr: str | None = None,
        next_run_at: datetime | None = None,
        conversation_id: str | None = None,
        *,
        delivery_channel_id: str | None = None,
        owner_id: str | None = None,
    ) -> bool:
        sets = []
        params: list[Any] = []
        if prompt is not None:
            sets.append("prompt = %s")
            params.append(prompt)
        if cron_expr is not None:
            sets.append("cron_expr = %s")
            params.append(cron_expr or None)
        if next_run_at is not None:
            sets.append("next_run_at = %s")
            params.append(next_run_at)
        if delivery_channel_id is not None:
            sets.append("delivery_channel_id = %s")
            params.append(delivery_channel_id)
        if not sets:
            return False
        # Owner- and conversation-scoped for the same reason as set_task_status.
        clauses = ["id = %s"]
        params.append(task_id)
        if owner_id:
            clauses.append("owner_id = %s")
            params.append(owner_id)
        if conversation_id:
            clauses.append("conversation_id = %s")
            params.append(conversation_id)
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                f"UPDATE tasks SET {', '.join(sets)} WHERE {' AND '.join(clauses)}",
                params,
            )
            return cur.rowcount > 0

    # --- transcript --------------------------------------------------------

    async def add_transcript(
        self,
        conversation_id: str,
        direction: str,
        content: str,
        status: str = "ok",
        meta: dict[str, Any] | None = None,
        activity: bool = True,
    ) -> int:
        """Insert one transcript row and return its id.

        A row of a workspace thread is activity in that workspace, so it
        stamps ``last_activity_at`` there: a person writing, Joshua answering,
        a row that normal chat injected, the text of a notification. The
        second statement matches the conversation to the workspace of its
        channel, so a conversation of any other channel touches no row. The
        stamp is what the list of the threads orders by, and it leaves the rest
        of the workspace, ``updated_at`` with it, as it was.

        ``activity`` false writes the row and no stamp. A row of a subagent
        session takes it: the record of a side job is not activity of the
        thread, so the list of the threads stays where it was while one runs.
        """
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                INSERT INTO transcript (conversation_id, direction, content, status, meta)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id
                """,
                (conversation_id, direction, content, status, Json(meta or {})),
            )
            row = await cur.fetchone()
            if activity:
                await conn.execute(
                    """
                    UPDATE workspaces w SET last_activity_at = now()
                    FROM conversations c
                    WHERE c.id = %s AND c.channel_id = 'workspace:' || w.id::text
                    """,
                    (conversation_id,),
                )
        return int(row["id"])

    async def recent_transcripts(self, since: datetime) -> list[dict[str, Any]]:
        """All transcript rows since ``since``, ordered for grouping by conversation."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT conversation_id, direction, content, status, meta, created_at
                FROM transcript
                WHERE created_at >= %s
                ORDER BY conversation_id, created_at
                """,
                (since,),
            )
            rows = await cur.fetchall()
        return [
            {
                "conversation_id": str(r["conversation_id"]),
                "direction": r["direction"],
                "content": r["content"],
                "status": r.get("status") or "ok",
                "meta": r.get("meta") or {},
                "created_at": r.get("created_at"),
            }
            for r in rows
        ]

    async def transcript_tail(self, conversation_id: str, limit: int = 40) -> list[dict[str, Any]]:
        """The last ``limit`` transcript rows for a conversation, oldest-first.

        The record of a subagent session is not one of them: it is the work of
        another session, and a session of the conversation reads it with the
        ``history`` tools or not at all."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT * FROM (
                    SELECT direction, content, status, meta, created_at
                    FROM transcript
                    WHERE conversation_id = %s AND direction <> %s
                    ORDER BY created_at DESC
                    LIMIT %s
                ) t ORDER BY created_at ASC
                """,
                (conversation_id, SUB_DIRECTION, limit),
            )
            rows = await cur.fetchall()
        return [
            {
                "direction": r["direction"],
                "content": r["content"],
                "status": r.get("status") or "ok",
                "meta": r.get("meta") or {},
                "created_at": r.get("created_at"),
            }
            for r in rows
        ]

    async def conversation_sources(self, conversation_ids: Collection[str]) -> dict[str, str]:
        """The name of the place of each conversation in ``conversation_ids``.

        A search over several conversations names the source of each row, so
        the reader knows where it was said. ``store.transcript.source_label``
        builds each name. A conversation that the store does not hold is not
        in the answer.
        """
        ids = [str(i) for i in conversation_ids]
        if not ids:
            return {}
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT c.id, ch.channel_type, ch.display_name AS channel_name,
                       w.title AS workspace_title, w.slug AS workspace_slug
                FROM conversations c
                LEFT JOIN channels ch ON ch.id = c.channel_id
                LEFT JOIN workspaces w ON c.channel_id = 'workspace:' || w.id::text
                WHERE c.id = ANY(%s::uuid[])
                """,
                (ids,),
            )
            rows = await cur.fetchall()
        return {str(row["id"]): source_label(row) for row in rows}

    async def search_transcript(
        self,
        conversation_ids: Collection[str],
        query: str,
        *,
        limit: int,
        sessions: bool = False,
    ) -> list[TranscriptHit]:
        """Word search over the visible rows of ``conversation_ids``, newest first.

        A row of any other conversation is never returned. An empty
        collection or an empty query returns ``[]``. ``query`` is web search
        syntax (``websearch_to_tsquery``): words, ``"a phrase"``, ``or``,
        ``-word``.

        With ``sessions`` the rows of the subagent sessions of those
        conversations are searched too, and each hit names its session and its
        role. Without it, no session row ever comes back.
        """
        ids = list(conversation_ids)
        query = (query or "").strip()
        if not ids or not query or limit < 1:
            return []
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                f"""
                SELECT t.id, t.conversation_id, t.direction, t.meta->>'speaker' AS speaker,
                       t.created_at, t.meta->>'handle' AS handle, t.meta->>'role' AS role,
                       ts_headline('{TS_CONFIG}', t.content, q, %(opts)s) AS snippet
                FROM transcript t, websearch_to_tsquery('{TS_CONFIG}', %(query)s) AS q
                WHERE t.conversation_id = ANY(%(ids)s::uuid[])
                  AND t.direction = ANY(%(dirs)s)
                  AND t.status <> %(failed)s
                  AND btrim(t.content, %(ws)s) NOT IN ('', %(silent)s)
                  AND to_tsvector('{TS_CONFIG}', t.content) @@ q
                ORDER BY t.created_at DESC, t.id DESC
                LIMIT %(limit)s
                """,
                {
                    "opts": HEADLINE_OPTIONS,
                    "query": query,
                    "ids": ids,
                    "dirs": read_directions(sessions),
                    "failed": FAILED_STATUS,
                    "silent": SILENT_REPLY,
                    "ws": BLANK_CHARS,
                    "limit": limit,
                },
            )
            rows = await cur.fetchall()
        return [
            TranscriptHit(
                id=int(r["id"]),
                conversation_id=str(r["conversation_id"]),
                direction=r["direction"],
                speaker=r.get("speaker"),
                created_at=r["created_at"],
                snippet=r["snippet"] or "",
                handle=r.get("handle"),
                role=r.get("role"),
            )
            for r in rows
        ]

    async def read_transcript(
        self,
        conversation_ids: Collection[str],
        start: datetime,
        end: datetime,
        *,
        cursor: str | None = None,
        max_rows: int,
        max_chars: int,
        sessions: bool = False,
    ) -> TranscriptPage:
        """The visible rows of ``conversation_ids`` from ``start`` (included) to
        ``end`` (not included), oldest first, one page at a time.

        ``store.transcript.page_rows`` sets the page limits. ``cursor`` is the
        cursor of the page before. A cursor that names a row of another
        conversation returns an empty page. A row of any other conversation
        is never returned. Raises ``ValueError`` for a cursor that is not valid.

        With ``sessions`` the rows of the subagent sessions of those
        conversations come too, each with its session and its role. Without
        it, no session row ever comes back.
        """
        ids = list(conversation_ids)
        after = decode_cursor(cursor)
        if not ids or max_rows < 1:
            return TranscriptPage(rows=[], cursor=None)
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT t.id, t.conversation_id, t.direction, t.meta->>'speaker' AS speaker,
                       t.created_at, t.content, t.meta->>'handle' AS handle,
                       t.meta->>'role' AS role
                FROM transcript t
                WHERE t.conversation_id = ANY(%(ids)s::uuid[])
                  AND t.direction = ANY(%(dirs)s)
                  AND t.status <> %(failed)s
                  AND btrim(t.content, %(ws)s) NOT IN ('', %(silent)s)
                  AND t.created_at >= %(start)s AND t.created_at < %(end)s
                  AND (
                    %(after)s::bigint IS NULL
                    OR (t.created_at, t.id) > (
                        SELECT c.created_at, c.id FROM transcript c
                        WHERE c.id = %(after)s::bigint
                          AND c.conversation_id = ANY(%(ids)s::uuid[])
                    )
                  )
                ORDER BY t.created_at, t.id
                LIMIT %(fetch)s
                """,
                {
                    "ids": ids,
                    "dirs": read_directions(sessions),
                    "failed": FAILED_STATUS,
                    "silent": SILENT_REPLY,
                    "ws": BLANK_CHARS,
                    "start": start,
                    "end": end,
                    "after": after,
                    "fetch": max_rows + 1,
                },
            )
            rows = await cur.fetchall()
        found = [
            TranscriptRow(
                id=int(r["id"]),
                conversation_id=str(r["conversation_id"]),
                direction=r["direction"],
                speaker=r.get("speaker"),
                created_at=r["created_at"],
                content=r["content"],
                handle=r.get("handle"),
                role=r.get("role"),
            )
            for r in rows
        ]
        return page_rows(found, max_rows=max_rows, max_chars=max_chars)

    async def transcript_page(
        self, conversation_id: str, limit: int = 50, before: int | None = None
    ) -> tuple[list[dict[str, Any]], int | None]:
        """One page of a conversation's transcript, oldest first.

        The page holds the newest ``limit`` rows with ``id < before``, or the
        newest rows when ``before`` is None. ``limit`` is clamped to
        ``[1, TRANSCRIPT_PAGE_MAX]``. The second value is the cursor for the
        page before this one: the smallest id in this page when older rows
        exist, else None.

        A reply that says nothing (``out`` with a blank text or the silent
        marker ``SILENT_REPLY``) is left out, as delivery drops it, so the
        viewer never shows it. The row stays stored. The record of a subagent
        session is left out as well: the thread shows the call-out of the
        session and not its messages. A failed reply and an event line stay:
        the viewer shows both.
        """
        limit = max(1, min(limit, TRANSCRIPT_PAGE_MAX))
        clauses = [
            "conversation_id = %s",
            "direction <> %s",
            "NOT (direction = 'out' AND btrim(content, %s) IN ('', %s))",
        ]
        params: list[Any] = [conversation_id, SUB_DIRECTION, BLANK_CHARS, SILENT_REPLY]
        if before is not None:
            clauses.append("id < %s")
            params.append(before)
        params.append(limit + 1)
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                f"""
                SELECT id, direction, content, status, meta, created_at
                FROM transcript
                WHERE {" AND ".join(clauses)}
                ORDER BY id DESC
                LIMIT %s
                """,
                tuple(params),
            )
            rows = await cur.fetchall()
        more = len(rows) > limit
        page = list(reversed(rows[:limit]))
        out = [
            {
                "id": r["id"],
                "direction": r["direction"],
                "content": r["content"],
                "status": r.get("status") or "ok",
                "meta": r.get("meta") or {},
                "created_at": r.get("created_at"),
            }
            for r in page
        ]
        next_before = out[0]["id"] if more and out else None
        return out, next_before

    async def read_conversation_meta(self, conversation_id: str) -> dict[str, Any] | None:
        """Conversation + channel labels for a conversation id."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT c.id, c.person_id, p.display_name, ch.id AS channel_id,
                       ch.channel_type, ch.display_name AS channel_name, ch.session_mode
                FROM conversations c
                LEFT JOIN channels ch ON ch.id = c.channel_id
                LEFT JOIN people p ON p.id = c.person_id
                WHERE c.id = %s
                """,
                (conversation_id,),
            )
            row = await cur.fetchone()
        return dict(row) if row else None

    async def latest_conversation_for(
        self, person_id: str, channel_like: str | None = None
    ) -> str | None:
        """The person's most-recently-active conversation id, optionally narrowed
        to a surface (channel id/type substring)."""
        clauses = ["c.person_id = %s"]
        params: list[Any] = [person_id]
        if channel_like is not None:
            clauses.append("(ch.id ILIKE %s OR ch.channel_type ILIKE %s)")
            params.extend([f"%{channel_like}%", f"%{channel_like}%"])
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                f"""
                SELECT c.id FROM conversations c
                LEFT JOIN channels ch ON ch.id = c.channel_id
                WHERE {" AND ".join(clauses)}
                ORDER BY c.last_active_at DESC NULLS LAST
                LIMIT 1
                """,
                tuple(params),
            )
            row = await cur.fetchone()
        return str(row["id"]) if row else None

    # --- kb retrieval audit ------------------------------------------------

    async def add_kb_event(
        self,
        *,
        kind: str,
        query: str,
        conversation_id: str | None = None,
        turn_id: str | None = None,
        decision: str | None = None,
        prefer_recent: bool | None = None,
        best_sim: float | None = None,
        duration_ms: int | None = None,
        results: list[dict[str, Any]] | None = None,
    ) -> None:
        """One retrieval-audit row per injection decision or kb tool call.
        Callers wrap this in try/except — telemetry must never break a turn."""
        async with self._pool.connection() as conn:
            await conn.execute(
                """
                INSERT INTO kb_event
                    (conversation_id, turn_id, kind, query, decision,
                     prefer_recent, best_sim, duration_ms, results)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    conversation_id,
                    turn_id,
                    kind,
                    query,
                    decision,
                    prefer_recent,
                    best_sim,
                    duration_ms,
                    Json(results or []),
                ),
            )

    async def kb_events(self, limit: int = 50) -> list[dict[str, Any]]:
        """The most recent retrieval-audit rows, newest first — backs
        ``GET /admin/kb/events`` and the shadow-mode comparison."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT id, conversation_id, turn_id, kind, query, decision,
                       prefer_recent, best_sim, duration_ms, results, created_at
                FROM kb_event
                ORDER BY created_at DESC, id DESC
                LIMIT %s
                """,
                (limit,),
            )
            return await cur.fetchall()

    # --- usage ----------------------------------------------------------------

    async def add_usage_event(self, event: UsageEvent) -> None:
        """Insert one `usage_event` row. A row with a `ref` that is already
        there is skipped."""
        used = event.usage
        async with self._pool.connection() as conn:
            await conn.execute(
                """
                INSERT INTO usage_event
                    (at, kind, name, worker, model, person_id, conversation_id, run_id,
                     ref, calls, input, output, cache_read, cache_write, endpoint)
                VALUES (COALESCE(%s, now()), %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (ref) DO NOTHING
                """,
                (
                    event.at,
                    event.kind,
                    event.name,
                    event.worker,
                    event.model,
                    event.person_id,
                    event.conversation_id,
                    event.run_id,
                    event.ref,
                    event.calls,
                    used.input,
                    used.output,
                    used.cache_read,
                    used.cache_write,
                    event.endpoint,
                ),
            )

    async def usage_rows(self, since: datetime, timezone: str) -> list[dict[str, Any]]:
        """The sums of `usage_event` since `since`, by day, name, worker, and
        model. The day is the date of `at` in `timezone`."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT (at AT TIME ZONE %s)::date AS day, name, worker, model,
                       SUM(calls) AS calls, SUM(input) AS input, SUM(output) AS output,
                       SUM(cache_read) AS cache_read, SUM(cache_write) AS cache_write
                FROM usage_event
                WHERE at >= %s
                GROUP BY 1, 2, 3, 4
                ORDER BY 1 DESC, 2, 3, 4
                """,
                (timezone, since),
            )
            return await cur.fetchall()

    # --- workspaces --------------------------------------------------------

    async def create_workspace(
        self,
        owner: str,
        title: str,
        *,
        goal: str = "",
        model: str | None = None,
        servers: Collection[str] = (),
        notify: str = "none",
        agent: str = "",
        members: Collection[str] = (),
        template: str = "",
    ) -> Workspace:
        """Create a workspace, its channel ``workspace:<id>`` (type ``workspace``,
        a direct thread of the owner), and its conversation.

        The slug comes from the title and is made unique among the owner's
        workspaces that are not archived, with a number: a closed workspace
        keeps its slug but frees the name, so the same title takes the plain
        slug again.

        ``members`` makes it a shared workspace: one thread that the owner and
        the members write in, so the channel is ``shared`` and the conversation
        belongs to nobody. Its slug is one for everyone, so a taken one raises
        ``SlugTaken`` instead of taking a number.

        ``template`` is the name of the template the setup came from, which the
        row keeps as it was at the create.
        """
        shared = bool(members)
        base = slugify(title)
        workspace_id = str(uuid4())
        row: dict[str, Any] | None = None
        for attempt in range(1, 50):
            slug = base if attempt == 1 else f"{base}-{attempt}"
            try:
                async with self._pool.connection() as conn:
                    cur = await conn.execute(
                        """
                        INSERT INTO workspaces
                            (id, slug, title, owner, goal, servers, model, notify,
                             agent, shared, members, template)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        RETURNING *
                        """,
                        (
                            workspace_id,
                            slug,
                            title,
                            owner,
                            goal,
                            Json(list(servers)),
                            model,
                            notify,
                            agent,
                            shared,
                            Json(list(members)),
                            template,
                        ),
                    )
                    row = await cur.fetchone()
                break
            except psycopg.errors.UniqueViolation:
                if shared:
                    raise SlugTaken(base) from None
                continue
        if row is None:
            raise ValueError("no free slug for this title")
        workspace = _workspace(row)
        try:
            await self.upsert_channel(
                workspace.channel_id,
                WORKSPACE_CHANNEL_TYPE,
                display_name=title,
                default_person_id=owner,
                session_mode="shared" if shared else "per_person",
            )
            await self.workspace_conversation(workspace)
        except Exception:
            # No row without its channel: a workspace that cannot hold a thread
            # would show in the list and fail on the first turn.
            async with self._pool.connection() as conn:
                await conn.execute("DELETE FROM workspaces WHERE id = %s", (workspace.id,))
            raise
        return workspace

    async def get_workspace(self, workspace_id: str) -> Workspace | None:
        try:
            UUID(str(workspace_id))
        except ValueError:
            return None
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM workspaces WHERE id = %s", (workspace_id,))
            row = await cur.fetchone()
        return _workspace(row) if row else None

    async def find_workspace_for(self, person_id: str, ref: str) -> Workspace | None:
        """The workspace that ``ref`` names for ``person_id``. A ref has one
        segment or two, and a two-segment one names the namespace:

        - ``shared/<slug>``: the shared workspace of that slug;
        - ``<owner>/<slug>``: the workspace of that owner with that slug;
        - ``<slug>`` or ``<id>``: the workspace of the person with that slug,
          then the workspace of that id.

        A slug names the live workspace that holds it: a closed workspace keeps
        its slug, and a new workspace may take the name, so a slug reaches an
        archived row only when no live row holds it (``_workspace_by_slug``).
        An id names one row for ever, archived or not.

        The person must be one of the people of the workspace; any other one is
        never found, and any other ref is None. A ref with a slash reaches a
        route URL-encoded as well as in the path, so it is decoded here."""
        ref = unquote((ref or "").strip())
        if not ref or not person_id:
            return None
        namespace, slash, slug = ref.partition("/")
        if slash:
            if not namespace or not slug or "/" in slug:
                return None
            found = await self._workspace_by_slug(namespace, slug)
            return found if found is not None and person_id in found.people else None
        found = await self._workspace_by_slug(person_id, ref)
        if found is not None:
            return found
        found = await self.get_workspace(ref)
        return found if found is not None and person_id in found.people else None

    async def _workspace_by_slug(self, namespace: str, slug: str) -> Workspace | None:
        """The workspace of a namespace and a slug: the shared one of that slug
        under ``shared``, the workspace of that owner otherwise.

        A closed workspace keeps its slug, and only the live rows hold a slug
        uniquely (store/db.py), so a slug may name an archived row beside a
        live one: the live one comes first, and the newest inside each group."""
        shared = namespace == SHARED_NAMESPACE
        sql = "SELECT * FROM workspaces WHERE slug = %s AND " + (
            "shared" if shared else "owner = %s"
        )
        sql += " ORDER BY status = 'archived', created_at DESC, id LIMIT 1"
        args = (slug,) if shared else (slug, namespace)
        async with self._pool.connection() as conn:
            cur = await conn.execute(sql, args)
            row = await cur.fetchone()
        return _workspace(row) if row else None

    async def find_workspace(self, owner: str, ref: str) -> Workspace | None:
        """The workspace of ``owner`` that ``ref`` names: its id or its slug.
        Another person's workspace, a shared one included, is never found. A
        turn runs only in a workspace of its own person, so it asks this one."""
        found = await self.find_workspace_for(owner, ref)
        return found if found is not None and found.owner == owner else None

    async def workspace_conversation(self, workspace: Workspace) -> Conversation:
        """The thread of a workspace: the one thread of everyone when it is
        shared, the owner's thread when it is not."""
        return await self.get_or_create_conversation(
            workspace.channel_id, None if workspace.shared else workspace.owner
        )

    async def list_workspaces(self, person_id: str, status: str | None = None) -> list[Workspace]:
        """The workspaces a person reaches: the ones they own and the shared
        ones whose members hold them, the newest activity in the thread
        first."""
        sql = (
            "SELECT * FROM workspaces "
            "WHERE (owner = %s OR (shared AND members @> to_jsonb(%s::text)))"
        )
        args: list[Any] = [person_id, person_id]
        if status is not None:
            sql += " AND status = %s"
            args.append(status)
        sql += " ORDER BY last_activity_at DESC, slug"
        async with self._pool.connection() as conn:
            cur = await conn.execute(sql, tuple(args))
            rows = await cur.fetchall()
        return [_workspace(r) for r in rows]

    async def list_all_workspaces(self, status: str | None = None) -> list[Workspace]:
        """Every workspace of every owner, for the KB source."""
        sql = "SELECT * FROM workspaces"
        args: tuple[Any, ...] = ()
        if status is not None:
            sql += " WHERE status = %s"
            args = (status,)
        sql += " ORDER BY owner, slug"
        async with self._pool.connection() as conn:
            cur = await conn.execute(sql, args)
            rows = await cur.fetchall()
        return [_workspace(r) for r in rows]

    # --- the templates of a new workspace ----------------------------------

    async def list_workspace_templates(self) -> list[WorkspaceTemplate]:
        """Every template, by name. The route of a person filters them by
        access (``joshua_core.workspace_templates``)."""
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM workspace_templates ORDER BY name")
            rows = await cur.fetchall()
        return [_workspace_template(r) for r in rows]

    async def get_workspace_template(self, name: str) -> WorkspaceTemplate | None:
        """The template of that name, or None."""
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM workspace_templates WHERE name = %s", (name,))
            row = await cur.fetchone()
        return _workspace_template(row) if row else None

    async def create_workspace_template(
        self,
        name: str,
        *,
        description: str = "",
        agent: str = "",
        servers: Collection[str] = (),
        repositories: Collection[str] = (),
        notes: str = "",
        notify: str | None = None,
        title: str = "",
    ) -> WorkspaceTemplate:
        """Write one template. A name another template holds raises
        ``psycopg.errors.UniqueViolation``."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                INSERT INTO workspace_templates
                    (name, description, agent, servers, repositories, notes, notify, title)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING *
                """,
                (
                    name,
                    description,
                    agent,
                    Json(list(servers)),
                    Json(list(repositories)),
                    notes,
                    notify,
                    title,
                ),
            )
            row = await cur.fetchone()
        assert row is not None
        return _workspace_template(row)

    async def update_workspace_template(
        self, current: str, **fields: Any
    ) -> WorkspaceTemplate | None:
        """Change the given fields of the template called ``current``, and
        return it.

        ``fields`` are among ``WORKSPACE_TEMPLATE_FIELDS``, ``name`` among
        them: an admin renames a template. A workspace made from the template
        keeps the setup and the name it was made with: nothing here touches a
        workspace.
        """
        unknown = set(fields) - set(WORKSPACE_TEMPLATE_FIELDS)
        if unknown:
            raise ValueError(f"cannot update {sorted(unknown)}")
        if not fields:
            return await self.get_workspace_template(current)
        sets: list[str] = []
        args: list[Any] = []
        for key, value in fields.items():
            sets.append(f"{key} = %s")
            args.append(Json(list(value)) if key in ("servers", "repositories") else value)
        args.append(current)
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                f"UPDATE workspace_templates SET {', '.join(sets)}, updated_at = now() "
                "WHERE name = %s RETURNING *",
                tuple(args),
            )
            row = await cur.fetchone()
        return _workspace_template(row) if row else None

    async def delete_workspace_template(self, name: str) -> bool:
        """Remove one template. The workspaces made from it stay as they are:
        each holds a copy of the setup and the name in its ``template``."""
        async with self._pool.connection() as conn:
            cur = await conn.execute("DELETE FROM workspace_templates WHERE name = %s", (name,))
            return cur.rowcount > 0

    async def workspaces_per_template(self) -> dict[str, int]:
        """How many workspaces each template name has made, by name. A name
        that made none is not in the answer."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "SELECT template, count(*) AS n FROM workspaces "
                "WHERE template <> '' GROUP BY template"
            )
            rows = await cur.fetchall()
        return {row["template"]: int(row["n"]) for row in rows}

    async def add_chat_row(self, conversation_id: str, text: str) -> int:
        """Write ``text`` into a workspace thread as a row from normal chat. It
        is unseen until the workspace block shows it. No turn runs."""
        return await self.add_transcript(
            conversation_id, "inject", text, meta={"source": FROM_CHAT_SOURCE, "seen": False}
        )

    async def add_notification_row(self, conversation_id: str, text: str) -> int:
        """Write the text of a push notification into the conversation it came
        from, as a message from Joshua.

        A notification carries one short line and goes away on a tap, so the
        text has to stay in the chat the tap opens: the thread of a workspace
        for a workspace notification, the person's normal chat for
        ``notify_person``. No turn runs."""
        return await self.add_transcript(
            conversation_id, "out", text, meta={"source": NOTIFICATION_SOURCE}
        )

    async def add_subagent_row(self, conversation_id: str, text: str) -> int:
        """Call out a running subagent in its thread: the handle, the
        deliverable, and the brief.

        A person reads which side job Joshua sent and what for, while the
        running indicator of the chat says that it works. The deliverable of
        the subagent never comes through here: a document and a wiki page stay
        where they were written. No turn runs."""
        return await self.add_transcript(
            conversation_id, "inject", text, meta={"source": SUBAGENT_SOURCE}
        )

    async def add_session_message(
        self,
        conversation_id: str,
        handle: str,
        role: str,
        content: str,
        *,
        person_id: str = "",
        turn_id: str = "",
        tool: str = "",
    ) -> int:
        """Write one message of a subagent session into the transcript of the
        thread that sent it, and return the id of the row.

        ``role`` is one of ``store.transcript.SESSION_ROLES``, ``handle`` is
        the handle of the session, and the row carries the person and the turn
        the session ran for. The row is a ``sub`` one, so the thread a person
        scrolls, the unread counts and the daily reflection all leave it out,
        and the agent of this conversation reads it with the ``history``
        tools. A long text is cut: the record says what the session did, not
        everything it read."""
        return await self.add_transcript(
            conversation_id,
            SUB_DIRECTION,
            cut_to(content, MAX_RESULT_CHARS),
            meta=session_meta(handle, role, person_id=person_id, turn_id=turn_id, tool=tool),
            activity=False,
        )

    async def prune_tool_results(
        self, *, days: int = TOOL_RESULT_DAYS, now: datetime | None = None
    ) -> int:
        """Drop the text of every tool result of a subagent session older than
        ``days``, and return how many rows changed.

        The row stays, with ``PRUNED_RESULT`` in place of the text, so the
        record still says which tool ran and what it was asked. The brief, the
        texts of the subagent, and the outcome stay as long as the transcript
        does."""
        cutoff = prune_before(now or datetime.now(UTC), days)
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                UPDATE transcript SET content = %(note)s
                WHERE direction = %(sub)s
                  AND meta->>'role' = %(role)s
                  AND created_at < %(cutoff)s
                  AND content <> %(note)s
                """,
                {
                    "note": PRUNED_RESULT,
                    "sub": SUB_DIRECTION,
                    "role": ROLE_TOOL,
                    "cutoff": cutoff,
                },
            )
        return int(cur.rowcount)

    async def unseen_chat_rows(self, conversation_id: str) -> list[dict[str, Any]]:
        """The rows from normal chat that no block has shown yet, oldest first."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT id, content, created_at FROM transcript
                WHERE conversation_id = %s
                  AND meta->>'source' = %s AND meta->>'seen' = 'false'
                ORDER BY created_at, id
                """,
                (conversation_id, FROM_CHAT_SOURCE),
            )
            rows = await cur.fetchall()
        return [
            {"id": int(r["id"]), "content": r["content"], "created_at": r.get("created_at")}
            for r in rows
        ]

    async def mark_chat_rows_seen(self, row_ids: Collection[int]) -> None:
        if not row_ids:
            return
        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE transcript SET meta = meta || '{\"seen\": true}'::jsonb WHERE id = ANY(%s)",
                (list(row_ids),),
            )

    async def update_workspace(self, workspace_id: str, **fields: Any) -> Workspace | None:
        """Change the given fields of a workspace. ``fields`` are among
        ``WORKSPACE_FIELDS``; a name outside raises ``ValueError``. No slug is
        ever written here.

        Closing a workspace (``status`` ``archived``) frees its name at once,
        because the uniqueness of a slug holds among the live rows only
        (store/db.py): a new workspace of the same title takes the plain slug.
        The closed row keeps the slug it was created with, and stays reachable
        at its permanent address, ``/chat/w/<id>``. The close stamps
        ``archived_at``, which says the day the Profile page of the viewer
        shows; a workspace that is opened again clears it. A row that is closed
        again keeps the first stamp."""
        unknown = set(fields) - set(WORKSPACE_FIELDS)
        if unknown:
            raise ValueError(f"cannot update {sorted(unknown)}")
        if not fields:
            return await self.get_workspace(workspace_id)
        sets = []
        args: list[Any] = []
        for name, value in fields.items():
            sets.append(f"{name} = %s")
            args.append(Json(list(value)) if name == "servers" else value)
        if "status" in fields:
            sets.append(
                "archived_at = COALESCE(archived_at, now())"
                if fields["status"] == "archived"
                else "archived_at = NULL"
            )
        args.append(workspace_id)
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                f"UPDATE workspaces SET {', '.join(sets)}, updated_at = now() "
                "WHERE id = %s RETURNING *",
                tuple(args),
            )
            row = await cur.fetchone()
        return _workspace(row) if row else None

    async def list_workspace_items(
        self, workspace_id: str, *, unseen_only: bool = False
    ) -> list[WorkspaceItem]:
        """The items of a workspace, pinned first, then newest first."""
        sql = "SELECT * FROM workspace_items WHERE workspace_id = %s"
        if unseen_only:
            sql += " AND NOT seen"
        sql += " ORDER BY pinned DESC, added_at DESC, id"
        async with self._pool.connection() as conn:
            cur = await conn.execute(sql, (workspace_id,))
            rows = await cur.fetchall()
        return [_workspace_item(r) for r in rows]

    async def workspace_of_item(self, person_id: str, ref: str) -> Workspace | None:
        """The live workspace that ``person_id`` reaches and that holds the item
        ``ref``, the newest activity in the thread first, or None.

        An item is in more than one workspace when two of them hold the same
        document, and then the busiest thread is the one that gets the event."""
        if not person_id or not ref:
            return None
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT w.* FROM workspaces w
                JOIN workspace_items i ON i.workspace_id = w.id
                WHERE i.ref = %s
                  AND w.status <> 'archived'
                  AND (w.owner = %s OR (w.shared AND w.members @> to_jsonb(%s::text)))
                ORDER BY w.last_activity_at DESC, w.slug
                LIMIT 1
                """,
                (ref, person_id, person_id),
            )
            row = await cur.fetchone()
        return _workspace(row) if row else None

    async def add_workspace_item(
        self,
        workspace_id: str,
        kind: str,
        ref: str,
        title: str,
        *,
        url: str | None = None,
        added_by: str = "agent",
        seen: bool = True,
        rename: bool = True,
        pinned: bool = False,
        role: str | None = None,
        state: str | None = None,
    ) -> WorkspaceItem:
        """Add an item. An item with the same kind and ref gets the new title
        and url, and keeps its pin. With ``rename`` false it keeps its title.

        ``pinned`` pins a new item, and ``role`` says what it is to the
        workspace (``notes`` for the notes document). An item that is already
        there keeps the pin the person gave it, and takes the role again, so
        the notes document stays the notes document. ``state`` is ``live`` or
        ``retired`` for a ``repo`` item, and an item that is already there
        takes the new state."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                INSERT INTO workspace_items
                    (workspace_id, kind, ref, title, url, added_by, seen, pinned, role, state)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (workspace_id, kind, ref) DO UPDATE SET
                    title = CASE WHEN %s THEN EXCLUDED.title ELSE workspace_items.title END,
                    url = COALESCE(EXCLUDED.url, workspace_items.url),
                    seen = workspace_items.seen AND EXCLUDED.seen,
                    role = COALESCE(EXCLUDED.role, workspace_items.role),
                    state = COALESCE(EXCLUDED.state, workspace_items.state)
                RETURNING *
                """,
                (workspace_id, kind, ref, title, url, added_by, seen, pinned, role, state, rename),
            )
            row = await cur.fetchone()
            await conn.execute(
                "UPDATE workspaces SET updated_at = now() WHERE id = %s", (workspace_id,)
            )
        return _workspace_item(row)

    async def update_workspace_item(
        self,
        workspace_id: str,
        item_id: str,
        *,
        pinned: bool | None = None,
        seen: bool | None = None,
        state: str | None = None,
    ) -> WorkspaceItem | None:
        """Change the pin, the seen mark, or the state of one item. ``state``
        retires a ``repo`` item, or makes it live again."""
        try:
            UUID(str(item_id))
        except ValueError:
            return None
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                UPDATE workspace_items
                SET pinned = COALESCE(%s, pinned),
                    seen = COALESCE(%s, seen),
                    state = COALESCE(%s, state)
                WHERE id = %s AND workspace_id = %s
                RETURNING *
                """,
                (pinned, seen, state, item_id, workspace_id),
            )
            row = await cur.fetchone()
        return _workspace_item(row) if row else None

    async def delete_workspace_item(self, workspace_id: str, item_id: str) -> bool:
        try:
            UUID(str(item_id))
        except ValueError:
            return False
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "DELETE FROM workspace_items WHERE id = %s AND workspace_id = %s",
                (item_id, workspace_id),
            )
            return cur.rowcount > 0

    async def mark_items_seen(self, item_ids: Collection[str]) -> None:
        if not item_ids:
            return
        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE workspace_items SET seen = TRUE WHERE id = ANY(%s::uuid[])",
                (list(item_ids),),
            )

    # --- the long jobs of a workspace --------------------------------------

    async def start_workspace_job(
        self, workspace_id: str, kind: str, *, ref: str = "", label: str = ""
    ) -> WorkspaceJob:
        """Write one long job of a workspace as running, and return it.

        The ``ref`` names the job: a job of the same ref that is already
        running is that job, whatever kind either call gives, so a start that
        arrives twice leaves one row and the end of that ref finds it.
        """
        async with self._pool.connection() as conn:
            if ref:
                cur = await conn.execute(
                    """
                    SELECT * FROM workspace_jobs
                    WHERE workspace_id = %s AND ref = %s AND ended_at IS NULL
                    ORDER BY started_at LIMIT 1
                    """,
                    (workspace_id, ref),
                )
                found = await cur.fetchone()
                if found:
                    return _workspace_job(found)
            cur = await conn.execute(
                """
                INSERT INTO workspace_jobs (workspace_id, kind, ref, label)
                VALUES (%s, %s, %s, %s)
                RETURNING *
                """,
                (workspace_id, kind, ref, label),
            )
            row = await cur.fetchone()
        return _workspace_job(row)

    async def end_workspace_jobs(
        self,
        workspace_id: str,
        *,
        kind: str = "",
        ref: str = "",
        outcome: str = "done",
        detail: str = "",
    ) -> list[WorkspaceJob]:
        """End every running job of a workspace that matches, oldest first.

        A ``ref`` names one job: the row of that ref ends whatever kind it
        carries, so the kind a start wrote and the kind an end names never
        split the pair. With no ref, ``kind`` narrows the end to that kind, and
        a call with neither ends every job of the workspace. A job that has
        ended already is left as it is.
        """
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                UPDATE workspace_jobs
                SET ended_at = now(), outcome = %s, detail = %s
                WHERE workspace_id = %s AND ended_at IS NULL
                  AND (%s = '' OR ref = %s)
                  AND (%s <> '' OR %s = '' OR kind = %s)
                RETURNING *
                """,
                (outcome, detail, workspace_id, ref, ref, ref, kind, kind),
            )
            rows = await cur.fetchall()
        jobs = [_workspace_job(row) for row in rows]
        jobs.sort(key=lambda job: (job.started_at or _OLDEST, job.id))
        return jobs

    async def end_stale_workspace_jobs(self, started_before: datetime) -> list[WorkspaceJob]:
        """End every running job of every workspace that started before
        ``started_before``, and return them, oldest first.

        This is the sweep of :mod:`joshua_core.workspace_jobs`: a job whose end
        never arrived holds a charm for as long as its row stays open, and the
        age of the row is what core can tell about a job it does not run.
        """
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                UPDATE workspace_jobs
                SET ended_at = now(), outcome = 'done'
                WHERE ended_at IS NULL AND started_at < %s
                RETURNING *
                """,
                (started_before,),
            )
            rows = await cur.fetchall()
        jobs = [_workspace_job(row) for row in rows]
        jobs.sort(key=lambda job: (job.started_at or _OLDEST, job.id))
        return jobs

    async def running_workspace_jobs(self, workspace_id: str) -> list[WorkspaceJob]:
        """The jobs of a workspace that have not ended, oldest first."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT * FROM workspace_jobs
                WHERE workspace_id = %s AND ended_at IS NULL
                ORDER BY started_at, id
                """,
                (workspace_id,),
            )
            rows = await cur.fetchall()
        return [_workspace_job(row) for row in rows]

    async def workspaces_with_running_jobs(self, workspace_ids: Collection[str]) -> set[str]:
        """Of ``workspace_ids``, the ones that hold a job that has not ended."""
        ids = [str(one) for one in workspace_ids]
        if not ids:
            return set()
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT DISTINCT workspace_id FROM workspace_jobs
                WHERE ended_at IS NULL AND workspace_id = ANY(%s::uuid[])
                """,
                (ids,),
            )
            rows = await cur.fetchall()
        return {str(row["workspace_id"]) for row in rows}

    async def set_handoff(self, conversation_id: str, text: str | None) -> None:
        """Keep the handoff that a session wrote before the context cap. None
        clears it."""
        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE conversations SET handoff = %s WHERE id = %s",
                (text, conversation_id),
            )

    async def conversation_handoff(self, conversation_id: str) -> str | None:
        """The last handoff of a conversation, or None."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "SELECT handoff FROM conversations WHERE id = %s", (conversation_id,)
            )
            row = await cur.fetchone()
        return (row or {}).get("handoff") or None

    async def clear_sdk_session(self, conversation_id: str) -> None:
        """Forget the SDK session of a conversation. The next turn starts a new one."""
        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE conversations SET sdk_session_id = NULL WHERE id = %s",
                (conversation_id,),
            )

    async def main_conversation(self, person_id: str) -> Conversation | None:
        """The person's main thread: the most recently active conversation that
        is not a workspace, a terminal (``cli``) or a voice thread, on a direct
        channel (``session_mode`` ``per_person``). Send to
        ``conversation.last_channel_id or conversation.channel_id``."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT c.* FROM conversations c
                JOIN channels ch ON ch.id = c.channel_id
                WHERE c.person_id = %s
                  AND ch.session_mode = 'per_person'
                  AND ch.channel_type NOT IN ('workspace', 'cli', 'voice')
                ORDER BY c.last_active_at DESC
                LIMIT 1
                """,
                (person_id,),
            )
            row = await cur.fetchone()
        return _conversation(row) if row else None

    async def usage_by_conversation(self, since: datetime, person_id: str) -> list[dict[str, Any]]:
        """The sums of `usage_event` since `since`, for each conversation of
        `person_id`, with
        the slug and the title of its workspace when it belongs to one."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT u.conversation_id, c.channel_id, w.slug AS workspace_slug,
                       w.title AS workspace_title,
                       SUM(u.calls) AS calls, SUM(u.input) AS input, SUM(u.output) AS output,
                       SUM(u.cache_read) AS cache_read, SUM(u.cache_write) AS cache_write
                FROM usage_event u
                LEFT JOIN conversations c ON c.id = u.conversation_id
                LEFT JOIN workspaces w ON c.channel_id = 'workspace:' || w.id::text
                WHERE u.at >= %s AND u.conversation_id IS NOT NULL AND c.person_id = %s
                GROUP BY u.conversation_id, c.channel_id, w.slug, w.title
                ORDER BY SUM(u.input + u.output + u.cache_read + u.cache_write) DESC,
                         u.conversation_id
                """,
                (since, person_id),
            )
            return await cur.fetchall()

    # --- subscription limits ----------------------------------------------------

    async def load_limits_snapshot(self) -> dict[str, Any] | None:
        """The body of the last saved limits snapshot, or None."""
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT body FROM limits_snapshot WHERE id = 1")
            row = await cur.fetchone()
        if row is None:
            return None
        body = row["body"]
        return body if isinstance(body, dict) else None

    async def save_limits_snapshot(self, data: dict[str, Any]) -> None:
        """Replace the saved limits snapshot with ``data``."""
        async with self._pool.connection() as conn:
            await conn.execute(
                """
                INSERT INTO limits_snapshot (id, saved_at, body) VALUES (1, now(), %s)
                ON CONFLICT (id) DO UPDATE SET saved_at = now(), body = EXCLUDED.body
                """,
                (Json(data),),
            )

    async def backfill_usage(self) -> dict[str, int]:
        """Write the `usage_event` rows of the calls made before the table
        existed, and return how many rows each kind added.

        `chat`: one row for each `out` transcript row with a `meta.usage`
        object, at its `created_at`, with the ref `transcript:<id>`. The
        model of a backfilled row is NULL. A ref that is already there is
        skipped, so this is safe to run at each start.
        """
        async with self._pool.connection() as conn:
            chat = await conn.execute(_BACKFILL_CHAT_SQL)
        return {
            "chat": max(chat.rowcount, 0),
        }


def _count_sql(expr: str) -> str:
    """SQL for a token count read from the JSON value `expr`: a number held
    to the INT range, else 0."""
    return (
        f"CASE WHEN jsonb_typeof({expr}) = 'number' "
        f"THEN LEAST(GREATEST(({expr} #>> '{{}}')::numeric, 0), 2147483647)::int ELSE 0 END"
    )


_SDK_USAGE = "t.meta->'usage'"

_BACKFILL_CHAT_SQL = f"""
INSERT INTO usage_event
    (at, kind, name, person_id, conversation_id, ref, calls,
     input, output, cache_read, cache_write)
SELECT t.created_at, 'chat', 'chat', c.person_id, t.conversation_id, 'transcript:' || t.id, 1,
       {_count_sql(_SDK_USAGE + "->'input_tokens'")},
       {_count_sql(_SDK_USAGE + "->'output_tokens'")},
       {_count_sql(_SDK_USAGE + "->'cache_read_input_tokens'")},
       {_count_sql(_SDK_USAGE + "->'cache_creation_input_tokens'")}
FROM transcript t
LEFT JOIN conversations c ON c.id = t.conversation_id
WHERE t.direction = 'out' AND jsonb_typeof({_SDK_USAGE}) = 'object'
ON CONFLICT (ref) DO NOTHING
"""
