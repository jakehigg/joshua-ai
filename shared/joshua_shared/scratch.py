"""The scratch space of one conversation: what goes in it, and what comes out.

Every conversation of Joshua — a chat thread and a workspace thread alike — has
one folder under `<data>/scratch/<conversation id>/`. A tool result that is too
big for one reply is saved there (`gateway/tool_result_file.py`), and the agent
reads it back with the `scratch` tools of core
(`core/joshua_core/engine/tools/scratch.py`). The agent also writes its own
notes there, which is how it hands a long text to a subagent.

The key of a folder is the id of the conversation, and the server derives it
from the identity of the session: the gateway from `X-Joshua-Conversation`, core
from the conversation of the turn. **No tool argument names a folder.** One
conversation therefore reads its own files and nobody else's, whatever the role
of the person is, and a subagent reads the folder of the conversation that sent
it, because it runs with that conversation's id.

Every path a tool gives is relative to the folder, and :meth:`Space.resolve`
refuses anything else:

- an absolute path, a `~` path, `..`, `.`, a NUL byte, or a backslash;
- a segment that is not plain (letters, digits, `.`, `-`, `_`), a hidden
  segment, a segment over :data:`SEGMENT_MAX_CHARS`, or a path deeper than
  :data:`DEPTH_MAX`;
- a symlink at any step of the path, so a link inside the folder reaches
  nothing outside it, be it a file or a directory;
- anything that is not a regular file, so a device, a FIFO, a socket, and a
  directory are all refused;
- anything that is not under the folder after the whole path is resolved.

A file is opened with `O_NOFOLLOW`, so a link that appears between the check
and the open is refused by the kernel as well.

The caps come from the `scratch` section of the config: the size of one file,
the size of one folder, the number of files, and the size of one answer. A call
that crosses a cap raises :class:`ScratchError`, whose message is what the agent
reads and reports.

Nothing here reaches the wiki, the journal, memory, or the network: the index
walks `wiki/` and `shared/` only, and no tool of this space sends a file
anywhere. A member who wants a scratch file in the wiki copies the text with the
`files` tools, on purpose.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import time
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath

from joshua_shared import config, layout
from joshua_shared.log import get_logger

logger = get_logger("joshua_shared.scratch")

# The folder of the tool results that were too big for one reply.
TOOL_RESULTS = "tool-results"

# What a path segment may hold, how long it may be, and how deep a path may go.
SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\Z")
SEGMENT_MAX_CHARS = 120
DEPTH_MAX = 8

# The modes of a write.
CREATE = "create"
OVERWRITE = "overwrite"
APPEND = "append"
WRITE_MODES = (CREATE, OVERWRITE, APPEND)

# The units of a read.
LINES = "lines"
BYTES = "bytes"
READ_UNITS = (LINES, BYTES)

# How a search is guarded, so no pattern can hang the server: the length of the
# pattern, the characters of a line a regex is matched against, and the seconds
# the whole scan may take.
PATTERN_MAX_CHARS = 200
REGEX_LINE_MAX_CHARS = 2_000
SEARCH_SECONDS = 2.0
# A quantifier on a group that holds a quantifier of its own. Such a pattern
# backtracks for ever on a long line, so it is refused before it runs.
_NESTED_QUANTIFIER_RE = re.compile(r"\([^()]*[+*][^()]*\)\s*[+*{]")

# The defaults of a search and the ceiling of each.
CONTEXT_DEFAULT = 2
CONTEXT_MAX = 10
MATCHES_DEFAULT = 50
MATCHES_MAX = 200

# What a tool says when a call cannot be done. Each line is read by the agent.
NO_PATH = "give a path, relative to your scratch space."
ABSOLUTE_PATH = "{path} is an absolute path. A scratch path is relative to your scratch space."
BAD_PATH = "{path} is not a scratch path: {why}."
NOT_A_FILE = "{path} is not a file in your scratch space."
NO_FILE = "there is no {path} in your scratch space."
SYMLINK = "{path} is a link, and a link is not read here."
OUTSIDE = "{path} leads out of your scratch space."
FILE_EXISTS = "{path} is already there. Use mode 'overwrite' to replace it, or 'append' to add."
NOT_TEXT = "the text of a scratch file must be UTF-8 text."
FILE_CAP = "{path} would be {size} bytes, and one scratch file takes {cap}."
SPACE_CAP = "your scratch space holds {used} bytes of {cap}. Delete nothing; it expires by itself."
COUNT_CAP = "your scratch space holds {count} files, which is the limit of {cap}."
BAD_MODE = "mode must be one of {modes}."
BAD_UNIT = "unit must be one of {units}."
BAD_PATTERN = "that pattern is not a regular expression: {why}."
LONG_PATTERN = f"a search pattern takes at most {PATTERN_MAX_CHARS} characters."
RISKY_PATTERN = (
    "that pattern can run for ever (a repeat inside a repeat). Search for a literal string, or "
    "write the pattern without the nested repeat."
)
SLOW_PATTERN = (
    f"the search passed {SEARCH_SECONDS:g} seconds and stopped. Search for a literal string, or "
    "for a smaller part of the file."
)

# The notes at the end of an answer.
MORE_LINES = "[More: call scratch_read again with offset {offset}.]"
MORE_BYTES = "[More: call scratch_read again with offset {offset}, unit 'bytes'.]"
END_OF_FILE = "[End of the file.]"
ANSWER_CUT = "[The answer stops here, at {cap} bytes. Ask for a smaller window.]"
MORE_MATCHES = "[More matches than the {cap} this answer holds. Narrow the pattern.]"
MORE_FILES = "[More files than this answer holds. Narrow it with 'prefix'.]"

_TIME_FORMAT = "%Y-%m-%d %H:%M"


class ScratchError(Exception):
    """A call the scratch space refuses. The message is what the agent reads."""


@dataclass(frozen=True)
class Caps:
    """The caps of one scratch space, in bytes and in files."""

    file_bytes: int
    space_bytes: int
    files: int
    answer_bytes: int
    expire_days: int


@dataclass(frozen=True)
class Entry:
    """One file of a scratch space, as `scratch_list` reports it."""

    path: str
    size: int
    modified: datetime
    expires: datetime


def caps(settings: config.JoshuaConfig | None = None) -> Caps:
    """The caps of the `scratch` section, read on each call.

    A config that cannot be read gives the defaults of the section, so a tool
    call never fails on the config.
    """
    section = None
    if settings is not None:
        section = settings.scratch
    else:
        try:
            section = config.load().scratch
        except Exception as exc:  # noqa: BLE001 — a tool call never fails on this
            logger.warning({"message": "scratch caps unavailable", "error": type(exc).__name__})
    if section is None:
        section = config.Scratch()
    return Caps(
        file_bytes=section.max_file_mb * 1024 * 1024,
        space_bytes=section.max_space_mb * 1024 * 1024,
        files=section.max_files,
        answer_bytes=section.max_answer_bytes,
        expire_days=section.expire_days,
    )


def space(
    key: str,
    *,
    root: Path | str | None = None,
    settings: config.JoshuaConfig | None = None,
) -> Space:
    """The scratch space of the conversation ``key``.

    Raises `ValueError` for a key that is not a conversation id, so a key that
    does not come from a verified session reaches no folder.
    """
    return Space(
        key=layout.scratch_key(key), dir=layout.scratch_dir(key, root), caps=caps(settings)
    )


@dataclass(frozen=True)
class Space:
    """One conversation's scratch folder, and every operation on it."""

    key: str
    dir: Path
    caps: Caps

    # --- paths -----------------------------------------------------------

    def relative(self, path: str) -> PurePosixPath:
        """``path`` as a relative path of this space, or raise :class:`ScratchError`."""
        raw = (path or "").strip()
        if not raw:
            raise ScratchError(NO_PATH)
        if "\0" in raw:
            raise ScratchError(BAD_PATH.format(path="that path", why="it holds a NUL byte"))
        if raw.startswith("/") or raw.startswith("~"):
            raise ScratchError(ABSOLUTE_PATH.format(path=raw))
        if "\\" in raw:
            raise ScratchError(BAD_PATH.format(path=raw, why="it holds a backslash"))
        rel = PurePosixPath(raw)
        if rel.is_absolute():
            raise ScratchError(ABSOLUTE_PATH.format(path=raw))
        parts = rel.parts
        if not parts:
            raise ScratchError(NO_PATH)
        if len(parts) > DEPTH_MAX:
            raise ScratchError(BAD_PATH.format(path=raw, why=f"it is deeper than {DEPTH_MAX}"))
        for part in parts:
            if part == "..":
                raise ScratchError(BAD_PATH.format(path=raw, why="'..' leads out of the space"))
            if part == ".":
                raise ScratchError(BAD_PATH.format(path=raw, why="'.' is not a name"))
            if len(part) > SEGMENT_MAX_CHARS:
                raise ScratchError(
                    BAD_PATH.format(
                        path=raw, why=f"'{part}' is over {SEGMENT_MAX_CHARS} characters"
                    )
                )
            if not SEGMENT_RE.match(part):
                raise ScratchError(
                    BAD_PATH.format(
                        path=raw, why=f"'{part}' is not a plain name of letters, digits, . - _"
                    )
                )
        return rel

    def resolve(self, path: str) -> Path:
        """The real path of ``path`` in this space, checked at every step.

        Refuses a symlink at any step and anything that leaves the folder once
        the whole path is resolved. The file itself need not exist: a write
        resolves a path before it makes it.
        """
        rel = self.relative(path)
        here = self.dir
        for part in rel.parts:
            here = here / part
            if here.is_symlink():
                raise ScratchError(SYMLINK.format(path=str(rel)))
        base = Path(os.path.realpath(self.dir))
        real = Path(os.path.realpath(here))
        if real != base and base not in real.parents:
            raise ScratchError(OUTSIDE.format(path=str(rel)))
        return here

    def _readable(self, path: str) -> tuple[Path, PurePosixPath]:
        """The resolved path of a file that may be read, and its relative path."""
        rel = self.relative(path)
        target = self.resolve(path)
        try:
            info = os.lstat(target)
        except FileNotFoundError:
            raise ScratchError(NO_FILE.format(path=str(rel))) from None
        except OSError as exc:
            raise ScratchError(NOT_A_FILE.format(path=str(rel))) from exc
        if stat.S_ISLNK(info.st_mode):
            raise ScratchError(SYMLINK.format(path=str(rel)))
        if not stat.S_ISREG(info.st_mode):
            raise ScratchError(NOT_A_FILE.format(path=str(rel)))
        return target, rel

    # --- what the space holds ---------------------------------------------

    def usage(self) -> tuple[int, int]:
        """The bytes and the number of regular files in the space."""
        total, count = 0, 0
        for entry in self._walk():
            total += entry.size
            count += 1
        return total, count

    def entries(self, prefix: str | None = None) -> list[Entry]:
        """Every file of the space, by path, optionally under ``prefix``."""
        start = self._prefix(prefix)
        found = [entry for entry in self._walk() if entry.path.startswith(start)]
        return sorted(found, key=lambda entry: entry.path)

    def _prefix(self, prefix: str | None) -> str:
        """``prefix`` as a path prefix, checked segment by segment. ``""`` is all."""
        raw = (prefix or "").strip()
        if not raw:
            return ""
        trailing = "/" if raw.endswith("/") else ""
        return str(self.relative(raw)) + trailing

    def _walk(self) -> list[Entry]:
        keep = timedelta(days=self.caps.expire_days)
        found: list[Entry] = []
        for folder, dirs, names in os.walk(self.dir, followlinks=False):
            # A symlinked directory is never walked and never listed.
            dirs[:] = [name for name in dirs if not os.path.islink(os.path.join(folder, name))]
            for name in names:
                full = Path(folder) / name
                try:
                    info = os.lstat(full)
                except OSError:
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                at = datetime.fromtimestamp(info.st_mtime, UTC)
                found.append(
                    Entry(
                        path=full.relative_to(self.dir).as_posix(),
                        size=info.st_size,
                        modified=at,
                        expires=at + keep,
                    )
                )
        return found

    # --- the four operations ----------------------------------------------

    def write(self, path: str, text: str, mode: str = CREATE) -> Entry:
        """Write UTF-8 ``text`` to ``path``, and return the file as it now is."""
        if mode not in WRITE_MODES:
            raise ScratchError(BAD_MODE.format(modes=", ".join(f"'{m}'" for m in WRITE_MODES)))
        rel = self.relative(path)
        target = self.resolve(path)
        try:
            data = (text or "").encode("utf-8")
        except UnicodeEncodeError:
            raise ScratchError(NOT_TEXT) from None
        existing = 0
        there = False
        try:
            info = os.lstat(target)
        except FileNotFoundError:
            info = None
        except OSError as exc:
            raise ScratchError(NOT_A_FILE.format(path=str(rel))) from exc
        if info is not None:
            if stat.S_ISLNK(info.st_mode):
                raise ScratchError(SYMLINK.format(path=str(rel)))
            if not stat.S_ISREG(info.st_mode):
                raise ScratchError(NOT_A_FILE.format(path=str(rel)))
            if mode == CREATE:
                raise ScratchError(FILE_EXISTS.format(path=str(rel)))
            there = True
            existing = info.st_size
        size = existing + len(data) if mode == APPEND else len(data)
        if size > self.caps.file_bytes:
            raise ScratchError(FILE_CAP.format(path=str(rel), size=size, cap=self.caps.file_bytes))
        used, count = self.usage()
        if used - existing + size > self.caps.space_bytes:
            raise ScratchError(SPACE_CAP.format(used=used, cap=self.caps.space_bytes))
        if not there and count + 1 > self.caps.files:
            raise ScratchError(COUNT_CAP.format(count=count, cap=self.caps.files))
        target.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        flags |= os.O_APPEND if mode == APPEND else os.O_TRUNC
        if mode == CREATE:
            flags |= os.O_EXCL
        try:
            handle = os.open(target, flags, 0o600)
        except FileExistsError:
            raise ScratchError(FILE_EXISTS.format(path=str(rel))) from None
        except OSError as exc:
            raise ScratchError(NOT_A_FILE.format(path=str(rel))) from exc
        try:
            with os.fdopen(handle, "wb") as out:
                out.write(data)
        except OSError as exc:
            raise ScratchError(NOT_A_FILE.format(path=str(rel))) from exc
        info = os.lstat(target)
        at = datetime.fromtimestamp(info.st_mtime, UTC)
        return Entry(
            path=str(rel),
            size=info.st_size,
            modified=at,
            expires=at + timedelta(days=self.caps.expire_days),
        )

    def save_result(self, name: str, text: str) -> Entry:
        """Save a tool result under `tool-results/`, and return the file.

        ``name`` names the server and the tool of the call; this makes it a
        plain file name and adds a number when that name is taken, so two
        results of one tool are two files.
        """
        stem = _slug(name) or "result"
        for number in range(1, self.caps.files + 2):
            path = f"{TOOL_RESULTS}/{stem}-{number}.txt"
            try:
                return self.write(path, text, CREATE)
            except ScratchError as exc:
                if str(exc) != FILE_EXISTS.format(path=path):
                    raise
        raise ScratchError(COUNT_CAP.format(count=self.caps.files, cap=self.caps.files))

    def read(self, path: str, offset: int = 0, limit: int | None = None, unit: str = LINES) -> str:
        """A window of ``path``: the lines or the bytes from ``offset``."""
        if unit not in READ_UNITS:
            raise ScratchError(BAD_UNIT.format(units=", ".join(f"'{u}'" for u in READ_UNITS)))
        target, rel = self._readable(path)
        start = max(0, int(offset or 0))
        want = int(limit) if limit else 0
        if unit == BYTES:
            return self._read_bytes(target, rel, start, want)
        return self._read_lines(target, rel, start, want)

    def _read_bytes(self, target: Path, rel: PurePosixPath, start: int, want: int) -> str:
        total = os.lstat(target).st_size
        room = self.caps.answer_bytes
        take = min(want or room, room)
        with _open_read(target) as handle:
            handle.seek(min(start, total))
            data = handle.read(take)
        text = data.decode("utf-8", errors="replace")
        end = min(start, total) + len(data)
        head = f"{rel}, bytes {start}-{end} of {total}."
        tail = MORE_BYTES.format(offset=end) if end < total else END_OF_FILE
        return f"{head}\n{text}\n{tail}"

    def _read_lines(self, target: Path, rel: PurePosixPath, start: int, want: int) -> str:
        room = self.caps.answer_bytes
        lines: list[str] = []
        size, total, cut = 0, 0, False
        with _open_read(target) as handle:
            for number, raw in enumerate(handle):
                total = number + 1
                if number < start or cut or (want and len(lines) >= want):
                    continue
                line = raw.decode("utf-8", errors="replace").rstrip("\n")
                size += len(line.encode("utf-8")) + 1
                if size > room:
                    cut = True
                    continue
                lines.append(line)
        end = start + len(lines)
        head = f"{rel}, lines {start + 1}-{end} of {total} ({os.lstat(target).st_size} bytes)."
        if cut:
            tail = ANSWER_CUT.format(cap=room) + "\n" + MORE_LINES.format(offset=end)
        elif end < total:
            tail = MORE_LINES.format(offset=end)
        else:
            tail = END_OF_FILE
        body = "\n".join(lines)
        return f"{head}\n{body}\n{tail}"

    def search(
        self,
        path: str,
        pattern: str,
        literal: bool = True,
        context: int = CONTEXT_DEFAULT,
        max_matches: int = MATCHES_DEFAULT,
    ) -> str:
        """The lines of ``path`` that match ``pattern``, with their line numbers."""
        target, rel = self._readable(path)
        wanted = (pattern or "").strip()
        if not wanted:
            raise ScratchError("give a pattern to search for.")
        if len(wanted) > PATTERN_MAX_CHARS:
            raise ScratchError(LONG_PATTERN)
        around = max(0, min(int(context if context is not None else CONTEXT_DEFAULT), CONTEXT_MAX))
        most = max(1, min(int(max_matches or MATCHES_DEFAULT), MATCHES_MAX))
        matches = _matcher(wanted, literal)
        deadline = time.monotonic() + SEARCH_SECONDS
        hits: list[tuple[int, str]] = []
        before: deque[tuple[int, str]] = deque(maxlen=around or 1)
        shown: set[int] = set()
        after, found, total = 0, 0, 0
        with _open_read(target) as handle:
            for number, raw in enumerate(handle, start=1):
                total = number
                if number % 200 == 0 and time.monotonic() > deadline:
                    raise ScratchError(SLOW_PATTERN)
                if found >= most and after == 0:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\n")
                if matches(line):
                    found += 1
                    if around:
                        for mark, text in before:
                            if mark not in shown:
                                hits.append((mark, text))
                                shown.add(mark)
                        before.clear()
                    hits.append((number, line))
                    shown.add(number)
                    after = around
                elif after > 0:
                    hits.append((number, line))
                    shown.add(number)
                    after -= 1
                elif around:
                    before.append((number, line))
        return self._search_answer(rel, wanted, hits, total, most, found >= most)

    def _search_answer(
        self,
        rel: PurePosixPath,
        pattern: str,
        hits: list[tuple[int, str]],
        total: int,
        most: int,
        more: bool,
    ) -> str:
        if not hits:
            return f"No line of {rel} matches '{pattern}' ({total} lines read)."
        lines = [f"{rel}, lines that match '{pattern}', read to line {total}:"]
        size = len(lines[0]) + 1
        cut = False
        for number, text in hits:
            line = f"{number}: {text}"
            size += len(line.encode("utf-8")) + 1
            if size > self.caps.answer_bytes:
                cut = True
                break
            lines.append(line)
        if cut:
            lines.append(ANSWER_CUT.format(cap=self.caps.answer_bytes))
        elif more:
            lines.append(MORE_MATCHES.format(cap=most))
        return "\n".join(lines)

    def listing(self, prefix: str | None = None) -> str:
        """Every file of the space: its path, its size, and when it expires."""
        found = self.entries(prefix)
        if not found:
            where = f" under '{prefix}'" if prefix else ""
            return f"Your scratch space holds no file{where}."
        used, count = self.usage()
        head = (
            f"{count} file(s) in your scratch space, {used} bytes in all. "
            f"A file is deleted {self.caps.expire_days} days after it was written. "
            "Times are UTC."
        )
        lines = [head]
        size = len(head) + 1
        cut = False
        for entry in found:
            line = (
                f"{entry.path}  {entry.size} bytes  "
                f"written {entry.modified.strftime(_TIME_FORMAT)}  "
                f"expires {entry.expires.strftime(_TIME_FORMAT)}"
            )
            size += len(line.encode("utf-8")) + 1
            if size > self.caps.answer_bytes:
                cut = True
                break
            lines.append(line)
        if cut:
            lines.append(MORE_FILES)
        return "\n".join(lines)


def _open_read(target: Path):  # type: ignore[no-untyped-def]
    """Open ``target`` for reading, with no follow of a link."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        handle = os.open(target, flags)
    except OSError as exc:
        raise ScratchError(NOT_A_FILE.format(path=target.name)) from exc
    return os.fdopen(handle, "rb")


def _matcher(pattern: str, literal: bool):  # type: ignore[no-untyped-def]
    """The test one line is put to: a literal string, or a guarded regex."""
    if literal:
        return lambda line: pattern in line
    if _NESTED_QUANTIFIER_RE.search(pattern):
        raise ScratchError(RISKY_PATTERN)
    try:
        expression = re.compile(pattern)
    except re.error as exc:
        raise ScratchError(BAD_PATTERN.format(why=exc.msg)) from None
    return lambda line: expression.search(line[:REGEX_LINE_MAX_CHARS]) is not None


def _slug(name: str) -> str:
    """``name`` as one plain file name: anything else becomes a hyphen.

    A dot goes with the rest, so no name of a tool brings a `..` into a path.
    """
    clean = re.sub(r"[^A-Za-z0-9_-]+", "-", (name or "").strip()).strip("-")
    return clean[:SEGMENT_MAX_CHARS]


def remove(key: str, root: Path | str | None = None) -> bool:
    """Delete the whole scratch folder of ``key``. True when one was there.

    The close of a workspace calls this, so the files of a thread that is over
    do not wait for their expiry.
    """
    try:
        folder = layout.scratch_dir(key, root)
    except ValueError:
        return False
    if not folder.is_dir() or folder.is_symlink():
        return False
    shutil.rmtree(folder, ignore_errors=True)
    logger.info({"message": "scratch space removed", "conversation": key})
    return True


def expire(
    root: Path | str | None = None,
    *,
    days: int | None = None,
    settings: config.JoshuaConfig | None = None,
) -> int:
    """Delete every scratch file older than ``days``, and return how many.

    An empty folder goes with its last file, so a conversation that is quiet
    leaves nothing behind. A file that cannot be read is left where it is: the
    sweep is a reclaim, never a failure.
    """
    keep = days if days is not None else caps(settings).expire_days
    base = layout.scratch_root(root)
    if not base.is_dir():
        return 0
    cutoff = time.time() - keep * 86_400
    gone = 0
    for folder, dirs, names in os.walk(base, topdown=False, followlinks=False):
        dirs[:] = [name for name in dirs if not os.path.islink(os.path.join(folder, name))]
        for name in names:
            full = Path(folder) / name
            try:
                info = os.lstat(full)
                if stat.S_ISREG(info.st_mode) and info.st_mtime < cutoff:
                    full.unlink()
                    gone += 1
            except OSError:
                continue
        if Path(folder) != base:
            try:
                Path(folder).rmdir()
            except OSError:
                pass
    if gone:
        logger.info({"message": "scratch files expired", "files": gone, "days": keep})
    return gone
