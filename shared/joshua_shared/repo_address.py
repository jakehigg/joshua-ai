"""The address of a repository: one spelling for every entry point.

A workspace names the repositories of its work as ``repo`` items, and the
developer tools name a repository by argument. The two are compared, so both
sides read the address through :func:`normalize_repo_address`, which gives
``host/owner/name`` in lower case. A caller can give a URL (``https://``,
``ssh://``, or ``git@host:owner/name``) or the short form; both become the
short form. ``owner`` can hold more than one part, for a GitLab subgroup.

Text that is not an address comes back trimmed, in lower case, and with a
trailing ``.git`` and the slashes at its ends removed, so a name nobody can
parse still compares with itself. Nothing here raises: a check never fails a
tool call, and a refusal of an unparsable name would say nothing useful.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

_PART_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*\Z")
_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:[0-9]{1,5})?\Z")
_SCP_RE = re.compile(r"^[^/@:]+@([^/:]+):(.+)\Z")


def _plain(text: str) -> str:
    """The fallback spelling of text that is no repository address."""
    stripped = text.strip().strip("/").lower()
    return stripped[: -len(".git")] if stripped.endswith(".git") else stripped


def normalize_repo_address(raw: str) -> str:
    """``raw`` as ``host/owner/name`` in lower case, else the trimmed text."""
    text = (raw or "").strip()
    if not text:
        return ""
    scp = _SCP_RE.match(text)
    if "://" in text:
        parts = urlsplit(text)
        if parts.scheme not in ("http", "https", "ssh", "git"):
            return _plain(text)
        try:
            port = parts.port
        except ValueError:
            # A port that is not a number from 0 to 65535.
            return _plain(text)
        host = parts.hostname or ""
        if port is not None:
            host = f"{host}:{port}"
        path = parts.path
    elif scp:
        host, path = scp.group(1), scp.group(2)
    else:
        host, _, path = text.partition("/")
    host = host.lower()
    path = path.strip("/").lower()
    if path.endswith(".git"):
        path = path[: -len(".git")]
    segments = path.split("/") if path else []
    if not _HOST_RE.match(host) or "." not in host.split(":")[0] or len(segments) < 2:
        return _plain(text)
    if any(not _PART_RE.match(s) or s in (".", "..") for s in segments):
        return _plain(text)
    return "/".join([host, *segments])
