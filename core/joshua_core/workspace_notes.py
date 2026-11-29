"""The notes of a workspace, as one document on the data volume.

The notes are the memory of a workspace: standing facts and rules in ``## ``
sections, which every turn of the thread carries in the workspace block. They
live in one document, ``documents/<owner>/ws-<slug>-notes.md``, where
``<owner>`` is the owner of the workspace or ``shared`` for a shared one. The
workspace creates it at create time, and it is an item of the workspace, of
kind ``document``, pinned and marked ``role: notes``, so it stands first in the
Items panel of the viewer and opens as a document.

This module is the one reader and the one writer of that document in core:

- :func:`read_notes` gives the body, without the frontmatter;
- :func:`write_notes` replaces the body and keeps the frontmatter;
- :func:`open_comments` reads the comments a person left on it and that
  nobody has resolved, which the block shows as "Comments on the notes";
- :func:`ensure_notes` makes the document and the pinned item, and
  :func:`migrate_notes` copies the ``notes`` column of each workspace from
  before the document into it. Both are safe to run again.

The gateway owns the rest of ``documents/``: its ``documents`` server writes
every other document, and the agent reads this one with ``read_document`` and
resolves a comment on it with ``resolve_document_comment``. The file is the
truth, so an edit through either side is the notes of the next turn.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from joshua_shared import layout, wikigit
from joshua_shared.log import get_logger

from joshua_core.store.models import Workspace
from joshua_core.store.repo import SHARED_NAMESPACE, Repo

logger = get_logger("workspace_notes")

# The flag that marks the item of the notes document. It is not a kind: the
# item is a document like any other, and this says which document it is.
NOTES_ROLE = "notes"
# The title of the item and of the document.
NOTES_TITLE = "Workspace notes"
# The kind and the status the document carries, as the documents server writes
# them: the notes are a note, and they are in use.
NOTES_KIND = "note"
NOTES_STATUS = "active"
# The comments of a document are one JSON object a line in this file beside it.
COMMENTS_SUFFIX = ".comments.jsonl"
# The most open comments the block shows.
MAX_COMMENTS = 20


def notes_owner(workspace: Workspace) -> str:
    """The documents folder of the notes: ``shared`` for a shared workspace,
    its owner for a personal one."""
    return SHARED_NAMESPACE if workspace.shared else workspace.owner


def notes_slug(workspace: Workspace) -> str:
    """``ws-<slug>-notes``, the slug of the notes document."""
    return f"ws-{workspace.slug}-notes"


def notes_path(workspace: Workspace) -> str:
    """``documents/<owner>/ws-<slug>-notes.md``, the path of the document on
    the volume and the ref of its item."""
    return f"{layout.DOCUMENTS}/{notes_owner(workspace)}/{notes_slug(workspace)}.md"


def notes_url(workspace: Workspace) -> str:
    """``/documents/<owner>/ws-<slug>-notes``, the page of the viewer that
    opens the notes."""
    return f"/{layout.DOCUMENTS}/{notes_owner(workspace)}/{notes_slug(workspace)}"


def notes_file(workspace: Workspace, root: Path | str | None = None) -> Path:
    """The file of the notes on the data volume."""
    folder = layout.documents_owner_dir(notes_owner(workspace), root)
    return folder / f"{notes_slug(workspace)}.md"


# --- the document ------------------------------------------------------------


def _split(raw: str) -> tuple[list[str], str]:
    """``(frontmatter lines, body)`` of a document. A document with no closed
    ``---`` block has no frontmatter, and all of it is the body."""
    lines = raw.splitlines()
    if not lines or lines[0].strip() != "---":
        return [], raw
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            return lines[1:index], "\n".join(lines[index + 1 :]).lstrip("\n")
    return [], raw


def _quote(value: str) -> str:
    """``value`` as a YAML double-quoted scalar. JSON escaping is YAML's."""
    return json.dumps(value, ensure_ascii=False)


def _frontmatter(workspace: Workspace, kept: list[str], stamp: str) -> list[str]:
    """The frontmatter of the notes: the lines the document has, with
    ``updated`` set, or a fresh block for a document that has none."""
    if not kept:
        return [
            f"title: {_quote(f'{workspace.title} notes')}",
            f"kind: {NOTES_KIND}",
            f"status: {NOTES_STATUS}",
            f"tags: [ws:{workspace.slug}]",
            f"summary: {_quote(f'The standing notes of the workspace {workspace.title}.')}",
            f"created: {stamp}",
            f"updated: {stamp}",
        ]
    lines = [line for line in kept if not line.startswith("updated:")]
    return [*lines, f"updated: {stamp}"]


def read_notes(workspace: Workspace, root: Path | str | None = None) -> str:
    """The notes of a workspace: the body of its document, without the
    frontmatter. Empty when no document is there yet."""
    file = notes_file(workspace, root)
    try:
        raw = file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return _split(raw)[1].strip()


def write_notes(workspace: Workspace, notes: str, root: Path | str | None = None) -> None:
    """Replace the body of the notes document and keep its frontmatter.

    The write is atomic, and it is one commit of the documents repository when
    that repository is there, so each version of the notes is kept.
    """
    file = notes_file(workspace, root)
    try:
        raw = file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        raw = ""
    kept, _ = _split(raw)
    stamp = datetime.now(UTC).isoformat(timespec="seconds")
    block = "\n".join(_frontmatter(workspace, kept, stamp))
    body = notes.strip()
    text = f"---\n{block}\n---\n{body}\n" if body else f"---\n{block}\n---\n"
    _atomic_write(file, text.encode("utf-8"))
    _commit(file, f"workspace notes: {notes_path(workspace)}", root)


def _atomic_write(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` atomically, creating the parent folder."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, tmp = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _commit(file: Path, message: str, root: Path | str | None = None) -> None:
    """Commit the write in the documents repository, when the gateway has
    made one. A failure is logged and never breaks the write."""
    base = layout.documents_root(root)
    if not (base / ".git").is_dir():
        return
    try:
        wikigit.commit(base, [file], message)
    except Exception as exc:  # noqa: BLE001 — a commit never breaks the write
        logger.warning({"message": "notes commit failed", "error": type(exc).__name__})


# --- the comments ------------------------------------------------------------


@dataclass(frozen=True)
class NotesComment:
    """One open comment a person left on the notes document."""

    id: str
    line_no: int
    line_text: str
    body: str
    author: str

    def line(self) -> str:
        """The comment on one line of the block."""
        where = f'line {self.line_no} "{self.line_text}"' if self.line_no else "the notes"
        return f"- #{self.id} on {where}: {self.body} ({self.author})"


def comments_file(workspace: Workspace, root: Path | str | None = None) -> Path:
    """The comments file beside the notes document."""
    file = notes_file(workspace, root)
    return file.with_name(f"{file.stem}{COMMENTS_SUFFIX}")


def _comment(row: Any) -> NotesComment | None:
    if not isinstance(row, dict) or row.get("resolved_at"):
        return None
    body = " ".join(str(row.get("body") or "").split())
    if not body:
        return None
    try:
        line_no = int(row.get("line_no") or 0)
    except (TypeError, ValueError):
        line_no = 0
    return NotesComment(
        id=str(row.get("id") or ""),
        line_no=max(line_no, 0),
        line_text=" ".join(str(row.get("line_text") or "").split()),
        body=body,
        author=str(row.get("author") or "the person"),
    )


def open_comments(workspace: Workspace, root: Path | str | None = None) -> list[NotesComment]:
    """The comments on the notes document that nobody has resolved, oldest
    first. No comments file, or a line that does not parse, gives none."""
    try:
        raw = comments_file(workspace, root).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out: list[NotesComment] = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        comment = _comment(row)
        if comment is not None:
            out.append(comment)
    return out[:MAX_COMMENTS]


# --- the item and the migration ---------------------------------------------


async def ensure_notes(
    repo: Repo, workspace: Workspace, *, notes: str = "", root: Path | str | None = None
) -> None:
    """Make the notes document of a workspace and its pinned item.

    A document that is already there keeps its text: ``notes`` is written only
    when there is no document yet, so a second call changes nothing.
    """
    if not notes_file(workspace, root).exists():
        write_notes(workspace, notes, root)
    await repo.add_workspace_item(
        workspace.id,
        "document",
        notes_path(workspace),
        NOTES_TITLE,
        url=notes_url(workspace),
        added_by="core",
        pinned=True,
        role=NOTES_ROLE,
        rename=False,
    )


async def migrate_notes(repo: Repo, root: Path | str | None = None) -> int:
    """Give every workspace its notes document, and return how many were
    written.

    A workspace from before the document holds its notes in the ``notes``
    column; this copies that text into the document once. It is safe to run
    again: a workspace whose document is there keeps it, and the item is
    written by its kind and ref, so no second item appears. It never stops the
    start of core.
    """
    written = 0
    try:
        workspaces = await repo.list_all_workspaces()
    except Exception as exc:  # noqa: BLE001 — a migration never stops the start
        logger.warning({"message": "notes migration failed", "error": type(exc).__name__})
        return 0
    for workspace in workspaces:
        try:
            fresh = not notes_file(workspace, root).exists()
            await ensure_notes(repo, workspace, notes=workspace.notes, root=root)
            written += 1 if fresh else 0
        except Exception as exc:  # noqa: BLE001 — one workspace never stops the rest
            logger.warning(
                {
                    "message": "notes migration failed",
                    "workspace": workspace.id,
                    "error": type(exc).__name__,
                }
            )
    if written:
        logger.info({"message": "workspace notes documents written", "count": written})
    return written
