"""The subagent session itself, with a fake SDK: its prompt, its caps, its text."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from engine_fakes import resolved
from joshua_core.engine import agent
from joshua_core.engine.types import TOKEN_CAP_ERROR

SERVERS = {"files": {"type": "http", "url": "http://gateway:8080/files"}}


class FakeOptions:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


class AssistantMessage:
    def __init__(self, content):
        self.content = content
        self.message_id = "m1"
        self.usage = {"input_tokens": 10, "output_tokens": 5}


class Block:
    def __init__(self, *, text=None, name=None):
        self.text = text
        self.name = name


class ResultMessage:
    def __init__(self, *, result, is_error=False, usage=None):
        self.result = result
        self.session_id = "sub-1"
        self.usage = usage or {"input_tokens": 100, "output_tokens": 20}
        self.is_error = is_error


class FakeClient:
    """A session that reads a page and then reports, as a subagent does."""

    messages: list[Any] = []

    def __init__(self, options):
        self.options = options
        self.queries: list[str] = []
        self.interrupted = False
        self.disconnected = False
        FakeClient.last = self

    async def connect(self):
        return None

    async def query(self, prompt):
        self.queries.append(prompt)

    async def receive_response(self):
        for msg in self.messages:
            if msg == "wait":
                await asyncio.sleep(5)
                continue
            yield msg

    async def interrupt(self):
        self.interrupted = True

    async def disconnect(self):
        self.disconnected = True


@pytest.fixture
def sdk(monkeypatch):
    monkeypatch.setattr(agent, "ClaudeAgentOptions", FakeOptions)
    monkeypatch.setattr(agent, "ClaudeSDKClient", FakeClient)
    FakeClient.messages = []


async def _run(**kwargs: Any):
    return await agent.run_subagent_session(
        system_prompt="You are a subagent.",
        brief="Which kettle lasts longer?",
        mcp_servers=SERVERS,
        inference=resolved("chat"),
        timeout_s=kwargs.pop("timeout_s", 5.0),
        max_turns=kwargs.pop("max_turns", 30),
        max_tokens=kwargs.pop("max_tokens", 400_000),
        **kwargs,
    )


async def test_the_brief_is_the_only_prompt_and_the_result_comes_back(sdk) -> None:
    FakeClient.messages = [
        AssistantMessage([Block(name="mcp__files__read_file")]),
        AssistantMessage([Block(text="The steel one.")]),
        ResultMessage(result="The steel one."),
    ]
    used: list[Any] = []

    run = await _run(usage_out=used)

    assert run.text == "The steel one."
    assert run.timed_out is False
    assert run.error is None
    assert FakeClient.last.queries == ["Which kettle lasts longer?"]
    assert FakeClient.last.disconnected
    assert used[0].total == 120


async def test_the_session_holds_the_caps_and_no_sdk_tool(sdk) -> None:
    FakeClient.messages = [ResultMessage(result="Done.")]

    await _run(max_turns=7)

    options = FakeClient.last.options
    assert options.tools == []
    assert options.max_turns == 7
    assert options.mcp_servers == SERVERS
    assert options.system_prompt == "You are a subagent."
    assert options.setting_sources == []
    assert "resume" not in options.__dict__


async def test_a_timeout_keeps_the_text_that_arrived(sdk) -> None:
    FakeClient.messages = [AssistantMessage([Block(text="Half an answer.")]), "wait"]

    run = await _run(timeout_s=0.05)

    assert run.timed_out is True
    assert run.text == "Half an answer."
    assert FakeClient.last.disconnected


async def test_the_token_cap_stops_the_session_and_keeps_its_text(sdk) -> None:
    FakeClient.messages = [
        AssistantMessage([Block(text="As far as I got.")]),
        "wait",
    ]

    run = await _run(max_tokens=10)

    assert run.error == TOKEN_CAP_ERROR
    assert run.text == "As far as I got."
    assert FakeClient.last.interrupted


async def test_a_failed_call_gives_a_label_and_never_the_error_text(sdk) -> None:
    FakeClient.messages = [ResultMessage(result="Overloaded: key abc", is_error=True)]

    run = await _run()

    assert run.error == "error"
    assert run.text == ""


async def test_a_session_that_breaks_does_not_raise(sdk, monkeypatch) -> None:
    class Breaking(FakeClient):
        async def connect(self):
            raise RuntimeError("no CLI here")

    monkeypatch.setattr(agent, "ClaudeSDKClient", Breaking)

    run = await _run()

    assert run.error == "failed"
    assert run.text == ""
