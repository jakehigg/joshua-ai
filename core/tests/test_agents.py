"""The library of agents (``joshua_core.agents``), offline.

The parser, the three kinds, the reads of ``wiki/agents/`` and the prompt
order of a session. Stdlib only: no database and no embedding.
"""

from __future__ import annotations

from pathlib import Path

from joshua_core.agents import (
    KIND_CHAT,
    KIND_VOICE,
    KIND_WORKSPACE,
    chat_agent,
    list_agents,
    parse_agent,
    prompt_bodies,
    read_agent,
    split_frontmatter,
    workspace_agent,
)
from joshua_shared.layout import agent_path

PM = """---
name: Product manager
description: Runs a release workspace.
kind: workspace
tools: [developer-addon, github, tasks]
---

Ship a piece a week.
"""


def _write(data_dir: Path, slug: str, text: str) -> None:
    path = agent_path(slug, data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


# --- split_frontmatter -------------------------------------------------------


def test_split_frontmatter_reads_the_block_and_the_body() -> None:
    meta, body = split_frontmatter(PM)
    assert meta["kind"] == "workspace"
    assert meta["name"] == "Product manager"
    assert body == "Ship a piece a week."


def test_split_frontmatter_without_a_block_is_all_body() -> None:
    assert split_frontmatter("# A page\n") == ({}, "# A page\n")
    assert split_frontmatter("---\nkind: chat\nnever closes\n") == (
        {},
        "---\nkind: chat\nnever closes\n",
    )


# --- parse_agent -------------------------------------------------------------


def test_parse_agent_reads_every_field() -> None:
    agent = parse_agent("product-manager", PM)
    assert agent is not None
    assert agent.slug == "product-manager"
    assert agent.name == "Product manager"
    assert agent.description == "Runs a release workspace."
    assert agent.kind == KIND_WORKSPACE
    assert agent.tools == ("developer-addon", "github", "tasks")
    assert agent.body == "Ship a piece a week."


def test_parse_agent_takes_the_three_kinds() -> None:
    for kind in (KIND_CHAT, KIND_VOICE, KIND_WORKSPACE):
        text = f"---\nname: A\nkind: {kind}\n---\n\nBody.\n"
        agent = parse_agent("a", text)
        assert agent is not None and agent.kind == kind


def test_parse_agent_refuses_a_page_that_is_no_agent() -> None:
    """No frontmatter, no known kind, or no body: an ordinary wiki page."""
    assert parse_agent("a", "# Notes\n\nSomething.\n") is None
    assert parse_agent("a", "---\nkind: pirate\n---\n\nBody.\n") is None
    assert parse_agent("a", "---\nkind: chat\n---\n\n\n") is None
    assert parse_agent("Caps", PM) is None


def test_parse_agent_defaults_the_name_to_the_slug_and_the_tools_to_none() -> None:
    agent = parse_agent("ste", "---\nkind: workspace\n---\n\nShort sentences.\n")
    assert agent is not None
    assert (agent.name, agent.description, agent.tools) == ("ste", "", ())


def test_parse_agent_reads_a_plain_list_of_tools() -> None:
    agent = parse_agent("a", "---\nkind: workspace\ntools: github, tasks\n---\n\nBody.\n")
    assert agent is not None and agent.tools == ("github", "tasks")


# --- the library on the volume -----------------------------------------------


def test_read_agent_and_list_agents(tmp_path) -> None:
    _write(tmp_path, "product-manager", PM)
    _write(tmp_path, "ste", "---\nname: STE\nkind: workspace\n---\n\nShort sentences.\n")
    _write(tmp_path, "chat", "---\nname: Chat\nkind: chat\n---\n\nThe base.\n")
    _write(tmp_path, "notes", "# Not an agent\n")

    assert read_agent("ste", tmp_path).name == "STE"
    assert read_agent("absent", tmp_path) is None
    assert read_agent("../escape", tmp_path) is None
    # By slug, and the page that is no agent is not one.
    assert [a.slug for a in list_agents(data_dir=tmp_path)] == ["chat", "product-manager", "ste"]
    assert [a.slug for a in list_agents(KIND_WORKSPACE, tmp_path)] == ["product-manager", "ste"]
    assert chat_agent(tmp_path).body == "The base."


def test_an_empty_library_gives_nothing(tmp_path) -> None:
    assert list_agents(data_dir=tmp_path) == []
    assert chat_agent(tmp_path) is None
    assert prompt_bodies(None, tmp_path) == []


def test_workspace_agent_takes_only_a_workspace_agent(tmp_path) -> None:
    _write(tmp_path, "chat", "---\nkind: chat\n---\n\nThe base.\n")
    _write(tmp_path, "voice", "---\nkind: voice\n---\n\nSpeak short.\n")
    _write(tmp_path, "ste", "---\nkind: workspace\n---\n\nShort sentences.\n")

    assert workspace_agent("ste", tmp_path).slug == "ste"
    assert workspace_agent("chat", tmp_path) is None
    assert workspace_agent("voice", tmp_path) is None
    assert workspace_agent("", tmp_path) is None


def test_prompt_bodies_put_the_chat_agent_first(tmp_path) -> None:
    """A workspace agent adds to the chat agent and never replaces it."""
    _write(tmp_path, "chat", "---\nkind: chat\n---\n\nThe base.\n")
    _write(tmp_path, "ste", "---\nkind: workspace\n---\n\nShort sentences.\n")

    assert prompt_bodies(None, tmp_path) == ["The base."]
    agent = workspace_agent("ste", tmp_path)
    assert prompt_bodies(agent, tmp_path) == ["The base.", "Short sentences."]
    # The chat agent is never named twice.
    assert prompt_bodies(chat_agent(tmp_path), tmp_path) == ["The base."]
