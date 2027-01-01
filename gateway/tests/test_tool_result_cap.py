"""The size of one tool result for a workspace turn.

The upstream is a real ``MCPServer`` in the gateway process, held by the
``documents`` builtin entry, as in ``test_workspace_stamp.py``. It answers with
results the size of a file of a repository, so the cut is measured where the
agent would read it: at the end of the proxy, after every hook.
"""

from __future__ import annotations

from typing import Any

import pytest
from conftest import gateway_session
from joshua_gateway import tool_result_cap
from joshua_gateway.files_mcp import server as files_server
from joshua_gateway.main import lifespan
from joshua_gateway.proxy import cap_result
from joshua_shared import config
from mcp.server.mcpserver import MCPServer
from mcp_types import (
    CallToolResult,
    EmbeddedResource,
    ResourceLink,
    TextContent,
    TextResourceContents,
)

WORKSPACE = "11111111-1111-4111-8111-111111111111"
STAMPED = {
    "X-Joshua-Person": "alex",
    "X-Joshua-Role": "member",
    "X-Joshua-Workspace": WORKSPACE,
}
PLAIN = {"X-Joshua-Person": "alex", "X-Joshua-Role": "member"}

DOCUMENTS = "documents:\n  kind: builtin\n  allow: all\n"

# Small enough to read in a test, and the same number the config carries.
LIMIT = 400


def _workspaces(limit: int = LIMIT) -> str:
    return f"workspaces:\n  tool_result_max_chars: {limit}\n"


def _upstream() -> MCPServer:
    app = MCPServer("documents")

    @app.tool()
    def long_text(size: int) -> str:
        """One block, the size of a file of a repository."""
        return "x" * size

    @app.tool()
    def three_parts() -> CallToolResult:
        """Three blocks, as a server that answers part by part."""
        return CallToolResult(
            content=[
                TextContent(text="a" * 300),
                TextContent(text="b" * 300),
                TextContent(text="c" * 300),
            ]
        )

    @app.tool()
    def file_resource(size: int) -> CallToolResult:
        """A file, in the shape a server that answers with one sends it."""
        return CallToolResult(
            content=[
                TextContent(text="successfully downloaded text file"),
                EmbeddedResource(
                    resource=TextResourceContents(uri="repo://joshua/uv.lock", text="x" * size)
                ),
            ]
        )

    @app.tool()
    def text_and_link() -> CallToolResult:
        """A long block and a link, which is not text."""
        return CallToolResult(
            content=[
                TextContent(text="x" * 900),
                ResourceLink(uri="https://example.com/page", name="The page"),
            ]
        )

    return app


@pytest.fixture
def app(gateway, monkeypatch):
    monkeypatch.setattr(files_server, "build_builtin_server", lambda name, options: _upstream())

    def _make(limit: int | None = LIMIT):
        return gateway(DOCUMENTS, extra="" if limit is None else _workspaces(limit))

    return _make


async def _call(app, headers: dict[str, str], tool: str, args: dict | None = None):
    async with lifespan(app):
        async with gateway_session(app, "/documents", "core", headers) as session:
            return await session.call_tool(tool, args or {})


async def _schemas(app, headers: dict[str, str]) -> dict[str, Any]:
    async with lifespan(app):
        async with gateway_session(app, "/documents", "core", headers) as session:
            listed = await session.list_tools()
            return {tool.name: tool.output_schema for tool in listed.tools}


def _texts(result) -> list[str]:
    return [block.text for block in result.content if isinstance(block, TextContent)]


# ── the cut, where the agent reads it ────────────────────────────────────────


async def test_a_long_result_in_a_workspace_is_cut_to_the_configured_size(app):
    result = await _call(app(), STAMPED, "long_text", {"size": 5000})

    text = _texts(result)[0]
    assert text.startswith("x" * LIMIT)
    assert "Cut here: the result was 5000 characters and a workspace turn takes 400" in text
    # The note says what a session with no file tool can do instead.
    assert "subagent" in text
    # The structured copy is the same text again, so a cut result has none.
    assert result.structured_content is None


async def test_a_result_within_the_size_is_whole(app):
    result = await _call(app(), STAMPED, "long_text", {"size": 100})

    assert _texts(result) == ["x" * 100]


async def test_a_call_of_another_chat_is_never_cut(app):
    result = await _call(app(), PLAIN, "long_text", {"size": 5000})

    assert _texts(result) == ["x" * 5000]


async def test_a_size_of_zero_turns_the_cut_off(app):
    result = await _call(app(0), STAMPED, "long_text", {"size": 5000})

    assert _texts(result) == ["x" * 5000]


async def test_the_default_size_is_the_one_of_the_config(app):
    """No ``workspaces`` section: the default of the key, 20000 characters."""
    result = await _call(app(None), STAMPED, "long_text", {"size": 25_000})

    text = _texts(result)[0]
    assert len(text.rstrip()) > 20_000
    assert "a workspace turn takes 20000" in text


async def test_the_parts_after_the_cut_are_one_note(app):
    result = await _call(app(), STAMPED, "three_parts")

    first, second, note = _texts(result)
    assert first == "a" * 300
    assert second.startswith("b" * 100)
    assert "Cut here" in second
    assert "1 more part(s) of this result are not here" in note


async def test_a_workspace_session_lists_no_output_schema(app):
    """A cut result has no structured copy, so a client must not expect one."""
    assert await _schemas(app(), STAMPED) == {
        "long_text": None,
        "three_parts": None,
        "file_resource": None,
        "text_and_link": None,
    }


async def test_another_chat_lists_the_output_schema_of_the_upstream(app):
    assert (await _schemas(app(), PLAIN))["long_text"] is not None


async def test_the_output_schema_stays_when_the_cut_is_off(app):
    assert (await _schemas(app(0), STAMPED))["long_text"] is not None


async def test_the_text_of_a_file_in_a_resource_is_cut_as_well(app):
    """A server that answers with a file sends the text in a resource block."""
    result = await _call(app(), STAMPED, "file_resource", {"size": 5000})

    text = _texts(result)[1]
    assert text.startswith("x" * 100)
    assert "Cut here: the result was 5000 characters" in text
    assert [block for block in result.content if isinstance(block, EmbeddedResource)] == []


async def test_a_block_that_is_not_text_stays(app):
    result = await _call(app(), STAMPED, "text_and_link")

    links = [block for block in result.content if isinstance(block, ResourceLink)]
    assert [str(link.uri) for link in links] == ["https://example.com/page"]
    assert "Cut here" in _texts(result)[0]


# ── the functions ────────────────────────────────────────────────────────────


def test_the_text_of_a_block_is_its_own_or_the_one_of_its_resource() -> None:
    resource = EmbeddedResource(
        resource=TextResourceContents(uri="repo://joshua/uv.lock", text="the lock file")
    )

    assert tool_result_cap.block_text(TextContent(text="one")) == "one"
    assert tool_result_cap.block_text(resource) == "the lock file"
    assert tool_result_cap.block_text(ResourceLink(uri="https://example.com", name="The page")) is (
        None
    )


def test_a_text_within_the_limit_is_not_cut() -> None:
    assert tool_result_cap.cut("hello", 5) is None
    assert tool_result_cap.cut("hello", 6) is None


def test_a_limit_of_zero_cuts_nothing() -> None:
    assert tool_result_cap.cut("hello", 0) is None
    assert tool_result_cap.cut("hello", -1) is None


def test_a_cut_text_names_the_size_and_the_limit() -> None:
    cut = tool_result_cap.cut("hello", 2)

    assert cut.startswith("he\n[Cut here:")
    assert "the result was 5 characters and a workspace turn takes 2" in cut


def test_the_dropped_note_counts_the_parts() -> None:
    note = tool_result_cap.dropped_note(3, 400)

    assert "3 more part(s)" in note
    assert "400 characters" in note


def test_the_limit_comes_from_the_config(config_path, monkeypatch) -> None:
    from conftest import joshua_yaml

    config_path.write_text(joshua_yaml(DOCUMENTS, extra=_workspaces(1234)))
    monkeypatch.setattr(config, "_cache", None)

    assert tool_result_cap.workspace_limit() == 1234


def test_the_default_limit_is_twenty_thousand_characters(config_path, monkeypatch) -> None:
    from conftest import joshua_yaml

    config_path.write_text(joshua_yaml(DOCUMENTS))
    monkeypatch.setattr(config, "_cache", None)

    assert tool_result_cap.workspace_limit() == 20_000


def test_a_config_that_cannot_be_read_cuts_nothing(monkeypatch) -> None:
    def broken() -> None:
        raise RuntimeError("no config")

    monkeypatch.setattr(config, "load", broken)

    assert tool_result_cap.workspace_limit() == 0


def test_a_result_within_the_limit_is_the_same_object() -> None:
    res = CallToolResult(content=[TextContent(text="hello")])

    assert cap_result(res, 400) is res
    assert cap_result(res, 0) is res
