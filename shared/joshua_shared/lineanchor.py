"""Where a comment on a line of a text belongs after the text changed.

A comment anchors to the text of its line, not to its number. It names a line
number (``line_no``, from 1 at the first line) and the text of that line
(``line_text``) as the person saw it. When the line at that number no longer
holds that text, the line moved, and the functions here say where it is now.

- :func:`anchor` is for a comment that a person adds or edits. It gives the
  line nearest to ``line_no`` whose text is ``line_text``, or None when no
  line holds that text any more.
- :func:`moved` is for a write of the agent. It also takes the lines before
  the write, so a line diff says where the old line is now, and the comment
  goes to the occurrence of its text nearest to that place. With no line of
  that text, the comment goes where the diff maps its line and stays stale.

Line 0 is the text as a whole, and it never moves. Every function is pure.
"""

from __future__ import annotations

from collections.abc import Sequence
from difflib import SequenceMatcher

# The text as a whole, which no write moves.
WHOLE = 0


def nearest(lines: Sequence[str], line_no: int, line_text: str) -> int | None:
    """The line of ``lines`` whose text is ``line_text`` and which is nearest
    to ``line_no``, or None when no line holds that text.

    The line with the lower number wins a tie, so the answer never depends on
    the order of a search."""
    found = [n for n, text in enumerate(lines, 1) if text == line_text]
    return min(found, key=lambda n: (abs(n - line_no), n)) if found else None


def holds(lines: Sequence[str], line_no: int, line_text: str) -> bool:
    """True when the line ``line_no`` of ``lines`` is ``line_text``."""
    return 1 <= line_no <= len(lines) and lines[line_no - 1] == line_text


def anchor(lines: Sequence[str], line_no: int, line_text: str) -> int | None:
    """The line of ``lines`` that a comment on ``line_no`` with ``line_text``
    belongs on now, or None when no line holds that text.

    It is ``line_no`` while that line holds the text, and the line nearest to
    it with that text otherwise. Line 0 stays line 0."""
    if line_no == WHOLE:
        return WHOLE
    if holds(lines, line_no, line_text):
        return line_no
    return nearest(lines, line_no, line_text)


def line_map(old: Sequence[str], new: Sequence[str]) -> dict[int, int]:
    """Where each line of ``old`` is in ``new``, by a line diff of the two.

    A line that the write kept maps to the line that holds it. A line that the
    write changed or removed maps to the first line of what took its place, so
    every line of ``old`` has a place in ``new``."""
    out: dict[int, int] = {}
    last = max(len(new), 1)
    for tag, i1, i2, j1, _ in SequenceMatcher(
        a=list(old), b=list(new), autojunk=False
    ).get_opcodes():
        for index in range(i1, i2):
            if tag == "equal":
                out[index + 1] = j1 + (index - i1) + 1
            else:
                out[index + 1] = min(max(j1 + 1, 1), last)
    return out


def moved(old: Sequence[str], new: Sequence[str], line_no: int, line_text: str) -> int:
    """Where a comment on ``line_no`` with ``line_text`` goes after a write
    that changed ``old`` into ``new``.

    It stays while its line holds its text. Otherwise it goes to the line with
    that text nearest to where the diff maps its old line, and, when no line
    holds that text, to that place itself: the comment is then stale, on the
    line the write left in its place."""
    if line_no == WHOLE:
        return WHOLE
    if holds(new, line_no, line_text):
        return line_no
    place = min(max(line_map(old, new).get(line_no, line_no), 1), max(len(new), 1))
    found = nearest(new, place, line_text)
    return place if found is None else found
