"""The JSON routes of the documents: the list, one document, and its comments.

- ``GET /api/v1/documents?status=&kind=&tag=`` gives the documents of the member
  who signed in and the shared ones, one status at a time, with how many
  documents each status holds and the kinds of the chips.
- ``GET /api/v1/documents/{owner}/{slug}?rev=<sha>`` gives one document: its
  frontmatter, its blocks, every line of its body, its comments, and its
  versions. ``?rev=`` gives an older version, which is read-only.
- ``POST /api/v1/documents/{owner}/{slug}/comments`` adds one comment of the
  person on a line of the body.
- ``POST /api/v1/documents/{owner}/{slug}/comments/{cid}/edit`` writes the
  body of their own open comment again, on the line that holds its text.
- ``POST /api/v1/documents/{owner}/{slug}/comments/{cid}/delete`` removes
  their own comment, open or resolved.
- ``POST /api/v1/documents/{owner}/{slug}/comments/send`` is the control
  "Tell Joshua I am done", and with "Joshua edits live" off "Send my comments
  to Joshua": it sends the comments of the person that no event holds, as one
  event, at once (``viewer_doc_events``).
- ``POST /api/v1/documents/{owner}/{slug}/comments/live`` keeps the checkbox
  "Joshua edits live" of the person on this document (``viewer_live``). With
  it off, the two-minute timer sends nothing, and the control alone sends.

A member reads their own folder and ``shared/``, and no other member's
folder; a guest gets no documents at all. ``viewer._document`` calls
``viewer_docstore.find``, which enforces that, so a document of another
member answers 404, never 403.

A comment names a line of the body, from 1 at the first line after the
closing ``---`` of the frontmatter. Line 0 is the document as a whole, and
its text is the ``title:`` line. The blocks keep the line numbers that
``viewer_blocks`` computes, because a comment anchors to a line, and each
write of a comment is one commit of the documents repository.

A comment anchors to the text of its line, not to its number: an add and an
edit put it on the line that holds the ``line_text`` of the page, and a write
of Joshua moves it with that text (``viewer_docstore.anchor_line`` and
``viewer_docstore.move_comments``). A ``line_text`` that is on no line any
more is 409 ``CHANGED``: the page reads the document again and keeps the
text of the comment in its box.

``report`` is the body as the showcase reads it
(``viewer_api.assignments.report_json``): a document whose body has the
headings of a report shows as that report, with the same cards as an
assignment's.

The answers hold data: the React app renders the blocks, the showcase, the
gutter and the list (``src/blocks/``, ``src/showcase/``, ``src/comments/``,
``src/pages/Documents.tsx`` and ``src/pages/Document.tsx``).
``GET /documents/{owner}/{slug}.json`` and
``GET /documents/{owner}/{slug}/artifact`` stay in ``viewer``: the chat reads
the first for the head of an artifact card and frames the second for an HTML
document.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from joshua_shared.config import Person, is_member
from joshua_shared.log import get_logger
from starlette.requests import Request
from starlette.responses import JSONResponse

from joshua_gateway import viewer_blocks as vb
from joshua_gateway import viewer_comments as comments_mod
from joshua_gateway import viewer_doc_events as doc_events
from joshua_gateway import viewer_docstore as docstore
from joshua_gateway import viewer_documents as documents_mod
from joshua_gateway import viewer_live as live_mod
from joshua_gateway.viewer_api import assignments as assignments_api
from joshua_gateway.viewer_api.edit import (
    NOT_JSON,
    _answer,
    _bad,
    _csrf_token,
    _csrf_valid,
    _field,
    _fields,
    _origin_ok,
    _refused,
)

logger = get_logger("viewer")

# The refusal of a comment whose line text is on no line of the document any
# more: the page reads the document again and keeps the text in the box.
CHANGED = "The document changed. The page reloads. Put the comment again."

# What the person reads when the setting of the checkbox could not be kept.
NOT_KEPT = "The setting was not saved. Try it again."


def comments_scope(url: str) -> str:
    """The CSRF scope of the comments of the document at ``url``."""
    return f"comments:{url}"


def _not_found() -> JSONResponse:
    return _answer({"error": "not found"}, 404)


def _json_value(value: Any) -> Any:
    """One frontmatter value as JSON: a time as text, a nest as a nest."""
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, bool | int | float | str) or value is None:
        return value
    if isinstance(value, list | tuple):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    return str(value)


def _frontmatter(doc: docstore.Document) -> dict[str, Any]:
    """The frontmatter of ``doc`` as JSON, in the order of the file."""
    return {str(key): _json_value(value) for key, value in doc.front.items()}


def _comment(comment: docstore.DocComment, doc: docstore.Document) -> dict[str, Any]:
    """One comment: where it is, whether its line changed, who wrote it, and
    how far it is on its way to Joshua. ``sent_at`` is the event that holds
    it, ``read_at`` the moment Joshua read it, so the page shows whose turn
    it is."""
    return {
        "id": str(comment.id),
        "line_no": comment.line_no,
        "line_text": comment.line_text,
        "line_now": doc.line(comment.line_no),
        "stale": comment.stale,
        "body": comment.body,
        "author": comment.author,
        "created_at": comment.created_at,
        "edited_at": comment.edited_at,
        "resolved_at": comment.resolved_at,
        "resolution": comment.resolution,
        "sent_at": comment.sent_at,
        "read_at": comment.read_at,
    }


def _comments(doc: docstore.Document) -> list[dict[str, Any]]:
    return [_comment(c, doc) for c in docstore.read_comments(doc)]


# -- the list ---------------------------------------------------------------


def _row(doc: docstore.Document, *, person_id: str, open_comments: int) -> dict[str, Any]:
    return {
        "path": doc.tool_path,
        "url": doc.url,
        "title": doc.title,
        "kind": doc.kind,
        "status": doc.status,
        "owner": doc.owner,
        "owner_label": documents_mod.owner_label(doc.owner, person_id),
        "summary": doc.summary,
        "tags": doc.tags,
        "updated": doc.updated,
        "open_comments": open_comments,
    }


async def documents(request: Request, person: Person) -> JSONResponse:
    """The documents of the person and the shared ones, of one status.

    ``counts`` says how many documents each status holds, so the tabs of the
    page name a number, and it follows the kind filter, because a tab keeps
    the chip of the kind. ``kinds`` is every kind of the chips: the known
    ones, then any other kind a document names. Only a document of the
    status that shows counts its open comments, as the page does. A guest is
    404, and with no documents folder the list is empty and nothing is
    created.
    """
    if not is_member(person.role):
        return _not_found()
    status = documents_mod.parse_status(request.query_params.get("status"))
    kind = documents_mod.parse_kind(request.query_params.get("kind"))
    base = docstore.root()
    docs = docstore.list_documents(base, docstore.owners(person.id)) if base.is_dir() else []
    tag = (request.query_params.get("tag") or "").strip()
    # ``tag`` narrows the list like ``kind`` does: a workspace shows its own
    # documents with ``tag=ws:<slug>``.
    of_kind = [d for d in docs if (kind is None or d.kind == kind) and (not tag or tag in d.tags)]
    counts = {key: sum(1 for d in of_kind if d.status == key) for key, _, _ in documents_mod.PILLS}
    shown = [d for d in of_kind if d.status == status]
    kinds = list(dict.fromkeys([*docstore.KINDS, *sorted({d.kind for d in docs})]))
    return _answer(
        {
            "status": status,
            "kind": kind,
            "tag": tag or None,
            "counts": counts,
            "kinds": kinds,
            "documents": [
                _row(d, person_id=person.id, open_comments=docstore.open_count(d)) for d in shown
            ],
        }
    )


# -- one document -----------------------------------------------------------


def _blocks(doc: docstore.Document) -> list[dict[str, Any]]:
    """The blocks of a Markdown document, each with its lines of the body.

    An HTML document has no block: its body renders in the frame of the
    artifact route.
    """
    if doc.format == "html":
        return []
    lines = doc.body_lines
    return [
        {
            "id": f"L{block.first}",
            "kind": block.kind,
            "depth": min(block.depth, vb.MAX_DEPTH),
            "markdown": vb.block_markdown(lines, block),
            "first_line": block.first,
            "last_line": block.last,
        }
        for block in vb.blocks(doc.body)
    ]


def _report(doc: docstore.Document) -> dict[str, Any] | None:
    """The body of the document as a showcase reads it, or None for an HTML
    document, whose body renders in the frame of the artifact route.

    A body with the headings of the report shape has ``structured`` true and
    shows as the showcase of a report; any other body has it false, and the
    page shows its blocks. The copy text of a decision names the document, so
    a person pastes it into a conversation with Joshua."""
    if doc.format == "html":
        return None
    return assignments_api.report_json(
        doc.body, prefix="L", copy_prefix=f"Document {doc.tool_path}"
    )


async def document(request: Request, person: Person) -> JSONResponse:
    """One document, as the page of the React app reads it.

    ``lines`` are the lines of the body, which a comment counts from 1, and
    ``preamble`` the lines of the frontmatter, which the Source fold shows
    first with no number and no "+".

    ``?rev=<sha>`` gives the document at that commit of its file: read-only,
    with no comment and no token, so the page offers no "+". A document of
    another member, one that is not there, and a ``rev`` that is no version
    of the file are each 404.

    ``live`` is the checkbox "Joshua edits live" of the person on this
    document: it is true while the two-minute timer sends their comments.
    """
    from joshua_gateway import viewer  # ``viewer`` imports this package

    doc = viewer._document(request, person)
    if doc is None:
        return _not_found()
    base = docstore.root()
    versions = docstore.versions(base, doc)
    version = None
    shown = doc
    rev = request.query_params.get("rev")
    if rev:
        found = docstore.at_version(base, doc, rev)
        if found is None:
            return _not_found()
        version, shown = found
    old = version is not None
    artifact = f"{doc.url}/artifact" if shown.format == "html" else None
    if artifact is not None and version is not None:
        artifact = f"{artifact}?rev={version.sha}"
    return _answer(
        {
            "path": shown.tool_path,
            "url": doc.url,
            "title": shown.title,
            "kind": shown.kind,
            "status": shown.status,
            "format": shown.format,
            "summary": shown.summary,
            "updated": shown.updated,
            "owner": shown.owner,
            "owner_label": documents_mod.owner_label(shown.owner, person.id),
            "frontmatter": _frontmatter(shown),
            "artifact_url": artifact,
            "blocks": _blocks(shown),
            "report": _report(shown),
            "lines": shown.body_lines,
            "preamble": shown.lines[: shown.offset],
            "comments": [] if old else _comments(doc),
            "live": live_mod.is_live(doc.owner, doc.slug, person.id),
            "versions": [{"sha": v.sha, "when": v.when, "message": v.subject} for v in versions],
            "version": None if version is None else {"sha": version.sha, "when": version.when},
            "csrf": None if old else _csrf_token(person.id, comments_scope(doc.url)),
        }
    )


# -- the comments -----------------------------------------------------------


def _line_no(fields: dict[str, Any]) -> int:
    """The ``line_no`` of the body, or -1 when it is not a number."""
    raw = fields.get("line_no")
    if isinstance(raw, bool):
        return -1
    try:
        return int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return -1


def _line_text(fields: dict[str, Any], doc: docstore.Document, line_no: int) -> str | None:
    """The text of the line the person commented on: the ``line_text`` of the
    body, which the page sends from the version it shows, else the line of the
    document now, else None when there is no such line."""
    given = fields.get("line_text")
    return given if isinstance(given, str) else doc.line(line_no)


def _changed(doc: docstore.Document) -> JSONResponse:
    """The refusal of a comment whose line is gone: the page reads the
    document again and puts the comment on its line."""
    return _answer({"error": CHANGED, "comments": _comments(doc)}, 409)


def _body(fields: dict[str, Any]) -> str | JSONResponse:
    """The text of a comment, or the refusal that the page shows. An empty
    comment and one over ``MAX_COMMENT`` characters are each 400."""
    body = _field(fields, "body").strip()
    if not body:
        return _bad("The comment is empty.")
    if len(body) > comments_mod.MAX_COMMENT:
        return _bad(f"The comment exceeds {comments_mod.MAX_COMMENT} characters.")
    return body


async def add_comment(request: Request, person: Person) -> JSONResponse:
    """Add one comment of the person on a line of a document, in one commit.

    The checks are those of every write: the document the person may read,
    the CSRF token of the scope of the page, and the ``Origin`` header. A
    line that is not in the document, an empty comment, and one over
    ``MAX_COMMENT`` characters are each 400 with the message the page shows.

    The comment goes on the line that holds the ``line_text`` the page sends,
    which is the line of the version the person reads: Joshua may have moved
    that text while they wrote. It is ``line_no`` while that line kept the
    text, and the line nearest to it with that text otherwise. A text that is
    on no line any more is 409 ``CHANGED``, and nothing is stored.

    The comment then starts the wait of ``viewer_doc_events``: with no click
    on "Tell Joshua I am done", the event of this comment and of every other
    one of that wait goes two minutes later.
    """
    from joshua_gateway import viewer  # ``viewer`` imports this package

    doc = viewer._document(request, person)
    if doc is None:
        return _not_found()
    fields = await _fields(request)
    if fields is None:
        return _bad(NOT_JSON)
    if not _csrf_valid(person.id, comments_scope(doc.url), _field(fields, "csrf")):
        return _refused(403)
    if not _origin_ok(request):
        return _refused(403)
    line_no = _line_no(fields)
    line_text = _line_text(fields, doc, line_no)
    if line_text is None:
        return _bad("The line is not in the document.")
    body = _body(fields)
    if isinstance(body, JSONResponse):
        return body
    at = docstore.anchor_line(doc, line_no, line_text)
    if at is None:
        return _changed(doc)
    docstore.add_comment(
        docstore.root(),
        doc,
        author=person.id,
        line_no=at,
        line_text=line_text,
        body=body,
        now=viewer._now(UTC),
    )
    doc_events.schedule(doc.owner, doc.slug, person.id)
    logger.info({"message": "viewer comment", "kind": "document", "write": "add"})
    return _answer({"ok": True, "anchor": f"L{at}", "comments": _comments(doc)})


async def edit_comment(request: Request, person: Person) -> JSONResponse:
    """Write the body of one open comment of the person again, in one commit.

    The comment keeps its id and its ``line_text``, and it gets ``edited_at``.
    The edit anchors it again, as an add does: it goes on the line that holds
    its ``line_text`` now, so a write of Joshua between the two does not leave
    it on another line. A ``line_text`` that is on no line any more is 409
    ``CHANGED``, and nothing is written. The checks are those of every write,
    and a comment that is not their own open comment is 404.
    """
    from joshua_gateway import viewer  # ``viewer`` imports this package

    doc = viewer._document(request, person)
    if doc is None:
        return _not_found()
    fields = await _fields(request)
    if fields is None:
        return _bad(NOT_JSON)
    if not _csrf_valid(person.id, comments_scope(doc.url), _field(fields, "csrf")):
        return _refused(403)
    if not _origin_ok(request):
        return _refused(403)
    body = _body(fields)
    if isinstance(body, JSONResponse):
        return body
    cid = str(request.path_params["cid"])
    written = docstore.edit_comment(
        docstore.root(),
        doc,
        author=person.id,
        comment_id=cid,
        body=body,
        now=viewer._now(UTC),
    )
    if written == "gone":
        return _changed(doc)
    if written != "ok":
        return _not_found()
    logger.info({"message": "viewer comment", "kind": "document", "write": "edit"})
    return _answer({"ok": True, "comments": _comments(doc)})


async def delete_comment(request: Request, person: Person) -> JSONResponse:
    """Remove one comment of the person, in one commit. A resolved comment
    goes with the resolution of Joshua. A comment of another person is 404."""
    from joshua_gateway import viewer  # ``viewer`` imports this package

    doc = viewer._document(request, person)
    if doc is None:
        return _not_found()
    fields = await _fields(request)
    if fields is None:
        return _bad(NOT_JSON)
    if not _csrf_valid(person.id, comments_scope(doc.url), _field(fields, "csrf")):
        return _refused(403)
    if not _origin_ok(request):
        return _refused(403)
    cid = str(request.path_params["cid"])
    if not docstore.delete_comment(docstore.root(), doc, author=person.id, comment_id=cid):
        return _not_found()
    logger.info({"message": "viewer comment", "kind": "document", "write": "delete"})
    return _answer({"ok": True, "comments": _comments(doc)})


async def set_live(request: Request, person: Person) -> JSONResponse:
    """The checkbox "Joshua edits live" of the person on this document.

    The checks are those of every write. The body is ``{csrf, live}``, and a
    ``live`` that is not true or false is 400. With ``live`` false the
    two-minute timer sends no comment of this person on this document, and
    the control sends them. With ``live`` true again, the comments that no
    event holds start the wait of their event. A setting that could not be
    written is 503 with the line the page shows.
    """
    from joshua_gateway import viewer  # ``viewer`` imports this package

    doc = viewer._document(request, person)
    if doc is None:
        return _not_found()
    fields = await _fields(request)
    if fields is None:
        return _bad(NOT_JSON)
    if not _csrf_valid(person.id, comments_scope(doc.url), _field(fields, "csrf")):
        return _refused(403)
    if not _origin_ok(request):
        return _refused(403)
    value = fields.get("live")
    if not isinstance(value, bool):
        return _bad("live is true or false.")
    if not live_mod.set_live(doc.owner, doc.slug, person.id, value):
        return _answer({"error": NOT_KEPT}, 503)
    if value and docstore.unsent_comments(doc, person.id):
        doc_events.schedule(doc.owner, doc.slug, person.id)
    logger.info({"message": "viewer comment", "kind": "document", "write": "live", "live": value})
    return _answer({"ok": True, "live": value, "comments": _comments(doc)})


async def send_comments(request: Request, person: Person) -> JSONResponse:
    """The control "Tell Joshua I am done", and "Send my comments to Joshua"
    with "Joshua edits live" off: send the comments of the person that no
    event holds, as one event, at once.

    The checks are those of every write. The open wait of the document is
    cancelled, so the comments of that wait go in this one event and no
    comment goes twice. ``sent`` is how many comments went; nothing unsent is
    ``sent`` 0 and no event. A channels that does not take the event is 503
    with the line the page shows, and the comments stay unsent.
    """
    from joshua_gateway import viewer  # ``viewer`` imports this package

    doc = viewer._document(request, person)
    if doc is None:
        return _not_found()
    fields = await _fields(request)
    if fields is None:
        return _bad(NOT_JSON)
    if not _csrf_valid(person.id, comments_scope(doc.url), _field(fields, "csrf")):
        return _refused(403)
    if not _origin_ok(request):
        return _refused(403)
    sent = await doc_events.send_now(doc.owner, doc.slug, person.id)
    if sent.error:
        return _answer({"error": sent.error}, 503)
    logger.info(
        {"message": "viewer comment", "kind": "document", "write": "send", "sent": sent.count}
    )
    return _answer({"ok": True, "sent": sent.count, "comments": _comments(doc)})
