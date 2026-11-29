"""The notes of a workspace as a document: the file, the pinned item, the
migration, the block text, and the Rules guard of the agent's tools.

The data volume is a tmp_path, and a fake repo stands in for Postgres.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from engine_fakes import BASE_CONFIG  # noqa: F401 — the fakes load the config
from joshua_core.engine import workspace as ws
from joshua_core.engine.tools import ToolDeps
from joshua_core.engine.tools import workspace as ws_tools
from joshua_core.store.models import Channel, Workspace, WorkspaceItem
from joshua_core.workspace_notes import (
    NOTES_ROLE,
    NOTES_TITLE,
    comments_file,
    ensure_notes,
    migrate_notes,
    notes_file,
    notes_path,
    notes_url,
    open_comments,
    read_notes,
    write_notes,
)

pytestmark = pytest.mark.anyio

WS_ID = "11111111-1111-1111-1111-111111111111"


def _ws(**fields: Any) -> Workspace:
    base = dict(id=WS_ID, slug="solar", title="Solar install", owner="alex", goal="Go solar")
    base.update(fields)
    return Workspace(**base)


class _Repo:
    """``list_all_workspaces`` and ``add_workspace_item``, in memory."""

    def __init__(self, *workspaces: Workspace) -> None:
        self.workspaces = list(workspaces)
        self.items: list[dict[str, Any]] = []

    async def list_all_workspaces(self, status: str | None = None) -> list[Workspace]:
        return [w for w in self.workspaces if status is None or w.status == status]

    async def add_workspace_item(self, workspace_id, kind, ref, title, **kw) -> None:
        row = {"workspace_id": workspace_id, "kind": kind, "ref": ref, "title": title, **kw}
        for item in self.items:
            if (item["workspace_id"], item["kind"], item["ref"]) == (workspace_id, kind, ref):
                item.update({k: v for k, v in row.items() if v is not None})
                return
        self.items.append(row)


def _comment(**fields: Any) -> str:
    row = {
        "id": "c1",
        "line_no": 3,
        "line_text": "- no calls before nine",
        "body": "make it ten",
        "author": "alex",
        "created_at": "2026-11-29T09:00:00+00:00",
        "resolved_at": None,
    }
    row.update(fields)
    return json.dumps(row)


# --- the document ------------------------------------------------------------


def test_the_notes_of_a_workspace_are_one_document_of_its_owner(tmp_path) -> None:
    assert notes_path(_ws()) == "documents/alex/ws-solar-notes.md"
    assert notes_url(_ws()) == "/documents/alex/ws-solar-notes"
    # A shared workspace keeps its notes in the shared folder.
    shared = _ws(shared=True, members=("mia",))
    assert notes_path(shared) == "documents/shared/ws-solar-notes.md"

    assert read_notes(_ws(), tmp_path) == ""
    write_notes(_ws(), "## Rules\n\n- no calls before nine\n", tmp_path)
    assert read_notes(_ws(), tmp_path) == "## Rules\n\n- no calls before nine"
    raw = notes_file(_ws(), tmp_path).read_text(encoding="utf-8")
    assert raw.startswith("---\n") and 'title: "Solar install notes"' in raw
    assert "kind: note" in raw and "tags: [ws:solar]" in raw

    # A second write keeps the frontmatter and replaces the body.
    write_notes(_ws(), "- one rule only", tmp_path)
    again = notes_file(_ws(), tmp_path).read_text(encoding="utf-8")
    assert 'title: "Solar install notes"' in again
    assert "no calls before nine" not in again
    assert read_notes(_ws(), tmp_path) == "- one rule only"


def test_the_open_comments_of_the_notes_are_read_and_the_rest_skipped(tmp_path) -> None:
    write_notes(_ws(), "- no calls before nine", tmp_path)
    comments_file(_ws(), tmp_path).write_text(
        "\n".join(
            [
                _comment(),
                _comment(id="c2", line_no=0, line_text="", body="add the budget"),
                _comment(id="c3", body="done", resolved_at="2026-11-29T10:00:00+00:00"),
                _comment(id="c4", body="   "),
                "not json",
                "",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    comments = open_comments(_ws(), tmp_path)
    assert [c.id for c in comments] == ["c1", "c2"]
    assert comments[0].line() == '- #c1 on line 3 "- no calls before nine": make it ten (alex)'
    assert comments[1].line() == "- #c2 on the notes: add the budget (alex)"


# --- the pinned item and the migration ---------------------------------------


async def test_the_notes_document_is_the_pinned_first_item(tmp_path) -> None:
    repo = _Repo(_ws())
    await ensure_notes(repo, _ws(), notes="Stay under budget", root=tmp_path)

    assert len(repo.items) == 1
    item = repo.items[0]
    assert item["kind"] == "document" and item["ref"] == notes_path(_ws())
    assert item["title"] == NOTES_TITLE and item["url"] == notes_url(_ws())
    assert item["pinned"] is True and item["role"] == NOTES_ROLE
    assert item["added_by"] == "core"
    assert read_notes(_ws(), tmp_path) == "Stay under budget"


async def test_the_migration_copies_the_notes_once_and_runs_twice(tmp_path) -> None:
    first = _ws(notes="Stay under budget")
    second = _ws(id="22222222-2222-4222-8222-222222222222", slug="roof", notes="")
    repo = _Repo(first, second)

    assert await migrate_notes(repo, tmp_path) == 2
    assert read_notes(first, tmp_path) == "Stay under budget"
    assert read_notes(second, tmp_path) == ""
    assert [i["ref"] for i in repo.items] == [notes_path(first), notes_path(second)]

    # The agent then changes the notes, and a second run keeps that text and
    # adds no second item.
    write_notes(first, "Stay under 25k", tmp_path)
    assert await migrate_notes(repo, tmp_path) == 0
    assert read_notes(first, tmp_path) == "Stay under 25k"
    assert len(repo.items) == 2


async def test_the_migration_never_stops_the_start(tmp_path) -> None:
    class _Broken:
        async def list_all_workspaces(self, status=None):
            raise RuntimeError("no database")

    assert await migrate_notes(_Broken(), tmp_path) == 0


# --- the block ---------------------------------------------------------------


class _BlockRepo(_Repo):
    """What ``WorkspaceBlock.render`` asks of the repo."""

    def __init__(self, workspace: Workspace, items: list[WorkspaceItem]) -> None:
        super().__init__(workspace)
        self.rows = items

    async def list_workspace_items(self, workspace_id, *, unseen_only: bool = False):
        return list(self.rows)

    async def unseen_chat_rows(self, conversation_id: str):
        return []

    async def transcript_tail(self, conversation_id: str, limit: int = 40):
        return []

    async def conversation_handoff(self, conversation_id: str):
        return None


async def test_the_block_carries_the_notes_document_and_its_open_comments(tmp_path) -> None:
    workspace = _ws()
    write_notes(workspace, "## Rules\n\n- no calls before nine", tmp_path)
    comments_file(workspace, tmp_path).write_text(_comment() + "\n", encoding="utf-8")
    item = WorkspaceItem(
        id="i1",
        workspace_id=WS_ID,
        kind="document",
        ref=notes_path(workspace),
        title=NOTES_TITLE,
        pinned=True,
        role=NOTES_ROLE,
    )

    block = ws.WorkspaceBlock(_BlockRepo(workspace, [item]), str(tmp_path))
    text = await block.render(workspace, "c-ws", fresh=False)

    assert "Notes:" in text and "- no calls before nine" in text
    assert "Comments on the notes" in text
    assert '- #c1 on line 3 "- no calls before nine": make it ten (alex)' in text
    assert "resolve_document_comment" in text
    # The notes document is the first item of the block as well.
    assert f"- [pinned] document: {NOTES_TITLE}" in text


# --- the Rules section is append-only for the agent --------------------------

RULES = "## Rules\n\n- no calls before nine\n- ask before you buy\n\n## Repositories\n\n- the app"


def _deps(workspace: Workspace) -> ToolDeps:
    class _ToolRepo(_Repo):
        async def get_workspace(self, workspace_id: str):
            return workspace if workspace_id == workspace.id else None

    return ToolDeps(
        repo=_ToolRepo(workspace),
        conversation=None,
        channel=Channel(
            id=workspace.channel_id, channel_type="workspace", default_person_id=workspace.owner
        ),
        tz="UTC",
        person_id=workspace.owner,
    )


def _text(reply: dict[str, Any]) -> str:
    return reply["content"][0]["text"]


def test_a_rule_keeps_its_match_when_it_gains_a_source() -> None:
    old = "## Rules\n\n- no calls before nine"
    assert ws_tools.dropped_rules(old, "## Rules\n\n- no calls before nine (row 1420)") == []
    assert ws_tools.dropped_rules(old, "## Rules\n\n- No calls  before nine [2026-11-29]") == []
    assert ws_tools.dropped_rules(old, "## Rules\n\n- calls are fine before nine") == [
        "- no calls before nine"
    ]
    # A rule outside the Rules section is no rule.
    assert ws_tools.dropped_rules("## Repositories\n\n- the app", "## Repositories") == []


async def test_the_notes_tool_adds_a_rule_and_refuses_to_change_one(tmp_path) -> None:
    workspace = _ws()
    write_notes(workspace, RULES, tmp_path)
    deps = _deps(workspace)

    added = await ws_tools.do_update_workspace_notes(
        deps, notes=RULES + "\n- keep the receipts", data_dir=tmp_path
    )
    assert "Notes updated" in _text(added)
    assert "- keep the receipts" in read_notes(workspace, tmp_path)

    changed = await ws_tools.do_update_workspace_notes(
        deps,
        notes="## Rules\n\n- calls are fine\n- ask before you buy",
        data_dir=tmp_path,
    )
    assert "append-only" in _text(changed) and "ask the person" in _text(changed)
    assert '"- no calls before nine"' in _text(changed)
    assert "- no calls before nine" in read_notes(workspace, tmp_path)
    assert "- keep the receipts" in read_notes(workspace, tmp_path)


async def test_the_notes_section_tool_may_only_add_to_the_rules(tmp_path) -> None:
    workspace = _ws()
    write_notes(workspace, RULES, tmp_path)
    deps = _deps(workspace)

    added = await ws_tools.do_update_workspace_notes_section(
        deps,
        heading="Rules",
        text="- no calls before nine\n- ask before you buy\n- keep the receipts",
        data_dir=tmp_path,
    )
    assert "Section replaced" in _text(added)
    assert "- keep the receipts" in read_notes(workspace, tmp_path)

    for text in ("- ask before you buy", "- no calls before ten\n- ask before you buy", ""):
        refused = await ws_tools.do_update_workspace_notes_section(
            deps, heading="Rules", text=text, data_dir=tmp_path
        )
        assert "append-only" in _text(refused), text
    # Nothing was written: the three rules are all there.
    assert ws_tools.section_body(read_notes(workspace, tmp_path), "rules").splitlines() == [
        "- no calls before nine",
        "- ask before you buy",
        "- keep the receipts",
    ]

    # Another section is replaced as it was before.
    other = await ws_tools.do_update_workspace_notes_section(
        deps, heading="Repositories", text="- the other app", data_dir=tmp_path
    )
    assert "Section replaced" in _text(other)
    assert "- the other app" in read_notes(workspace, tmp_path)
