"""The library of agents: ``wiki/agents/<slug>.md``.

An agent is a Markdown file a member writes to the wiki. The frontmatter says
what it is and what it may call; the body is the text core puts in the system
prompt. A member edits it in the viewer, as they edit a taught skill, and the
change reaches the next session.

```
---
name: Product manager
description: Runs a release workspace, and writes in Simplified Technical English.
kind: workspace
tools: [developer-addon, github, tasks]
---

The body goes in the prompt.
```

The frontmatter holds:

- ``name``: what a person reads in the picker. The slug is the fallback.
- ``description``: the one line under the name.
- ``kind``: ``chat``, ``voice``, or ``workspace``.
- ``tools``: the servers of the session. An empty list names none.

Three kinds:

- ``chat`` is the base. Every chat session runs its body, and a workspace
  agent is a layer on it. There is one.
- ``voice`` is the house voice on a call: the short spoken style and a narrow
  tool set. There is one. This module parses and lists it; no call is routed
  to it yet.
- ``workspace`` is the layer a workspace picks. The session composes the body
  of the chat agent, then the body of the workspace agent, then the goal, the
  notes, and the items of the workspace.

**The tools of an agent are a ceiling, never a grant.** ``tools`` narrows what
a workspace session may call. It never widens it: the per-person access of
each MCP server still decides, and a shared workspace still reaches only the
servers that every person of it may use. ``engine/workspace.py`` applies the
rule. A name that is not a gateway server (``history``, a builtin of core) is
already in every session and narrows nothing.

This module is dependency-light (stdlib only), so a test reads an agent file
without psycopg.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from joshua_shared.layout import agents_root
from joshua_shared.log import get_logger

logger = get_logger("agents")

# The kinds of agent. ``chat`` is the base, ``voice`` the house voice on a
# call, and ``workspace`` the layer a workspace picks.
KIND_CHAT = "chat"
KIND_VOICE = "voice"
KIND_WORKSPACE = "workspace"
AGENT_KINDS = (KIND_CHAT, KIND_VOICE, KIND_WORKSPACE)

# An agent file is ``wiki/agents/<slug>.md`` at that exact depth, with the slug
# a skill file takes.
AGENT_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")

# A frontmatter line, ``key: value``.
_FENCE = "---"


@dataclass(frozen=True)
class Agent:
    """One agent of the library."""

    slug: str
    name: str
    description: str
    kind: str
    # The servers of a session that runs this agent. Empty names none, and a
    # workspace then keeps the servers it picked.
    tools: tuple[str, ...] = ()
    # The text that goes in the system prompt.
    body: str = ""


def _parse_list(raw: str) -> tuple[str, ...]:
    """A frontmatter list value as names: ``[a, b]`` or ``a, b``, and ``()``
    for an empty one."""
    raw = (raw or "").strip()
    if raw.startswith("[") and raw.endswith("]"):
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, list):
            return tuple(str(item).strip() for item in parsed if str(item).strip())
        raw = raw[1:-1]
    return tuple(part.strip().strip("'\"") for part in raw.split(",") if part.strip().strip("'\""))


def split_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """``(frontmatter, body)``: the ``key: value`` lines of the leading ``---``
    block, and the rest. ``({}, text)`` when the block is missing or does not
    close."""
    lines = (text or "").splitlines()
    if not lines or lines[0].strip() != _FENCE:
        return {}, text or ""
    for index in range(1, len(lines)):
        if lines[index].strip() != _FENCE:
            continue
        meta: dict[str, str] = {}
        for line in lines[1:index]:
            if ":" in line:
                key, _, value = line.partition(":")
                meta[key.strip().lower()] = value.strip()
        return meta, "\n".join(lines[index + 1 :]).lstrip("\n")
    return {}, text or ""


def parse_agent(slug: str, text: str) -> Agent | None:
    """One agent from the text of its file, or None when the file is not one.

    A file with no frontmatter, with a ``kind`` that is not of
    :data:`AGENT_KINDS`, or with an empty body is no agent: it is an ordinary
    wiki page, and the picker does not show it.
    """
    if not AGENT_SLUG_RE.match(slug or ""):
        return None
    meta, body = split_frontmatter(text)
    body = body.strip()
    if not meta or not body:
        return None
    kind = (meta.get("kind") or "").strip().strip("\"'").lower()
    if kind not in AGENT_KINDS:
        logger.warning({"message": "agent has no known kind", "agent": slug, "kind": kind})
        return None
    return Agent(
        slug=slug,
        name=(meta.get("name") or "").strip().strip("\"'") or slug,
        description=(meta.get("description") or "").strip().strip("\"'"),
        kind=kind,
        tools=_parse_list(meta.get("tools", "")),
        body=body,
    )


def read_agent(slug: str, data_dir: Path | str | None = None) -> Agent | None:
    """The agent of this slug, or None when there is no such file."""
    if not AGENT_SLUG_RE.match(slug or ""):
        return None
    path = agents_root(data_dir) / f"{slug}.md"
    try:
        text = path.read_text()
    except OSError:
        return None
    return parse_agent(slug, text)


def list_agents(kind: str | None = None, data_dir: Path | str | None = None) -> list[Agent]:
    """The agents of the library, by slug. ``kind`` keeps that kind alone."""
    folder = agents_root(data_dir)
    try:
        files = sorted(folder.glob("*.md"))
    except OSError:
        return []
    found = []
    for path in files:
        agent = read_agent(path.name.removesuffix(".md"), data_dir)
        if agent is not None and (kind is None or agent.kind == kind):
            found.append(agent)
    return found


def workspace_agent(slug: str, data_dir: Path | str | None = None) -> Agent | None:
    """The workspace agent of this slug, or None: an agent of another kind is
    not one a workspace may run."""
    agent = read_agent(slug, data_dir) if slug else None
    return agent if agent is not None and agent.kind == KIND_WORKSPACE else None


def chat_agent(data_dir: Path | str | None = None) -> Agent | None:
    """The one agent of kind ``chat``, the base of every session, or None when
    the library holds none."""
    agents = list_agents(KIND_CHAT, data_dir)
    return agents[0] if agents else None


def prompt_bodies(agent: Agent | None, data_dir: Path | str | None = None) -> list[str]:
    """The agent text of a session, in prompt order: the body of the chat
    agent, then the body of ``agent`` when there is one.

    A workspace agent adds to the chat agent and never replaces it.
    """
    bodies = []
    base = chat_agent(data_dir)
    if base is not None:
        bodies.append(base.body)
    if agent is not None and agent.kind != KIND_CHAT:
        bodies.append(agent.body)
    return bodies
