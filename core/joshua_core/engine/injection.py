"""Per-turn KB injection: the confidence-gated RAG note prepended to a turn.

Before a turn runs, :func:`kb_context` embeds the incoming text, searches the
person's scope of the in-core index (own documents plus shared), and
:func:`plan_injection` decides ``full`` / ``hint`` / ``none``:

- ``full``  — the top match clears ``full_sim``; the top ``top_k`` chunk bodies
  go into the turn, so the model answers with zero tool calls.
- ``hint``  — the best match is only above ``hint_sim``; the note names up to
  three documents so the model can open one with ``read_file``.
- ``none``  — nothing cleared ``hint_sim``; no note.

A ``snapshot`` chunk (the state of a live system, ``memory.snapshots``) is
never shown in full. It takes one slot of ``top_k`` and is one short line
under a header that says to check the live tool before a change. The other
chunks get the same decision as on a turn with no snapshot.

A ``document`` chunk (the ``documents`` source) is never shown by its body.
In both notes it is one line, ``document: <title> (<path>, <kind>, <status>)``,
and the agent reads it with ``read_document``. Only a conversation of a
member finds a document.

Every decision writes one ``kb_event`` audit row. Retrieval never breaks a turn:
an unavailable embedding model or a failed search skips the note and logs a
warning. The provider is registered on the manager's context-provider hook.
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from time import monotonic
from typing import Any

from joshua_shared.attachments import is_no_caption
from joshua_shared.config import JoshuaConfig, is_member
from joshua_shared.log import get_logger

from joshua_core.engine import workspace as workspace_engine
from joshua_core.memory import embed as embed_module
from joshua_core.memory.models import KbChunk
from joshua_core.memory.search import document_reader, search
from joshua_core.memory.skills import SKILL_KIND
from joshua_core.memory.sources.documents import document_pointer
from joshua_core.memory.sources.snapshots import item_body, shown, snapshot_labels
from joshua_core.memory.store import DOCUMENT_KIND, SNAPSHOT_KIND, MemoryStore
from joshua_core.store.repo import WORKSPACE_CHANNEL_TYPE, Repo

logger = get_logger("engine.injection")

# Below this length a message is a greeting or an acknowledgement, not a query.
MIN_QUERY_CHARS = 8
# A hint names at most this many distinct documents.
HINT_MAX_DOCS = 3
# The audit stores the query text capped to this many characters.
QUERY_CAP = 500

FULL_HEADER = (
    "[From your notes and files — likely relevant; use directly, or open the file "
    "with read_file for more:]"
)
HINT_HEADER = "[Related notes and files may help — open with read_file if useful: {files}]"
SNAPSHOT_HEADER = (
    "[Snapshots of live systems, as of the time on each line. They can be out of "
    "date: call the live tool to check before you change anything:]"
)
# A snapshot line holds at most this many characters of the item.
SNAPSHOT_LINE_CHARS = 200


@dataclass
class InjectionPlan:
    """The injection decision for one turn.

    ``injected`` is the chunks placed in the note (empty for ``none``);
    ``best_sim`` is the highest cosine similarity among the candidates.
    """

    decision: str  # "full" | "hint" | "none"
    injected: list[KbChunk]
    best_sim: float


def _distinct_docs(ranked: Sequence[KbChunk], limit: int) -> list[KbChunk]:
    """First chunk of each distinct document, in rank order, up to ``limit``."""
    seen: set[str] = set()
    out: list[KbChunk] = []
    for chunk in ranked:
        if chunk.path in seen:
            continue
        seen.add(chunk.path)
        out.append(chunk)
        if len(out) >= limit:
            break
    return out


def plan_injection(ranked: Sequence[KbChunk], *, inject_sim: float, top_k: int) -> InjectionPlan:
    """Decide ``full`` / ``hint`` / ``none`` over ranked candidates.

    Candidates are already above the hint floor (the search ``min_sim``). When the
    best similarity clears ``inject_sim`` the plan is ``full`` over the top
    ``top_k`` chunks; otherwise ``hint`` over up to three distinct documents. No
    candidates is ``none``.
    """
    if not ranked:
        return InjectionPlan("none", [], 0.0)
    best_sim = max((c.similarity or 0.0) for c in ranked)
    if best_sim >= inject_sim and top_k > 0:
        return InjectionPlan("full", list(ranked[:top_k]), best_sim)
    return InjectionPlan("hint", _distinct_docs(ranked, HINT_MAX_DOCS), best_sim)


def _full_note(chunks: Sequence[KbChunk], max_chars: int) -> str:
    blocks = []
    for chunk in chunks:
        if chunk.kind == DOCUMENT_KIND:
            blocks.append(f"{document_pointer(chunk)}, open with read_document")
            continue
        label = chunk.title or chunk.path
        blocks.append(f"{label} (read_file: {chunk.path})\n{(chunk.text or '')[:max_chars]}")
    return FULL_HEADER + "\n\n" + "\n\n".join(blocks)


def _hint_note(chunks: Sequence[KbChunk]) -> str:
    files = ", ".join(_hint_item(c) for c in chunks)
    return HINT_HEADER.format(files=files)


def _hint_item(chunk: KbChunk) -> str:
    if chunk.kind == DOCUMENT_KIND:
        return f"{document_pointer(chunk)}, open with read_document"
    return f"{chunk.path} ({chunk.title})" if chunk.title else chunk.path


def _snapshot_line(chunk: KbChunk, labels: dict[str, str]) -> str:
    """``<name> as of <time>: <item>`` on one line, the item cut to
    ``SNAPSHOT_LINE_CHARS``. The time is the latest good fetch, from
    ``labels``."""
    head = labels.get(chunk.title, chunk.title)
    item = " ".join(item_body(chunk.text or "").split())[:SNAPSHOT_LINE_CHARS]
    return f"{head}: {item}" if item else head


def _snapshot_note(chunks: Sequence[KbChunk], labels: dict[str, str]) -> str:
    lines = "\n".join(_snapshot_line(c, labels) for c in chunks)
    return SNAPSHOT_HEADER + "\n" + lines


def split_snapshots(ranked: Sequence[KbChunk], top_k: int) -> tuple[list[KbChunk], list[KbChunk]]:
    """``(snapshots, others)``: the snapshot chunks among the top ``top_k``,
    and every chunk that is not a snapshot, in rank order."""
    snaps = [c for c in ranked[:top_k] if c.kind == SNAPSHOT_KIND]
    others = [c for c in ranked if c.kind != SNAPSHOT_KIND]
    return snaps, others


def _audit_results(
    ranked: Sequence[KbChunk], injected: Sequence[KbChunk], max_chars: int
) -> list[dict[str, Any]]:
    injected_ids = {id(c) for c in injected}
    return [
        {
            "uri": c.path,
            "title": c.title,
            "heading": c.heading,
            "sim": round(c.similarity or 0.0, 4),
            "score": round(c.similarity or 0.0, 4),
            "injected": id(c) in injected_ids,
            "text": (c.text or "")[:max_chars],
        }
        for c in ranked
    ]


async def kb_context(
    ctx: Any,
    *,
    store: MemoryStore,
    repo: Repo,
    embed_model: str,
    full_sim: float,
    hint_sim: float,
    top_k: int,
    max_chars: int,
    recency_bonus: float,
    recency_half_life_days: float,
    per_doc_cap: int,
    timezone: str = "UTC",
    exclude_folders: Sequence[str] = (),
    people: Sequence[Any] = (),
    exclude_paths: Collection[str] = (),
    snapshots_only: bool = False,
) -> str | None:
    """Build the per-turn injection note for one ``TurnCtx``, or None.

    With ``snapshots_only`` the note holds the snapshot lines and no body or
    hint of a page.

    A chunk whose path is in ``exclude_paths`` is dropped. A workspace turn
    passes the documents and the wiki pages that are items of the workspace,
    because its block already holds them.

    A snapshot line shows the time of the latest good fetch in ``timezone``,
    read once for the turn; a snapshot chunk with no good fetch is dropped.
    A document shows only when the person of the conversation is a member of
    ``people``.

    A message shorter than :data:`MIN_QUERY_CHARS`, an unavailable embedding
    model, or a failed retrieval returns None with no audit row (the turn
    proceeds without a note).
    """
    text = (ctx.text or "").strip()
    if len(text) < MIN_QUERY_CHARS or is_no_caption(text):
        # The no-caption placeholder is the same words on every such turn, so a
        # search with it returns whatever sits nearest that sentence.
        return None

    t0 = monotonic()
    vec = await asyncio.to_thread(embed_module.embed, text, embed_model)
    if vec is None:
        logger.warning({"message": "kb inject skipped: embedding unavailable"})
        return None
    # Share the vector with the taught-skill provider so one turn embeds once.
    try:
        ctx.embedding = vec
    except AttributeError:
        pass

    try:
        ranked = await search(
            store,
            ctx.person_id,
            vec,
            k=max(6, top_k * 3),
            min_sim=hint_sim,
            exclude_kinds=(SKILL_KIND,),
            recency_bonus=recency_bonus,
            recency_half_life_days=recency_half_life_days,
            per_doc_cap=per_doc_cap,
            exclude_folders=exclude_folders,
            document_reader=(
                document_reader(people, ctx.conversation.person_id)
                if is_member(getattr(ctx, "role", "guest"))
                else None
            ),
        )
    except Exception as exc:  # noqa: BLE001 — retrieval must never break a turn
        logger.warning({"message": "kb inject skipped: retrieval failed", "error": str(exc)})
        return None

    if exclude_paths:
        ranked = [c for c in ranked if c.path not in exclude_paths]
    labels = await snapshot_labels(store, ranked, timezone)
    ranked = shown(ranked, labels)
    # A snapshot chunk takes a slot of `top_k` and is always a short line. The
    # other chunks get the same decision as on a turn with no snapshot.
    snaps, others = split_snapshots(ranked, top_k)
    plan = plan_injection(others, inject_sim=full_sim, top_k=top_k - len(snaps))
    if snapshots_only:
        plan = InjectionPlan("none", [], plan.best_sim)
    decision = plan.decision
    if snaps and decision == "none":
        decision = "snapshot"
    duration_ms = round((monotonic() - t0) * 1000)
    logger.info(
        {
            "message": "kb inject",
            "conversation_id": ctx.conversation.id,
            "decision": decision,
            "best_sim": round(plan.best_sim, 4),
            "results": len(ranked),
            "snapshots": len(snaps),
            "duration_ms": duration_ms,
        }
    )
    try:
        await repo.add_kb_event(
            kind="inject",
            query=text[:QUERY_CAP],
            conversation_id=ctx.conversation.id,
            turn_id=ctx.turn_id,
            decision=decision,
            best_sim=plan.best_sim,
            duration_ms=duration_ms,
            results=_audit_results(ranked, [*plan.injected, *snaps], max_chars),
        )
    except Exception as exc:  # noqa: BLE001 — telemetry must never break a turn
        logger.warning({"message": "kb inject audit failed", "error": str(exc)})

    notes: list[str] = []
    if plan.decision == "full":
        notes.append(_full_note(plan.injected, max_chars))
    elif plan.decision == "hint":
        notes.append(_hint_note(plan.injected))
    if snaps:
        notes.append(_snapshot_note(snaps, labels))
    return "\n\n".join(notes) or None


# The directions of a turn that no person wrote.
UNATTENDED_DIRECTIONS = ("task", "inject")


def injection_scope(ctx: Any, *, workspaces: bool, unattended: str) -> str:
    """What a turn gets: ``all``, ``snapshots`` (the live-state lines only), or
    ``none``.

    A workspace thread gets nothing unless ``workspaces`` is on: its notes,
    its items and its history cover it, and a note stays in the session until
    the context cap. A scheduled task or an event gets ``unattended``.
    """
    channel = getattr(ctx, "channel", None)
    if getattr(channel, "channel_type", None) == WORKSPACE_CHANNEL_TYPE and not workspaces:
        return "none"
    if getattr(ctx, "direction", "in") in UNATTENDED_DIRECTIONS:
        return unattended
    return "all"


def register(manager: Any, store: MemoryStore, settings: JoshuaConfig, repo: Repo) -> None:
    """Wire the injection context provider into the conversation manager.

    Does nothing when ``memory.inject.enabled`` is false.
    """
    memory = settings.memory
    inject = memory.inject
    if not inject.enabled:
        logger.info({"message": "kb injection disabled"})
        return

    async def provider(ctx: Any) -> str | None:
        scope = injection_scope(ctx, workspaces=inject.workspaces, unattended=inject.unattended)
        if scope == "none":
            return None
        return await kb_context(
            ctx,
            snapshots_only=scope == "snapshots",
            store=store,
            repo=repo,
            embed_model=memory.embed_model,
            full_sim=inject.full_sim,
            hint_sim=inject.hint_sim,
            top_k=inject.top_k,
            max_chars=inject.max_chars,
            recency_bonus=memory.recency_bonus,
            recency_half_life_days=memory.recency_half_life_days,
            per_doc_cap=memory.per_doc_cap,
            timezone=getattr(settings, "timezone", "UTC"),
            exclude_folders=memory.exclude_folders,
            people=settings.people,
            exclude_paths=await workspace_engine.rag_exclude_paths(repo, ctx),
        )

    manager.add_context_provider(provider)
