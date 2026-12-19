"""Event and event-skill routing tests.

The whole path runs offline: a fake repo, a counting manager (so a test can prove
no model call happened), a fake resolver, and a deliverer that points at a fake
channels app over an ``httpx.ASGITransport``. No DB, no SDK, no network.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import joshua_core.events
import pytest
from fastapi import FastAPI, HTTPException, Request
from joshua_core.delivery import Deliverer
from joshua_core.engine.types import TurnResult
from joshua_core.events import (
    INJECT_FALLBACK,
    SKILL_FRAMING,
    ChannelsResolver,
    EventService,
    ResolvedChannel,
    SkillRegistry,
    append_event_payload,
    build_channels_resolver,
)
from joshua_core.store.models import Channel, Conversation, WorkspaceJob
from joshua_shared.config import VoiceChannel
from joshua_shared.contracts import Attachment, Chat, EventOptions, TurnEvent
from joshua_shared.http import FleetClient


class EventsFakeRepo:
    """In-memory channels, conversations, transcript writes, and workspace jobs."""

    def __init__(self) -> None:
        self.channels: dict[str, Channel] = {}
        # The long jobs of a workspace, behind the running charm of its chat.
        self.jobs: list[WorkspaceJob] = []
        self.conversations: dict[tuple[str, str | None], Conversation] = {}
        self.transcripts: list[dict[str, Any]] = []
        self._next = 0

    async def get_channel(self, channel_id: str) -> Channel | None:
        return self.channels.get(channel_id)

    async def upsert_channel(
        self,
        channel_id: str,
        channel_type: str,
        display_name: str | None = None,
        default_person_id: str | None = None,
        config: dict[str, Any] | None = None,
        session_mode: str = "per_person",
    ) -> None:
        self.channels[channel_id] = Channel(
            id=channel_id,
            channel_type=channel_type,
            display_name=display_name,
            default_person_id=default_person_id,
            session_mode=session_mode,
        )

    async def resolve_channel(self, ref: str) -> Channel | None:
        return self.channels.get(ref)

    async def get_or_create_conversation(
        self, channel_id: str, person_id: str | None
    ) -> Conversation:
        key = (channel_id, person_id)
        conv = self.conversations.get(key)
        if conv is None:
            self._next += 1
            conv = Conversation(id=f"conv-{self._next}", channel_id=channel_id, person_id=person_id)
            self.conversations[key] = conv
        return conv

    async def workspace_conversation(self, workspace: Any) -> Conversation:
        return await self.get_or_create_conversation(
            workspace.channel_id, None if workspace.shared else workspace.owner
        )

    async def get_workspace(self, workspace_id: str) -> Any:
        # A repo with no workspace of its own; ``workspace_repo`` gives one.
        return None

    async def start_workspace_job(
        self, workspace_id: str, kind: str, *, ref: str = "", label: str = ""
    ) -> WorkspaceJob:
        if ref:
            for job in self.jobs:
                if job.running and job.ref == ref:
                    return job
        job = WorkspaceJob(
            id=f"j-{len(self.jobs) + 1}",
            workspace_id=workspace_id,
            kind=kind,
            ref=ref,
            label=label,
            started_at=datetime(2026, 1, 1, 10, 0, tzinfo=UTC),
        )
        self.jobs.append(job)
        return job

    async def end_workspace_jobs(
        self,
        workspace_id: str,
        *,
        kind: str = "",
        ref: str = "",
        outcome: str = "done",
        detail: str = "",
    ) -> list[WorkspaceJob]:
        ended = []
        for place, job in enumerate(self.jobs):
            if not job.running:
                continue
            if ref:
                if job.ref != ref:
                    continue
            elif kind and job.kind != kind:
                continue
            self.jobs[place] = replace(
                job,
                ended_at=datetime(2026, 1, 1, 11, 0, tzinfo=UTC),
                outcome=outcome,
                detail=detail,
            )
            ended.append(self.jobs[place])
        return ended

    async def running_workspace_jobs(self, workspace_id: str) -> list[WorkspaceJob]:
        return [job for job in self.jobs if job.workspace_id == workspace_id and job.running]

    async def add_transcript(
        self,
        conversation_id: str,
        direction: str,
        content: str,
        status: str = "ok",
        meta: dict[str, Any] | None = None,
    ) -> None:
        self.transcripts.append(
            {
                "conversation_id": conversation_id,
                "direction": direction,
                "content": content,
                "status": status,
                "meta": meta or {},
            }
        )


class CountingManager:
    """Counts ``run_turn`` calls and returns a canned reply."""

    def __init__(self, reply: str = "(reply)") -> None:
        self.calls: list[SimpleNamespace] = []
        self._reply = reply

    async def run_turn(
        self, channel: Channel, conversation: Conversation, text: str, **kwargs: Any
    ) -> TurnResult:
        self.calls.append(
            SimpleNamespace(channel=channel, conversation=conversation, text=text, **kwargs)
        )
        return TurnResult(
            text=self._reply, session_id="s-1", is_error=False, usage={}, cost_usd=0.0
        )


def make_deliverer(received: list[dict[str, Any]]) -> Deliverer:
    app = FastAPI()

    @app.post("/v1/deliver")
    async def deliver(request: Request) -> dict[str, bool]:
        received.append(await request.json())
        return {"ok": True}

    client = FleetClient("http://channels", "core-tok", transport=httpx.ASGITransport(app=app))
    return Deliverer(client)


def static_resolver(mapping: dict[str, ResolvedChannel]):
    async def resolve(ref: str) -> ResolvedChannel | None:
        return mapping.get(ref)

    return resolve


def write_skill(prompts_dir: Path, event_type: str, body: str) -> None:
    skills = prompts_dir / "skills"
    skills.mkdir(parents=True, exist_ok=True)
    (skills / f"{event_type}.md").write_text(body)


def build_service(
    tmp_path: Path,
    *,
    repo: EventsFakeRepo | None = None,
    manager: CountingManager | None = None,
    received: list[dict[str, Any]] | None = None,
    resolver: Any = None,
    voice: Any = None,
) -> tuple[EventService, EventsFakeRepo, CountingManager, list[dict[str, Any]]]:
    repo = repo or EventsFakeRepo()
    manager = manager or CountingManager()
    received = received if received is not None else []
    resolver = resolver or static_resolver({})
    service = EventService(
        repo=repo,
        registry=SkillRegistry(tmp_path),
        resolver=resolver,
        manager=manager,
        deliverer=make_deliverer(received),
        prompts_dir=tmp_path,
        voice=voice,
    )
    return service, repo, manager, received


def named_event(event_type: str = "motion", **overrides: Any) -> TurnEvent:
    data: dict[str, Any] = {
        "channel": "",
        "chat": Chat(kind="dm", id="event"),
        "kind": "event",
        "event_type": event_type,
        "payload": {"room": "kitchen"},
    }
    data.update(overrides)
    return TurnEvent(**data)


# --- named events ----------------------------------------------------------


async def test_unknown_event_type_is_ignored(tmp_path) -> None:
    service, _repo, manager, received = build_service(tmp_path)
    resp = await service.handle(named_event("nope"))
    await service.drain()

    assert resp.status_code == 200
    assert resp.body == b'{"ignored":true}'
    assert manager.calls == []
    assert received == []


async def test_named_event_runs_skill_and_delivers_to_destination(tmp_path) -> None:
    write_skill(tmp_path, "motion", "---\ndestination: everyone\n---\nReport the motion.")
    resolver = static_resolver(
        {"everyone": ResolvedChannel(channel_id="telegram:-100", chat_kind="group")}
    )
    service, repo, manager, received = build_service(tmp_path, resolver=resolver)

    resp = await service.handle(named_event("motion"))
    assert resp.status_code == 202
    await service.drain()

    assert len(manager.calls) == 1
    call = manager.calls[0]
    assert call.framing == SKILL_FRAMING
    assert call.direction == "inject"
    assert "Report the motion." in call.text
    assert '"room": "kitchen"' in call.text  # payload appended as a JSON block
    # The destination channel is created on first use, group -> shared session.
    assert repo.channels["telegram:-100"].session_mode == "shared"
    assert received == [{"channel": "everyone", "text": "(reply)", "attachments": []}]


async def test_skill_frontmatter_overrides_framing(tmp_path) -> None:
    write_skill(
        tmp_path, "digest", "---\ndestination: everyone\nframing: Custom framing.\n---\nBody."
    )
    resolver = static_resolver(
        {"everyone": ResolvedChannel(channel_id="telegram:1", chat_kind="dm")}
    )
    service, _repo, manager, _received = build_service(tmp_path, resolver=resolver)

    await service.handle(named_event("digest"))
    await service.drain()

    assert manager.calls[0].framing == "Custom framing."


async def test_named_event_unresolved_destination_is_ignored(tmp_path) -> None:
    write_skill(tmp_path, "motion", "---\ndestination: nowhere\n---\nBody.")
    service, _repo, manager, received = build_service(tmp_path)  # empty resolver

    resp = await service.handle(named_event("motion"))
    await service.drain()

    assert resp.status_code == 200
    assert b"unresolved_destination" in resp.body
    assert manager.calls == []
    assert received == []


async def test_ignore_reply_is_not_delivered(tmp_path) -> None:
    write_skill(tmp_path, "quiet", "---\ndestination: everyone\n---\nMaybe stay silent.")
    resolver = static_resolver(
        {"everyone": ResolvedChannel(channel_id="telegram:1", chat_kind="dm")}
    )
    manager = CountingManager(reply="[IGNORE]")
    service, _repo, _mgr, received = build_service(tmp_path, manager=manager, resolver=resolver)

    await service.handle(named_event("quiet"))
    await service.drain()

    assert received == []


# --- channel-addressed events ---------------------------------------------


def addressed_event(**overrides: Any) -> TurnEvent:
    data: dict[str, Any] = {
        "channel": "telegram:998877",
        "chat": Chat(kind="dm", id="998877"),
        "kind": "event",
        "text": "the garage door is open",
    }
    data.update(overrides)
    return TurnEvent(**data)


async def test_verbatim_delivers_input_with_no_model_call(tmp_path) -> None:
    repo = EventsFakeRepo()
    repo.channels["telegram:998877"] = Channel(
        id="telegram:998877", channel_type="telegram", session_mode="per_person"
    )
    service, repo, manager, received = build_service(tmp_path, repo=repo)

    resp = await service.handle(addressed_event(options=EventOptions(verbatim=True)))
    await service.drain()

    assert resp.status_code == 200
    assert manager.calls == []  # no model call
    inject_rows = [r for r in repo.transcripts if r["direction"] == "inject"]
    assert len(inject_rows) == 1
    assert inject_rows[0]["content"] == "the garage door is open"
    assert received == []  # channels already delivered; core only records


async def test_channel_addressed_without_verbatim_runs_inject_framing(tmp_path) -> None:
    repo = EventsFakeRepo()
    repo.channels["telegram:998877"] = Channel(
        id="telegram:998877", channel_type="telegram", session_mode="per_person"
    )
    service, repo, manager, received = build_service(tmp_path, repo=repo)

    attach = Attachment(path="attachments/2026/08/x.jpg", mime="image/jpeg")
    resp = await service.handle(addressed_event(attachments=[attach]))
    assert resp.status_code == 202
    await service.drain()

    assert len(manager.calls) == 1
    call = manager.calls[0]
    assert call.direction == "inject"
    assert "webhook event" in call.framing
    assert call.text == "the garage door is open"
    assert call.attachments[0].path == "attachments/2026/08/x.jpg"
    assert received == [{"channel": "telegram:998877", "text": "(reply)", "attachments": []}]


async def test_channel_addressed_unknown_channel_is_ignored(tmp_path) -> None:
    service, _repo, manager, received = build_service(tmp_path)  # no channels

    resp = await service.handle(addressed_event(channel="telegram:404"))
    await service.drain()

    assert resp.status_code == 200
    assert b"unknown_channel" in resp.body
    assert manager.calls == []
    assert received == []


# --- voice delivery reroute -------------------------------------------------


async def test_channel_addressed_voice_reply_reroutes_via_deliver_via(tmp_path) -> None:
    repo = EventsFakeRepo()
    repo.channels["voice:threads"] = Channel(
        id="voice:threads",
        channel_type="voice",
        session_mode="per_person",
        default_person_id="alex",
    )
    voice = VoiceChannel(deliver_via="imessage")
    service, _repo, manager, received = build_service(tmp_path, repo=repo, voice=voice)

    resp = await service.handle(addressed_event(channel="voice:threads"))
    assert resp.status_code == 202
    await service.drain()

    assert len(manager.calls) == 1
    assert received == [{"channel": "imessage:dm:alex", "text": "(reply)", "attachments": []}]


async def test_channel_addressed_voice_device_thread_is_dropped(tmp_path) -> None:
    repo = EventsFakeRepo()
    repo.channels["voice:kitchen"] = Channel(
        id="voice:kitchen", channel_type="voice", session_mode="per_person", default_person_id=None
    )
    voice = VoiceChannel(deliver_via="imessage")
    service, _repo, manager, received = build_service(tmp_path, repo=repo, voice=voice)

    resp = await service.handle(addressed_event(channel="voice:kitchen"))
    assert resp.status_code == 202
    await service.drain()

    assert len(manager.calls) == 1  # the turn still ran
    assert received == []  # nowhere to deliver it


async def test_channel_addressed_voice_reply_with_deliver_via_unset_is_dropped(tmp_path) -> None:
    repo = EventsFakeRepo()
    repo.channels["voice:threads"] = Channel(
        id="voice:threads",
        channel_type="voice",
        session_mode="per_person",
        default_person_id="alex",
    )
    service, _repo, _manager, received = build_service(tmp_path, repo=repo)  # no voice config

    resp = await service.handle(addressed_event(channel="voice:threads"))
    await service.drain()

    assert resp.status_code == 202
    assert received == []


# --- units -----------------------------------------------------------------


def test_append_event_payload() -> None:
    assert append_event_payload("prompt", None) == "prompt"
    assert append_event_payload("prompt", {}) == "prompt"
    out = append_event_payload("prompt", {"b": 1, "a": 2})
    assert out.startswith("prompt\n\n```json\n")
    assert '"a": 2' in out and '"b": 1' in out


def test_registry_rejects_bad_slug_and_missing_destination(tmp_path) -> None:
    registry = SkillRegistry(tmp_path)
    assert registry.get("../secret") is None  # path traversal blocked
    assert registry.get("Bad Name") is None
    assert registry.get("absent") is None  # no file

    write_skill(tmp_path, "nodest", "---\nframing: x\n---\nBody.")
    assert registry.get("nodest") is None  # no destination -> ignored


def test_registry_reads_frontmatter(tmp_path) -> None:
    write_skill(tmp_path, "ok", '---\ndestination: "everyone"\n---\nThe body.')
    skill = SkillRegistry(tmp_path).get("ok")
    assert skill is not None
    assert skill.destination == "everyone"
    assert skill.prompt == "The body."
    assert skill.framing is None


def test_registry_reads_body_without_frontmatter(tmp_path) -> None:
    # A file with no frontmatter has no destination, so it is ignored.
    write_skill(tmp_path, "plain", "Just a body, no frontmatter.")
    assert SkillRegistry(tmp_path).get("plain") is None


def test_inject_fallback_used_when_event_file_missing(tmp_path) -> None:
    # prompts_dir has no builtin/event.md, so the fallback framing is used.
    service, _repo, _mgr, _received = build_service(tmp_path)
    assert service._inject_framing() == INJECT_FALLBACK


def test_inject_fallback_says_that_joshuas_own_work_leaves_a_line() -> None:
    # Kept in sync with prompts/builtin/event.md: the end of a task Joshua
    # started, and a question of a worker that Joshua answers, are never silent.
    for words in (
        "a task or an assignment that you started ends",
        "asks a question and you answer it",
        "always post one short line",
        "says so plainly and first",
    ):
        assert words in INJECT_FALLBACK, words


def test_inject_framing_reads_event_file(tmp_path) -> None:
    builtin = tmp_path / "builtin"
    builtin.mkdir()
    (builtin / "event.md").write_text("Framed by the file.\n")
    service, _repo, _mgr, _received = build_service(tmp_path)
    assert service._inject_framing() == "Framed by the file."


async def test_event_turn_failure_is_swallowed(tmp_path) -> None:
    class BoomManager:
        async def run_turn(self, *args: Any, **kwargs: Any) -> TurnResult:
            raise RuntimeError("boom")

    repo = EventsFakeRepo()
    repo.channels["telegram:998877"] = Channel(
        id="telegram:998877", channel_type="telegram", session_mode="per_person"
    )
    received: list[dict[str, Any]] = []
    service = EventService(
        repo=repo,
        registry=SkillRegistry(tmp_path),
        resolver=static_resolver({}),
        manager=BoomManager(),
        deliverer=make_deliverer(received),
        prompts_dir=tmp_path,
    )

    resp = await service.handle(addressed_event())
    assert resp.status_code == 202
    await service.drain()  # must not raise
    assert received == []


def test_build_channels_resolver() -> None:
    with pytest.raises(RuntimeError):
        build_channels_resolver({})
    resolver = build_channels_resolver(
        {"CHANNELS_URL": "http://channels", "JOSHUA_TOKEN_CORE": "t"}
    )
    assert isinstance(resolver, ChannelsResolver)


async def test_channels_resolver_missing_channel_id_returns_none() -> None:
    app = FastAPI()

    @app.get("/v1/channels/resolve")
    async def resolve(ref: str) -> dict[str, str]:
        return {}

    client = FleetClient("http://channels", "core-tok", transport=httpx.ASGITransport(app=app))
    assert await ChannelsResolver(client).resolve("everyone") is None


async def test_event_kind_without_service_is_501() -> None:
    from joshua_core.turns import TurnService

    turns = TurnService(
        repo=EventsFakeRepo(),
        settings=SimpleNamespace(core=SimpleNamespace(hold_max_age_s=900, draft_max_age_s=604_800)),
        manager=CountingManager(),
        deliverer=make_deliverer([]),
        events=None,
    )
    resp = await turns.accept(addressed_event())
    assert resp.status_code == 501


async def test_channels_resolver_over_http() -> None:
    app = FastAPI()

    @app.get("/v1/channels/resolve")
    async def resolve(ref: str) -> dict[str, str]:
        if ref == "everyone":
            return {"channel_id": "telegram:-100", "chat_kind": "group"}
        raise HTTPException(status_code=404)

    client = FleetClient("http://channels", "core-tok", transport=httpx.ASGITransport(app=app))
    resolver = ChannelsResolver(client)

    hit = await resolver.resolve("everyone")
    assert hit == ResolvedChannel(channel_id="telegram:-100", chat_kind="group")
    assert await resolver.resolve("missing") is None


def test_skill_registry_default_resolves_to_the_packaged_prompts() -> None:
    """``SkillRegistry(None)`` must resolve, because ``core.prompts_dir``
    defaults to None. A caller that raises on the default blocks it for
    everybody."""
    from joshua_core.events import SkillRegistry

    registry = SkillRegistry(None)
    expected = Path(joshua_core.events.__file__).parent / "prompts" / "skills"
    assert registry._dir == expected
    assert registry.get("anything") is None


async def test_an_event_attachment_keeps_the_sender_filename(tmp_path) -> None:
    """The name the sender gave the file reaches the agent, the same as in a chat."""
    repo = EventsFakeRepo()
    repo.channels["telegram:998877"] = Channel(
        id="telegram:998877", channel_type="telegram", session_mode="per_person"
    )
    service, repo, manager, received = build_service(tmp_path, repo=repo)

    attach = Attachment(
        path="shared/attachments/events/2026/08/x.jpg",
        mime="image/jpeg",
        name="2026-08-27-000000-porch.jpg",
        original_name="porch.jpg",
    )
    resp = await service.handle(addressed_event(attachments=[attach]))
    assert resp.status_code == 202
    await service.drain()

    sent = manager.calls[0].attachments[0]
    assert sent.original_name == "porch.jpg"
    assert sent.name == "2026-08-27-000000-porch.jpg"


# --- workspace events -----------------------------------------------------------------------

WS_ID = "11111111-1111-4111-8111-111111111111"


def workspace_repo(shared: bool = False) -> EventsFakeRepo:
    from joshua_core.store.models import Workspace

    repo = EventsFakeRepo()
    workspace = Workspace(
        id=WS_ID,
        slug="solar",
        title="Solar",
        owner="alex",
        shared=shared,
        members=("mia",) if shared else (),
    )
    repo.channels[workspace.channel_id] = Channel(
        id=workspace.channel_id,
        channel_type="workspace",
        default_person_id="alex",
        session_mode="shared" if shared else "per_person",
    )

    async def get_workspace(workspace_id: str):
        return workspace if workspace_id == WS_ID else None

    repo.get_workspace = get_workspace  # type: ignore[attr-defined]
    return repo


def workspace_event(**overrides: Any) -> TurnEvent:
    data: dict[str, Any] = {
        "channel": f"workspace:{WS_ID}",
        "chat": Chat(kind="dm", id=WS_ID),
        "kind": "event",
        "text": "the build finished",
        "workspace": WS_ID,
    }
    data.update(overrides)
    return TurnEvent(**data)


async def test_a_workspace_event_runs_in_the_workspace_thread_and_delivers_nothing(tmp_path):
    service, repo, manager, received = build_service(tmp_path, repo=workspace_repo())

    resp = await service.handle(workspace_event())
    await service.drain()

    assert resp.status_code == 202
    assert len(manager.calls) == 1
    call = manager.calls[0]
    assert call.channel.id == f"workspace:{WS_ID}"
    assert call.conversation.person_id == "alex"  # the owner
    assert call.direction == "inject"
    assert call.text == "the build finished"
    assert received == []  # the phase 1 gate keeps the reply in the transcript


async def test_a_verbatim_workspace_event_is_recorded_in_the_thread_with_no_model_call(tmp_path):
    service, repo, manager, received = build_service(tmp_path, repo=workspace_repo())

    resp = await service.handle(workspace_event(options=EventOptions(verbatim=True)))
    await service.drain()

    assert resp.status_code == 200
    assert manager.calls == [] and received == []
    rows = [r for r in repo.transcripts if r["direction"] == "inject"]
    assert [r["content"] for r in rows] == ["the build finished"]
    assert rows[0]["conversation_id"] == repo.conversations[(f"workspace:{WS_ID}", "alex")].id


async def test_a_shared_workspace_event_runs_in_the_thread_of_everyone(tmp_path):
    service, repo, manager, received = build_service(tmp_path, repo=workspace_repo(shared=True))

    resp = await service.handle(workspace_event())
    await service.drain()

    assert resp.status_code == 202
    assert len(manager.calls) == 1
    # One thread for the owner and the members, so it belongs to nobody.
    assert manager.calls[0].conversation.person_id is None
    assert list(repo.conversations) == [(f"workspace:{WS_ID}", None)]
    assert received == []


async def test_the_event_of_a_job_takes_the_running_charm_off(tmp_path):
    """The end event of a job names its id, so the charm of that job goes with
    no action of the agent, and a job that is still running keeps the charm."""
    service, repo, manager, received = build_service(tmp_path, repo=workspace_repo())
    await repo.start_workspace_job(WS_ID, "developer", ref="task-7", label="The developer run")
    await repo.start_workspace_job(WS_ID, "assignment", ref="a-3", label="The assignment")

    resp = await service.handle(workspace_event(text="developer task task-7 finished"))
    await service.drain()

    assert resp.status_code == 202
    assert [job.ref for job in await repo.running_workspace_jobs(WS_ID)] == ["a-3"]
    # An event that names no running job leaves the charm of the other one on.
    await service.handle(workspace_event(text="nothing of a job here"))
    await service.drain()
    assert [job.ref for job in await repo.running_workspace_jobs(WS_ID)] == ["a-3"]


@pytest.mark.parametrize(
    "text",
    [
        "The run task-7 finished: the branch is pushed.",
        "The run task-7 failed: the tests did not pass.",
        "The run task-7 was stopped by the owner.",
    ],
)
async def test_the_end_of_a_run_leaves_no_open_job_however_it_ended(tmp_path, text):
    """Success, failure, and a stop all name the run, so each one takes the
    charm off: the outcome of the work is not the outcome of the row."""
    service, repo, manager, received = build_service(tmp_path, repo=workspace_repo())
    await repo.start_workspace_job(WS_ID, "developer", ref="task-7", label="The developer run")

    await service.handle(workspace_event(text=text))
    await service.drain()

    assert await repo.running_workspace_jobs(WS_ID) == []


async def test_an_event_addressed_to_the_workspace_channel_ends_its_job(tmp_path):
    """A worker that reaches the thread by its channel, and not by the id of
    the workspace, ends its job too: the charm goes either way."""
    service, repo, manager, received = build_service(tmp_path, repo=workspace_repo())
    await repo.start_workspace_job(WS_ID, "developer", ref="task-7", label="The developer run")

    resp = await service.handle(
        TurnEvent(
            channel=f"workspace:{WS_ID}",
            chat=Chat(kind="dm", id=WS_ID),
            kind="event",
            text="The run task-7 finished.",
        )
    )
    await service.drain()

    assert resp.status_code == 202
    assert await repo.running_workspace_jobs(WS_ID) == []


async def test_a_workspace_event_for_an_unknown_workspace_is_refused_with_a_reason(tmp_path):
    other = "22222222-2222-4222-8222-222222222222"
    service, repo, manager, received = build_service(tmp_path, repo=workspace_repo())

    for workspace in (other, "not-a-uuid"):
        resp = await service.handle(workspace_event(workspace=workspace))
        assert resp.status_code == 404
        assert b"unknown_workspace" in resp.body
    assert manager.calls == [] and received == [] and repo.transcripts == []
    # No channel or conversation is created for an unknown id.
    assert list(repo.conversations) == []


async def test_a_workspace_event_with_a_destination_or_an_event_type_still_goes_to_the_workspace(
    tmp_path,
):
    service, repo, manager, received = build_service(tmp_path, repo=workspace_repo())
    resp = await service.handle(workspace_event(event_type="motion", channel="telegram:998877"))
    await service.drain()
    assert resp.status_code == 202
    assert manager.calls[0].channel.id == f"workspace:{WS_ID}"
    assert received == []


# --- person events ---------------------------------------------------------


def person_repo(main: Conversation | None = None, cli: Conversation | None = None):
    """A repo whose normal chat is ``main``, with ``cli`` as the fallback."""
    repo = EventsFakeRepo()
    for conv in (main, cli):
        if conv is not None:
            repo.conversations[(conv.channel_id, conv.person_id)] = conv
            repo.channels[conv.channel_id] = Channel(
                id=conv.channel_id,
                channel_type=conv.channel_id.split(":")[0],
                session_mode="per_person",
            )

    async def main_conversation(person_id: str) -> Conversation | None:
        return main if person_id == "alex" else None

    async def find_conversation(channel_id: str, person_id: str | None) -> Conversation | None:
        return repo.conversations.get((channel_id, person_id))

    repo.main_conversation = main_conversation  # type: ignore[attr-defined]
    repo.find_conversation = find_conversation  # type: ignore[attr-defined]
    return repo


def person_event(**overrides: Any) -> TurnEvent:
    data: dict[str, Any] = {
        "channel": "",
        "chat": Chat(kind="dm", id="event"),
        "kind": "event",
        "text": "Two comments wait on a document.",
        "person": "alex",
    }
    data.update(overrides)
    return TurnEvent(**data)


async def test_a_person_event_runs_in_the_normal_chat_and_delivers_there(tmp_path):
    main = Conversation(id="c-main", channel_id="telegram:55", person_id="alex")
    service, _repo, manager, received = build_service(tmp_path, repo=person_repo(main))

    resp = await service.handle(person_event())
    await service.drain()

    assert resp.status_code == 202
    assert len(manager.calls) == 1
    call = manager.calls[0]
    assert call.conversation is main
    assert call.channel.id == "telegram:55"
    assert call.direction == "inject"
    assert call.text == "Two comments wait on a document."
    assert received == [{"channel": "telegram:55", "text": "(reply)", "attachments": []}]


async def test_a_person_event_delivers_to_the_channel_of_the_last_turn(tmp_path):
    main = Conversation(
        id="c-main", channel_id="telegram:55", person_id="alex", last_channel_id="imessage:+1"
    )
    service, _repo, _manager, received = build_service(tmp_path, repo=person_repo(main))

    await service.handle(person_event())
    await service.drain()

    assert received == [{"channel": "imessage:+1", "text": "(reply)", "attachments": []}]


async def test_a_person_event_falls_back_to_the_thread_of_the_viewer(tmp_path):
    cli = Conversation(id="c-cli", channel_id="cli:alex", person_id="alex")
    service, _repo, manager, received = build_service(tmp_path, repo=person_repo(cli=cli))

    resp = await service.handle(person_event())
    await service.drain()

    assert resp.status_code == 202
    assert manager.calls[0].conversation is cli
    assert received == [{"channel": "cli:alex", "text": "(reply)", "attachments": []}]


async def test_a_person_event_for_a_person_with_no_thread_is_ignored(tmp_path):
    service, _repo, manager, received = build_service(tmp_path, repo=person_repo())

    resp = await service.handle(person_event())
    await service.drain()

    assert resp.status_code == 200
    assert b"no_normal_chat" in resp.body
    assert manager.calls == [] and received == []


async def test_a_workspace_event_that_also_names_a_person_goes_to_the_workspace(tmp_path):
    service, _repo, manager, received = build_service(tmp_path, repo=workspace_repo())

    resp = await service.handle(workspace_event(person="alex"))
    await service.drain()

    assert resp.status_code == 202
    assert manager.calls[0].channel.id == f"workspace:{WS_ID}"
    assert received == []


# --- a subagent that ran in the background ---------------------------------


async def test_a_subagent_report_runs_one_event_turn_in_its_thread(tmp_path):
    service, repo, manager, received = build_service(tmp_path)
    channel = Channel(id="telegram:1", channel_type="telegram", session_mode="per_person")
    conversation = await repo.get_or_create_conversation(channel.id, "alex")

    await service.subagent_event(channel, conversation, "A subagent you sent has finished.")

    assert len(manager.calls) == 1
    call = manager.calls[0]
    assert call.channel is channel
    assert call.conversation is conversation
    assert call.text == "A subagent you sent has finished."
    assert call.direction == "inject"
    assert call.framing == INJECT_FALLBACK
    assert call.attachments == []
    assert received == [{"channel": "telegram:1", "text": "(reply)", "attachments": []}]


async def test_a_subagent_report_of_a_workspace_stays_in_the_thread(tmp_path):
    service, repo, manager, received = build_service(tmp_path)
    channel = Channel(id=f"workspace:{WS_ID}", channel_type="workspace", session_mode="per_person")
    conversation = await repo.get_or_create_conversation(channel.id, "alex")

    await service.subagent_event(channel, conversation, "Done.")

    assert len(manager.calls) == 1
    # A workspace reply is transcript-only, so nothing is delivered.
    assert received == []


async def test_the_report_of_a_subagent_ends_the_job_of_its_handle(tmp_path):
    """The report names the handle of the subagent, which is the ref of the job
    Joshua registered for it, so the charm goes with the report."""
    repo = workspace_repo()
    service, repo, manager, received = build_service(tmp_path, repo=repo)
    channel = repo.channels[f"workspace:{WS_ID}"]
    conversation = await repo.get_or_create_conversation(channel.id, "alex")
    await repo.start_workspace_job(WS_ID, "subagent", ref="sub-1a2b3c4d", label="The subagent")

    await service.subagent_event(channel, conversation, "The subagent sub-1a2b3c4d has finished.")

    assert await repo.running_workspace_jobs(WS_ID) == []
