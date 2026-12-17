"""Async PostgreSQL pool and the self-creating kernel schema.

One SQL constant, applied at startup with ``CREATE TABLE IF NOT EXISTS`` and
``ADD COLUMN IF NOT EXISTS`` — additive only, no migration tool. Single writer,
so this stays simple. A step that needs a value from the code, such as the
rename of a stored server name, is a statement of its own beside it, and it is
safe to run again.
"""

from __future__ import annotations

from collections.abc import Collection

from joshua_shared.gateway_mcp import SERVER_RENAMES
from joshua_shared.log import get_logger
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

logger = get_logger("store.db")


SCHEMA_SQL = """
-- pgvector, for the kb_chunk embedding column below.
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS channels (
    id                TEXT PRIMARY KEY,
    channel_type      TEXT NOT NULL,
    display_name      TEXT,
    default_person_id TEXT,
    config            JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- session_mode: 'per_person' (DMs — one thread per person) or 'shared' (group
-- chats — one thread for the whole channel, turns labelled by speaker).
ALTER TABLE channels ADD COLUMN IF NOT EXISTS session_mode TEXT NOT NULL DEFAULT 'per_person';

CREATE TABLE IF NOT EXISTS people (
    id            TEXT PRIMARY KEY,
    display_name  TEXT NOT NULL,
    role          TEXT NOT NULL DEFAULT 'member',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS person_handles (
    channel_type TEXT NOT NULL,
    handle       TEXT NOT NULL,
    person_id    TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    PRIMARY KEY (channel_type, handle)
);

CREATE TABLE IF NOT EXISTS conversations (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    channel_id     TEXT NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    person_id      TEXT REFERENCES people(id) ON DELETE SET NULL,
    sdk_session_id TEXT,
    last_active_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One conversation per (channel, person). person_id NULL collapses to a single
-- "unidentified" conversation per channel via the partial unique indexes below.
CREATE UNIQUE INDEX IF NOT EXISTS uq_conversations_channel_person
    ON conversations (channel_id, person_id)
    WHERE person_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_conversations_channel_anon
    ON conversations (channel_id)
    WHERE person_id IS NULL;

-- Last physical channel a turn ran on. NULL falls back to channel_id.
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS last_channel_id TEXT;
-- Date the current SDK session started; the phase 4 daily rollover reads it.
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS session_started_on DATE;
-- The server label (`anthropic` or a host) the SDK session ran on. NULL is
-- `anthropic`. A session from another server is not resumed.
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS inference_endpoint TEXT;
-- The handoff that the last session wrote before the context cap ended it.
-- The fresh session reads it. NULL when no session wrote one.
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS handoff TEXT;

CREATE TABLE IF NOT EXISTS tasks (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    conversation_id UUID NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    prompt          TEXT NOT NULL,
    cron_expr       TEXT,
    next_run_at     TIMESTAMPTZ NOT NULL,
    status          TEXT NOT NULL DEFAULT 'active',
    last_run_at     TIMESTAMPTZ,
    last_error      TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_tasks_due ON tasks (next_run_at) WHERE status = 'active';

-- Whose task it is. A task belongs to a person and not to the channel that
-- made it, so the person manages it from any channel. The column is plain
-- text and references nothing: the id can name a speaker of a shared room,
-- which is a person row today and may stop being one. NULL is a task that no
-- person owns, and only a person with the `owner` role manages it.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS owner_id TEXT;
-- Where the fired turn goes: a channel id. The channel that made the task by
-- default, and a person can change it. NULL falls back to the channel of the
-- task's conversation.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS delivery_channel_id TEXT;
CREATE INDEX IF NOT EXISTS idx_tasks_owner ON tasks (owner_id, next_run_at)
    WHERE status IN ('active', 'paused');

-- The one-time migration of the tasks made before a task had an owner: the
-- person of its conversation owns it, and it fires where it fires today. A
-- group thread has no person, so its task gets no owner. A task of a shared
-- room's voice speaker stays that speaker's, because the speaker is the
-- person of its conversation. Every task written since sets the delivery
-- channel, so this statement matches no new row.
UPDATE tasks t
   SET owner_id = c.person_id,
       delivery_channel_id = COALESCE(c.last_channel_id, c.channel_id)
  FROM conversations c
 WHERE c.id = t.conversation_id AND t.delivery_channel_id IS NULL;

CREATE TABLE IF NOT EXISTS transcript (
    id              BIGSERIAL PRIMARY KEY,
    conversation_id UUID NOT NULL,
    direction       TEXT NOT NULL,
    content         TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'ok',
    meta            JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_transcript_conv ON transcript (conversation_id, created_at);
-- Recent-window scans over the transcript.
CREATE INDEX IF NOT EXISTS idx_transcript_created ON transcript (created_at DESC);
-- Word search over the transcript (the `history` tools). The configuration
-- must equal `store/transcript.py::TS_CONFIG`.
CREATE INDEX IF NOT EXISTS idx_transcript_fts
    ON transcript USING gin (to_tsvector('english', content));
-- The record of the subagent sessions, which `Repo.prune_tool_results` walks
-- by age at the end of each session.
CREATE INDEX IF NOT EXISTS idx_transcript_sub
    ON transcript (created_at) WHERE direction = 'sub';

-- What a person has read of a conversation. `last_read_turn_id` is the id of
-- the newest transcript row they have seen, so the rows after it are their
-- unread ones. The key is the person and the conversation, never the
-- conversation alone: in a shared workspace every person reads one
-- conversation, and each of them has a count of their own. Nothing reads this
-- table until a row exists.
CREATE TABLE IF NOT EXISTS conversation_reads (
    person_id         TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    conversation_id   UUID NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    last_read_turn_id BIGINT NOT NULL DEFAULT 0,
    last_read_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (person_id, conversation_id)
);

-- KB retrieval audit (phase 4). One row per injection decision or kb tool call;
-- `results` carries what the model was given. Write-only from the app.
CREATE TABLE IF NOT EXISTS kb_event (
    id              BIGSERIAL PRIMARY KEY,
    conversation_id UUID,
    turn_id         TEXT,
    kind            TEXT NOT NULL,               -- 'inject' | 'search' | 'read'
    query           TEXT NOT NULL DEFAULT '',
    decision        TEXT,                        -- inject only: 'full'|'hint'|'none'
    prefer_recent   BOOLEAN,
    best_sim        REAL,
    duration_ms     INT,
    results         JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_kb_event_created ON kb_event (created_at DESC);
-- Join kb_event.turn_id to the outgoing transcript row's meta for per-turn timings.
CREATE INDEX IF NOT EXISTS idx_transcript_turn
    ON transcript ((meta->>'turn_id')) WHERE direction = 'out';

-- In-core RAG index (phase 4). One row per chunk of a markdown document, scoped
-- by person; person_id NULL is a shared document. source is the
-- adapter name ('files' | 'memos' | …); path is the adapter's document uri.
CREATE TABLE IF NOT EXISTS kb_chunk (
    id           BIGSERIAL PRIMARY KEY,
    person_id    TEXT REFERENCES people(id) ON DELETE CASCADE,   -- NULL = shared/
    source       TEXT NOT NULL,
    kind         TEXT NOT NULL DEFAULT '',   -- files → 'journal' | 'profile' | 'wiki' | 'shared'
    path         TEXT NOT NULL,
    provenance   TEXT NOT NULL DEFAULT 'own',   -- 'own' | 'external'
    title        TEXT NOT NULL DEFAULT '',
    heading      TEXT NOT NULL DEFAULT '',
    chunk_index  INT NOT NULL,
    text         TEXT NOT NULL,
    embedding    vector(384),
    file_mtime   TIMESTAMPTZ NOT NULL,
    file_sha256  TEXT NOT NULL,
    doc_date     DATE,                       -- journal pages: the day the page belongs to
    indexed_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- A NULL person_id does not dedupe under a plain UNIQUE, so key on COALESCE.
CREATE UNIQUE INDEX IF NOT EXISTS uq_kb_chunk_doc
    ON kb_chunk (COALESCE(person_id, ''), source, path, chunk_index);
CREATE INDEX IF NOT EXISTS idx_kb_chunk_embedding
    ON kb_chunk USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS idx_kb_chunk_scope ON kb_chunk (person_id, source);

-- The tokens of the model calls, for the usage page (see docs/operations.md).
-- `kind`: 'chat' | 'reflection' | 'internet' | 'describe'. `name` is the
-- group of the usage page, the kind. `worker` names a part inside a group, or
-- NULL. `run_id` is NULL. `calls` is the count of calls the row sums. `ref`
-- names the source of the row, such as 'transcript:<id>', so a backfill
-- writes a row once. A row holds counts only: no message, no question, no token.
CREATE TABLE IF NOT EXISTS usage_event (
    id              BIGSERIAL PRIMARY KEY,
    at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    kind            TEXT NOT NULL,
    name            TEXT NOT NULL,
    worker          TEXT,
    model           TEXT,
    person_id       TEXT,
    conversation_id UUID,
    run_id          BIGINT,
    ref             TEXT UNIQUE,
    calls           INT NOT NULL DEFAULT 1,
    input           INT NOT NULL DEFAULT 0,
    output          INT NOT NULL DEFAULT 0,
    cache_read      INT NOT NULL DEFAULT 0,
    cache_write     INT NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_usage_event_at ON usage_event (at DESC);
-- The server label of the call: `anthropic` or a host. NULL for a row from
-- before the column.
ALTER TABLE usage_event ADD COLUMN IF NOT EXISTS endpoint TEXT;

-- The latest output of each configured snapshot (memory.snapshots). A failed
-- call keeps the last good text and adds one to failures.
CREATE TABLE IF NOT EXISTS snapshot_result (
    name        TEXT PRIMARY KEY,
    person_id   TEXT,
    fetched_at  TIMESTAMPTZ,
    ok          BOOLEAN NOT NULL DEFAULT FALSE,
    text        TEXT,
    sha256      TEXT,
    failures    INT NOT NULL DEFAULT 0,
    last_error  TEXT
);

-- The last snapshot of the Claude subscription limits (see joshua_core.limits),
-- so a restart keeps it. One row, id 1. `body` holds percentages and reset
-- times only: never a token.
CREATE TABLE IF NOT EXISTS limits_snapshot (
    id        SMALLINT PRIMARY KEY CHECK (id = 1),
    saved_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    body      JSONB NOT NULL
);

-- Workspaces: a place in Chat for one large piece of work. The thread of a
-- workspace is the conversation of the channel `workspace:<id>`. Nothing reads
-- these tables until a row exists.
CREATE TABLE IF NOT EXISTS workspaces (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    slug        TEXT NOT NULL,
    title       TEXT NOT NULL,
    owner       TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    goal        TEXT NOT NULL DEFAULT '',
    -- The notes a workspace held before they became a document. The notes of a
    -- workspace are the body of `documents/<owner>/ws-<slug>-notes.md`, and
    -- only the migration of joshua_core.workspace_notes reads this column.
    notes       TEXT NOT NULL DEFAULT '',
    servers     JSONB NOT NULL DEFAULT '[]'::jsonb,
    model       TEXT,
    notify      TEXT NOT NULL DEFAULT 'none'
                CHECK (notify IN ('none', 'questions', 'questions+finishes')),
    status      TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'paused', 'archived')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The agent of this workspace: the slug of a `wiki/agents/<slug>.md` file of
-- kind `workspace`, or '' for none. It sets the words and the tools of the
-- thread (joshua_core.agents). It replaces the writing style the column
-- `style` held: a workspace of style `ste` or `coach` takes the agent file of
-- that name, and one of style `none` takes no agent. The move runs once per
-- workspace and is safe to run again: a row that already names an agent keeps
-- it, and the column goes after the move.
ALTER TABLE workspaces ADD COLUMN IF NOT EXISTS agent TEXT NOT NULL DEFAULT '';
ALTER TABLE workspaces DROP CONSTRAINT IF EXISTS workspaces_agent_check;
ALTER TABLE workspaces ADD CONSTRAINT workspaces_agent_check
    CHECK (agent = '' OR agent ~ '^[a-z0-9][a-z0-9-]{0,63}$');
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'workspaces' AND column_name = 'style'
    ) THEN
        UPDATE workspaces SET agent = style
        WHERE agent = '' AND style IN ('ste', 'coach');
    END IF;
END $$;
ALTER TABLE workspaces DROP CONSTRAINT IF EXISTS workspaces_style_check;
ALTER TABLE workspaces DROP COLUMN IF EXISTS style;

-- When something last happened in the thread of this workspace: every
-- transcript row of it stamps this column, whoever wrote it (store/repo.py).
-- `updated_at` is the last edit of the row and says nothing about the thread,
-- so the list of the threads orders by this one. A row from before the column
-- takes its `updated_at`, the newest stamp that database holds.
ALTER TABLE workspaces ADD COLUMN IF NOT EXISTS last_activity_at TIMESTAMPTZ;
UPDATE workspaces SET last_activity_at = updated_at WHERE last_activity_at IS NULL;
ALTER TABLE workspaces ALTER COLUMN last_activity_at SET DEFAULT now();
ALTER TABLE workspaces ALTER COLUMN last_activity_at SET NOT NULL;

-- A shared workspace is one thread that several people write in. `members`
-- holds the ids beside the owner, and they never change after the create.
ALTER TABLE workspaces ADD COLUMN IF NOT EXISTS shared BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE workspaces ADD COLUMN IF NOT EXISTS members JSONB NOT NULL DEFAULT '[]'::jsonb;
-- "the shared workspaces that hold this person", for the list and the reach rule.
CREATE INDEX IF NOT EXISTS ix_workspaces_members ON workspaces USING gin (members);

-- When this workspace was closed: `update_workspace` stamps it with the change
-- of the status to `archived` and clears it when the status leaves `archived`
-- (store/repo.py), so the Profile page of the viewer says the day each closed
-- workspace was closed. A row closed before the column takes its `updated_at`,
-- the nearest stamp that database holds.
ALTER TABLE workspaces ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ;
UPDATE workspaces SET archived_at = updated_at
WHERE status = 'archived' AND archived_at IS NULL;

-- The status is part of the uniqueness of a slug: a closed (archived)
-- workspace frees its name at once, so a new workspace of the same title takes
-- the plain slug, while the archived row keeps the slug it was created with.
-- Nothing is ever renamed. A slug lookup therefore orders the live rows first
-- (store/repo.py), and the permanent address of a workspace is its id.
-- A database from before this rule holds the inline UNIQUE (owner, slug),
-- which knew nothing of the status, under the name Postgres gives such a
-- constraint, and the shared index without the status. Both go, so a fresh
-- database and a migrated one hold the same two indexes and nothing else.
ALTER TABLE workspaces DROP CONSTRAINT IF EXISTS workspaces_owner_slug_key;
DROP INDEX IF EXISTS ux_workspaces_shared_slug;
-- One slug per owner among the workspaces that are not archived.
CREATE UNIQUE INDEX IF NOT EXISTS ux_workspaces_owner_slug_live
    ON workspaces (owner, slug) WHERE status <> 'archived';
-- The slug of a shared workspace is one for everyone, so no second live one
-- takes it.
CREATE UNIQUE INDEX IF NOT EXISTS ux_workspaces_shared_slug_live
    ON workspaces (slug) WHERE shared AND status <> 'archived';

CREATE TABLE IF NOT EXISTS workspace_items (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    kind         TEXT NOT NULL
                 CHECK (kind IN ('document', 'artifact', 'plan', 'wiki', 'tasks_project',
                                 'task', 'assignment', 'developer_task', 'pr', 'link',
                                 'file', 'repo')),
    ref          TEXT NOT NULL,
    title        TEXT NOT NULL DEFAULT '',
    url          TEXT,
    added_by     TEXT NOT NULL DEFAULT 'agent',
    added_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    pinned       BOOLEAN NOT NULL DEFAULT FALSE,
    seen         BOOLEAN NOT NULL DEFAULT TRUE
);
-- Adding an item again updates the row.
CREATE UNIQUE INDEX IF NOT EXISTS uq_workspace_items_ref
    ON workspace_items (workspace_id, kind, ref);
-- What an item is to its workspace, when it is not just a link: `notes` marks
-- the notes document of the workspace (joshua_core.workspace_notes). NULL for
-- every other item, which is every item from before the column.
ALTER TABLE workspace_items ADD COLUMN IF NOT EXISTS role TEXT;

-- A `repo` item names a repository of the work: `ref` is the address, `title`
-- the role it plays, and `state` whether the work still touches it. The kinds
-- are a constrained set, so a database from before the kind takes the check
-- again with `repo` in it; the name is the one Postgres gave the inline check.
ALTER TABLE workspace_items DROP CONSTRAINT IF EXISTS workspace_items_kind_check;
ALTER TABLE workspace_items ADD CONSTRAINT workspace_items_kind_check
    CHECK (kind IN ('document', 'artifact', 'plan', 'wiki', 'tasks_project',
                    'task', 'assignment', 'developer_task', 'pr', 'link',
                    'file', 'repo'));
-- The state of a `repo` item. NULL for every other item, and for a `repo`
-- item it reads as `live`.
ALTER TABLE workspace_items ADD COLUMN IF NOT EXISTS state TEXT;
ALTER TABLE workspace_items DROP CONSTRAINT IF EXISTS workspace_items_state_check;
ALTER TABLE workspace_items ADD CONSTRAINT workspace_items_state_check
    CHECK (state IS NULL OR state IN ('live', 'retired'));

-- The long jobs of a workspace: the running charm of its chat
-- (joshua_core.workspace_jobs). A row is written when a job starts and ended
-- when it ends, so the charm survives a restart of core and has no timeout.
-- `kind` is the kind of job, for the match of an end and for the log, and it
-- never reaches a screen. `ref` is the id the job has in its own service, or
-- '' for a job with none. `label` is the line the charm says.
-- `outcome`: 'done' or 'failed'; `detail` says why a job failed.
CREATE TABLE IF NOT EXISTS workspace_jobs (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    kind         TEXT NOT NULL,
    ref          TEXT NOT NULL DEFAULT '',
    label        TEXT NOT NULL DEFAULT '',
    started_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at     TIMESTAMPTZ,
    outcome      TEXT CHECK (outcome IN ('done', 'failed')),
    detail       TEXT NOT NULL DEFAULT ''
);
-- "the jobs of this workspace that have not ended", which is every read.
CREATE INDEX IF NOT EXISTS ix_workspace_jobs_running
    ON workspace_jobs (workspace_id) WHERE ended_at IS NULL;

-- When Joshua may reach one person of one workspace (see store/notify.py).
-- `mode`: 'off' never, 'decide' when the thread needs them, 'all' on every
-- turn another person writes. A person with no row takes the default of the
-- workspace: 'decide' in a shared one, 'off' in a personal one, so this table
-- is empty until somebody changes a mode. `last_notified_at` is the
-- ten-minute guard of `notify_user`: one notification per person per
-- workspace in that time.
CREATE TABLE IF NOT EXISTS notify_prefs (
    person_id        TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    workspace_id     UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    mode             TEXT NOT NULL DEFAULT 'decide'
                     CHECK (mode IN ('off', 'decide', 'all')),
    last_notified_at TIMESTAMPTZ,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (person_id, workspace_id)
);

-- The secret of a person, for the sign-in of the viewer (see joshua_core.auth_api).
-- Only the bcrypt hash is stored, and no route ever gives it back. A hard
-- delete of a person takes the row with it.
CREATE TABLE IF NOT EXISTS auth_secret (
    person_id   TEXT PRIMARY KEY REFERENCES people(id) ON DELETE CASCADE,
    secret_hash TEXT NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The settings of the instance, one row per setting (see store/settings.py).
-- `key` is namespaced by a dotted prefix, such as `push.vapid_public_key`.
-- `value` holds the text of a plain setting, and the ciphertext of a secret
-- one: `is_secret` says which, and no route ever answers a secret value.
-- `updated_by` is the person who wrote it last, or NULL for server code.
-- Nothing reads this table until a row exists.
CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL DEFAULT '',
    is_secret  BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_by TEXT
);

-- The web push subscriptions, one row per browser a person subscribed with
-- (see store/push.py). One person has several rows, one per device, and
-- `endpoint` is the push service URL of that browser, so it is unique: a
-- browser that subscribes again updates its row. `p256dh` and `auth` are the
-- keys the payload is encrypted to (RFC 8291). `failures` counts the sends in
-- a row that the push service refused; a row over the threshold is dropped,
-- and a 404 or a 410 drops it at once.
CREATE TABLE IF NOT EXISTS push_subscriptions (
    id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    person_id  TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    endpoint   TEXT NOT NULL UNIQUE,
    p256dh     TEXT NOT NULL,
    auth       TEXT NOT NULL,
    user_agent TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_ok_at TIMESTAMPTZ,
    failures   INT NOT NULL DEFAULT 0
);
-- "the subscriptions of this person", for a send and for the list.
CREATE INDEX IF NOT EXISTS ix_push_subscriptions_person
    ON push_subscriptions (person_id);

-- The marker of the one-time import of the viewer passwords into auth_secret.
-- This schema has no key/value or meta table, so the import gets this small
-- one of its own: one row, the id of the import.
CREATE TABLE IF NOT EXISTS auth_import_marker (
    id           TEXT PRIMARY KEY,
    done_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    rows_written INT NOT NULL DEFAULT 0
);

-- The inbound messages that started a turn, for a short window: a message
-- that channels posts again after a restart is a duplicate, and it does not
-- run a second turn. The key names the channel, the chat, and the message id
-- of the platform. Rows older than the window are deleted at the next claim.
CREATE TABLE IF NOT EXISTS turn_message_seen (
    key     TEXT PRIMARY KEY,
    seen_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_turn_message_seen_seen_at
    ON turn_message_seen (seen_at);

-- The hold of a chat thread: the messages a person wrote while a turn of that
-- thread was still running (see joshua_core.turns). The rows are here and not
-- in the process, so a restart of core keeps every waiting message. `channel`
-- and `person_id` name the thread, as the `/v1/holds` routes do; `person_id`
-- references nothing, because a hold is written for the person the route names
-- and reads no roster. `attachments` holds the files channels landed for the
-- message, each the JSON of one inbound attachment, so a stored path stays on
-- the server. `state` is `waiting` while the message waits for a turn, and
-- `dropped` once the age limit took it: a dropped row keeps its full text
-- until a client reads it, and that read deletes the row, so the words reach
-- the person once and are never lost. `waiting_since` is the start of the age
-- limit: the time of the hold, and the end of each turn of the thread sets it
-- again, so a message waits as long as the turn it waits for runs.
CREATE TABLE IF NOT EXISTS held_message (
    id            TEXT PRIMARY KEY,
    channel       TEXT NOT NULL,
    person_id     TEXT NOT NULL,
    text          TEXT NOT NULL DEFAULT '',
    attachments   JSONB NOT NULL DEFAULT '[]'::jsonb,
    state         TEXT NOT NULL DEFAULT 'waiting'
                  CHECK (state IN ('waiting', 'dropped')),
    held_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    waiting_since TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- "the hold of this thread, oldest first", for every hold route.
CREATE INDEX IF NOT EXISTS ix_held_message_thread
    ON held_message (channel, person_id, state, held_at);
"""


# The live tasks that no single human owns. A task of a shared room's voice
# speaker belongs to that speaker, and a task of a group thread belongs to
# nobody, so neither is any one person's: only a person with the `owner` role
# manages them. `init_schema` logs these two counts when either is not zero,
# so an operator can see how many such tasks an instance carries.
TASK_OWNER_REPORT_SQL = """
SELECT count(*) FILTER (WHERE ch.channel_type = 'voice') AS room_voice,
       count(*) FILTER (WHERE t.owner_id IS NULL) AS no_owner
  FROM tasks t
  JOIN conversations c ON c.id = t.conversation_id
  LEFT JOIN channels ch ON ch.id = c.channel_id
 WHERE t.status IN ('active', 'paused')
"""


# The schema step of a renamed MCP server (``SERVER_RENAMES``). A workspace
# stores the names of the servers it picked, so a rename of the ``mcp`` section
# leaves a name that the configuration does not have and the thread loses that
# tool. Every row is rewritten, the archived ones with the live ones, and the
# names keep the order they had; a name that the rename maps onto a name the
# row already holds is kept once. The statement is safe to run again: it
# matches only a row that still holds an old name, and after the rewrite no
# row holds one.
WORKSPACE_SERVER_RENAME_SQL = """
UPDATE workspaces AS w
   SET servers = (
           SELECT COALESCE(jsonb_agg(kept.name ORDER BY kept.first_at), '[]'::jsonb)
             FROM (
                   SELECT COALESCE(%(renames)s::jsonb ->> s.name, s.name) AS name,
                          min(s.at) AS first_at
                     FROM jsonb_array_elements_text(w.servers)
                          WITH ORDINALITY AS s(name, at)
                    GROUP BY 1
                  ) AS kept
       )
 WHERE w.servers ?| %(old)s::text[]
"""

# The same rename in ``added_by`` of a workspace item, which says which tool
# call added the item, as ``tool:<server>``, so the item names the server that
# is gone.
ITEM_ADDED_BY_RENAME_SQL = """
UPDATE workspace_items
   SET added_by = %(renames)s::jsonb ->> added_by
 WHERE added_by = ANY(%(old)s::text[])
"""

# The same rename in the setting that names the servers a new workspace starts
# with (``workspaces.default_servers`` of ``workspaces_api``, one line of names
# separated by a comma). The options route drops a name the configuration does
# not have, so until this is rewritten every new workspace starts without that
# tool. The names keep their order, each one once, and the line is written
# with one comma and one space between them.
DEFAULT_SERVERS_SETTING_KEY = "workspaces.default_servers"
DEFAULT_SERVERS_RENAME_SQL = """
UPDATE settings AS t
   SET value = (
           SELECT COALESCE(string_agg(kept.name, ', ' ORDER BY kept.first_at), '')
             FROM (
                   SELECT COALESCE(%(renames)s::jsonb ->> trim(s.name), trim(s.name)) AS name,
                          min(s.at) AS first_at
                     FROM unnest(string_to_array(t.value, ','))
                          WITH ORDINALITY AS s(name, at)
                    WHERE trim(s.name) <> ''
                    GROUP BY 1
                  ) AS kept
       )
 WHERE t.key = %(setting)s
   AND ARRAY(
           SELECT trim(name) FROM unnest(string_to_array(t.value, ',')) AS u(name)
       ) && %(old)s::text[]
"""

# Every server name a workspace holds that the configuration does not name.
# The rename above leaves no old name behind, so a name here is one that no
# release renamed: the server was removed from the ``mcp`` section, or it was
# renamed and no entry says so. ``init_schema`` logs one line for each.
UNKNOWN_SERVER_SQL = """
SELECT w.slug AS slug, s.name AS server
  FROM workspaces AS w, LATERAL jsonb_array_elements_text(w.servers) AS s(name)
 WHERE NOT (s.name = ANY(%(known)s::text[]))
 ORDER BY w.slug, s.name
"""


async def rename_servers(conn: AsyncConnection) -> dict[str, int]:
    """Rewrite each renamed server name, and return the rows changed by table.

    One pass over each place of this schema that stores a server name: the
    servers of a workspace, the ``added_by`` of a workspace item, and the
    setting of the servers a new workspace starts with. It changes nothing when
    no row holds an old name, so a second start is a no-op.
    """
    names = {"renames": Jsonb(SERVER_RENAMES), "old": list(SERVER_RENAMES)}
    items = {f"tool:{old}": f"tool:{new}" for old, new in SERVER_RENAMES.items()}
    workspaces = await conn.execute(WORKSPACE_SERVER_RENAME_SQL, names)
    added_by = await conn.execute(
        ITEM_ADDED_BY_RENAME_SQL, {"renames": Jsonb(items), "old": list(items)}
    )
    default = await conn.execute(
        DEFAULT_SERVERS_RENAME_SQL, {**names, "setting": DEFAULT_SERVERS_SETTING_KEY}
    )
    return {
        "workspaces": workspaces.rowcount,
        "workspace_items": added_by.rowcount,
        "settings": default.rowcount,
    }


class Database:
    """Owns the async connection pool and exposes it to the repo."""

    def __init__(self, database_url: str, *, min_size: int = 1, max_size: int = 10):
        self._url = database_url
        self._min_size = min_size
        self._max_size = max_size
        self.pool: AsyncConnectionPool | None = None

    async def connect(self) -> None:
        # open=False + explicit open() avoids the "opened in constructor" warning
        # and lets the lifespan control startup ordering.
        self.pool = AsyncConnectionPool(
            self._url,
            min_size=self._min_size,
            max_size=self._max_size,
            open=False,
            kwargs={"row_factory": dict_row, "autocommit": True},
        )
        await self.pool.open(wait=True, timeout=30)
        logger.info({"message": "Postgres pool open"})

    async def init_schema(self, known_servers: Collection[str] | None = None) -> None:
        """Apply the schema, rewrite a renamed server name, and report.

        ``known_servers`` is the server names of the ``mcp`` section. With it,
        the start logs one warning for each server name a workspace holds that
        the configuration does not name. Without it the check does not run, so
        a caller that has no configuration applies the schema alone.
        """
        assert self.pool is not None, "connect() first"
        unknown: list[dict[str, str]] = []
        async with self.pool.connection() as conn:
            await conn.execute(SCHEMA_SQL)
            renamed = await rename_servers(conn)
            cur = await conn.execute(TASK_OWNER_REPORT_SQL)
            report = await cur.fetchone()
            if known_servers is not None:
                cur = await conn.execute(UNKNOWN_SERVER_SQL, {"known": list(known_servers)})
                unknown = await cur.fetchall()
        logger.info({"message": "Schema verified"})
        if any(renamed.values()):
            logger.info({"message": "renamed a stored server name", **renamed})
        for row in unknown:
            logger.warning(
                {
                    "message": "a workspace names a server the configuration does not have",
                    "workspace": row["slug"],
                    "server": row["server"],
                }
            )
        room_voice = int((report or {}).get("room_voice") or 0)
        no_owner = int((report or {}).get("no_owner") or 0)
        if room_voice or no_owner:
            logger.info(
                {
                    "message": "scheduled tasks that no single person owns",
                    "room_voice": room_voice,
                    "no_owner": no_owner,
                }
            )

    async def close(self) -> None:
        if self.pool is not None:
            await self.pool.close()
            self.pool = None
            logger.info({"message": "Postgres pool closed"})
