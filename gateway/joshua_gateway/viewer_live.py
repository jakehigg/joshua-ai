"""The setting "Joshua edits live" of one person on one document.

A person who comments on a document chooses whether Joshua writes it while
they comment. The setting is on by default: a comment then goes to Joshua two
minutes after it was written, and Joshua writes the document while the person
still comments (``viewer_doc_events``). With the setting off, no timer sends:
the comments stay open and unsent until the person sends them.

The setting is of one person on one document, so a second person on the same
shared document keeps their own. The timer is on the server, so the setting
is on the server too: one small file, ``<data>/documents/.viewer/live.json``,
which holds for each person the documents they turned it off for. On is the
default, so a person who leaves it on has no entry, and an empty file means
that every document edits live. The dot directory keeps the file out of the
documents tree and out of each commit of the documents repository.

This module has no routes. ``viewer_api.documents`` serves the setting;
this module reads and writes the file.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from joshua_shared import layout
from joshua_shared.log import get_logger

logger = get_logger("viewer.documents")

# The file, under the documents root.
LIVE_DIR = ".viewer"
LIVE_FILE = "live.json"


def live_path() -> Path:
    """``<data>/documents/.viewer/live.json``."""
    return layout.documents_root(layout.data_root()) / LIVE_DIR / LIVE_FILE


def document_key(owner: str, slug: str) -> str:
    """The key of one document in the file: ``<owner>/<slug>``."""
    return f"{owner}/{slug}"


def _off() -> dict[str, list[str]]:
    """The documents each person turned the setting off for.

    A file that is not there, that cannot be read, or that is not an object
    of lists gives nothing, so every document edits live.
    """
    try:
        raw: Any = json.loads(live_path().read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return {}
    if not isinstance(raw, dict):
        logger.warning(
            {"message": "the live setting file is not an object; every document is live"}
        )
        return {}
    out: dict[str, list[str]] = {}
    for person, refs in raw.items():
        if isinstance(refs, list):
            out[str(person)] = [str(ref) for ref in refs if isinstance(ref, str)]
    return out


def is_live(owner: str, slug: str, person: str) -> bool:
    """True while Joshua edits this document live for ``person``."""
    return document_key(owner, slug) not in _off().get(person, [])


def set_live(owner: str, slug: str, person: str, live: bool) -> bool:
    """Keep the setting of ``person`` on this document. True when it is kept.

    The file holds the documents of the person that do not edit live, so
    ``live`` true takes the document out of that list. A write that fails is
    logged and is False, and the route then tells the person.
    """
    off = _off()
    refs = [ref for ref in off.get(person, []) if ref != document_key(owner, slug)]
    if not live:
        refs.append(document_key(owner, slug))
    if refs:
        off[person] = refs
    else:
        off.pop(person, None)
    path = live_path()
    temporary = path.with_name(f"{LIVE_FILE}.new")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(json.dumps(off, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(temporary, path)
    except OSError as exc:
        logger.warning({"message": "the live setting was not written", "error": type(exc).__name__})
        return False
    return True
