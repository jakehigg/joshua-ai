"""The writes of the documents server: the frontmatter it writes, the fields a
caller sets, the edit of a document, the check of the file an edit leaves, and
the resolution of a comment.

``viewer_docstore`` is the one reader of the documents and their comments
files; this module only writes. A document is a YAML frontmatter block, then
the body. The comments of a document are one JSON object per line in
``<slug>.comments.jsonl`` beside it.

``edit_text`` and ``replace_lines`` are the edit of the files server as well:
``edit_file`` changes a wiki page by the same two forms and the same refusals,
and names the page instead of the document in a message.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from datetime import date, datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import yaml

KINDS = ("plan", "report", "spec", "artifact", "note")
STATUSES = ("draft", "active", "final", "archived")
FORMATS = ("markdown", "html")

# The frontmatter keys in the order they are written.
FIELD_ORDER = (
    "title",
    "kind",
    "status",
    "format",
    "scripts",
    "tags",
    "summary",
    "author",
    "assignment",
    "created",
    "updated",
    "promoted_to",
)

# The frontmatter keys the server owns. An edit never changes one of them.
SERVER_FIELDS = ("author", "created", "updated")

MAX_TITLE = 200
MAX_SUMMARY = 300
MAX_TAGS = 20
MAX_TAG = 40
MAX_RESOLUTION = 300
MAX_MESSAGE = 500

# A refusal names at most this many matching lines, and shows at most this
# many characters of each one.
MAX_MATCHES = 10
MAX_EXCERPT = 80


class DocumentError(Exception):
    """A document operation that is not valid. The message is safe to return."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def plain(value: Any) -> Any:
    """``value`` with each date and time that YAML parsed as ISO text again."""
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, list):
        return [plain(item) for item in value]
    if isinstance(value, dict):
        return {str(key): plain(item) for key, item in value.items()}
    return value


def join(meta: dict[str, Any], body: str) -> str:
    """The document text for ``meta`` and ``body``. Known keys go first, in order."""
    ordered = {key: meta[key] for key in FIELD_ORDER if meta.get(key) is not None}
    for key, value in meta.items():
        if key not in ordered and value is not None:
            ordered[key] = value
    block = yaml.safe_dump(ordered, sort_keys=False, allow_unicode=True)
    return f"---\n{block}---\n{body}"


def has_frontmatter(body: str) -> bool:
    """True when ``body`` opens with a closed ``---`` block."""
    lines = body.splitlines()
    if not lines or lines[0].strip() != "---":
        return False
    return any(line.strip() == "---" for line in lines[1:])


# -- the fields a caller sets ------------------------------------------------


def one_line(value: Any, name: str, limit: int, *, required: bool = False) -> str | None:
    """``value`` as one trimmed line of at most ``limit`` characters."""
    if value is None:
        if required:
            raise DocumentError(f"{name} is required")
        return None
    if not isinstance(value, str):
        raise DocumentError(f"{name} is text")
    text = " ".join(value.split())
    if not text:
        if required:
            raise DocumentError(f"{name} is required")
        return None
    if len(text) > limit:
        raise DocumentError(f"{name} is at most {limit} characters")
    return text


def choice(value: Any, name: str, options: tuple[str, ...]) -> str | None:
    if value is None:
        return None
    if value not in options:
        raise DocumentError(f"{name} is one of {', '.join(options)}")
    return str(value)


def flag(value: Any, name: str) -> bool | None:
    """``value`` as a boolean, or None when the caller gave none."""
    if value is None:
        return None
    if not isinstance(value, bool):
        raise DocumentError(f"{name} is true or false")
    return value


def tags_of(value: Any) -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(tag, str) for tag in value):
        raise DocumentError("tags is a list of words")
    tags = [" ".join(tag.split()) for tag in value]
    tags = [tag for tag in tags if tag]
    if len(tags) > MAX_TAGS:
        raise DocumentError(f"at most {MAX_TAGS} tags")
    if any(len(tag) > MAX_TAG for tag in tags):
        raise DocumentError(f"a tag is at most {MAX_TAG} characters")
    return list(dict.fromkeys(tags))


# -- an edit of the document --------------------------------------------------


def numbered(text: str) -> str:
    """``text`` with the number of each line before it, from 1, after a tab.

    ``read_document`` numbers the whole file, so line 1 is the opening ``---``
    of the frontmatter and a line number of a read is the line number
    ``edit_document`` takes.
    """
    lines = text.split("\n")
    width = len(str(len(lines)))
    return "\n".join(f"{number:>{width}}\t{line}" for number, line in enumerate(lines, start=1))


def excerpt(text: str) -> str:
    """``text`` on one line, short enough for a refusal."""
    one = " ".join(text.split())
    return one if len(one) <= MAX_EXCERPT else one[: MAX_EXCERPT - 1] + "…"


def match_lines(text: str, old_string: str) -> list[int]:
    """The line number of each match of ``old_string`` in ``text``, from 1.

    The matches are the ones ``str.replace`` makes: left to right, and never
    overlapping.
    """
    out: list[int] = []
    start = 0
    while True:
        found = text.find(old_string, start)
        if found < 0:
            return out
        out.append(text.count("\n", 0, found) + 1)
        start = found + max(len(old_string), 1)


def nearest_line(text: str, old_string: str) -> tuple[int, str] | None:
    """The line of ``text`` that looks most like the first line of
    ``old_string``, with its number, or None when the text has no line with
    anything on it."""
    wanted = " ".join(old_string.split("\n", 1)[0].split())
    best: tuple[float, int, str] | None = None
    for number, line in enumerate(text.split("\n"), start=1):
        one = " ".join(line.split())
        if not one:
            continue
        ratio = SequenceMatcher(None, wanted, one).ratio()
        if best is None or ratio > best[0]:
            best = (ratio, number, line)
    return None if best is None else (best[1], best[2])


def edit_text(
    text: str,
    old_string: Any,
    new_string: Any,
    replace_all: bool,
    *,
    noun: str = "document",
    reader: str = "read_document",
) -> tuple[str, int]:
    """``text`` with ``old_string`` replaced by ``new_string``, and the count.

    One match is replaced. A match that is not unique is refused, with the
    line of each match, unless ``replace_all``. A match that is not found is
    refused, with the closest line the document does hold. ``text`` is the
    whole file, so a line of the frontmatter is one more line to match.

    ``noun`` is what the text is in a refusal and ``reader`` the tool that
    reads it, because the files server edits a wiki page with the same rules.
    """
    if not isinstance(old_string, str) or not old_string:
        raise DocumentError(f"old_string is the text to replace, copied from the {noun}")
    if not isinstance(new_string, str):
        raise DocumentError("new_string is the text that replaces old_string")
    if old_string == new_string:
        raise DocumentError("old_string and new_string are the same: nothing to change")
    hits = match_lines(text, old_string)
    if not hits:
        nearest = nearest_line(text, old_string)
        where = (
            f"the {noun} is empty"
            if nearest is None
            else f'the closest line is {nearest[0]}: "{excerpt(nearest[1])}"'
        )
        raise DocumentError(
            f"old_string is not in the {noun}: {where}. Copy the text from "
            f"{reader}, with its spaces and its case."
        )
    if len(hits) > 1 and not replace_all:
        lines = text.split("\n")
        where = ", ".join(
            f'line {number} "{excerpt(lines[number - 1])}"' for number in hits[:MAX_MATCHES]
        )
        more = "" if len(hits) <= MAX_MATCHES else f", and {len(hits) - MAX_MATCHES} more"
        raise DocumentError(
            f"old_string matches {len(hits)} times: {where}{more}. Give more of the text "
            "around it, so one match is left, or set replace_all: true."
        )
    return text.replace(old_string, new_string), len(hits)


def replace_lines(
    text: str, start_line: Any, end_line: Any, new_string: Any, *, noun: str = "document"
) -> str:
    """``text`` with the lines ``start_line`` to ``end_line`` replaced by
    ``new_string``. An empty ``new_string`` removes the lines. The lines count
    the whole file, so line 1 is the opening ``---``."""
    if not isinstance(new_string, str):
        raise DocumentError("new_string is the text that replaces the lines")
    lines = text.split("\n")
    start = _line_number(start_line, "start_line", len(lines), noun)
    end = _line_number(end_line, "end_line", len(lines), noun)
    if end < start:
        raise DocumentError(f"end_line {end} is before start_line {start}")
    lines[start - 1 : end] = [] if new_string == "" else new_string.split("\n")
    return "\n".join(lines)


def _line_number(value: Any, name: str, count: int, noun: str = "document") -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise DocumentError(f"{name} is a line number, from 1")
    if not 1 <= value <= count:
        raise DocumentError(f"{name} is from 1 to {count}: the {noun} has {count} lines")
    return value


# -- the file an edit leaves --------------------------------------------------


def front_block(text: str) -> tuple[list[str], int]:
    """The frontmatter lines of ``text`` and the line of its closing ``---``.

    The lines are the ones between the two ``---``, and a line number counts
    the whole file, so line 1 is the opening ``---``. Raises ``DocumentError``
    when the block does not open on line 1 or is never closed.
    """
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        raise DocumentError(
            "line 1 is no longer the opening --- of the frontmatter: a document keeps its "
            "frontmatter block"
        )
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            return lines[1:index], index + 1
    raise DocumentError(
        "the frontmatter has no closing --- line: a document keeps its frontmatter block"
    )


def key_line(block: list[str], key: str) -> int:
    """The line of ``key:`` in a frontmatter ``block``, counting the whole file.

    1, the line of the opening ``---``, when the block holds no such key.
    """
    for number, line in enumerate(block, start=2):
        if line.startswith(f"{key}:"):
            return number
    return 1


def check_front(text: str, before: dict[str, Any], fmt: str) -> None:
    """Refuse the file an edit leaves when its frontmatter is not valid.

    The block stays well formed and parses as a mapping, ``status`` is one of
    ``STATUSES``, ``scripts: true`` is on an HTML document only, and the
    fields the server owns are the ones ``before`` holds. Each message names
    the line of the fault.
    """
    block, close = front_block(text)
    try:
        data = yaml.safe_load("\n".join(block))
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f"line {mark.line + 2}" if mark is not None else f"line 1 to line {close}"
        problem = getattr(exc, "problem", None) or "it does not parse"
        raise DocumentError(f"{where}: the frontmatter is not valid YAML: {problem}") from exc
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise DocumentError(
            f"line 1 to line {close}: the frontmatter is not a mapping: each line of it is "
            "a field, such as title: Party plan"
        )
    status = data.get("status")
    if status is not None and status not in STATUSES:
        raise DocumentError(
            f"line {key_line(block, 'status')}: status is one of {', '.join(STATUSES)}"
        )
    if data.get("scripts") is True and fmt != "html":
        raise DocumentError(
            f"line {key_line(block, 'scripts')}: scripts is for an HTML artifact, and this "
            "document is markdown"
        )
    for key in SERVER_FIELDS:
        if plain(data.get(key)) != plain(before.get(key)):
            raise DocumentError(
                f"line {key_line(block, key)}: an edit never changes {key}: the server owns "
                f"{', '.join(SERVER_FIELDS)}, and sets updated itself on the write"
            )


def set_updated(text: str, when: str) -> str:
    """``text`` with ``updated`` set to ``when``, and every other byte as it is.

    The key goes in before the closing ``---`` when the frontmatter has none.
    """
    line = yaml.safe_dump({"updated": when}, sort_keys=False, allow_unicode=True).strip("\n")
    lines = text.split("\n")
    block, close = front_block(text)
    number = key_line(block, "updated")
    if number == 1:
        lines.insert(close - 1, line)
    else:
        lines[number - 1] = line
    return "\n".join(lines)


# -- comments ----------------------------------------------------------------


def set_resolution(comments_file: Path, resolutions: Mapping[Any, str], when: str) -> None:
    """Mark each comment of ``resolutions`` resolved with its line, and keep
    every other line as it is.

    ``resolutions`` maps the id of a comment to the one line that says what
    was done. A comment that carries no ``read_at`` takes ``when`` there as
    well: the agent resolves a comment it read. One call is one write, so a
    batch of comments is one version of the comments file.
    """
    wanted = {str(key): value for key, value in resolutions.items()}
    out = []
    for line in comments_file.read_text(encoding="utf-8").split("\n"):
        try:
            row = json.loads(line) if line.strip() else None
        except ValueError:
            row = None
        if isinstance(row, dict) and str(row.get("id")) in wanted:
            row["resolved_at"] = when
            row["resolution"] = wanted[str(row.get("id"))]
            if not row.get("read_at"):
                row["read_at"] = when
            line = json.dumps(row, ensure_ascii=False)
        out.append(line)
    atomic_write(comments_file, "\n".join(out).encode("utf-8"))


# -- disk --------------------------------------------------------------------


def atomic_write(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` atomically, creating the parent folder."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
