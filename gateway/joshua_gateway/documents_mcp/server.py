"""The documents MCP server, hosted in-process by the gateway as the ``documents`` builtin.

A document is what Joshua works on or has produced for a member: a plan, a
report, a spec, a meal plan, an artifact. It has an owner, a status, and many
versions. It is not the wiki: the wiki is what Joshua knows, and a document's
body is never recall.

**The root.** ``/data/documents/`` holds ``<person>/`` for each member and
``shared/`` for every member. A tool path is ``documents/<owner>/<slug>.md``
(or ``.html``). ``.trash/<UTC timestamp>/`` holds a removed document. The root
is its own git repository, made on first use; each write is one commit by
Joshua with the message ``<tool>: <path>``, and an edit adds what it changed,
so the versions of a document are its ``git log``.

**An edit.** ``edit_document`` changes any line of a document that exists, in
the frontmatter or in the body, in one version. It replaces one unique match
of ``old_string``, every match with ``replace_all``, or the lines
``start_line`` to ``end_line``, over the whole file: ``title: Party plan`` is
one more line to match. A line number counts the whole file too, so line 1 is
the opening ``---`` and a line number from ``read_document`` is the line
number an edit takes. The server checks the file the edit leaves and writes
nothing when the check fails (``store.check_front``). ``write_document``
writes a new document and rewrites one whole; with no ``body`` it changes the
frontmatter of a document that exists.

**Comments.** A comment of a person anchors to the text of its line, not to
its number. Each write of ``write_document`` and of ``edit_document`` moves
every open comment of the document onto the line that holds its text, and
writes the comments in the same version as the document. A comment whose text
is on no line stays where the write left it, and it is stale. A resolved
comment never moves.

**Access.** Members only. A member reads and writes their own folder and
``shared/``, and never the folder of another member. A guest, and a request
with no role, gets no tools: the list is empty and a call is refused. The role
and the person come from the request (``role_ctx``, ``person_ctx``), never from
a tool argument.

**Fields the server sets.** ``author``, ``created`` and ``updated`` are set
here, and ``promoted_to`` only by ``promote_document``. ``author`` is the
person, or ``assignment:<id>`` when the session of an assignment writes the
document. Then the server also sets ``assignment: <id>``. A request is of an
assignment only when its fleet identity is ``assignments`` and its
conversation header is ``assignment:<id>`` (``contracts.assignment_of``).
This is attribution, not access control: the person still decides the
folders. A caller sets
``title``, ``kind``, ``status``, ``format``, ``tags``, ``summary``, and
``scripts`` on a write, and an edit that changes ``author``, ``created``, or
``updated`` is refused.

**Scripts.** ``scripts: true`` is in the frontmatter of an HTML artifact
whose inline ``<script>`` must run, and of no other document: the server
refuses the field, and an edit that sets it, on a Markdown document, and
writes the key only for the value ``true``. The viewer reads it and runs the
script in the sandbox of the frame, with an opaque origin and no network but
the media origins of ``viewer.artifact_trusted_origins``
(``viewer_documents.artifact_policy``).
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

import mcp_types as types
from joshua_shared import layout
from joshua_shared.config import is_member
from joshua_shared.contracts import assignment_of
from joshua_shared.log import get_logger
from mcp.server.lowlevel import Server

from joshua_gateway import viewer_docstore as docstore
from joshua_gateway.documents_mcp import store
from joshua_gateway.documents_mcp.store import DocumentError
from joshua_gateway.files_mcp.boundary import BoundaryError, check_boundary
from joshua_gateway.files_mcp.paths import MEMBER, UNKNOWN, PathError
from joshua_gateway.files_mcp.paths import roots as roots_for_role
from joshua_gateway.observability import conversation_ctx, identity_ctx, person_ctx, role_ctx

_logger = get_logger("documents_mcp")

# One document is at most this many bytes, frontmatter included.
MAX_BYTES = 256 * 1024
# A search returns at most this many documents.
MAX_SEARCH_RESULTS = 50
_TRASH_STAMP = "%Y%m%dT%H%M%SZ"

_PATH_HINT = "a document path is documents/<owner>/<slug>.md, where owner is your id or shared"
_NOT_YOURS = "that folder is not yours: you reach documents/<your id>/ and documents/shared/"
_MEMBERS_ONLY = "documents are for members"


def _now() -> datetime:
    """The current UTC time. A seam the tests override for a fixed clock."""
    return datetime.now(UTC)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds")


_PATH = {"type": "string", "description": "documents/<owner>/<slug>.md or .html"}

TOOLS = [
    types.Tool(
        name="list_documents",
        description=(
            "List documents: plans, reports, specs, artifacts, and notes that you work "
            "on for a person. By default, the documents of the person you talk to and "
            "the shared ones, and no archived ones. owner is your person id or shared. "
            "Each item has path, title, kind, status, tags, summary, author, updated, "
            "assignment, and open_comments."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "owner": {"type": "string"},
                "kind": {"type": "string", "enum": list(store.KINDS)},
                "status": {"type": "string", "enum": list(store.STATUSES)},
                "tag": {"type": "string"},
                "include_archived": {"type": "boolean", "default": False},
            },
        },
    ),
    types.Tool(
        name="read_document",
        description=(
            "Read one document: its frontmatter, the whole file with a line number on "
            "each line, the number of lines, and its open comment count. "
            "numbered_document holds the file as <number>\\t<text>, line 1 being the "
            "opening --- of the frontmatter, so you can name a line for edit_document. "
            "With plain: true the body comes back as body instead, with no frontmatter "
            "and no numbers, for a caller that needs the text itself."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": _PATH,
                "plain": {
                    "type": "boolean",
                    "default": False,
                    "description": "give the plain body, with no line numbers",
                },
            },
            "required": ["path"],
        },
    ),
    types.Tool(
        name="edit_document",
        description=(
            "Change any line of one document that exists, in its frontmatter or in its "
            "body, without sending the whole file. Use this for every change of a "
            "document, and write_document for a new document or a full rewrite. Give "
            "one of the two forms, never both: old_string with new_string replaces one "
            "exact match of old_string, copied from the document, and replace_all: "
            "true replaces every match; or start_line with end_line replaces those "
            "lines with new_string, where an empty new_string removes them. A line "
            "number counts the whole file, as read_document numbers it: line 1 is the "
            "opening ---, so 'title: Party plan' is one more line to match. A match "
            "that is not unique is refused, with the line of each match; a match that "
            "is not found is refused, with the closest line. The file is checked after "
            "the edit, and nothing is written when the check fails: the frontmatter "
            "stays a well formed block of fields, status is draft, active, final, or "
            "archived, scripts: true is on an HTML document only, and author, created, "
            "and updated are the server's, which sets updated itself. Each edit is one "
            "version, whose message says what changed. Max 256 KB, and message at most "
            "500 characters."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": _PATH,
                "old_string": {"type": "string", "description": "the exact text to replace"},
                "new_string": {"type": "string", "description": "the text that replaces it"},
                "replace_all": {"type": "boolean", "default": False},
                "start_line": {
                    "type": "integer",
                    "description": "the first line to replace, from 1 at the opening ---",
                },
                "end_line": {"type": "integer", "description": "the last line to replace"},
                "message": {"type": "string", "description": "a note for the version"},
            },
            "required": ["path"],
        },
    ),
    types.Tool(
        name="write_document",
        description=(
            "Create a document, rewrite one whole, or change the frontmatter of one, "
            "at documents/<owner>/<slug>.md (or .html for an HTML artifact). Change a "
            "document that exists with edit_document instead: it changes any line of "
            "it, in the frontmatter or in the body. Use a short slug of lower case "
            "words and hyphens. "
            "body is the text without frontmatter: it is required for a new document, "
            "and optional for a change to the frontmatter of one that exists, where "
            "the body stays as it is, so a change of the title alone sends no body. A "
            "new document needs a title. On a rewrite, the fields you give change and "
            "the others stay. kind is plan, report, spec, artifact, or note (default "
            "note); status is draft, active, final, or archived (default draft). "
            "scripts: true lets the inline script of an HTML artifact run, for an "
            "artifact that answers a click; leave it out for a static page. The "
            "server sets author, created, and updated. Each write is one version. Max "
            "256 KB, title at most 200 characters, summary at most 300, at most 20 "
            "tags of at most 40 characters each, and message at most 500. A path under "
            "wiki/ is refused."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": _PATH,
                "body": {
                    "type": "string",
                    "description": (
                        "the text of the document; leave it out to change the frontmatter "
                        "of a document that exists"
                    ),
                },
                "title": {"type": "string"},
                "kind": {"type": "string", "enum": list(store.KINDS)},
                "status": {"type": "string", "enum": list(store.STATUSES)},
                "tags": {"type": "array", "items": {"type": "string"}},
                "summary": {"type": "string"},
                "format": {"type": "string", "enum": list(store.FORMATS)},
                "scripts": {
                    "type": "boolean",
                    "description": "run the inline script of an HTML artifact",
                },
                "message": {"type": "string", "description": "a note for the version"},
            },
            "required": ["path"],
        },
    ),
    types.Tool(
        name="set_document_status",
        description="Set the status of one document: draft, active, final, or archived.",
        input_schema={
            "type": "object",
            "properties": {
                "path": _PATH,
                "status": {"type": "string", "enum": list(store.STATUSES)},
            },
            "required": ["path", "status"],
        },
    ),
    types.Tool(
        name="search_documents",
        description=(
            "Find documents whose title, tags, summary, or body hold the words, case "
            "insensitive, in your folder and the shared one. Returns path, title, kind, "
            "status, and a snippet. This is not search by meaning."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "include_archived": {"type": "boolean", "default": False},
            },
            "required": ["query"],
        },
    ),
    types.Tool(
        name="promote_document",
        description=(
            "Put the durable part of a finished document into the wiki: write markdown "
            "as the wiki page wiki_path (it replaces a page that is there), then archive "
            "the document with promoted_to set to wiki_path. The page follows the rules "
            "of write_file: it is reference, never a plan or a draft."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": _PATH,
                "wiki_path": {"type": "string", "description": "wiki/<folder>/<page>.md"},
                "markdown": {"type": "string"},
                "message": {"type": "string"},
            },
            "required": ["path", "wiki_path", "markdown"],
        },
    ),
    types.Tool(
        name="trash_document",
        description="Move one document and its comments to the trash of the documents.",
        input_schema={"type": "object", "properties": {"path": _PATH}, "required": ["path"]},
    ),
    types.Tool(
        name="document_comments",
        description=(
            "Read the comments a person left on a document. Each comment names a line "
            "of the body (line_no from 1, line_text), or line_no 0 for the document as "
            "a whole; line_now is that line now, and stale is true when it changed after "
            "the comment. edited_at is there when the author wrote the body again, so "
            "read the body as it is now. Open comments only, unless include_resolved."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": _PATH,
                "include_resolved": {"type": "boolean", "default": False},
            },
            "required": ["path"],
        },
    ),
    types.Tool(
        name="resolve_document_comment",
        description=(
            "Resolve one comment on a document after you applied it, with one line "
            "that says what you did. For more than one comment, call "
            "resolve_document_comments once with all of them."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": _PATH,
                "id": {"type": "integer"},
                "resolution": {"type": "string"},
            },
            "required": ["path", "id", "resolution"],
        },
    ),
    types.Tool(
        name="resolve_document_comments",
        description=(
            "Resolve every comment of a batch you applied on one document, in one call "
            "and one version: resolutions holds one {id, resolution} for each comment, "
            "with one line that says what you did. Either all of them are resolved or "
            "none is: an id that is not on the document, and a comment that is resolved "
            "already, refuse the whole call and name each bad id. Returns the ids it "
            "resolved and how many comments are still open."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": _PATH,
                "resolutions": {
                    "type": "array",
                    "description": "one {id, resolution} for each comment you applied",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "integer"},
                            "resolution": {
                                "type": "string",
                                "description": "one line on what you did",
                            },
                        },
                        "required": ["id", "resolution"],
                    },
                },
            },
            "required": ["path", "resolutions"],
        },
    ),
]


@dataclass(frozen=True)
class Request:
    """Who calls: the person and whether the request may use the documents."""

    root_dir: Path
    person: str | None
    member: bool
    # The id of the assignment whose session sends the request, or None.
    assignment: int | None = None

    def owners(self) -> list[str]:
        """The folders this request reaches: its own (when it has one) and shared."""
        own = self.own()
        return [own, layout.DOCUMENTS_SHARED] if own else [layout.DOCUMENTS_SHARED]

    def own(self) -> str | None:
        person = self.person
        if person is None or person in (UNKNOWN, layout.DOCUMENTS_SHARED):
            return None
        try:
            layout.safe_segment(person)
        except ValueError:
            return None
        return person

    def author(self) -> str:
        """The ``author`` of a new document: ``assignment:<id>`` or the person."""
        if self.assignment is not None:
            return f"assignment:{self.assignment}"
        return self.own() or UNKNOWN


@dataclass(frozen=True)
class Doc:
    """One resolved document path, whether the file exists or not."""

    owner: str
    slug: str
    ext: str
    abs_path: Path

    @property
    def rel(self) -> str:
        """The path in the documents repository: ``<owner>/<slug>.<ext>``."""
        return f"{self.owner}/{self.slug}.{self.ext}"

    @property
    def path(self) -> str:
        return f"{layout.DOCUMENTS}/{self.rel}"

    @property
    def fmt(self) -> str:
        return "html" if self.ext == "html" else "markdown"


def _role_from_config(person: str) -> str | None:
    from joshua_shared import config

    entry = config.load().person(person)
    return entry.role if entry is not None else None


def build_documents_server(
    root_dir: Path, *, role_for: Callable[[str], str | None] | None = None
) -> Server:
    """Build the documents ``Server`` for a data volume at ``root_dir``.

    ``role_for`` returns a person's role. It is the fallback for a request that
    carries a person but no role header, as in the files server.
    """
    roles = role_for or _role_from_config

    def request() -> Request:
        person = person_ctx.get()
        role = role_ctx.get()
        if role is None and person is not None and person != UNKNOWN:
            role = roles(person)
        return Request(
            root_dir=root_dir,
            person=person,
            member=is_member(role),
            assignment=assignment_of(identity_ctx.get(), conversation_ctx.get()),
        )

    async def on_list_tools(ctx, params):
        # The gateway lists the tools once at connect, with no request, for the
        # inventory. Every request of a person who is not a member sees none.
        if identity_ctx.get() == UNKNOWN and person_ctx.get() is None and role_ctx.get() is None:
            return types.ListToolsResult(tools=TOOLS)
        return types.ListToolsResult(tools=TOOLS if request().member else [])

    async def on_call_tool(ctx, params):
        args = params.arguments or {}
        try:
            handler = _HANDLERS.get(params.name)
            if handler is None:
                raise DocumentError(f"unknown tool: {params.name}")
            req = request()
            if not req.member:
                raise DocumentError(_MEMBERS_ONLY)
            return _json(handler(req, args))
        except (DocumentError, BoundaryError, PathError) as exc:
            return _error(exc.message)

    return Server("documents", on_list_tools=on_list_tools, on_call_tool=on_call_tool)


# -- paths --------------------------------------------------------------------


def _resolve(req: Request, path: Any) -> Doc:
    """Resolve a tool path to a document path that this request may reach.

    The names follow the rules of ``viewer_docstore``, the one reader of the
    documents. Raises ``DocumentError`` for a path that is not
    ``documents/<owner>/<slug>.md`` or ``.html``, for a folder of another
    member, and for a path that a symlink takes out of the documents root. A
    message never holds an absolute path.
    """
    raw = str(path or "").strip()
    if not raw or "\x00" in raw or "\\" in raw or raw.startswith("/"):
        raise DocumentError(_PATH_HINT)
    parts = PurePosixPath(raw).parts
    if len(parts) != 3 or parts[0] != layout.DOCUMENTS:
        raise DocumentError(_PATH_HINT)
    owner, name = parts[1], parts[2]
    slug, dot, ext = name.rpartition(".")
    if not dot or ext not in docstore.FORMATS or not docstore.valid_owner(owner):
        raise DocumentError(_PATH_HINT)
    if not docstore.valid_slug(slug):
        raise DocumentError(
            f"{_PATH_HINT}; slug is letters, digits, '.', '_', and '-', "
            "and does not end in '.comments' or '.json'"
        )
    if owner not in req.owners():
        raise DocumentError(_NOT_YOURS)
    folder = layout.documents_owner_dir(owner, req.root_dir)
    abs_path = folder / name
    base = Path(os.path.realpath(layout.documents_root(req.root_dir)))
    real = Path(os.path.realpath(abs_path))
    if not real.is_relative_to(base) or folder.is_symlink() or abs_path.is_symlink():
        raise DocumentError("path escapes documents")
    return Doc(owner=owner, slug=slug, ext=ext, abs_path=abs_path)


def _existing(req: Request, path: Any) -> tuple[Doc, docstore.Document]:
    doc = _resolve(req, path)
    found = docstore.find(layout.documents_root(req.root_dir), doc.owner, doc.slug, req.owners())
    if found is None or found.ext != doc.ext:
        raise DocumentError("document not found")
    return doc, found


def _meta(found: docstore.Document) -> dict[str, Any]:
    """The frontmatter of ``found`` with each date and time as ISO text."""
    return {str(key): store.plain(value) for key, value in found.front.items()}


# -- git ----------------------------------------------------------------------


def _ensure_root(root_dir: Path) -> Path:
    """Make the documents root, its shared folder, and its git repository."""
    root = layout.documents_root(root_dir)
    layout.documents_owner_dir(layout.DOCUMENTS_SHARED, root_dir).mkdir(parents=True, exist_ok=True)
    try:
        from joshua_shared import wikigit

        wikigit.ensure_repo(root)
    except Exception as exc:  # noqa: BLE001 — git must never fail the write
        _logger.warning({"message": "documents git init failed", "error": str(exc)})
    return root


def _commit(root_dir: Path, paths: Iterable[Path], subject: str, message: Any = None) -> None:
    """Commit a write that already landed. A failure is a WARNING only."""
    note = store.one_line(message, "message", store.MAX_MESSAGE) if message else None
    text = f"{subject}\n\n{note}" if note else subject
    try:
        from joshua_shared import wikigit

        wikigit.commit(layout.documents_root(root_dir), list(paths), text)
    except Exception as exc:  # noqa: BLE001 — a commit must never fail the tool
        _logger.warning({"message": "documents commit failed", "error": str(exc)})


def _save_text(req: Request, doc: Doc, text: str) -> int:
    """Write the whole file of a document, and give its size in bytes."""
    data = text.encode("utf-8")
    if len(data) > MAX_BYTES:
        raise DocumentError("document exceeds 256 KB")
    _ensure_root(req.root_dir)
    store.atomic_write(doc.abs_path, data)
    return len(data)


def _save(req: Request, doc: Doc, meta: dict[str, Any], body: str) -> int:
    return _save_text(req, doc, store.join(meta, body))


def _moved_comments(req: Request, doc: Doc, old_body: str) -> list[Path]:
    """Move the open comments of the document onto their lines after a write,
    and give the comments file to commit with the document, or nothing.

    A comment anchors to the text of its line: a write that adds or removes
    lines above it moves the line, and the comment goes with it
    (``viewer_docstore.move_comments``). The move is in the commit of the
    write, so one version holds the document and its comments.
    """
    found = docstore.find(layout.documents_root(req.root_dir), doc.owner, doc.slug, req.owners())
    if found is None or not docstore.move_comments(found, old_body):
        return []
    return [docstore.comments_path(found)]


# -- handlers -----------------------------------------------------------------


def _item(found: docstore.Document) -> dict[str, Any]:
    return {
        "path": found.tool_path,
        "title": found.title,
        "kind": found.kind,
        "status": found.status,
        "tags": found.tags,
        "summary": found.summary,
        "author": found.author or None,
        "updated": found.updated,
        "assignment": found.assignment or None,
        "open_comments": docstore.open_count(found),
    }


def _documents(req: Request, owners: list[str]) -> list[docstore.Document]:
    return docstore.list_documents(layout.documents_root(req.root_dir), owners)


def _list_documents(req: Request, args: dict[str, Any]) -> list[dict[str, Any]]:
    owner = args.get("owner")
    if owner:
        if owner not in req.owners():
            raise DocumentError(_NOT_YOURS)
        owners = [owner]
    else:
        owners = req.owners()
    kind = store.choice(args.get("kind"), "kind", store.KINDS)
    status = store.choice(args.get("status"), "status", store.STATUSES)
    tag = args.get("tag")
    include_archived = bool(args.get("include_archived")) or status == "archived"

    items = []
    for found in _documents(req, owners):
        if kind and found.kind != kind:
            continue
        if status and found.status != status:
            continue
        if not include_archived and found.status == "archived":
            continue
        if tag and tag not in found.tags:
            continue
        items.append(_item(found))
    return items


def _read_document(req: Request, args: dict[str, Any]) -> dict[str, Any]:
    doc, found = _existing(req, args.get("path"))
    plain = store.flag(args.get("plain"), "plain") or False
    payload: dict[str, Any] = {
        "path": doc.path,
        "frontmatter": _meta(found),
        "lines": len(found.lines),
        "open_comments": docstore.open_count(found),
    }
    # One key or the other, never both: the name says what the text is. The
    # numbered text is the whole file, line 1 being the opening ``---``, so a
    # line number here is the line number ``edit_document`` takes.
    if plain:
        payload["body"] = found.body
    else:
        payload["numbered_document"] = store.numbered(found.text)
    return payload


def _scripts_of(doc: Doc, args: dict[str, Any]) -> bool | None:
    """The ``scripts`` of a call. The field is for an HTML artifact only."""
    scripts = store.flag(args.get("scripts"), "scripts")
    if scripts and doc.fmt != "html":
        raise DocumentError("scripts is for an HTML artifact: give a path that ends in .html")
    return scripts


def _apply_fields(meta: dict[str, Any], updates: dict[str, Any], scripts: bool | None) -> list[str]:
    """Put each field the call gives into ``meta``, and name the ones it changed.

    A field the call leaves out is None and stays as it is.
    """
    changed = [key for key, value in updates.items() if value is not None]
    meta.update({key: value for key, value in updates.items() if value is not None})
    # Only ``true`` is in the frontmatter: a document with no key runs no
    # script, so ``scripts: false`` removes the key instead of writing it.
    if scripts is True:
        meta["scripts"] = True
        changed.append("scripts")
    elif scripts is False:
        meta.pop("scripts", None)
        changed.append("scripts")
    return changed


def _edit_document(req: Request, args: dict[str, Any]) -> dict[str, Any]:
    """Change any line of a document, frontmatter or body, in one version.

    The edit runs on the whole file, and the file it leaves is checked before
    anything is written: a refused edit leaves the document as it was. The
    open comments move with the lines they anchor to, in the same version.
    """
    doc, found = _existing(req, args.get("path"))
    old_string = args.get("old_string")
    new_string = args.get("new_string")
    start_line, end_line = args.get("start_line"), args.get("end_line")
    by_range = start_line is not None or end_line is not None
    if old_string is not None and by_range:
        raise DocumentError(
            "give old_string, or start_line and end_line, not both: one edit, one form"
        )
    if by_range:
        text = store.replace_lines(found.text, start_line, end_line, new_string)
        count = 1
        note = f"lines {start_line}-{end_line}"
    elif old_string is not None or new_string is not None:
        text, count = store.edit_text(
            found.text, old_string, new_string, bool(args.get("replace_all"))
        )
        note = f"{count} replacement" if count == 1 else f"{count} replacements"
    else:
        raise DocumentError(
            "give what to change: old_string with new_string, or start_line with end_line"
        )

    store.check_front(text, _meta(found), doc.fmt)
    text = store.set_updated(text, _stamp(_now()))
    size = _save_text(req, doc, text)
    _commit(
        req.root_dir,
        [doc.abs_path, *_moved_comments(req, doc, found.body)],
        f"edit_document: {doc.rel} ({note})",
        args.get("message"),
    )
    return {
        "path": doc.path,
        "edit": note,
        "replacements": count,
        "lines": len(text.split("\n")),
        "bytes": size,
    }


def _write_document(req: Request, args: dict[str, Any]) -> dict[str, Any]:
    path = str(args.get("path") or "")
    check_boundary(path, "", tool="write_document")
    doc = _resolve(req, path)
    # No ``body`` changes the frontmatter of a document that exists and keeps
    # the body as it is, so a change of the title alone sends no body.
    body = args.get("body")
    frontmatter_only = body is None
    if not frontmatter_only:
        if not isinstance(body, str):
            raise DocumentError("body is the text of the document")
        if store.has_frontmatter(body):
            raise DocumentError(
                "body has no frontmatter: give title, kind, status, and tags as fields"
            )
    fmt = store.choice(args.get("format"), "format", store.FORMATS)
    if fmt is not None and fmt != doc.fmt:
        raise DocumentError(f"format {fmt} does not match the file name {doc.abs_path.name}")
    scripts = _scripts_of(doc, args)
    for other in docstore.FORMATS:
        sibling = doc.abs_path.with_name(f"{doc.slug}.{other}")
        if other != doc.ext and sibling.exists():
            raise DocumentError(
                f"documents/{doc.owner}/{sibling.name} exists: one slug, one document"
            )

    created = not doc.abs_path.is_file()
    # The body before the write, which the comments of the document anchor
    # to. A new document has no comment and no body before it.
    old_body: str | None = None
    if created:
        if frontmatter_only:
            raise DocumentError("a new document needs a body: give body with the text of it")
        meta: dict[str, Any] = {"kind": "note", "status": "draft", "tags": []}
        title = store.one_line(args.get("title"), "title", store.MAX_TITLE, required=True)
    else:
        _, found = _existing(req, path)
        meta = _meta(found)
        old_body = found.body
        title = store.one_line(args.get("title"), "title", store.MAX_TITLE)
        if frontmatter_only:
            body = found.body

    changed = _apply_fields(
        meta,
        {
            "title": title,
            "kind": store.choice(args.get("kind"), "kind", store.KINDS),
            "status": store.choice(args.get("status"), "status", store.STATUSES),
            "tags": store.tags_of(args.get("tags")),
            "summary": store.one_line(args.get("summary"), "summary", store.MAX_SUMMARY),
        },
        scripts,
    )
    if frontmatter_only and not changed:
        raise DocumentError(
            "give a field to change, such as title, or body to rewrite the document"
        )
    now = _stamp(_now())
    meta["format"] = doc.fmt
    meta["author"] = meta.get("author") or req.author()
    if req.assignment is not None and not meta.get("assignment"):
        meta["assignment"] = req.assignment
    meta["created"] = meta.get("created") or now
    meta["updated"] = now

    size = _save(req, doc, meta, body)
    subject = f"write_document: {doc.rel}"
    if frontmatter_only:
        subject = f"{subject} (set {', '.join(changed)})"
    moved = [] if old_body is None else _moved_comments(req, doc, old_body)
    _commit(req.root_dir, [doc.abs_path, *moved], subject, args.get("message"))
    return {
        "path": doc.path,
        "created": created,
        "bytes": size,
        "kind": meta.get("kind", "note"),
        "status": meta.get("status", "draft"),
    }


def _set_document_status(req: Request, args: dict[str, Any]) -> dict[str, Any]:
    status = store.choice(args.get("status"), "status", store.STATUSES)
    if status is None:
        raise DocumentError(f"status is one of {', '.join(store.STATUSES)}")
    doc, found = _existing(req, args.get("path"))
    meta = _meta(found)
    meta["status"] = status
    meta["updated"] = _stamp(_now())
    _save(req, doc, meta, found.body)
    _commit(req.root_dir, [doc.abs_path], f"set_document_status: {doc.rel}")
    return {"path": doc.path, "status": status}


def _search_documents(req: Request, args: dict[str, Any]) -> list[dict[str, Any]]:
    query = str(args.get("query") or "").strip().lower()
    if not query:
        raise DocumentError("query is the words to find")
    include_archived = bool(args.get("include_archived"))
    hits = []
    for found in _documents(req, req.owners()):
        if not include_archived and found.status == "archived":
            continue
        summary = " ".join(str(found.front.get("summary") or "").split())
        fields = [found.title, " ".join(found.tags), summary]
        snippet = next((text for text in fields if query in text.lower()), None)
        if snippet is None:
            snippet = next(
                (line.strip() for line in found.body_lines if query in line.lower()), None
            )
        if snippet is None:
            continue
        hits.append(
            {
                "path": found.tool_path,
                "title": found.title,
                "kind": found.kind,
                "status": found.status,
                "snippet": snippet[:200],
            }
        )
        if len(hits) >= MAX_SEARCH_RESULTS:
            break
    return hits


def _promote_document(req: Request, args: dict[str, Any]) -> dict[str, Any]:
    """Write the wiki page through ``write_wiki_page``, then archive the document.

    The wiki write runs first and is its own commit in the wiki repository, so
    a refused page leaves the document as it was. The archive is the second
    commit, in the documents repository.
    """
    from joshua_gateway.files_mcp.server import FilesError, write_wiki_page

    doc, found = _existing(req, args.get("path"))
    wiki_path = str(args.get("wiki_path") or "").strip()
    if not wiki_path.startswith("wiki/"):
        raise DocumentError("wiki_path is a page under wiki/, such as wiki/recipes/soup.md")
    markdown = args.get("markdown")
    if not isinstance(markdown, str) or not markdown.strip():
        raise DocumentError("markdown is the text of the wiki page")
    wiki_roots = roots_for_role(req.root_dir, role=MEMBER)
    try:
        written = write_wiki_page(
            wiki_roots, wiki_path, markdown, "overwrite", req.root_dir, tool="promote_document"
        )
    except FilesError as exc:
        raise DocumentError(exc.message) from exc

    meta = _meta(found)
    meta["status"] = "archived"
    meta["promoted_to"] = wiki_path
    meta["updated"] = _stamp(_now())
    _save(req, doc, meta, found.body)
    _commit(req.root_dir, [doc.abs_path], f"promote_document: {doc.rel}", args.get("message"))
    return {
        "path": doc.path,
        "wiki_path": written["path"],
        "bytes": written["bytes"],
        "status": "archived",
    }


def _trash_document(req: Request, args: dict[str, Any]) -> dict[str, Any]:
    doc, found = _existing(req, args.get("path"))
    stamp = _now().astimezone(UTC).strftime(_TRASH_STAMP)
    folder = layout.documents_trash_dir(stamp, req.root_dir) / doc.owner
    folder.mkdir(parents=True, exist_ok=True)
    comments_file = docstore.comments_path(found)
    moved = [doc.abs_path]
    if comments_file.exists():
        moved.append(comments_file)
    for source in moved:
        os.replace(source, _free(folder / source.name))
    _ensure_root(req.root_dir)
    # The owner's folder, not the two files: git refuses a path it never knew,
    # and a comments file can be new since the last commit.
    _commit(req.root_dir, [doc.abs_path.parent], f"trash_document: {doc.rel}")
    return {"path": doc.path, "trashed": True, "comments_moved": len(moved) == 2}


def _free(target: Path) -> Path:
    """``target``, or ``<name>-2``, ``-3``, ... when a file is there already."""
    if not target.exists():
        return target
    stem = target.name.split(".", 1)[0]
    rest = target.name[len(stem) :]
    counter = 2
    while (target.parent / f"{stem}-{counter}{rest}").exists():
        counter += 1
    return target.parent / f"{stem}-{counter}{rest}"


def _comment_view(comment: docstore.DocComment, found: docstore.Document) -> dict[str, Any]:
    view = {
        "id": comment.id,
        "line_no": comment.line_no,
        "line_text": comment.line_text,
        "line_now": found.line(comment.line_no),
        "body": comment.body,
        "author": comment.author or None,
        "created_at": comment.created_at,
        "resolved_at": comment.resolved_at,
        "resolution": comment.resolution,
        "stale": comment.stale,
    }
    # ``edited_at`` is there only when the author wrote the body again, so a
    # comment that nobody changed says nothing about an edit.
    if comment.edited_at is not None:
        view["edited_at"] = comment.edited_at
    return view


def _mark_read(
    req: Request, doc: Doc, found: docstore.Document, comments: list[docstore.DocComment]
) -> None:
    """Stamp ``read_at`` on each open comment an event held and that Joshua
    had not read, so the document page says that the agent reads."""
    ids = [
        c.id
        for c in comments
        if c.resolved_at is None and c.sent_at is not None and c.read_at is None
    ]
    if not ids:
        return
    if docstore.stamp_comments(found, ids, "read_at", _stamp(_now())):
        _ensure_root(req.root_dir)
        _commit(req.root_dir, [docstore.comments_path(found)], f"document_comments: {doc.rel}")


def _document_comments(req: Request, args: dict[str, Any]) -> dict[str, Any]:
    doc, found = _existing(req, args.get("path"))
    include_resolved = bool(args.get("include_resolved"))
    comments = docstore.read_comments(found)
    shown = [c for c in comments if include_resolved or c.resolved_at is None]
    still_open = [c for c in comments if c.resolved_at is None]
    _mark_read(req, doc, found, comments)
    return {
        "path": doc.path,
        "comments": [_comment_view(c, found) for c in shown],
        "open": len(still_open),
        "stale": sum(1 for c in still_open if c.stale),
    }


def _resolve_document_comment(req: Request, args: dict[str, Any]) -> dict[str, Any]:
    doc, found = _existing(req, args.get("path"))
    resolution = store.one_line(
        args.get("resolution"), "resolution", store.MAX_RESOLUTION, required=True
    )
    wanted = str(args.get("id"))
    comments = docstore.read_comments(found)
    comment = next((c for c in comments if str(c.id) == wanted), None)
    if comment is None:
        raise DocumentError(f"no comment {wanted} on this document")
    if comment.resolved_at is not None:
        raise DocumentError(f"comment {wanted} is resolved already")
    comments_file = docstore.comments_path(found)
    store.set_resolution(comments_file, {comment.id: resolution}, _stamp(_now()))
    _ensure_root(req.root_dir)
    _commit(req.root_dir, [comments_file], f"resolve_document_comment: {doc.rel}")
    still_open = sum(1 for c in comments if c.resolved_at is None) - 1
    return {"path": doc.path, "id": comment.id, "open": still_open}


def _resolutions_of(value: Any) -> dict[str, str]:
    """The ``resolutions`` of a batch as the id of each comment to its line.

    The order is the order of the call, and an id that comes two times is
    refused: one comment, one resolution.
    """
    if not isinstance(value, list) or not value:
        raise DocumentError(
            "resolutions is a list of {id, resolution}, one for each comment you applied"
        )
    out: dict[str, str] = {}
    for item in value:
        if not isinstance(item, dict) or item.get("id") is None:
            raise DocumentError("each item of resolutions is an object with id and resolution")
        wanted = str(item["id"])
        if wanted in out:
            raise DocumentError(f"comment {wanted} is in resolutions two times")
        line = store.one_line(
            item.get("resolution"), "resolution", store.MAX_RESOLUTION, required=True
        )
        out[wanted] = line or ""
    return out


def _resolve_document_comments(req: Request, args: dict[str, Any]) -> dict[str, Any]:
    """Resolve a batch of comments on one document, in one write and one commit.

    Every comment of the batch is open, or nothing is resolved: the refusal
    names each id that the document does not hold and each one that is
    resolved already.
    """
    doc, found = _existing(req, args.get("path"))
    resolutions = _resolutions_of(args.get("resolutions"))
    comments = docstore.read_comments(found)
    by_id = {str(c.id): c for c in comments}
    problems = [
        f"no comment {wanted} on this document"
        if wanted not in by_id
        else f"comment {wanted} is resolved already"
        for wanted in resolutions
        if wanted not in by_id or by_id[wanted].resolved_at is not None
    ]
    if problems:
        raise DocumentError(f"nothing is resolved: {'; '.join(problems)}")
    comments_file = docstore.comments_path(found)
    store.set_resolution(comments_file, resolutions, _stamp(_now()))
    _ensure_root(req.root_dir)
    _commit(
        req.root_dir, [comments_file], f"resolve_document_comments: {doc.rel} ({len(resolutions)})"
    )
    still_open = sum(1 for c in comments if c.resolved_at is None) - len(resolutions)
    return {
        "path": doc.path,
        "resolved": [by_id[wanted].id for wanted in resolutions],
        "open": still_open,
    }


_HANDLERS: dict[str, Callable[[Request, dict[str, Any]], Any]] = {
    "list_documents": _list_documents,
    "read_document": _read_document,
    "edit_document": _edit_document,
    "write_document": _write_document,
    "set_document_status": _set_document_status,
    "search_documents": _search_documents,
    "promote_document": _promote_document,
    "trash_document": _trash_document,
    "document_comments": _document_comments,
    "resolve_document_comment": _resolve_document_comment,
    "resolve_document_comments": _resolve_document_comments,
}


def _json(payload: Any) -> types.CallToolResult:
    body = json.dumps(payload, ensure_ascii=False)
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=body)], structured_content={"result": payload}
    )


def _error(message: str) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=message)], is_error=True
    )
