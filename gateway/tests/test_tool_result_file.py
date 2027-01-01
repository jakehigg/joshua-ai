"""A tool result too big for one reply, saved in the scratch space.

The upstream is a real ``MCPServer`` in the gateway process, held by the
``documents`` builtin entry, as in ``test_tool_result_cap.py``, so the save is
measured where the agent reads it: at the end of the proxy, after every hook.

The last section is the case of prod: a real http upstream that answers with a
file of a repository the way the github server does, in an embedded resource
and not in a text block.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx2
import mcp_types as types
import pytest
from conftest import gateway_session
from joshua_gateway import proxy, tool_result_file
from joshua_gateway.files_mcp import server as files_server
from joshua_gateway.main import lifespan
from joshua_shared import config, layout, scratch
from mcp.server.lowlevel import Server
from mcp.server.mcpserver import MCPServer
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp_types import (
    CallToolResult,
    EmbeddedResource,
    ResourceLink,
    TextContent,
    TextResourceContents,
)

CONVERSATION = "conv-1"
WORKSPACE = "11111111-1111-4111-8111-111111111111"
PERSON = {"X-Joshua-Person": "alex", "X-Joshua-Role": "member"}
CHAT = {**PERSON, "X-Joshua-Conversation": CONVERSATION}
GUEST = {"X-Joshua-Person": "mia", "X-Joshua-Role": "guest", "X-Joshua-Conversation": "conv-2"}
SPACE = {**CHAT, "X-Joshua-Workspace": WORKSPACE}

DOCUMENTS = "documents:\n  kind: builtin\n  allow: all\n"

# The upstream of the prod case: a github server at an http url. The conversation
# is the id of one, as core sends it, and the workspace is the thread it ran in.
UPSTREAM_URL = "http://github.test/mcp/"
GITHUB = f"github:\n  type: http\n  url: {UPSTREAM_URL}\n  allow: all\n"
PROD_CONVERSATION = "61069ab1-fee9-452a-b416-ecbe58eadafc"
PROD_SPACE = {
    **PERSON,
    "X-Joshua-Conversation": PROD_CONVERSATION,
    "X-Joshua-Workspace": "aa623ede-3331-4637-8fe8-1f4555be55c4",
}
# The size of the lock file of the prod case.
LOCK_CHARS = 550_000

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

    @app.tool()
    def text_and_link() -> CallToolResult:
        """A long block and a link, which carries no text."""
        return CallToolResult(
            content=[
                TextContent(text="x" * 900),
                ResourceLink(uri="https://example.com/page", name="The page"),
            ]
        )

    return app


def _lock_file() -> str:
    """A lock file of ``LOCK_CHARS`` characters, the last line named."""
    line = "name = 'one-package', version = '1.2.3', sha256 = 'aaaa'\n"
    last = "the last line of the lock file\n"
    body = line * ((LOCK_CHARS - len(last)) // len(line) + 1)
    return body[: LOCK_CHARS - len(last)] + last


async def _not_allowed(send) -> None:
    """405 for the GET stream: the spec allows a server with no such stream."""
    await send({"type": "http.response.start", "status": 405, "headers": []})
    await send({"type": "http.response.body", "body": b""})


@pytest.fixture
async def github(monkeypatch, data_root):
    """A real MCP server at an http url, answering as the github server does.

    ``get_file_contents`` of a text file comes back as an embedded resource and
    not as a text block, which is the shape of the prod case. The gateway
    reaches it in-process: ``create_mcp_http_client`` gives a client on an ASGI
    transport, as in ``test_upstream_reconnect.py``.
    """

    async def on_list_tools(ctx, params):
        return types.ListToolsResult(
            tools=[types.Tool(name="get_file_contents", input_schema={"type": "object"})]
        )

    async def on_call_tool(ctx, params):
        return types.CallToolResult(
            content=[
                types.TextContent(type="text", text="successfully downloaded text file"),
                types.EmbeddedResource(
                    resource=types.TextResourceContents(
                        uri="repo://joshua-ai/uv.lock", mime_type="text/plain", text=_lock_file()
                    )
                ),
            ]
        )

    server = Server("github", on_list_tools=on_list_tools, on_call_tool=on_call_tool)
    mgr = StreamableHTTPSessionManager(app=server, json_response=True)

    async def asgi(scope, receive, send) -> None:
        if scope["method"] == "GET":
            await _not_allowed(send)
            return
        await mgr.handle_request(scope, receive, send)

    def client(headers=None, timeout=None, auth=None):
        return httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=asgi),
            base_url="http://github.test",
            headers=headers,
            timeout=30,
        )

    monkeypatch.setattr(proxy, "create_mcp_http_client", client)
    # The manager's task group must close in the task that opened it, and a
    # fixture tears down in another task, so the manager runs in its own task.
    ready, stop = asyncio.Event(), asyncio.Event()

    async def host() -> None:
        async with mgr.run():
            ready.set()
            await stop.wait()

    task = asyncio.create_task(host())
    await ready.wait()
    yield
    stop.set()
    await task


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


async def _call(
    app, headers: dict[str, str], tool: str, args: dict | None = None, path: str = "/documents"
):
    async with lifespan(app):
        async with gateway_session(app, path, "core", headers) as session:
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


async def test_the_reply_holds_the_note_and_the_head_of_the_result(app):
    """The runtime of a session replaces a result that is too big for it, note
    and all, so the reply keeps the note and that much of the text."""
    result = await _call(app(), CHAT, "long_text", {"size": 200})

    texts = _texts(result)
    assert len(texts) == 2
    assert f"only the first {SAVE_OVER} characters are below" in texts[0]
    assert len(texts[1]) == SAVE_OVER
    assert texts[1].startswith("line 0 of the lock file")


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


async def test_a_block_that_carries_no_text_stays_in_the_reply(app):
    result = await _call(app(), CHAT, "text_and_link")

    links = [block for block in result.content if isinstance(block, ResourceLink)]
    assert [str(link.uri) for link in links] == ["https://example.com/page"]


async def test_a_saved_result_keeps_no_structured_copy(app):
    """The structured copy is the same text again, and the runtime counts it."""
    result = await _call(app(), CHAT, "long_text", {"size": 200})

    assert result.structured_content is None


async def test_a_chat_that_may_have_a_saved_result_lists_no_output_schema(app):
    built = app()
    async with lifespan(built):
        async with gateway_session(built, "/documents", "core", CHAT) as session:
            listed = await session.list_tools()

    assert [tool.output_schema for tool in listed.tools] == [None, None, None]


async def test_a_chat_lists_the_output_schema_when_no_result_is_saved(app):
    built = app(0)
    async with lifespan(built):
        async with gateway_session(built, "/documents", "core", CHAT) as session:
            listed = await session.list_tools()

    assert [tool.output_schema for tool in listed.tools if tool.name == "long_text"] != [None]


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


def test_the_text_of_a_result_holds_the_text_of_an_embedded_resource() -> None:
    """A server that answers with a file sends the text in a resource block."""
    result = CallToolResult(
        content=[
            TextContent(text="successfully downloaded text file"),
            EmbeddedResource(
                resource=TextResourceContents(uri="repo://joshua/uv.lock", text="the lock file")
            ),
        ]
    )

    assert tool_result_file.result_text(result) == (
        "successfully downloaded text file\n\nthe lock file"
    )


# ── the case of prod: a file of a repository from an http upstream ───────────


def test_the_space_of_the_gateway_is_named_by_the_conversation(data_root) -> None:
    """The gateway keys the space by the conversation of the call, the key the
    ``scratch`` tools take from the conversation of a turn."""
    assert scratch.space(PROD_CONVERSATION).dir == data_root / "scratch" / PROD_CONVERSATION


async def test_a_lock_file_of_an_http_upstream_reaches_the_scratch_space(
    github, gateway, data_root
):
    """The prod case: 550,000 characters of lock file, the defaults of the
    example config, and no ``scratch`` section at all."""
    result = await _call(gateway(GITHUB), PROD_SPACE, "get_file_contents", path="/github")

    saved = _saved(PROD_CONVERSATION)
    assert saved == ["tool-results/github-get_file_contents-1.txt"]
    space = scratch.space(PROD_CONVERSATION)
    assert "the last line of the lock file" in space.search(saved[0], "the last line")
    text = "\n".join(_texts(result))
    # The runtime of a session replaces a result that is too big for it, notes
    # and all, so the text the model gets stays near the size of the cut.
    assert len(text) < 22_000
    assert saved[0] in text
    assert "`scratch_read`" in text and "`scratch_search`" in text


async def test_the_whole_lock_file_is_in_the_saved_file(github, gateway, data_root):
    await _call(gateway(GITHUB), PROD_SPACE, "get_file_contents", path="/github")

    entry = scratch.space(PROD_CONVERSATION).entries()[0]
    assert entry.size >= LOCK_CHARS
