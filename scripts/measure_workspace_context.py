#!/usr/bin/env python3
"""How many turns a workspace thread runs between two resets, and which tools fill it.

A workspace thread ends its SDK session when the input of a turn passes
`workspaces.context_cap`, and starts again from the workspace block and a
handoff. The question this answers is how many turns a thread gets between two
of those resets, and what share of the context each tool brought in.

The input is the `out` rows of the transcript of one or more workspace threads,
one JSON object per line, newest last, with the `meta` of the row. Export them
with psql:

    docker compose exec -T postgres psql -U joshua -d joshua -tA -c "\\
      copy (select json_build_object( \\
          'conversation', t.conversation_id, \\
          'at', t.created_at, 'meta', t.meta) \\
        from transcript t \\
        join conversations c on c.id = t.conversation_id \\
        join channels ch on ch.id = c.channel_id \\
        where ch.type = 'workspace' and t.direction = 'out' \\
        order by t.conversation_id, t.created_at) to stdout" > turns.jsonl

Then:

    python3 scripts/measure_workspace_context.py turns.jsonl --cap 150000

Each row's `meta.context_tokens` is the input of the last model call of the
turn: the size of the context after that turn. A session is the run of turns up
to and including the turn that passed the cap, and the number this prints is the
median length of those runs. The share of a tool is the growth of the context
over a turn, split evenly between the tools of that turn, because the meta
records which tools a turn used and not how many characters each one returned.

A thread whose rows are older than the version that records `context_tokens`
has none, and those rows are skipped; the script says how many it skipped.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from statistics import median
from typing import Any

# The default cap, the default of ``workspaces.context_cap``.
DEFAULT_CAP = 150_000


def turns(lines: Iterable[str]) -> Iterator[dict[str, Any]]:
    """The rows of the export that carry a context size, in the order read."""
    for line in lines:
        text = line.strip()
        if not text:
            continue
        row = json.loads(text)
        meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
        used = meta.get("context_tokens")
        if not isinstance(used, int):
            continue
        yield {
            "conversation": str(row.get("conversation") or ""),
            "context_tokens": used,
            "tools": [str(t) for t in meta.get("tools") or []],
        }


def threads(rows: Sequence[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The rows of each conversation, in the order read."""
    by_thread: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_thread[row["conversation"]].append(row)
    return dict(by_thread)


def sessions(rows: Sequence[dict[str, Any]], cap: int) -> list[int]:
    """The number of turns of each session of one thread.

    A session ends with the turn whose context passed ``cap``, which is the
    rule the manager applies. The last run is counted only when it ended, so a
    thread that is still running does not report a short session.
    """
    lengths: list[int] = []
    length = 0
    for row in rows:
        length += 1
        if row["context_tokens"] > cap:
            lengths.append(length)
            length = 0
    return lengths


def median_turns(by_thread: dict[str, list[dict[str, Any]]], cap: int) -> float | None:
    """The median length of a session over every thread, or None for no reset."""
    lengths = [n for rows in by_thread.values() for n in sessions(rows, cap)]
    return median(lengths) if lengths else None


def tool_shares(by_thread: dict[str, list[dict[str, Any]]], cap: int) -> list[tuple[str, float]]:
    """The share of the context that each tool brought in, highest first.

    The growth of a turn is its context minus the context of the turn before
    it, inside one session, and it is split evenly between the tools of that
    turn. A turn that called no tool is the cost of the prompt and the reply,
    and it is reported as ``(no tool)``.
    """
    growth: dict[str, float] = defaultdict(float)
    for rows in by_thread.values():
        last = 0
        for row in rows:
            step = row["context_tokens"] - last
            last = 0 if row["context_tokens"] > cap else row["context_tokens"]
            if step <= 0:
                continue
            names = row["tools"] or ["(no tool)"]
            for name in names:
                growth[name] += step / len(names)
    total = sum(growth.values())
    if total <= 0:
        return []
    return sorted(((name, value / total) for name, value in growth.items()), key=lambda p: -p[1])


def report(rows: Sequence[dict[str, Any]], cap: int, skipped: int) -> str:
    """The whole measurement, as the lines the command prints."""
    by_thread = threads(rows)
    lines = [
        f"turns with a context size: {len(rows)} in {len(by_thread)} thread(s)",
        f"turns with none (skipped): {skipped}",
        f"cap: {cap}",
    ]
    middle = median_turns(by_thread, cap)
    lines.append(
        f"median turns between two resets: {middle:g}"
        if middle is not None
        else "median turns between two resets: no thread reached the cap"
    )
    shares = tool_shares(by_thread, cap)
    lines.append("share of the context, by tool:")
    lines += [f"  {name}: {share * 100:.1f}%" for name, share in shares] or ["  (nothing)"]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rows", type=Path, help="the JSONL export of the transcript rows")
    parser.add_argument("--cap", type=int, default=DEFAULT_CAP, help="workspaces.context_cap")
    args = parser.parse_args(argv)
    lines = args.rows.read_text(encoding="utf-8").splitlines()
    rows = list(turns(lines))
    skipped = len([line for line in lines if line.strip()]) - len(rows)
    print(report(rows, args.cap, skipped))
    return 0


if __name__ == "__main__":  # pragma: no cover - the command line
    raise SystemExit(main())
