"""Core boot: load config, connect Postgres, apply schema, seed the roster.

The lifespan wires the ``AppContext`` (settings + repo; the engine, deliverer,
and scheduler join it in later tickets) and exposes ``/healthz`` and ``/readyz``.
Both probes are open and carry no secrets.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from joshua_shared import config as config_module
from joshua_shared import layout, wikigit
from joshua_shared.config import JoshuaConfig, is_member
from joshua_shared.log import get_logger, install_healthcheck_filter

from joshua_core import limits as limits_module
from joshua_core import workspace_jobs
from joshua_core.admin import build_admin_router
from joshua_core.auth_api import build_auth_router
from joshua_core.auth_import import import_once
from joshua_core.delivery import CORE_TOKEN_ENV, Deliverer, build_deliverer
from joshua_core.engine import inference as inference_plan
from joshua_core.engine import injection, taught_skills, workspace_awareness
from joshua_core.engine import internet as internet_agent
from joshua_core.engine import workspace as workspace_engine
from joshua_core.engine.manager import ConversationManager
from joshua_core.engine.profiles import derive_profile
from joshua_core.engine.prompts import PromptComposer
from joshua_core.engine.stub_agent import StubOneshot
from joshua_core.engine.tools import (
    history,
    internet,
    recall,
    registration,
    scheduling,
    scratch,
)
from joshua_core.engine.tools import limits as limits_tool
from joshua_core.engine.tools import subagent as subagent_tool
from joshua_core.engine.tools import workspace as workspace_tool
from joshua_core.engine.url_grants import UrlGrants
from joshua_core.engine.workspace import WorkspaceBlock
from joshua_core.events import EventService, SkillRegistry, build_channels_resolver
from joshua_core.history_api import build_history_router
from joshua_core.internet_api import build_internet_router
from joshua_core.limits import LimitsTracker
from joshua_core.limits_api import build_limits_router
from joshua_core.memory import embed
from joshua_core.memory.indexer import Indexer, IndexerLoop
from joshua_core.memory.nightly import NightlyReflector
from joshua_core.memory.sources.documents import DOCUMENTS_SOURCE, DocumentsSource
from joshua_core.memory.sources.files import FilesSource
from joshua_core.memory.sources.memos import build_memos_source, schedule_seconds
from joshua_core.memory.sources.snapshots import SOURCE_NAME as SNAPSHOTS_SOURCE
from joshua_core.memory.sources.snapshots import SnapshotsSource
from joshua_core.memory.sources.workspaces import WORKSPACES_SOURCE, WorkspacesSource
from joshua_core.memory.store import MemoryStore
from joshua_core.migrate_links import migrate_page_links
from joshua_core.model_forwarder import ModelForwarder
from joshua_core.profile_api import build_profile_router
from joshua_core.push_api import build_push_router
from joshua_core.scheduler import Scheduler
from joshua_core.scratch_cleanup import ScratchCleaner
from joshua_core.search_api import build_search_router
from joshua_core.settings_api import build_settings_router
from joshua_core.snapshots import SnapshotRunner, build_runner
from joshua_core.store.db import Database
from joshua_core.store.repo import Repo
from joshua_core.store.seed import seed_people
from joshua_core.transcript_api import build_transcript_router
from joshua_core.turns import RepoMessageClaims, TurnService, build_router
from joshua_core.update import running_version
from joshua_core.usage_api import build_usage_router
from joshua_core.workspace_notes import migrate_notes
from joshua_core.workspace_templates import build_templates_router
from joshua_core.workspaces_api import build_workspaces_router

logger = get_logger("core")

DATABASE_URL_ENV = "DATABASE_URL"
AGENT_BACKEND_ENV = "AGENT_BACKEND"
GATEWAY_URL_ENV = "GATEWAY_URL"
DATA_DIR_ENV = "JOSHUA_DATA_DIR"
_AGENT_BACKENDS = ("sdk", "stub")
# How often the index re-reads the `snapshots` source when nothing asked it
# to. The runner asks on each change; this pass also takes out a snapshot that
# went stale while the runner was down.
SNAPSHOT_INDEX_INTERVAL_S = 300.0


@dataclass
class AppContext:
    """Live application state shared by the request handlers.

    The engine reads ``agent_backend`` to pick the session backend; ``turns`` runs
    and delivers inbound turns; ``scheduler`` fires due tasks in the background.
    """

    settings: JoshuaConfig
    repo: Repo
    agent_backend: str
    manager: ConversationManager
    deliverer: Deliverer
    turns: TurnService
    scheduler: Scheduler
    memory: MemoryStore
    indexer: Indexer
    reflector: NightlyReflector
    # The snapshot runner, or None when `memory.snapshots` is empty.
    snapshots: SnapshotRunner | None = None
    # The call of `POST /admin/inference/check`, or None for `run_oneshot`.
    # The stub backend sets a call with no SDK and no network.
    oneshot: Any = None
    # The subscription limits, or None when `limits.enabled` is false.
    limits: LimitsTracker | None = None
    # The searcher of the internet agent, or None when the internet is off or
    # `internet.search` is not set. `POST /v1/internet` runs a lookup with it.
    internet_searcher: Any = None


def _database_url() -> str:
    url = os.environ.get(DATABASE_URL_ENV)
    if not url:
        raise RuntimeError(f"{DATABASE_URL_ENV} is not set")
    return url


def resolve_agent_backend(env: Mapping[str, str] | None = None) -> str:
    """Return the agent backend to run: ``sdk`` (default) or ``stub``.

    ``sdk`` runs the model through the Claude Agent SDK and the bundled
    ``claude`` CLI, with the server and the credential of each job from
    ``inference``. ``stub`` streams a canned reply with no SDK, token, or
    network. An unset value selects ``sdk``.
    Any other value is an error.
    """
    source = os.environ if env is None else env
    value = (source.get(AGENT_BACKEND_ENV) or "sdk").strip().lower()
    if value not in _AGENT_BACKENDS:
        raise RuntimeError(
            f"{AGENT_BACKEND_ENV} must be one of {', '.join(_AGENT_BACKENDS)}, got {value!r}"
        )
    return value


def _log_group_roles(settings) -> None:
    """Say what each group chat may do, and why.

    A group writes the wiki only when every handle in ``members`` names a
    member. One guest in a family chat therefore stops Joshua writing for the
    members too, and nothing on the screen says so. This line is where an
    operator finds out.
    """
    for group in settings.groups:
        role, blocked_by = settings.group_role(group)
        logger.info(
            {
                "message": "group role",
                "group": group.id,
                "channel": group.channel,
                "role": role,
                # The handle that held the group down to guest, or None when the
                # group is a member chat or lists nobody at all.
                "lowered_by": blocked_by,
            }
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    install_healthcheck_filter()
    settings = config_module.load()
    # After the config loads, because the config can refer to a provider
    # variable. From here on, only the environment of one job reaches the CLI.
    _take_credentials()
    agent_backend = resolve_agent_backend()

    db = Database(_database_url(), max_size=settings.core.pool_max)
    await db.connect()
    await db.init_schema()
    repo = Repo(db)
    await _backfill_usage(repo)
    await seed_people(repo, settings)
    # After the seed, because a secret references a person row: on a first
    # start the roster reaches the database here. It runs once ever, guarded by
    # its own marker, and never stops the start.
    await import_once(repo, settings)
    _bootstrap_layout(settings)
    # After the layout, because the notes document of a workspace stands in
    # `documents/`. It is safe to run again, and it never stops the start.
    await migrate_notes(repo, os.environ.get(DATA_DIR_ENV, "/data"))

    limits_tracker = await _build_limits(settings, repo)
    deliverer = build_deliverer()
    manager = _build_manager(settings, repo, agent_backend, limits_tracker, deliverer)
    memory_store = MemoryStore(db.pool)
    indexer, indexer_loop = _build_memory(settings, memory_store, manager, repo)
    internet_searcher = _build_internet(settings, manager)
    data_dir = os.environ.get(DATA_DIR_ENV, "/data")
    reflector = NightlyReflector(
        repo=repo, indexer=indexer, manager=manager, settings=settings, data_dir=data_dir
    )
    events = EventService(
        repo=repo,
        registry=SkillRegistry(settings.core.prompts_dir),
        resolver=build_channels_resolver(),
        manager=manager,
        deliverer=deliverer,
        prompts_dir=settings.core.prompts_dir,
        voice=settings.channels.voice,
    )
    # A subagent gets the skills it may be named (the indexer owns the
    # registry) and the way home for a call that did not wait: one event turn
    # in the thread that sent it.
    manager.subagents.skills = indexer.skills
    manager.subagents.events = events
    turns = TurnService(
        repo=repo,
        settings=settings,
        manager=manager,
        deliverer=deliverer,
        events=events,
        claims=RepoMessageClaims(repo),
    )
    scheduler = Scheduler(
        repo=repo,
        manager=manager,
        deliverer=deliverer,
        tz=settings.timezone,
        tick_seconds=settings.core.scheduler_tick_seconds,
        voice=settings.channels.voice,
        prompts_dir=settings.core.prompts_dir,
    )

    app.state.ctx = AppContext(
        settings=settings,
        repo=repo,
        agent_backend=agent_backend,
        manager=manager,
        deliverer=deliverer,
        turns=turns,
        scheduler=scheduler,
        memory=memory_store,
        indexer=indexer,
        reflector=reflector,
        snapshots=_build_snapshots(settings, repo, indexer),
        oneshot=StubOneshot() if agent_backend == "stub" else None,
        limits=limits_tracker,
        internet_searcher=internet_searcher,
    )
    # The backstop of the running charm: a long job whose end never arrived
    # would hold the charm of its workspace chat for ever.
    job_sweeper = workspace_jobs.JobSweeper(repo)
    # The scratch spaces of the conversations: a big tool result lives there for
    # a few days, and this deletes it afterwards.
    scratch_cleaner = ScratchCleaner(settings, data_dir)

    await scheduler.start()
    await job_sweeper.start()
    await scratch_cleaner.start()
    # A chat thread that held messages when core stopped has no turn left to
    # end, so the start of core drains its hold.
    await turns.resume_holds()
    manager.start_reaper()
    indexer_loop.start()
    _start_snapshots(app.state.ctx.snapshots)
    await reflector.start()
    _log_group_roles(settings)
    inference_plan.log_plan(settings)
    logger.info(
        {
            "message": "joshua-core up",
            "agent_backend": agent_backend,
            "release": running_version(),
        }
    )
    try:
        yield
    finally:
        logger.info({"message": "joshua-core shutting down"})
        await reflector.stop()
        if app.state.ctx.snapshots is not None:
            await app.state.ctx.snapshots.stop()
        await indexer_loop.stop()
        await job_sweeper.stop()
        await scratch_cleaner.stop()
        await scheduler.stop()
        # The subagents first: one that finishes sends an event turn, and
        # draining the turns then waits for that turn too.
        await manager.subagents.drain()
        await turns.drain()
        await manager.stop_reaper()
        await manager.shutdown()
        limits_module.install(None)
        if limits_tracker is not None:
            await limits_tracker.drain()
        forwarder = getattr(app.state, "forwarder", None)
        if forwarder is not None:
            await forwarder.aclose()
        await db.close()


def _take_credentials() -> None:
    """Keep the subscription token and remove the provider variables from
    ``os.environ``. The log line names the variables, never a value."""
    removed = inference_plan.take_credentials()
    logger.info({"message": "provider variables removed from the environment", "names": removed})


async def _backfill_usage(repo: Repo) -> None:
    """Write the usage rows of the chat turns made before `usage_event` existed.

    Each row has a source ref, so a second start adds nothing. The log line
    counts the rows added by kind. A failure is a warning: the usage page then
    misses the old calls, and core starts.
    """
    try:
        added = await repo.backfill_usage()
    except Exception as exc:  # noqa: BLE001 — the backfill never stops a start
        logger.warning({"message": "usage backfill failed", "error": str(exc)})
        return
    logger.info({"message": "usage backfill", "added": added})


def _build_snapshots(settings: JoshuaConfig, repo: Repo, indexer: Indexer) -> SnapshotRunner | None:
    """The snapshot runner, or None when `memory.snapshots` is empty or the
    runner cannot be built. A failure here is logged and never stops a start."""
    if not settings.memory.snapshots:
        return None
    try:
        return build_runner(
            settings.memory.snapshots,
            store=repo,
            indexer=indexer,
            gateway_url=os.environ.get(GATEWAY_URL_ENV, ""),
            gateway_token=os.environ.get(CORE_TOKEN_ENV, ""),
        )
    except Exception as exc:  # noqa: BLE001 — snapshots never stop a start
        logger.error({"message": "snapshot runner not built", "error": str(exc)})
        return None


def _start_snapshots(runner: SnapshotRunner | None) -> None:
    if runner is None:
        return
    try:
        runner.start()
    except Exception as exc:  # noqa: BLE001 — snapshots never stop a start
        logger.error({"message": "snapshot runner did not start", "error": str(exc)})
        return
    logger.info({"message": "snapshot runner started"})


async def _build_limits(settings: JoshuaConfig, repo: Repo) -> LimitsTracker | None:
    """The tracker of the subscription limits, with its last saved snapshot,
    or None when `limits.enabled` is false."""
    if not settings.limits.enabled:
        limits_module.install(None)
        return None
    tracker = LimitsTracker(timezone=settings.timezone, store=repo)
    await tracker.load()
    limits_module.install(tracker)
    return tracker


def _build_manager(
    settings: JoshuaConfig,
    repo: Repo,
    agent_backend: str,
    limits_tracker: LimitsTracker | None = None,
    deliverer: Deliverer | None = None,
) -> ConversationManager:
    """Wire the conversation manager from config and the fleet environment.

    The gateway url and the core fleet token route the agent's MCP servers
    through the gateway. The ``registration``, ``scheduling``, ``history``,
    ``limits``, ``scratch``, ``subagent``, and ``workspace`` builtins register
    here.
    ``limits`` goes only to the jobs that ``limits.chat_tool`` and
    ``limits.voice_tool`` name. The ``subagent`` builtin gets the gateway
    address of its own sessions, because their tool calls go through the
    gateway as the person of the calling turn.
    """
    composer = PromptComposer(settings.core.prompts_dir)
    data_dir = os.environ.get(DATA_DIR_ENV, "/data")
    # A URL a person writes is granted for that conversation, so the agent may
    # hand it to the internet agent. See ``engine/url_grants.py``.
    url_grants = UrlGrants()
    manager = ConversationManager(
        repo=repo,
        settings=settings,
        composer=composer,
        derive_profile=partial(derive_profile, voice=settings.channels.voice),
        gateway_url=os.environ.get(GATEWAY_URL_ENV, ""),
        gateway_token=os.environ.get(CORE_TOKEN_ENV, ""),
        agent_backend=agent_backend,
        data_dir=data_dir,
        url_grants=url_grants,
    )
    # The workspace block comes first, ahead of the memory notes. The manager
    # keeps it for the block route, and for the sections that later phases add.
    manager.workspace_block = WorkspaceBlock(repo, data_dir, delta=settings.workspaces.block_delta)
    manager.add_context_provider(manager.workspace_block)
    # The sections of the block that need no network, and the next steps of a
    # linked tasks project when ``workspaces.tasks_url`` is set.
    manager.workspace_block.add_section(workspace_engine.jobs_section(repo))
    next_steps = workspace_engine.next_steps_section(repo, settings.workspaces.tasks_url)
    if next_steps is not None:
        manager.workspace_block.add_section(next_steps)
    registration.register(manager, data_dir)
    scheduling.register(manager)
    history.register(manager)
    limits_tool.register(manager, limits_tracker, settings)
    scratch.register(manager, settings, data_dir)
    # The manager keeps the subagents: the running state of a thread feeds the
    # indicator of the chat, and the lifespan gives them the skill registry and
    # the event service.
    manager.subagents = subagent_tool.register(
        manager,
        settings,
        limits_tracker,
        gateway_url=os.environ.get(GATEWAY_URL_ENV, ""),
        gateway_token=os.environ.get(CORE_TOKEN_ENV, ""),
        data_dir=data_dir,
    )
    workspace_tool.register(manager, settings, deliverer, data_dir=data_dir)
    return manager


def _build_memory(
    settings: JoshuaConfig, store: MemoryStore, manager: ConversationManager, repo: Repo
) -> tuple[Indexer, IndexerLoop]:
    """Wire the in-core RAG: the ``files`` source (always on), the
    ``documents`` source unless ``memory.documents.enabled`` is false, any optional
    source adapter from ``memory.sources``, the ``snapshots`` source when
    ``memory.snapshots`` is not empty, the indexer, its interval loop, the
    ``recall`` builtin tool, the per-turn injection provider, and the taught-skill
    provider. A source with a bad config, or a name with no adapter yet, is logged
    and skipped rather than failing boot."""
    data_dir = os.environ.get(DATA_DIR_ENV, "/data")
    memory = settings.memory

    sources: dict[str, Any] = {
        "files": FilesSource(
            data_dir,
            index_attachments=settings.attachments.extract.embed,
            exclude_folders=memory.exclude_folders,
        )
    }
    intervals: dict[str, float] = {"files": float(memory.index_interval_s)}
    if memory.documents.enabled:
        sources[DOCUMENTS_SOURCE] = DocumentsSource(
            data_dir, members=[p.id for p in settings.people if is_member(p.role)]
        )
        intervals[DOCUMENTS_SOURCE] = float(memory.index_interval_s)
    # One record for each active workspace, for the hint in normal chat.
    sources[WORKSPACES_SOURCE] = WorkspacesSource(repo)
    intervals[WORKSPACES_SOURCE] = float(memory.index_interval_s)
    for name, options in memory.sources.items():
        if name == "files":
            continue
        if name == "memos":
            try:
                sources[name] = build_memos_source(options)
                intervals[name] = schedule_seconds(options.get("schedule"))
            except (ValueError, KeyError) as exc:
                logger.error(
                    {"message": "memos source config invalid; skipping", "error": str(exc)}
                )
            continue
        logger.warning({"message": "memory source adapter not available yet", "source": name})
    if memory.snapshots:
        sources[SNAPSHOTS_SOURCE] = SnapshotsSource(
            repo, memory.snapshots, timezone=settings.timezone
        )
        intervals[SNAPSHOTS_SOURCE] = SNAPSHOT_INDEX_INTERVAL_S
    indexer = Indexer(
        store,
        sources,
        embed_model=memory.embed_model,
        chunk_chars=memory.chunk_chars,
        known_people=[p.id for p in settings.people],
    )
    recall.register(manager, store, settings)
    injection.register(manager, store, settings, repo)
    workspace_awareness.register(manager, store, settings, repo)
    taught_skills.register(manager, store, settings, repo, indexer.skills)
    return indexer, IndexerLoop(indexer, intervals)


def _build_internet(settings: JoshuaConfig, manager: ConversationManager) -> Any:
    """Wire the ``internet`` builtin tool of the agent and return its searcher.

    The searcher runs the search of ``internet.search`` through the gateway.
    ``POST /v1/internet`` uses the same one, so a lookup of a session searches
    as a lookup of the agent does. None when the internet is off.
    """
    if not settings.internet.enabled:
        return None
    searcher = internet_agent.build_searcher(
        settings.internet,
        os.environ.get(GATEWAY_URL_ENV, ""),
        os.environ.get(CORE_TOKEN_ENV, ""),
    )
    internet.register(manager, settings, manager.url_grants, searcher)
    return searcher


def _bootstrap_layout(settings: JoshuaConfig) -> None:
    """Create the data volume tree, then bring an older layout onto it.

    `migrate_to_one_wiki` runs before any template page is written, so a
    profile it finds at its target is a real one, never a template this
    boot wrote first — a template written before the move ran would
    otherwise shadow the real profile forever. Idempotent: a second boot
    finds the wiki and its pages already settled and leaves them.
    `migrate_to_one_wiki` logs its own counts, so this function does not log
    them again. `migrate_page_links` then copies every picture a page points
    at into the wiki, so retention cannot take a picture off a page. The
    shipped documentation under `wiki/joshua-docs/` is rewritten each boot,
    because the repo owns it. The agents of `wiki/agents/` are written once
    each, because a member owns them.
    """
    layout.bootstrap_wiki()
    layout.bootstrap_shared()
    layout.migrate_to_one_wiki()
    layout.bootstrap_shared_profile(settings.name)
    migrate_page_links()
    pages = layout.bootstrap_docs()
    if pages:
        logger.info({"message": "repo docs published", "pages": pages})
    written = layout.bootstrap_agents()
    if written:
        logger.info({"message": "agents published", "agents": written})
    for person in settings.people:
        layout.bootstrap_person(person.id, person.name)
    _sync_wiki_git(settings)


def _sync_wiki_git(settings: JoshuaConfig) -> None:
    """Keep `wiki/` a git repository Joshua commits. See `wiki.git`.

    The first run on an existing wiki commits every page; a later start
    commits whatever changed outside Joshua (a person's editor, a sync
    tool). A no-op when `wiki.git` is off.
    """
    if not wikigit.is_enabled(settings):
        return
    wiki_root = layout.wiki_root()
    wikigit.ensure_repo(wiki_root)
    wikigit.commit(wiki_root, None, "start: sync the wiki")


async def healthz() -> dict[str, bool]:
    return {"ok": True}


async def readyz(request: Request) -> JSONResponse:
    """Readiness: the DB answers a trivial query and the data layout is good.

    The status code carries the answer: 200 when ready, 503 when not. A probe
    reads the code and nothing else, so a body that says ``ok: false`` under a
    200 is a probe that can never fail.

    ``checks.embed`` reports the embedding model, and does not hold ``ok`` down.
    A lost model costs the memory, not the turn, so core stays in service and
    answers. The check makes the loss visible to a probe, because the symptom
    is otherwise a healthy container that remembers nothing.

    ``inference_overrides`` is the number of ``inference`` job blocks that set
    ``base_url`` or ``model``. It names no server and no model.

    No secrets, no inventory.
    """
    ctx: AppContext | None = getattr(request.app.state, "ctx", None)
    db_ok = False
    if ctx is not None:
        try:
            async with ctx.repo._pool.connection() as conn:  # noqa: SLF001 — readiness probe
                await conn.execute("SELECT 1")
            db_ok = True
        except Exception:  # noqa: BLE001 — any failure means not ready
            db_ok = False
    layout_ok = not layout.validate_layout()
    embed_ok = embed.is_available()
    ok = db_ok and layout_ok
    settings = getattr(ctx, "settings", None)
    overrides = inference_plan.override_count(settings) if settings is not None else 0
    return JSONResponse(
        {
            "ok": ok,
            "checks": {"db": db_ok, "layout": layout_ok, "embed": embed_ok},
            "inference_overrides": overrides,
        },
        status_code=200 if ok else 503,
    )


def build_app() -> FastAPI:
    app = FastAPI(title="joshua-core", lifespan=lifespan)
    app.add_api_route("/healthz", healthz, methods=["GET"])
    app.add_api_route("/readyz", readyz, methods=["GET"])
    app.include_router(build_router())
    app.include_router(build_admin_router())
    app.include_router(build_auth_router())
    app.include_router(build_history_router())
    app.include_router(build_internet_router())
    app.include_router(build_profile_router())
    app.include_router(build_push_router())
    app.include_router(build_search_router())
    app.include_router(build_settings_router())
    app.include_router(build_transcript_router())
    app.include_router(build_usage_router())
    app.include_router(build_workspaces_router())
    app.include_router(build_templates_router())
    app.include_router(build_limits_router())
    app.state.forwarder = ModelForwarder()
    app.include_router(app.state.forwarder.router)
    return app


app = build_app()
