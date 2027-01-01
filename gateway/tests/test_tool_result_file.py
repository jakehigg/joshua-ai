"""A tool result too big for one reply, saved in the scratch space.

The upstream is a real ``MCPServer`` in the gateway process, held by the
``documents`` builtin entry, as in ``test_tool_result_cap.py``, so the save is
measured where the agent reads it: at the end of the proxy, after every hook.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import gateway_session
from joshua_gateway import tool_result_file
from joshua_gateway.files_mcp import server as files_server
from joshua_gateway.main import lifespan
from joshua_shared import config, layout, scratch
from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, TextContent

CONVERSATION = "conv-1"
WORKSPACE = "11111111-1111-4111-8111-111111111111"
PERSON = {"X-Joshua-Person": "alex", "X-Joshua-Role": "member"}
CHAT = {**PERSON, "X-Joshua-Conversation": CONVERSATION}
GUEST = {"X-Joshua-Person": "mia", "X-Joshua-Role": "guest", "X-Joshua-Conversation": "conv-2"}
SPACE = {**CHAT, "X-Joshua-Workspace": WORKSPACE}

DOCUMENTS = "documents:\n  kind: builtin\n  allow: all\n"

# Small enough to read in a test, and a workspace cut well under it.
SAVE_OVER = 500


def _scratch(save_over: int = SAVE_OVER, *, cut: int = 200, space_mb: int = 500) -> str:
    return (
        f"scratch:\n  save_result_over_chars: {save_over}\n  max_space_mb: {space_mb}\n"
        f"workspaces:\n  tool_result_max_chars: {cut}\n"
    )


def _upstream() -> MCPServer:
    app = MCPServer("documents")

    @app.tool()
    def long_text(size: int) -> str:
        """One block, the size of a file of a repository."""
        return "\n".join(f"line {number} of the lock file" for number in range(size))

    @app.tool()
    def three_parts() -> CallToolResult:
        """Three blocks, as a server that answers part by part."""
        return CallToolResult(
            content=[
                TextContent(text="a" * 300),
                TextContent(text="b" * 300),
                TextContent(text="needle here"),
            ]
        )

    return app


@pytest.fixture
def data_root(tmp_path, monkeypatch) -> Path:
    """A tmp ``/data``, so a saved result never touches the volume."""
    root = tmp_path / "data"
    root.mkdir(parents=True)
    monkeypatch.setenv(layout.DATA_DIR_ENV, str(root))
    return root


@pytest.fixture
def app(gateway, data_root, monkeypatch):
    monkeypatch.setattr(files_server, "build_builtin_server", lambda name, options: _upstream())

    def _make(save_over: int = SAVE_OVER, *, space_mb: int = 500):
        return gateway(DOCUMENTS, extra=_scratch(save_over, space_mb=space_mb))

    return _make


async def _call(app, headers: dict[str, str], tool: str, args: dict | None = None):
    async with lifespan(app):
        async with gateway_session(app, "/documents", "core", headers) as session:
            return await session.call_tool(tool, args or {})


def _texts(result) -> list[str]:
    return [block.text for block in result.content if isinstance(block, TextContent)]


def _saved(key: str = CONVERSATION) -> list[str]:
    return [entry.path for entry in scratch.space(key).entries()]


# ── the save, where the agent reads it ───────────────────────────────────────


async def test_a_big_result_is_saved_and_the_note_names_the_file(app, data_root):
    result = await _call(app(), CHAT, "long_text", {"size": 200})

    note = _texts(result)[0]
    assert "tool-results/documents-long_text-1.txt" in note
    assert "`scratch_read`" in note and "`scratch_search`" in note
    assert "Do not ask for a shell" in note
    assert _saved() == ["tool-results/documents-long_text-1.txt"]


async def test_the_saved_file_holds_the_whole_result(app):
    await _call(app(), CHAT, "long_text", {"size": 200})

    space = scratch.space(CONVERSATION)
    path = "tool-results/documents-long_text-1.txt"
    assert "line 0 of the lock file" in space.read(path, offset=0, limit=2)
    assert "200: line 199 of the lock file" in space.search(path, "line 199", context=0)


async def test_the_whole_result_is_still_in_the_reply(app):
    result = await _call(app(), CHAT, "long_text", {"size": 200})

    texts = _texts(result)
    assert len(texts) == 2
    assert texts[1].startswith("line 0 of the lock file")
    assert texts[1].rstrip().endswith("line 199 of the lock file")


async def test_a_result_within_the_size_is_not_saved(app):
    result = await _call(app(), CHAT, "long_text", {"size": 5})

    assert len(_texts(result)) == 1
    assert _saved() == []


async def test_a_size_of_zero_saves_nothing(app):
    await _call(app(0), CHAT, "long_text", {"size": 200})

    assert _saved() == []


async def test_a_call_with_no_conversation_saves_nothing(app, data_root):
    result = await _call(app(), PERSON, "long_text", {"size": 200})

    assert len(_texts(result)) == 1
    assert not layout.scratch_root().exists()


async def test_each_conversation_keeps_its_own_results(app):
    await _call(app(), CHAT, "long_text", {"size": 200})
    await _call(app(), GUEST, "long_text", {"size": 200})

    assert _saved(CONVERSATION) == ["tool-results/documents-long_text-1.txt"]
    assert _saved("conv-2") == ["tool-results/documents-long_text-1.txt"]
    mine = scratch.space(CONVERSATION)
    with pytest.raises(scratch.ScratchError):
        mine.read("../conv-2/tool-results/documents-long_text-1.txt")


async def test_two_results_of_one_tool_are_two_files(app):
    await _call(app(), CHAT, "long_text", {"size": 200})
    await _call(app(), CHAT, "long_text", {"size": 200})

    assert _saved() == [
        "tool-results/documents-long_text-1.txt",
        "tool-results/documents-long_text-2.txt",
    ]


async def test_every_part_of_a_result_is_in_the_saved_file(app):
    await _call(app(), CHAT, "three_parts")

    path = "tool-results/documents-three_parts-1.txt"
    assert "needle here" in scratch.space(CONVERSATION).search(path, "needle", context=0)


async def test_a_workspace_result_is_saved_whole_before_the_cut(app):
    result = await _call(app(), SPACE, "long_text", {"size": 200})

    text = _texts(result)[0]
    assert "tool-results/documents-long_text-1.txt" in text
    assert "Cut here" in text
    space = scratch.space(CONVERSATION)
    assert "line 199" in space.search("tool-results/documents-long_text-1.txt", "line 199")


async def test_a_full_space_leaves_the_result_as_it_is(app, data_root):
    """The cap of the space is reached, so the note is not there and the turn goes on."""
    built = app(space_mb=1)
    space = scratch.space(CONVERSATION)
    space.dir.mkdir(parents=True)
    (space.dir / "full.txt").write_bytes(b"x" * (space.caps.space_bytes + 1))

    result = await _call(built, CHAT, "long_text", {"size": 200})

    assert len(_texts(result)) == 1
    assert _saved() == ["full.txt"]


# ── the functions ────────────────────────────────────────────────────────────


def test_the_limit_comes_from_the_config(config_path, monkeypatch) -> None:
    from conftest import joshua_yaml

    config_path.write_text(joshua_yaml(DOCUMENTS, extra="scratch:\n  save_result_over_chars: 99\n"))
    monkeypatch.setattr(config, "_cache", None)

    assert tool_result_file.save_limit() == 99


def test_the_default_limit_is_twenty_thousand_characters(config_path, monkeypatch) -> None:
    from conftest import joshua_yaml

    config_path.write_text(joshua_yaml(DOCUMENTS))
    monkeypatch.setattr(config, "_cache", None)

    assert tool_result_file.save_limit() == 20_000


def test_a_config_that_cannot_be_read_saves_nothing(monkeypatch) -> None:
    def boom() -> config.JoshuaConfig:
        raise RuntimeError("no config here")

    monkeypatch.setattr(config, "load", boom)

    assert tool_result_file.save_limit() == 0


def test_the_text_of_a_result_joins_its_blocks() -> None:
    result = CallToolResult(content=[TextContent(text="one"), TextContent(text="two")])

    assert tool_result_file.result_text(result) == "one\n\ntwo"
    assert tool_result_file.result_text(CallToolResult(content=[])) == ""
