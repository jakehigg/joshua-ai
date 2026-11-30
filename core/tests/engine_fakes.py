"""Offline fakes for the engine unit tests.

They stand in for the store repo, the prompt composer, and the profile deriver
so the manager runs with no DB, no SDK, and no network.
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Any

from joshua_core.store.models import Channel, Conversation, Person
from joshua_shared import config as config_module
from joshua_shared.inference import ENV_KEYS, ResolvedInference

BASE_CONFIG = """
name: Test House
timezone: America/New_York
people:
  - id: alex
    name: Alex
    role: member
  - id: mia
    name: Mia
    role: member
"""


def make_settings(*, pool_max: int = 20, idle_seconds: int = 1800, mcp: str = "") -> Any:
    text = (
        BASE_CONFIG + f"\ncore:\n  pool_max: {pool_max}\n  session_idle_seconds: {idle_seconds}\n"
    )
    if mcp:
        text += mcp
    return config_module.parse(text, env={}, source="<test>")


def resolved(
    job: str = "chat",
    *,
    model: str = "test-model",
    endpoint: str = "anthropic",
    env: dict[str, str] | None = None,
) -> ResolvedInference:
    """A resolved job for a test that does not read the config."""
    full = dict.fromkeys(ENV_KEYS, "")
    full.update(env or {})
    return ResolvedInference(job=job, model=model, env=full, endpoint=endpoint)


class FakeRepo:
    """Records transcript writes and serves the two people the manager reads."""

    def __init__(self) -> None:
        self.transcripts: list[dict[str, Any]] = []
        self.sdk_sessions: dict[str, str] = {}
        self.sdk_endpoints: dict[str, str | None] = {}
        self.touched: list[str] = []
        self.usage_events: list[Any] = []
        self.handoffs: dict[str, str] = {}
        self._people = {
            "alex": Person(id="alex", display_name="Alex", role="member"),
            "mia": Person(id="mia", display_name="Mia", role="member"),
        }

    async def get_person(self, person_id: str) -> Person | None:
        return self._people.get(person_id)

    async def add_transcript(
        self,
        conversation_id: str,
        direction: str,
        content: str,
        status: str = "ok",
        meta: dict[str, Any] | None = None,
    ) -> int:
        self.transcripts.append(
            {
                "conversation_id": conversation_id,
                "direction": direction,
                "content": content,
                "status": status,
                "meta": meta or {},
            }
        )
        return len(self.transcripts)

    async def add_usage_event(self, event: Any) -> None:
        self.usage_events.append(event)

    async def clear_sdk_session(self, conversation_id: str) -> None:
        self.sdk_sessions.pop(conversation_id, None)

    async def set_handoff(self, conversation_id: str, text: str) -> None:
        self.handoffs[conversation_id] = text

    async def conversation_handoff(self, conversation_id: str) -> str | None:
        return self.handoffs.get(conversation_id)

    async def set_sdk_session(
        self,
        conversation_id: str,
        session_id: str,
        last_channel_id: str | None = None,
        inference_endpoint: str | None = None,
    ) -> None:
        self.sdk_sessions[conversation_id] = session_id
        self.sdk_endpoints[conversation_id] = inference_endpoint

    async def touch_conversation(
        self, conversation_id: str, last_channel_id: str | None = None
    ) -> None:
        self.touched.append(conversation_id)


class FakeComposer:
    """Records the ``new_day`` flag and the agent bodies of each call, so a
    test can read them."""

    def __init__(self) -> None:
        self.new_days: list[bool] = []
        self.agents: list[list[str]] = []

    def compose(
        self,
        profile: Any,
        person: Any,
        channel: Channel,
        memory: Any = None,
        servers: Any = (),
        new_day: bool = False,
        pr_approval: bool = True,
        agents: Any = (),
    ) -> str:
        self.new_days.append(new_day)
        self.agents.append(list(agents))
        return "you are joshua"


def fake_derive_profile(person: Any, channel: Channel) -> Any:
    return SimpleNamespace(name="default", model=None, max_turns=0)


def make_channel(channel_id: str = "telegram:1", session_mode: str = "per_person") -> Channel:
    return Channel(id=channel_id, channel_type="telegram", session_mode=session_mode)


def make_conversation(
    conversation_id: str = "c1",
    person_id: str | None = "alex",
    sdk_session_id: str | None = None,
    channel_id: str = "telegram:1",
    inference_endpoint: str | None = None,
    session_started_on: date | None = None,
) -> Conversation:
    return Conversation(
        id=conversation_id,
        channel_id=channel_id,
        person_id=person_id,
        sdk_session_id=sdk_session_id,
        inference_endpoint=inference_endpoint,
        session_started_on=session_started_on,
    )


# --- fake Claude Agent SDK -------------------------------------------------
# Enough of the SDK surface to drive the manager's SDK backend offline.


class FakeSDKOptions:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


class _StreamEvent:
    def __init__(self, text: str):
        self.event = {"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}}


class ResultMessage:
    def __init__(self):
        self.result = "Hello world"
        self.session_id = "sess-9"
        self.usage = {"input_tokens": 1, "output_tokens": 2}
        self.total_cost_usd = 0.01
        self.is_error = False


class FakeSDKClient:
    def __init__(self, options):
        self.options = options

    async def connect(self):
        return None

    async def get_mcp_status(self):
        return {"mcpServers": [{"name": "files", "status": "connected"}]}

    async def query(self, prompt):
        return None

    async def receive_response(self):
        yield _StreamEvent("Hello ")
        yield ResultMessage()

    async def interrupt(self):
        return None

    async def disconnect(self):
        return None


def install_fake_sdk(monkeypatch) -> None:
    from joshua_core.engine import agent

    monkeypatch.setattr(agent, "ClaudeAgentOptions", FakeSDKOptions)
    monkeypatch.setattr(agent, "ClaudeSDKClient", FakeSDKClient)
