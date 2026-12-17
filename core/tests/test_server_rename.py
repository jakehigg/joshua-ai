"""The schema step that rewrites a renamed MCP server name, and the warning
the start logs for a stored name the configuration does not name.

A workspace stores the names of the servers it picked, so the rename of a
server in the ``mcp`` section leaves a list that names no server. These run
against a live Postgres (``DATABASE_URL``), as the other store tests do.
"""

from __future__ import annotations

import json

import pytest
from joshua_core.store.db import (
    DEFAULT_SERVERS_SETTING_KEY,
    Database,
    rename_servers,
)
from joshua_shared.gateway_mcp import SERVER_RENAMES

pytestmark = pytest.mark.integration

# The one rename of this release: the entry the step carries.
OLD = "developer-addon"
NEW = "developer"
# The servers of the configuration in these tests.
KNOWN = [NEW, "github", "tasks"]


async def _workspace(db: Database, slug: str, servers: list[str], status: str = "active") -> str:
    async with db.pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO workspaces (slug, title, owner, servers, status) "
            "VALUES (%s, %s, 'alex', %s::jsonb, %s) RETURNING id",
            (slug, slug.title(), json.dumps(servers), status),
        )
        return str((await cur.fetchone())["id"])


async def _servers(db: Database, slug: str) -> list[str]:
    async with db.pool.connection() as conn:
        cur = await conn.execute("SELECT servers FROM workspaces WHERE slug = %s", (slug,))
        return (await cur.fetchone())["servers"]


async def test_a_stored_old_name_becomes_the_name_the_config_has(repo, db: Database) -> None:
    """The step rewrites the name and keeps the order of the list."""
    assert SERVER_RENAMES == {OLD: NEW}
    await repo.upsert_person("alex", "Alex")
    await _workspace(db, "release", [OLD, "github"])

    await db.init_schema(known_servers=KNOWN)

    assert await _servers(db, "release") == [NEW, "github"]


async def test_an_archived_workspace_is_rewritten_too(repo, db: Database) -> None:
    """Every row is rewritten, whatever its status: a workspace that is opened
    again holds the name the configuration has."""
    await repo.upsert_person("alex", "Alex")
    await _workspace(db, "closed", [OLD], status="archived")
    await _workspace(db, "resting", [OLD], status="paused")

    await db.init_schema(known_servers=KNOWN)

    assert await _servers(db, "closed") == [NEW]
    assert await _servers(db, "resting") == [NEW]


async def test_a_row_that_holds_both_names_keeps_one(repo, db: Database) -> None:
    await repo.upsert_person("alex", "Alex")
    await _workspace(db, "both", ["github", OLD, NEW])

    await db.init_schema(known_servers=KNOWN)

    assert await _servers(db, "both") == ["github", NEW]


async def test_the_added_by_of_a_workspace_item_is_rewritten(repo, db: Database) -> None:
    """``added_by`` says which tool call added the item, as ``tool:<server>``."""
    await repo.upsert_person("alex", "Alex")
    workspace = await _workspace(db, "items", [OLD])
    async with db.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO workspace_items (workspace_id, kind, ref, added_by) "
            "VALUES (%s, 'developer_task', '77', %s), (%s, 'link', 'https://x/1', 'tool:github')",
            (workspace, f"tool:{OLD}", workspace),
        )

    await db.init_schema(known_servers=KNOWN)

    async with db.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT ref, added_by FROM workspace_items WHERE workspace_id = %s ORDER BY ref",
            (workspace,),
        )
        rows = await cur.fetchall()
    assert [(r["ref"], r["added_by"]) for r in rows] == [
        ("77", f"tool:{NEW}"),
        ("https://x/1", "tool:github"),
    ]


async def test_the_servers_a_new_workspace_starts_with_are_rewritten(repo, db: Database) -> None:
    """``workspaces.default_servers`` is the pre-pick of the create dialog, as
    one line of names, and the options route drops a name the configuration
    does not have: an old name there keeps every new workspace without the
    tool."""
    await repo.settings.set(DEFAULT_SERVERS_SETTING_KEY, f"files, {OLD},github")

    await db.init_schema(known_servers=KNOWN)

    stored = await repo.settings.get(DEFAULT_SERVERS_SETTING_KEY, decrypt=False)
    assert stored.value == f"files, {NEW}, github"


async def test_a_name_in_no_map_stays_and_the_start_logs_it(
    repo, db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    """A name that no release renamed is left as it is, and one warning names
    the workspace and the server, so an operator sees it on the first start."""
    await repo.upsert_person("alex", "Alex")
    await _workspace(db, "crm-work", ["crm", "github"])

    with caplog.at_level("WARNING"):
        await db.init_schema(known_servers=KNOWN)

    assert await _servers(db, "crm-work") == ["crm", "github"]
    warnings = [
        r.msg for r in caplog.records if isinstance(r.msg, dict) and r.msg.get("server") == "crm"
    ]
    assert len(warnings) == 1
    assert warnings[0]["workspace"] == "crm-work"


async def test_a_second_run_changes_nothing(repo, db: Database) -> None:
    """The step is idempotent: the second start rewrites no row."""
    await repo.upsert_person("alex", "Alex")
    await _workspace(db, "release", [OLD, "github"])
    await db.init_schema(known_servers=KNOWN)
    after_first = await _servers(db, "release")

    async with db.pool.connection() as conn:
        assert await rename_servers(conn) == {
            "workspaces": 0,
            "workspace_items": 0,
            "settings": 0,
        }
    assert await _servers(db, "release") == after_first
