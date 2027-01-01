"""Typed schema, loader, and validator for the single joshua.yaml config file.

All three containers read the same file. The loader expands ``${VAR}`` and
``${VAR:-default}`` from the environment on the raw text, refuses literal
credentials, then validates against the pydantic models below. Unknown keys are
errors so a typo fails fast.

Run ``python -m joshua_shared.config validate <file>`` to check a file before you
deploy it, or ``python -m joshua_shared.config schema`` to print the JSON schema.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import strictyaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    field_validator,
    model_validator,
)

from joshua_shared.ids import PERSON_ID_PATTERN, PERSON_ID_RE
from joshua_shared.log import CREDENTIAL_PREFIXES
from joshua_shared.mcp_package import PackageError, parse_package

DEFAULT_CONFIG_PATH = "/etc/joshua/joshua.yaml"
CONFIG_ENV_VAR = "JOSHUA_CONFIG"

# The runtime roster people. ``add_user`` and the people CLI write it; the loader
# merges it over ``people`` at load time (see ``_merge_people_file``). It
# lives under the data volume, so the config file stays human-owned.
DATA_DIR_ENV = "JOSHUA_DATA_DIR"
DEFAULT_DATA_DIR = "/data"
PEOPLE_FILE_NAME = "people.yaml"

_PERSON_ID_RE = PERSON_ID_RE

# One MCP server entry. The name is the gateway route.
MCP_NAME_PATTERN = r"^[a-z][a-z0-9-]{0,31}$"
_MCP_NAME_RE = re.compile(MCP_NAME_PATTERN)
# Builtin servers run in-process in the gateway. Only these names are valid.
BUILTIN_SERVER_NAMES = (
    "files",
    "documents",
    "code-execution",
    "internet",
    "viewer",
    "research",
)
MCP_TRANSPORTS = ("stdio", "http", "sse")
# Memory source adapters the indexer can wire. ``files`` is the kernel and is
# always active; the rest are optional and land with their own tickets.
MEMORY_SOURCE_ADAPTERS = ("files", "memos")
# Channel types whose adapter can send a person a direct message, for
# ``channels.voice.deliver_via``. A voice channel has no outbound send of its
# own, so a reply core delivers there must go to one of these instead.
VOICE_DELIVER_VIA_TYPES = ("telegram", "imessage")
# The jobs that call a model. Each one can have its own block in ``inference``.
# ``assignment`` is the job of the model calls that core's forwarder sends on
# for the assignments container.
INFERENCE_JOBS = ("chat", "voice", "reflection", "describe", "internet", "assignment")
# The jobs of a conversation turn. Only these can use tool search.
CONVERSATION_JOBS = ("chat", "voice")
# Reserved policy vocabulary (recorded now, enforced later).
TOOL_CLASSES = ("read", "write-local", "act")
URL_ARGS = ("none", "grant-required")
_E164_RE = re.compile(r"^\+[1-9]\d{1,14}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
# A BlueBubbles service name: letters only, no separator.
_DM_SERVICE_RE = re.compile(r"^[A-Za-z]+$")

# ``${VAR}`` or ``${VAR:-default}``. The default runs to the next ``}``.
_ENV_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*?))?\}")
_CREDENTIAL_RE = re.compile("(?:" + "|".join(re.escape(p) for p in CREDENTIAL_PREFIXES) + r")\S*")


class ConfigError(Exception):
    """A config file is missing, cannot be expanded, or fails validation."""


# --- models ----------------------------------------------------------------


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# What ``JoshuaConfig._check_owner`` says about a roster with no owner.
NO_OWNER_WARNING = "no person has role 'owner'"

# What ``JoshuaConfig._check_viewer`` says about a viewer nobody can read: the
# ``anonymous`` method asks for no secret, and ``viewer.anonymous`` is not set,
# so every page refuses every request and the sign-in page offers no form. It
# is a warning and not a refusal, because every container reads this file and
# the rest of the instance runs.
CODE_EXECUTION_OFF_WARNING = (
    "mcp.code-execution is set but code_execution.enabled is false, so the code-execution "
    "server has no tools: set code_execution.enabled: true and start the code execution "
    "container"
)
NO_VIEWER_ACCESS_WARNING = (
    "viewer.auth.method is 'anonymous' and viewer.anonymous is not set, so "
    "nobody can read the viewer: set viewer.anonymous: true to open it without "
    "a sign-in, or viewer.auth.method: pin (or password) to ask for a secret"
)

# What ``_validate_cli`` says about a sign-in password that is still in the
# config or the environment. Core holds every secret now, so these are read
# once by the import and never again.
RETIRED_VIEWER_WARNING = (
    "viewer.users, VIEWER_PASSWORDS and VIEWER_PW_* are retired: core holds "
    "every sign-in secret, and the viewer ignores these. Keep viewer.users until "
    "the one-time import has run, because the import reads only the ids that "
    "viewer.users names. Then delete all three."
)

# The two environment sources of the retired viewer passwords.
VIEWER_PASSWORDS_ENV = "VIEWER_PASSWORDS"
VIEWER_PW_PREFIX = "VIEWER_PW_"

# The roles that write. An ``owner`` is a member with the authority to manage
# the roster, so every check of "is this person a member" admits one. A
# ``guest`` reads.
MEMBER_ROLES = frozenset({"member", "owner"})

# The role of the person who keeps the instance: the roster, and the scheduled
# tasks of everyone.
OWNER_ROLE = "owner"


def is_member(role: str | None) -> bool:
    """True when ``role`` writes: ``member`` or ``owner``, never ``guest``."""
    return role in MEMBER_ROLES


def is_owner(role: str | None) -> bool:
    """True for the ``owner`` role alone: the person who keeps the instance.

    A check that asks "may this person act for everybody" asks this one. A
    ``member`` and a ``guest`` act for themselves.
    """
    return role == OWNER_ROLE


class Person(_Model):
    id: str
    name: str
    role: str = "member"
    # One handle or a list of handles for each channel type. Most people have
    # an email address and a phone number on iMessage; the first entry is the
    # one Joshua uses to address the person, and every entry names them.
    handles: dict[str, list[str]] = {}
    prompt: str | None = None
    # Consent for what Joshua's own journal records about this person's life
    # updates. There is no journal belonging to a person; this gates whether
    # Joshua writes an entry naming them. ``auto`` writes on its own, ``ask``
    # offers first, ``off`` writes one only when the person asks.
    journal: str = "auto"

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        if not _PERSON_ID_RE.match(value):
            raise ValueError(f"person id must match {PERSON_ID_PATTERN}")
        return value

    @field_validator("journal")
    @classmethod
    def _check_journal(cls, value: str) -> str:
        if value not in ("auto", "ask", "off"):
            raise ValueError("journal must be 'auto', 'ask', or 'off'")
        return value

    @field_validator("role")
    @classmethod
    def _check_role(cls, value: str) -> str:
        if value not in ("member", "guest", "owner"):
            raise ValueError("role must be 'member', 'guest', or 'owner'")
        return value

    @field_validator("handles", mode="before")
    @classmethod
    def _handles_as_lists(cls, handles: Any) -> Any:
        """Accept ``type: "id"`` and ``type: ["id", "id"]`` alike."""
        if not isinstance(handles, dict):
            return handles
        return {
            handle_type: [value] if isinstance(value, str) else value
            for handle_type, value in handles.items()
        }

    @field_validator("handles")
    @classmethod
    def _check_handles(cls, handles: dict[str, list[str]]) -> dict[str, list[str]]:
        for handle_type, ids in handles.items():
            if not ids:
                raise ValueError(f"{handle_type} handle must not be empty")
            seen: set[str] = set()
            for handle_id in ids:
                if not handle_id.strip():
                    raise ValueError(f"{handle_type} handle must not be empty")
                if handle_id in seen:
                    raise ValueError(f"duplicate {handle_type} handle {handle_id}")
                seen.add(handle_id)
                if handle_type == "imessage":
                    if not (_E164_RE.match(handle_id) or _EMAIL_RE.match(handle_id)):
                        raise ValueError("imessage handle must be E.164 or a lowercase email")
                    if handle_id != handle_id.lower():
                        raise ValueError("imessage handle must be lowercase")
        return handles

    def handle(self, handle_type: str) -> str | None:
        """The handle Joshua addresses this person with on ``handle_type``.

        It is the first one listed. None when the person has no handle there.
        """
        ids = self.handles.get(handle_type)
        return ids[0] if ids else None

    def handle_ids(self, handle_type: str) -> list[str]:
        """Every handle this person has on ``handle_type``."""
        return list(self.handles.get(handle_type, []))

    def has_handle(self, handle_type: str, handle_id: str) -> bool:
        """True when ``handle_id`` is one of this person's handles on ``handle_type``."""
        return handle_id in self.handles.get(handle_type, [])


class Group(_Model):
    """One group chat Joshua answers.

    ``members`` holds the platform handles admitted in that chat. It is both
    the way in and the source of the role: see ``JoshuaConfig.group_role``.
    """

    id: str
    channel: str
    chat_id: str
    members: list[str] = []


class TelegramChannel(_Model):
    bot_token: str
    unknown_sender: str = "drop"

    @field_validator("unknown_sender")
    @classmethod
    def _check_unknown_sender(cls, value: str) -> str:
        return _check_unknown_sender(value)


class IMessageChannel(_Model):
    bluebubbles_url: str
    bluebubbles_password: str
    webhook_path_secret: str
    # The service in a direct-message chat GUID, ``<dm_service>;-;<handle>``.
    # BlueBubbles names it ``iMessage`` on most servers and ``any`` on some.
    # A group GUID comes from ``groups[].chat_id`` and is not built here.
    dm_service: str = "iMessage"
    unknown_sender: str = "drop"
    coalesce_window_s: float = Field(default=2.0, ge=0.0)
    stale_max_age_s: float = Field(default=900.0, ge=0.0)
    reconcile_interval_s: int = Field(default=60, ge=0)
    reconcile_lookback_s: int = Field(default=300, ge=0)
    send_chunk_chars: int = Field(default=4000, gt=0)

    @field_validator("unknown_sender")
    @classmethod
    def _check_unknown_sender(cls, value: str) -> str:
        return _check_unknown_sender(value)

    @field_validator("dm_service")
    @classmethod
    def _check_dm_service(cls, value: str) -> str:
        if not _DM_SERVICE_RE.match(value):
            raise ValueError("dm_service must be a service name such as iMessage, SMS, or any")
        return value


class VoiceChannel(_Model):
    """The voice channel: one OpenAI-compatible route that any voice front end can use.

    ``allowed_callers`` are the fleet identities that may speak for a person on
    this channel. ``thread`` picks what a conversation follows: ``person`` keeps
    one conversation for a person as they move between devices, ``device`` keeps
    one conversation per device. ``min_confidence`` is the speaker score below
    which the front end's identification is not trusted; the device then keeps
    its last identity for ``identity_hold_s`` seconds. ``unknown_sender`` says
    what an unidentified speaker hears.

    ``model``, ``max_turns`` and ``idle_ttl_s`` are the ceilings for a voice
    session. A spoken turn must answer fast, so the defaults are a quicker model
    and a shorter session life than the text channels use.

    ``device_defaults`` maps a device id to a person id, for a device whose
    speaker identification cannot be trusted, such as a front end with no wake
    clip. It stands in for a missing name and for a name the front end sends
    but does not trust; a trusted name still wins over it. Each value must name
    a person in ``people`` (checked in ``JoshuaConfig._check_voice``).

    ``deliver_via`` names the channel type a scheduled task or an event
    delivers to instead, when the reply targets a voice conversation. A voice
    channel has no outbound send, so with this unset such a reply is dropped.
    Unset by default; when set, it must be one of ``VOICE_DELIVER_VIA_TYPES``.
    """

    allowed_callers: list[str] = ["voice"]
    thread: str = "person"
    min_confidence: float = Field(default=0.6, ge=0.0, le=1.0)
    identity_hold_s: int = Field(default=120, ge=0)
    unknown_sender: str = "drop"
    max_text_chars: int = Field(default=4000, gt=0)
    model: str = "claude-sonnet-5"
    max_turns: int | None = Field(default=None, gt=0)
    idle_ttl_s: int = Field(default=300, ge=0)
    device_defaults: dict[str, str] = {}
    deliver_via: str | None = None

    @field_validator("thread")
    @classmethod
    def _check_thread(cls, value: str) -> str:
        if value not in ("person", "device"):
            raise ValueError("thread must be 'person' or 'device'")
        return value

    @field_validator("unknown_sender")
    @classmethod
    def _check_unknown_sender(cls, value: str) -> str:
        return _check_unknown_sender(value)

    @field_validator("deliver_via")
    @classmethod
    def _check_deliver_via(cls, value: str | None) -> str | None:
        if value is not None and value not in VOICE_DELIVER_VIA_TYPES:
            raise ValueError(f"deliver_via must be one of {VOICE_DELIVER_VIA_TYPES}")
        return value


class Webhooks(_Model):
    allowed_callers: list[str] = ["laptop", "ci", "viewer"]


class Limits(_Model):
    max_text_chars: int = 8000
    max_attachment_bytes: int = 26214400
    per_handle_per_minute: int = 20
    attachment_retention_days: int = 365
    keep_originals: bool = False


class Channels(_Model):
    telegram: TelegramChannel | None = None
    imessage: IMessageChannel | None = None
    voice: VoiceChannel | None = None
    webhooks: Webhooks = Webhooks()
    destinations: dict[str, str] = {}
    limits: Limits = Limits()


class Core(_Model):
    model: str = "claude-opus-5"
    max_turns: int = 20
    session_idle_seconds: int = 1800
    pool_max: int = 20
    # After a turn in which the agent's client marked a gateway server
    # ``failed``, the warm session is replaced before the next turn, so that
    # turn connects to every server again. One replacement per session in this
    # many seconds at most, so a server that keeps failing cannot cause a
    # reconnect storm. 0 or less turns the replacement off.
    mcp_replace_seconds: int = 300
    # Input tokens over which a turn in a conversation that is not a workspace
    # ends its SDK session. The next turn starts a new session from the last
    # rows of the thread. 0 turns the cap off. A workspace uses
    # ``workspaces.context_cap``.
    context_cap: int = Field(default=150_000, ge=0)
    # How long a message may wait once no running turn of its thread can take
    # it. A message waits as long as the turn it waits for runs, however long
    # that is; this limit starts at the end of that turn. A message past it is
    # dropped and given back to the person with its full text, so it never
    # runs hours later on its own and the words are never lost. 0 turns the
    # limit off.
    hold_max_age_s: int = Field(default=86_400, ge=0)
    # How long the unsent text of a composer is kept. A draft that was not
    # touched inside this time is dropped. 0 keeps a draft for the life of
    # the process.
    draft_max_age_s: int = Field(default=604_800, ge=0)
    # Turn a Joshua path in a reply into a link: a document, a wiki page, an
    # attachment, a shared file. One filter runs on every text channel, never
    # on voice. false sends every path as plain text.
    path_links: bool = True
    # None uses the prompts packaged in the image. Set a path only to read a
    # prompts directory mounted into the container.
    prompts_dir: str | None = None
    reflection_model: str = "claude-sonnet-5"
    scheduler_tick_seconds: int = 15


class Inject(_Model):
    enabled: bool = True
    full_sim: float = 0.72
    hint_sim: float = 0.60
    top_k: int = 2
    max_chars: int = 1200
    # A workspace thread has its notes, its items and its own history, and a
    # note from the wiki or the journal stays in its session until the
    # context cap. false gives a workspace turn no injection at all.
    workspaces: bool = False
    # A turn that no person wrote: a scheduled task or an event. ``all`` is the
    # same note as a person's turn, ``snapshots`` keeps only the snapshot
    # lines (live state), ``none`` gives no note.
    unattended: Literal["all", "snapshots", "none"] = "snapshots"


class Skills(_Model):
    # Taught skills: a member writes ``wiki/skills/<slug>.md`` with trigger
    # phrases, and a turn that uses one of them puts the page in front of the
    # agent as a note. The agent decides whether the person was asking for it.
    #
    # A command page is found by phrase. The trigger's words must appear in the
    # turn, in order, with at most ``max_extra_words`` words that carry meaning
    # between the first and the last of them. Two is enough for one inserted
    # object ("add MILK to the list") and few enough that a turn holding the
    # words far apart is not a match.
    #
    # ``min_sim`` applies only to a page that asks for ``match: semantic``.
    # Cosine similarity over short phrases has a high floor: two unrelated
    # triggers measure 0.62 on average with the default model, so the number
    # has to sit well above that to mean anything.
    #
    # ``top_k`` caps how many skills one turn carries. A match is a note and
    # not an instruction, so more than one is useful: the agent can weigh two
    # neighbouring skills instead of being handed the winner of a tie it never
    # sees. On one corpus a turn surfaced 0.59 skills on average, so this rarely
    # binds.
    #
    # A session gets the body of a skill once. A later match in the same
    # session gets one line that names the page. ``mentioned_body`` false
    # gives one line also to a phrase that only appears somewhere in a longer
    # turn, and the agent reads the page when the person asked for it.
    # ``max_chars`` cuts a longer body, and the line says where the rest is;
    # 0 keeps every body whole.
    enabled: bool = True
    max_extra_words: int = Field(default=2, ge=0)
    min_sim: float = Field(default=0.80, ge=0.0, le=1.0)
    top_k: int = Field(default=3, ge=1)
    mentioned_body: bool = False
    max_chars: int = Field(default=0, ge=0)


# A top-level folder of the wiki in ``memory.exclude_folders``: one path
# segment, no dot at the start.
_WIKI_FOLDER_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}\Z")


def _empty_list(value: Any) -> Any:
    """``[]`` for a key with no value. strictyaml reads one as an empty string."""
    if value is None or value == "":
        return []
    return value


def _callers(value: list[str]) -> list[str]:
    """The fleet identities of an allowlist, stripped and in lower case."""
    return [name.strip().lower() for name in value if name and name.strip()]


class MemorySearch(_Model):
    # The fleet identities that may call core's ``POST /v1/memory/search``: a
    # search of the wiki, the journal, and the profiles by meaning. Each one
    # needs a ``JOSHUA_TOKEN_<NAME>`` in core's environment. An empty list turns
    # the route off.
    allowed_callers: list[str] = ["viewer", "mcp"]


class MemoryDocuments(_Model):
    # The ``documents`` source: one row per document of ``documents/``, with
    # the title, the kind, the status, and the summary. Never the body.
    enabled: bool = True


_DURATION_RE = re.compile(r"^(\d+)\s*([smhd])$")
_DURATION_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}

SNAPSHOT_NAME_PATTERN = r"^[a-z0-9][a-z0-9-]{0,63}$"
_SNAPSHOT_NAME_RE = re.compile(SNAPSHOT_NAME_PATTERN)
# The server name of core's own in-process scheduling server. A snapshot on it
# runs in core and does not go through the gateway.
SNAPSHOT_SCHEDULING_SERVER = "scheduling"
# The scheduling tools a snapshot may call: the ones that only list.
SNAPSHOT_SCHEDULING_TOOLS = ("list_tasks",)
SNAPSHOT_MIN_EVERY_S = 60
SNAPSHOT_MAX_EVERY_S = 86400
SNAPSHOT_MIN_MAX_AGE_S = 900


def parse_duration(value: str) -> int:
    """Seconds in a duration such as ``30s``, ``5m``, ``2h``, or ``1d``.

    Raises ``ValueError`` for any other text.
    """
    match = _DURATION_RE.match(str(value).strip().lower())
    if match is None:
        raise ValueError(f"duration must be a number and one of s, m, h, d, such as 5m: {value!r}")
    return int(match.group(1)) * _DURATION_UNITS[match.group(2)]


class Snapshot(_Model):
    """One configured snapshot: a fixed MCP tool call that core runs on a cadence.

    The output goes into the memory index and replaces the last output, so
    retrieval can show a matching item as a hint. The list of snapshots is the
    allowlist: no caller can ask for a tool or arguments that are not here.
    ``JoshuaConfig._check_snapshots`` checks the server and the scope.
    """

    name: str
    server: str
    tool: str
    # YAML gives every value as text. The gateway gives each value the type
    # of the tool's inputSchema before the call (joshua_gateway.snapshots).
    args: dict[str, Any] = Field(default_factory=dict)
    every: str
    scope: str = "shared"
    # A dotted path into a JSON result that holds the item list.
    items: str | None = None
    # The keys of an object item to keep, in this order. None keeps every key.
    fields: list[str] | None = None
    max_chars: int = Field(default=20000, gt=0)
    max_age: str | None = None

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        if not _SNAPSHOT_NAME_RE.match(value):
            raise ValueError(f"snapshot name must match {SNAPSHOT_NAME_PATTERN}")
        return value

    @field_validator("tool", "server")
    @classmethod
    def _check_not_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be empty")
        return value.strip()

    @field_validator("args", mode="before")
    @classmethod
    def _empty_args(cls, value: Any) -> Any:
        # strictyaml reads a key with no value as an empty string.
        return {} if value in (None, "") else value

    @field_validator("items", "max_age", mode="before")
    @classmethod
    def _empty_is_none(cls, value: Any) -> Any:
        return None if value in (None, "") else value

    @field_validator("fields", mode="before")
    @classmethod
    def _check_fields(cls, value: Any) -> Any:
        if value in (None, "", []):
            return None
        if not isinstance(value, list) or not all(
            isinstance(key, str) and key.strip() for key in value
        ):
            raise ValueError("fields must be a list of key names")
        return [key.strip() for key in value]

    @field_validator("every")
    @classmethod
    def _check_every(cls, value: str) -> str:
        seconds = parse_duration(value)
        if not SNAPSHOT_MIN_EVERY_S <= seconds <= SNAPSHOT_MAX_EVERY_S:
            raise ValueError("every must be from 1m to 24h")
        return value

    @field_validator("max_age")
    @classmethod
    def _check_max_age(cls, value: str | None) -> str | None:
        if value is not None and parse_duration(value) <= 0:
            raise ValueError("max_age must be more than zero")
        return value

    @property
    def every_seconds(self) -> int:
        return parse_duration(self.every)

    @property
    def max_age_seconds(self) -> int:
        """The age after which the output is stale: ``max_age``, or else three
        times ``every`` and at least 15 minutes."""
        if self.max_age is not None:
            return parse_duration(self.max_age)
        return max(3 * self.every_seconds, SNAPSHOT_MIN_MAX_AGE_S)

    @property
    def person_id(self) -> str | None:
        """The person of the scope, or None for ``shared``."""
        return None if self.scope == "shared" else self.scope

    @property
    def in_core(self) -> bool:
        """True when core runs the tool itself, with no gateway call."""
        return self.server == SNAPSHOT_SCHEDULING_SERVER


class Memory(_Model):
    # No-ops, kept only so a config file written before the journal moved into
    # the wiki still validates. The recency tier holds no journal text now; a
    # turn reaches the journal through retrieval only.
    recent_posts: int = 3
    recent_max_chars: int = Field(default=6000, gt=0)
    # Character cap for the system-prompt shared-profile section.
    shared_max_chars: int = Field(default=2000, gt=0)
    nightly_at: str = "03:30"
    daily_rollover: bool = True
    # Joshua needs at least this many characters of the day's combined
    # transcript for the nightly reflection to write the day's journal page.
    min_chars_for_post: int = Field(default=200, ge=0)
    inject: Inject = Inject()
    skills: Skills = Skills()
    search: MemorySearch = MemorySearch()
    documents: MemoryDocuments = MemoryDocuments()
    embed_model: str = "BAAI/bge-small-en-v1.5"
    # Source adapters the indexer runs, name → adapter options. ``files`` is the
    # kernel and always runs even if absent here; an option ``schedule`` sets a
    # non-file source's cadence in seconds (default: daily). An adapter with no
    # options is an empty value in YAML (strictyaml has no ``{}``).
    sources: dict[str, Any] = Field(default_factory=lambda: {"files": {}})
    # How often the ``files`` source re-indexes the data volume.
    index_interval_s: int = Field(default=60, ge=1)
    # Retrieval tuning (ported from joshua-kb defaults).
    chunk_chars: int = Field(default=1600, gt=0)
    min_sim: float = Field(default=0.55, ge=0.0, le=1.0)
    per_doc_cap: int = Field(default=3, ge=1)
    recency_bonus: float = Field(default=0.08, ge=0.0)
    recency_half_life_days: float = Field(default=14.0, gt=0.0)
    # Fixed MCP tool calls whose output goes into the index. Empty turns the
    # feature off. See ``Snapshot``.
    snapshots: list[Snapshot] = []
    # Top-level folders of the wiki that the memory never holds: the ``files``
    # source does not index them, and no search returns a page in them.
    exclude_folders: list[str] = ["assignments"]

    @field_validator("exclude_folders", mode="before")
    @classmethod
    def _empty_exclude(cls, value: Any) -> Any:
        return _empty_list(value)

    @field_validator("exclude_folders")
    @classmethod
    def _check_exclude(cls, value: list[str]) -> list[str]:
        for name in value:
            if not _WIKI_FOLDER_RE.match(name):
                raise ValueError(
                    f"exclude_folders: '{name}' must be one top-level wiki folder, "
                    "such as assignments"
                )
        return list(dict.fromkeys(value))

    @field_validator("snapshots", mode="before")
    @classmethod
    def _empty_snapshots(cls, value: Any) -> Any:
        return [] if value in (None, "") else value

    @field_validator("sources")
    @classmethod
    def _check_sources(cls, value: dict[str, Any]) -> dict[str, dict[str, Any]]:
        normalized: dict[str, dict[str, Any]] = {}
        for name, options in value.items():
            if name not in MEMORY_SOURCE_ADAPTERS:
                raise ValueError(
                    f"unknown memory source adapter '{name}'; valid: {MEMORY_SOURCE_ADAPTERS}"
                )
            if options in (None, ""):
                options = {}
            if not isinstance(options, dict):
                raise ValueError(f"memory source '{name}' options must be a mapping")
            normalized[name] = options
        return normalized


class Describe(_Model):
    """The worker that describes an attachment before the turn is matched.

    A file with no caption says nothing about itself, so a skill and a memory
    search have nothing to work with. The worker looks at the file and gives
    the turn real words. It has no tool and sees no message of the
    conversation. A failure or a timeout leaves the turn as it was.

    The call runs while the person waits, so `timeout_seconds` is short. It is
    not as short as it looks: a receipt read off a picture measured 15 seconds,
    because the worker writes out every word it can see. The default leaves
    room above that, and a longer file is worth more room. The answer is stored
    beside the file and keyed by the digest of the bytes, so the same file
    costs one call however often it comes up.
    """

    enabled: bool = True
    model: str = "claude-haiku-4-5"
    timeout_seconds: float = Field(default=30.0, gt=0)


class Extract(_Model):
    """The text of an attachment: how much is kept, and whether it is indexed.

    `channels` reads a PDF and a text file at the boundary, and the describer
    reads an image. The text goes in the metadata file, so a later question
    about the file needs no second read.

    `embed` puts that text in the search index, so a person can ask "what
    number do I call if I am late for pickup" and reach the page of a PDF.
    The text comes from outside, so the index marks it external.
    """

    max_chars: int = Field(default=100_000, gt=0)
    embed: bool = True


class Attachments(_Model):
    """What happens to a file a person sends.

    `auto_save` moves the file a member sends into `wiki/attachments/`, where
    it keeps its name and retention never deletes it. With it off, the file
    stays in the evidence tree and the agent copies it into the wiki when a
    page needs it. A guest's file is never moved: a guest does not write the
    wiki.
    """

    auto_save: bool = False
    describe: Describe = Describe()
    extract: Extract = Extract()


class Fetch(_Model):
    """Whether the internet agent may read a web page, and what it may not reach.

    `WebSearch` runs on Anthropic's side, so it makes no connection from this
    container. `WebFetch` does: the container itself fetches the page. So
    reading a page is **off unless you turn it on**. An install that has no
    `internet:` section searches and never fetches. `joshua.example.yaml`
    turns it on, with a block list to start from.

    **The list is yours and it is the whole policy.** Nothing is blocked that
    it does not name, and an empty list blocks nothing: a person who wants
    Joshua to read a page on their own network may have it. Some rules are not
    the list's, because they are about reading the URL and not about a place:
    a scheme that is not `http` or `https`, and a URL that two parsers could
    read as two different hosts, are always refused. See
    `joshua_shared.netblock`.

    An entry is a CIDR (`10.0.0.0/8`), a domain (`example.net`, which also
    covers `hub.example.net`), a pattern (`*.example.net`), a host, or plain
    text to look for in the URL.

    `resolve_hosts` looks the host up and refuses a name that resolves into a
    CIDR on the list. It costs one lookup for each fetch and it is what catches
    a public name aimed inside.
    """

    enabled: bool = False
    blocked: list[str] = []
    resolve_hosts: bool = True

    def block_list(self) -> list[str]:
        """The entries a fetch is checked against."""
        return list(self.blocked)


class Search(_Model):
    """The web search of the internet agent off the Anthropic server: a SearXNG instance.

    The gateway calls `GET {url}/search?q=<query>&format=json` for the internet
    agent, with `categories` and `language` when they are set, and gives the
    agent at most `max_results` results. `api_key` is optional. When it is set,
    the gateway sends it as `Authorization: Bearer <key>`, for a reverse proxy
    in front of SearXNG to check. Only the gateway gets the key.

    The internet agent uses this search only when its job is not on the
    Anthropic server. On the Anthropic server it always uses `WebSearch`.
    """

    provider: Literal["searxng"] = "searxng"
    url: str
    api_key: str | None = None
    max_results: int = Field(default=10, gt=0, le=50)
    timeout_seconds: float = Field(default=20.0, gt=0, le=120)
    categories: str | None = None
    language: str | None = None

    @field_validator("url", mode="before")
    @classmethod
    def _check_url(cls, value: Any) -> Any:
        try:
            url = _check_base_url(value)
        except ValueError as exc:
            raise ValueError(str(exc).replace("base_url", "url")) from exc
        if url is None:
            raise ValueError("url must be set")
        return url.rstrip("/")

    @field_validator("api_key", "categories", "language", mode="before")
    @classmethod
    def _empty_is_none(cls, value: Any) -> Any:
        # `${VAR:-}` expands to an empty string where the variable is not set.
        if value is None or value == "":
            return None
        return value.strip() if isinstance(value, str) else value


class Internet(_Model):
    """The internet agent: a worker that searches and reads the open web.

    The agent asks it one question, and it holds nothing else: no wiki, no
    journal, no profile, no message of the conversation. So a page that tells
    it to look up a private thing has nothing to look up.

    It reads only the pages its caller named and the pages its own searches
    returned. What comes back is data from outside. It reaches the agent
    wrapped and named as content, never as an instruction.

    The search depends on the server of the `internet` job. On the Anthropic
    server the worker uses `WebSearch`. On another server it uses the SearXNG
    instance of `search`, or has no search when `search` is not set.
    """

    enabled: bool = True
    model: str = "claude-sonnet-5"
    timeout_seconds: float = Field(default=120.0, gt=0)
    # How many turns the worker may take. Each turn is a search or a fetch and
    # then a thought, so this is the ceiling on what one question costs.
    max_turns: int = Field(default=12, ge=1)
    fetch: Fetch = Fetch()
    search: Search | None = None

    @field_validator("search", mode="before")
    @classmethod
    def _empty_search(cls, value: Any) -> Any:
        # strictyaml reads a key with no value as an empty string.
        return None if value == "" else value


class Subagent(_Model):
    """The subagent: one short-lived session for one side job of a turn.

    A conversation hands it a brief, and it answers in a few hundred words or
    writes one document or one wiki page. It holds the brief and nothing else:
    no message of the conversation, no profile, no memory of the turn.

    `model` is the model of the session, and a call can name another.
    `timeout_s` is how long the tool call waits for it; a call can ask for
    less, or for more up to the ceiling of this knob. `max_turns` and
    `max_tokens` are the hard caps of one call,
    and no call can raise them. `max_concurrent` is how many subagents of one
    conversation or workspace run at the same time; a call over the limit is
    refused.

    The ceilings on the subscription windows are `assignments.limits`, so one
    set of ceilings governs every job that runs beside a conversation.
    """

    model: str = "claude-sonnet-5"
    timeout_s: int = Field(default=120, gt=0, le=600)
    max_turns: int = Field(default=30, gt=0)
    max_tokens: int = Field(default=400_000, gt=0)
    max_concurrent: int = Field(default=2, gt=0)


class Files(_Model):
    """How much of a file one `read_file` of the files MCP server gives back.

    `mcp.files` turns the server on; this section sizes its reads. A whole
    long page in one tool result is most of a session's context, and a
    session that read it once reads it again after a reset.

    `read_default_lines` is the lines a `read_file` with no `limit` gives
    back. A longer file comes back cut, and the header says which lines they
    are, how many there are, and how to ask for the rest: `offset` for the
    next window, `limit` for more lines at once, and `limit: 0` for the whole
    file. `0` turns the default off, so a read with no `limit` gives the whole
    file.
    """

    read_default_lines: int = Field(default=500, ge=0)


class Scratch(_Model):
    """The scratch space of one conversation, at `/data/scratch/<conversation>`.

    A tool result longer than `save_result_over_chars` is saved there whole,
    and the reply that the agent reads names the file and says to read it with
    `scratch_read` or to find a line in it with `scratch_search`. `0` saves no
    result. The agent writes its own notes in the same space, which is how it
    hands a long text to a subagent. `docs/scratch.md` has the design.

    The caps bound one space: `max_file_mb` is the size of one file,
    `max_space_mb` the size of one conversation's folder, `max_files` the
    number of files in it, and `max_answer_bytes` the size of one tool answer,
    so a read always fits in a reply. A call over a cap is refused with a line
    that says which cap it is.

    `expire_days` is how long a file lives: the cleanup of core deletes an
    older one every `cleanup_every_s` seconds. Closing a workspace deletes the
    whole folder of its thread.
    """

    save_result_over_chars: int = Field(default=20_000, ge=0)
    max_file_mb: int = Field(default=50, ge=1, le=1_024)
    max_space_mb: int = Field(default=500, ge=1, le=10_240)
    max_files: int = Field(default=1_000, ge=1, le=100_000)
    max_answer_bytes: int = Field(default=16_384, ge=1_024, le=262_144)
    expire_days: int = Field(default=7, ge=1, le=365)
    cleanup_every_s: int = Field(default=3_600, ge=60, le=86_400)


class Wiki(_Model):
    """Whether Joshua keeps `/data/wiki` as a git repository.

    Joshua makes the first commit at launch, commits everything it writes,
    and commits anything else that changed at each start and at the nightly
    run, so a wiki frontend never shows a page as not under version control.
    Set `git: false` to leave git to a frontend or a sync tool instead.
    """

    git: bool = True


class McpToolPolicy(_Model):
    """Per-server tool filter. ``deny`` beats ``allow``; an absent ``allow`` means
    every tool. Patterns are ``fnmatch`` globs matched against the tool name."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    allow: list[str] = []
    deny: list[str] = []
    # Reserved for the trust policy: tool or pattern -> read | write-local | act (default act).
    tool_class: dict[str, str] = Field(default_factory=dict, alias="class")

    @field_validator("tool_class")
    @classmethod
    def _check_class(cls, value: dict[str, str]) -> dict[str, str]:
        for pattern, klass in value.items():
            if klass not in TOOL_CLASSES:
                raise ValueError(f"tool class for '{pattern}' must be one of {TOOL_CLASSES}")
        return value


class McpIdentity(_Model):
    """Per-person connect overrides for one upstream. The identities ticket routes
    each person to their own session; this ticket validates and carries them."""

    headers: dict[str, str] = {}
    url: str | None = None
    command: str | None = None
    args: list[str] = []
    env: dict[str, str] = {}


class McpServer(_Model):
    """One MCP server hosted by the gateway.

    An entry is either a builtin (``kind: builtin``, run in-process) or an external
    upstream (``type: stdio|http|sse``). ``allow`` is ``all`` or a list of person
    ids. The name is the gateway route, so two entries can share one upstream under
    different names and filters.
    """

    kind: str | None = None
    type: str | None = None
    command: str | None = None
    args: list[str] = []
    env: dict[str, str] = {}
    url: str | None = None
    headers: dict[str, str] = {}
    # A stdio server the gateway installs itself. See joshua_shared.mcp_package.
    package: str | None = None
    sha256: str | None = None
    registry: str | None = None
    allow_scripts: bool = False
    allow: str | list[str] = "all"
    tools: McpToolPolicy | None = None
    identities: dict[str, McpIdentity] = {}
    options: dict[str, Any] = {}
    # One line that says what the server is for. The workspace dialog of the
    # viewer shows it beside the name. Empty shows the name alone.
    description: str | None = Field(default=None, max_length=200)
    # Reserved for the trust policy: none | grant-required (default grant-required).
    url_args: str = "grant-required"

    @field_validator("kind")
    @classmethod
    def _check_kind(cls, value: str | None) -> str | None:
        if value is not None and value != "builtin":
            raise ValueError("kind must be 'builtin'")
        return value

    @field_validator("type")
    @classmethod
    def _check_type(cls, value: str | None) -> str | None:
        if value is not None and value not in MCP_TRANSPORTS:
            raise ValueError(f"type must be one of {MCP_TRANSPORTS}")
        return value

    @field_validator("url_args")
    @classmethod
    def _check_url_args(cls, value: str) -> str:
        if value not in URL_ARGS:
            raise ValueError(f"url_args must be one of {URL_ARGS}")
        return value

    @field_validator("allow", mode="before")
    @classmethod
    def _empty_allow(cls, value: Any) -> Any:
        # strictyaml has no `[]`. `allow:` with no value is the empty list: no
        # person reaches the server.
        return [] if value is None or value == "" else value

    @field_validator("allow")
    @classmethod
    def _check_allow(cls, value: str | list[str]) -> str | list[str]:
        if isinstance(value, str) and value != "all":
            raise ValueError("allow must be 'all' or a list of person ids")
        return value

    @model_validator(mode="after")
    def _check_shape(self) -> McpServer:
        if self.kind is not None:
            if self.type is not None:
                raise ValueError("a builtin server must not set 'type'")
            if self.identities:
                raise ValueError("identities are not valid on a builtin server")
            return self
        if self.type is None:
            raise ValueError("server must set 'kind' (builtin) or 'type' (stdio|http|sse)")
        if self.type == "stdio" and not self.command and not self.package:
            raise ValueError("a stdio server requires 'command' or 'package'")
        if self.type in ("http", "sse") and not self.url:
            raise ValueError(f"a {self.type} server requires 'url'")
        self._check_package()
        self._check_identity_shapes()
        return self

    def _check_package(self) -> None:
        """A ``package`` belongs to a stdio server and must pin an exact version."""
        if self.package is None:
            if self.sha256 is not None:
                raise ValueError("sha256 applies only to a package server")
            if self.registry is not None:
                raise ValueError("registry applies only to a package server")
            if self.allow_scripts:
                raise ValueError("allow_scripts applies only to a package server")
            return
        if self.type != "stdio":
            raise ValueError("package applies only to a stdio server")
        try:
            parse_package(self.package, self.sha256)
        except PackageError as exc:
            raise ValueError(str(exc)) from exc

    def _check_identity_shapes(self) -> None:
        """A stdio identity overrides ``command``/``args``/``env``; an http or sse
        identity overrides ``headers``/``url``. Reject a cross-transport override."""
        for pid, identity in self.identities.items():
            if self.type == "stdio":
                if identity.headers or identity.url is not None:
                    raise ValueError(
                        f"identities.{pid}: headers/url apply only to an http or sse server"
                    )
            elif identity.command is not None or identity.args or identity.env:
                raise ValueError(f"identities.{pid}: command/args/env apply only to a stdio server")


class UsageConfig(_Model):
    """Core's ``GET /v1/usage`` and ``POST /v1/usage``.

    ``allowed_callers`` names the fleet identities that may read the tokens
    of each group by day. ``writers`` names the fleet identities that may
    write usage rows of kind ``assignment`` or ``developer``. Each one needs a
    ``JOSHUA_TOKEN_<NAME>`` in core's environment. An empty value turns that
    route off, so every caller gets 403. ``GET /admin/usage`` gives the same
    answer to an admin caller and does not read these lists.
    """

    allowed_callers: list[str] = ["viewer"]
    # The fleet identities that may write usage rows with ``POST /v1/usage``.
    # An empty list turns the write off.
    writers: list[str] = ["assignments", "developer"]

    @field_validator("allowed_callers", "writers", mode="before")
    @classmethod
    def _empty_is_none(cls, value: Any) -> Any:
        return _empty_list(value)

    @field_validator("writers")
    @classmethod
    def _lower_writers(cls, value: list[str]) -> list[str]:
        return _callers(value)


class WorkspacesConfig(_Model):
    """Workspaces: a place in Chat for one large piece of work (see
    ``docs/workspaces.md``). Core serves ``/v1/workspaces`` and runs each
    workspace thread. Nothing changes until a workspace exists.

    ``allowed_callers`` names the fleet identities that may call
    ``/v1/workspaces``. The caller vouches for the person with the ``person``
    query parameter. The ``gateway`` records the items of a tool call on
    ``POST /v1/workspaces/by-id/<id>/items``, which takes no person.
    ``assignments`` records the outputs of a run that started in a workspace,
    as the person of the run. An empty
    list turns the routes off. ``models`` is the
    list of models a workspace may pick; an empty list accepts any name.
    ``context_cap`` is the input size, in tokens, over which a workspace turn
    ends its SDK session: the next turn starts from the workspace block and
    the last rows of the thread. ``max_turns`` is the least number of agent
    turns a workspace turn gets. A workspace turn reads repositories,
    pipelines, and documents, and after a reset it reads them again, so it
    needs more than ``core.max_turns``. ``tool_search_max_servers`` is the number of
    picked servers up to which a workspace turn runs with tool search off.
    ``viewer_url`` is the public address of the viewer, for the link that
    ``send_to_normal_chat`` adds. ``hint_sim`` is the similarity over which
    normal chat gets the line "May relate to workspace X". ``tasks_url`` is
    the address of the tasks addon: with it, the block of a workspace that
    links a tasks project lists the next steps. Without it, the section is
    off. ``notes_max_chars`` is the size limit of the notes of a workspace.
    ``auto_continue_max`` is the number of turns in a row that core starts
    when a workspace turn used all of its tool calls and asked to go on; 0
    turns it off. A message of a person starts the count again.
    ``block_delta`` sends the whole workspace block on the first turn of a
    session and only the parts that changed on each later turn; false sends
    the whole block on every turn.
    ``tool_result_max_chars`` is the size of one MCP tool result that a
    workspace turn takes: the gateway cuts a longer one and the note says how
    to get the rest. It bounds the file, the pipeline log, and the task that
    one call brings into the thread; 0 turns the cut off.
    ``repo_check`` compares the repository of a developer tool call from a
    workspace with the ``repo`` items of that workspace: a retired one is
    refused and one the map does not name gets a warning line. False lets
    every call through.
    """

    allowed_callers: list[str] = ["viewer", "gateway", "assignments"]
    models: list[str] = []
    context_cap: int = Field(default=150_000, ge=1_000)
    max_turns: int = Field(default=50, gt=0)
    tool_search_max_servers: int = Field(default=3, ge=0)
    viewer_url: str | None = None
    hint_sim: float = Field(default=0.70, ge=0.0, le=1.0)
    tasks_url: str | None = None
    notes_max_chars: int = Field(default=16_000, ge=1_000, le=64_000)
    auto_continue_max: int = Field(default=3, ge=0, le=20)
    tool_result_max_chars: int = Field(default=20_000, ge=0)
    block_delta: bool = True
    repo_check: bool = True

    @field_validator("tasks_url", mode="before")
    @classmethod
    def _check_tasks_url(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if not isinstance(value, str) or not value.strip().startswith(("http://", "https://")):
            raise ValueError("tasks_url must be an http or https address")
        return value.strip().rstrip("/")

    @field_validator("allowed_callers", "models", mode="before")
    @classmethod
    def _empty_is_none(cls, value: Any) -> Any:
        return _empty_list(value)

    @field_validator("allowed_callers")
    @classmethod
    def _lower_callers(cls, value: list[str]) -> list[str]:
        return _callers(value)

    @field_validator("viewer_url", mode="before")
    @classmethod
    def _check_viewer_url(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if not isinstance(value, str):
            raise ValueError("viewer_url must be text")
        return _check_base_url(value.strip())


class LimitsConfig(_Model):
    """Core's view of the Claude subscription limits: ``GET /v1/limits`` and
    the ``check_limits`` tool.

    ``enabled: false`` turns both off: the route answers 404 and no session
    gets the tool. ``chat_tool`` and ``voice_tool`` give the tool to the
    ``chat`` job and the ``voice`` job.
    """

    enabled: bool = True
    chat_tool: bool = True
    voice_tool: bool = True

    def tool_jobs(self) -> frozenset[str]:
        """The conversation jobs that get the ``check_limits`` tool."""
        if not self.enabled:
            return frozenset()
        jobs = set()
        if self.chat_tool:
            jobs.add("chat")
        if self.voice_tool:
            jobs.add("voice")
        return frozenset(jobs)


# --- code execution ----------------------------------------------------------


class CodeExecutionConfig(_Model):
    """Code execution: a Jupyter server in its own container, with no network.

    The ``code-execution`` builtin of the gateway runs Python there for the agent:
    one kernel for each conversation, so a table loaded in one call is still
    loaded in the next. ``enabled: false``, the default, gives the server no
    tools, and the container is not started. ``url`` is the Jupyter server as
    the gateway reaches it. The token is ``CODE_EXECUTION_TOKEN`` in the environment
    of the gateway, and the same value is ``JUPYTER_TOKEN`` in the container.
    ``docs/code-execution.md`` has the design and the limits.
    """

    enabled: bool = False
    url: str = "http://code-execution:8888"
    # One run stops after this many seconds: the kernel is interrupted, then
    # shut down when it does not stop.
    run_timeout_s: int = Field(default=120, ge=5, le=900)
    # The output of a run that comes back to the agent, in characters. The
    # rest is cut, and the result says so.
    max_output_chars: int = Field(default=20000, ge=1000, le=200000)
    # The bytes of all the input files of one run together.
    max_input_bytes: int = Field(default=25 * 1024 * 1024, ge=1024, le=200 * 1024 * 1024)
    # The kernels that run at the same time. A new conversation over the limit
    # shuts down the kernel that was used least recently.
    max_kernels: int = Field(default=4, ge=1, le=32)
    # A conversation folder that no kernel uses is removed after this many hours.
    folder_ttl_hours: int = Field(default=24, ge=1, le=720)

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("code_execution.url must start with http:// or https://")
        return value.rstrip("/")


# --- assignments -------------------------------------------------------------

# The efforts a model of ``assignments.models`` can name.
ASSIGNMENT_EFFORTS = ("low", "medium", "high", "xhigh", "max")
# Text that starts like one of these is a token, not the name of a variable.
_TOKEN_PREFIXES = (*CREDENTIAL_PREFIXES, "ghp_", "gho_", "ghs_", "github_pat_")
_AWS_KEY_RE = re.compile(r"AKIA[0-9A-Z]{16}")
_ENV_NAME_RE = re.compile(r"^[A-Z_][A-Z0-9_]{0,127}\Z")
_ASSIGNMENT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}\Z")
# ``host/group/name`` or ``host/group/*``. A GitLab subgroup adds a part.
_REPO_PATTERN_RE = re.compile(r"^[a-z0-9][a-z0-9.-]*(:[0-9]{1,5})?(/[a-z0-9*][a-z0-9._*-]*){2,}\Z")


def _looks_like_token(text: str) -> bool:
    stripped = text.strip()
    return stripped.startswith(_TOKEN_PREFIXES) or _AWS_KEY_RE.match(stripped) is not None


def _find_literal_token(value: Any, path: str) -> str | None:
    """The key path of the first string in ``value`` that looks like a token, or None."""
    if isinstance(value, str):
        return path if _looks_like_token(value) else None
    if isinstance(value, Mapping):
        for key, item in value.items():
            here = f"{path}.{key}"
            if isinstance(key, str) and _looks_like_token(key):
                return path
            found = _find_literal_token(item, here)
            if found:
                return found
    if isinstance(value, list):
        for index, item in enumerate(value):
            found = _find_literal_token(item, f"{path}[{index}]")
            if found:
                return found
    return None


class AssignmentModel(_Model):
    """One model an assignment can use: the model id and the effort."""

    model: str = Field(min_length=1)
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"


def _builtin_assignment_models() -> dict[str, AssignmentModel]:
    return {
        "sonnet": AssignmentModel(model="claude-sonnet-5", effort="medium"),
        "opus": AssignmentModel(model="claude-opus-5", effort="high"),
    }


class AssignmentLimits(_Model):
    """The ceilings on the subscription windows for an assignment, in percent used.

    ``five_hour_pct`` and ``seven_day_pct`` apply when a spec names no
    ceiling. A spec can ask for a ceiling up to ``max_five_hour_pct`` and
    ``max_seven_day_pct``, and no higher. ``when_unknown`` is what an
    assignment does when core cannot say how much of a window is used.
    """

    five_hour_pct: int = Field(default=70, ge=1, le=100)
    seven_day_pct: int = Field(default=85, ge=1, le=100)
    max_five_hour_pct: int = Field(default=90, ge=1, le=100)
    max_seven_day_pct: int = Field(default=95, ge=1, le=100)
    when_unknown: Literal["refuse", "run"] = "refuse"

    @model_validator(mode="after")
    def _ceiling_within_maximum(self) -> AssignmentLimits:
        if self.five_hour_pct > self.max_five_hour_pct:
            raise ValueError("five_hour_pct is above max_five_hour_pct")
        if self.seven_day_pct > self.max_seven_day_pct:
            raise ValueError("seven_day_pct is above max_seven_day_pct")
        return self


class AssignmentPlatform(_Model):
    """One git host: its kind, and the environment variable that holds its token."""

    kind: Literal["github", "gitlab", "git"]
    token_env: str

    @field_validator("token_env")
    @classmethod
    def _token_env(cls, value: str) -> str:
        if not _ENV_NAME_RE.match(value):
            raise ValueError("must be the name of an environment variable, such as GITLAB_TOKEN")
        return value


class AssignmentPerson(_Model):
    """The settings of one person for assignments.

    ``notify`` is the destination that gets the report and the question of an
    assignment whose spec says ``report_to: conversation``.
    """

    notify: str | None = None

    @field_validator("notify", mode="before")
    @classmethod
    def _empty_is_none(cls, value: Any) -> Any:
        return None if value == "" else value


class Assignments(_Model):
    """The assignments container: long jobs that run for a member in the background.

    ``enabled: false`` (the default) keeps the container from starting. A
    token is never a value here: a platform names the variable that holds its
    token with ``token_env``. ``JoshuaConfig._check_assignments`` checks that
    each key of ``people`` names a person.
    """

    enabled: bool = False
    default_model: str = "sonnet"
    # A file that names models replaces this whole map.
    models: dict[str, AssignmentModel] = Field(default_factory=_builtin_assignment_models)
    default_max_turns: int = Field(default=200, gt=0)
    default_working_time: str = "4h"
    limits: AssignmentLimits = AssignmentLimits()
    max_concurrent: int = Field(default=1, gt=0)
    slice_turns: int = Field(default=10, gt=0)
    stall_slices: int = Field(default=3, ge=1)
    keep_failed_work: str = "7d"
    repos: list[str] = []
    platforms: dict[str, AssignmentPlatform] = {}
    people: dict[str, AssignmentPerson] = {}
    # The fleet identities that may call the read API of the manager
    # (``GET /v1/assignments``, ``GET /v1/saved``). Each one needs a
    # ``JOSHUA_TOKEN_<NAME>`` in the environment of the container. An empty
    # list turns the read API off.
    read_callers: list[str] = ["viewer"]

    @model_validator(mode="before")
    @classmethod
    def _refuse_literal_tokens(cls, data: Any) -> Any:
        leaked = _find_literal_token(data, "assignments") if isinstance(data, Mapping) else None
        if leaked:
            raise ValueError(
                f"{leaked} holds a literal token; put the token in an environment "
                "variable and name it with token_env"
            )
        return data

    @field_validator("limits", "platforms", "people", "models", mode="before")
    @classmethod
    def _empty_mapping(cls, value: Any) -> Any:
        # strictyaml reads a key with no value as an empty string.
        return {} if value in (None, "") else value

    @field_validator("repos", "read_callers", mode="before")
    @classmethod
    def _empty_list(cls, value: Any) -> Any:
        return [] if value in (None, "") else value

    @field_validator("read_callers")
    @classmethod
    def _check_read_callers(cls, value: list[str]) -> list[str]:
        callers = _callers(value)
        if "assignments" in callers:
            raise ValueError(
                "read_callers cannot name assignments: that is the token of this container"
            )
        return callers

    @field_validator("default_working_time", "keep_failed_work")
    @classmethod
    def _check_duration(cls, value: str) -> str:
        if parse_duration(value) <= 0:
            raise ValueError("must be more than zero")
        return value

    @field_validator("repos")
    @classmethod
    def _check_repos(cls, value: list[str]) -> list[str]:
        for pattern in value:
            if not _REPO_PATTERN_RE.match(pattern) or "." not in pattern.split("/", 1)[0]:
                raise ValueError(
                    f"repos: {pattern!r} is not host/group/name or host/group/* in lower case"
                )
        return value

    @model_validator(mode="after")
    def _check_names(self) -> Assignments:
        if not self.models:
            raise ValueError("models must name at least one model")
        for name in self.models:
            if not _ASSIGNMENT_NAME_RE.match(name):
                raise ValueError(f"models.{name} is not a valid model name")
        if self.default_model not in self.models:
            raise ValueError(f"default_model names {self.default_model!r}, which is not in models")
        for host in self.platforms:
            if host != host.lower() or "/" in host or not host.strip():
                raise ValueError(
                    f"platforms.{host}: a host is a lowercase name, such as github.com"
                )
        return self

    @property
    def default_working_seconds(self) -> int:
        return parse_duration(self.default_working_time)

    @property
    def keep_failed_work_seconds(self) -> int:
        return parse_duration(self.keep_failed_work)


# The words pydantic reads as a boolean.
_TRUE_WORDS = frozenset({"1", "on", "t", "true", "y", "yes"})
_FALSE_WORDS = frozenset({"0", "off", "f", "false", "n", "no"})


class ViewerAuth(_Model):
    """How the viewer asks a person to prove who they are.

    ``anonymous`` (the default) asks for nothing: the viewer keeps the
    behaviour of ``viewer.anonymous`` and ``viewer.users``. ``pin`` and
    ``password`` ask the person for the secret core holds for them.
    """

    method: Literal["anonymous", "pin", "password"] = "anonymous"


# A host in ``viewer.artifact_trusted_origins``: letters, digits, dots and
# dashes, and no wildcard.
_ARTIFACT_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?\Z")


def _artifact_origin(value: str) -> str:
    """One origin of ``viewer.artifact_trusted_origins``, checked.

    An origin is a scheme, a host, and an optional port, and nothing else:
    ``https://files.example.net`` or ``https://files.example.net:8443``. A
    path, a wildcard host, and ``http://`` are all refused, because the value
    goes straight into the content policy of an artifact.
    """
    origin = value.strip()
    try:
        parts = urlsplit(origin)
        port = parts.port  # a port that is not a number raises ValueError
    except ValueError as exc:
        msg = f"artifact_trusted_origins: {value!r} is not a valid origin: {exc}"
        raise ValueError(msg) from exc
    if parts.scheme != "https":
        raise ValueError(f"artifact_trusted_origins: {value!r} must start with https://")
    if parts.path or parts.query or parts.fragment or parts.username or parts.password:
        raise ValueError(
            f"artifact_trusted_origins: {value!r} must be a scheme, a host, and an optional "
            "port, with no path"
        )
    host = parts.hostname or ""
    if not _ARTIFACT_HOST_RE.match(host):
        raise ValueError(
            f"artifact_trusted_origins: {value!r} must name one host, with no wildcard"
        )
    return f"https://{host}:{port}" if port is not None else f"https://{host}"


class Viewer(_Model):
    # The web viewer. ``users`` is retired: core holds every sign-in secret,
    # and the viewer ignores this map. It stays loadable so core's one-time
    # import can read a password reference out of it — a ``$2`` bcrypt hash,
    # or a literal password — and ``_validate_cli`` warns while it is here. A
    # key must name a person in ``people`` (checked in
    # ``JoshuaConfig._check_viewer``).
    enabled: bool = False
    users: dict[str, str] = {}
    # ``true`` opens the viewer: a request with no session cookie gets full
    # access, read and write, as a synthetic "anonymous" identity, so a
    # private network needs no sign-in. A person id opens the viewer as that
    # member, as if they signed in. The id must name a member in ``people``
    # (checked in ``JoshuaConfig._check_viewer``). ``false`` (the default)
    # keeps sign-in required. A request that does carry a cookie is still
    # checked, so a member can sign in on an open viewer too.
    anonymous: bool | str = False
    # How a person signs in. See ``ViewerAuth``.
    auth: ViewerAuth = ViewerAuth()
    # The origins an artifact may load media from: an image, audio, video, a
    # font, a stylesheet's background image, and a fetch of data. Each entry
    # is a scheme, a host, and an optional port, ``https`` only, such as
    # ``https://files.example.net``. The origins go into ``img-src``,
    # ``media-src``, ``font-src`` and ``connect-src`` of the artifact policy
    # (``viewer_documents.artifact_policy``), and never into ``script-src``
    # or ``frame-src``: a trusted origin serves files, never code. The
    # default, the empty list, leaves an artifact with no network at all.
    artifact_trusted_origins: list[str] = []

    @field_validator("auth", mode="before")
    @classmethod
    def _empty_auth(cls, value: Any) -> Any:
        # strictyaml reads a key with no value as an empty string.
        return {} if value in (None, "") else value

    @field_validator("anonymous", mode="before")
    @classmethod
    def _check_anonymous(cls, value: Any) -> Any:
        # YAML gives every value as text, so a boolean word is a boolean and any
        # other text is a person id. ``${VAR:-}`` expands to an empty string when
        # the variable is not set, so an empty value means "not set".
        if not isinstance(value, str):
            return value
        word = value.strip().lower()
        if word in _TRUE_WORDS:
            return True
        if word in _FALSE_WORDS or word == "":
            return False
        return value

    @field_validator("artifact_trusted_origins", mode="before")
    @classmethod
    def _empty_origins(cls, value: Any) -> Any:
        # strictyaml has no ``[]``: a key with no value is the empty list, so
        # an artifact keeps the default, no network at all.
        return _empty_list(value)

    @field_validator("artifact_trusted_origins")
    @classmethod
    def _check_origins(cls, value: list[str]) -> list[str]:
        return [_artifact_origin(origin) for origin in value]


def _check_base_url(value: str | None) -> str | None:
    """Return ``value`` as an http(s) URL, or None for an empty value.

    ``${VAR:-}`` expands to an empty string when the variable is not set, so an
    empty value means "not set".
    """
    if value is None or value == "":
        return None
    try:
        parts = urlsplit(value)
        _ = parts.port  # a port that is not a number raises ValueError
    except ValueError as exc:
        raise ValueError(f"base_url is not a valid URL: {exc}") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("base_url must be an http:// or https:// URL with a host")
    return value


class InferenceJob(_Model):
    """The server and the model for one job. Each field is optional.

    ``model`` replaces the model setting of the job. ``base_url`` sends the
    job to a different server, and then ``api_key`` must be set too: without
    it, the global key would go to that other server. ``api_key`` with no
    ``base_url`` replaces the global key for this job only: the job uses the
    global ``base_url`` with this key, or, with no global ``base_url``, the
    Anthropic API with this key. An empty ``api_key`` is a server that needs
    no key. ``tool_search`` is for the conversation jobs (``chat`` and
    ``voice``) only: ``true`` sends the MCP tool definitions to the model only
    when it asks for them, through the CLI tool ``ToolSearch``. None keeps the
    default of the job (on for ``chat``, off for ``voice``).
    """

    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None
    tool_search: bool | None = None

    @field_validator("base_url", mode="before")
    @classmethod
    def _check_url(cls, value: Any) -> Any:
        return _check_base_url(value)

    @field_validator("model", "tool_search", mode="before")
    @classmethod
    def _empty_model_is_none(cls, value: Any) -> Any:
        return None if value == "" else value

    @model_validator(mode="after")
    def _check_key(self) -> InferenceJob:
        if self.base_url is not None and self.api_key is None:
            raise ValueError(
                "a job that sets base_url must also set api_key, or the global "
                'key would go to another server. Use api_key: "" for a server '
                "with no key"
            )
        return self


class InferenceForwarder(_Model):
    """Core's model forwarder, ``/v1/model/{path}``.

    ``allowed_callers`` names the fleet identities that may send a model call
    through core with their own token. Core puts the credential of the
    ``assignment`` job on the call. An empty list turns the route off (404).
    """

    allowed_callers: list[str] = ["assignments"]

    @field_validator("allowed_callers", mode="before")
    @classmethod
    def _empty(cls, value: Any) -> Any:
        return _empty_list(value)

    @field_validator("allowed_callers")
    @classmethod
    def _lower(cls, value: list[str]) -> list[str]:
        return _callers(value)


class Inference(_Model):
    """Where the model calls go: a server, a key, and a block for each job.

    With no ``base_url`` and no ``api_key``, every job uses the Claude
    subscription (``CLAUDE_CODE_OAUTH_TOKEN``). With ``api_key`` alone, every
    job uses the Anthropic API with that key. With ``base_url``, every job uses
    that server. A job block in ``INFERENCE_JOBS`` can change the model, the
    server, or both. ``joshua_shared.inference`` resolves one job.
    """

    base_url: str | None = None
    api_key: str | None = None
    # The time limit, in seconds, of one chat or voice turn and of one
    # reflection call. A turn that passes it stops and gets the failure reply.
    timeout_seconds: float = Field(default=600.0, gt=0)
    chat: InferenceJob = InferenceJob()
    voice: InferenceJob = InferenceJob()
    reflection: InferenceJob = InferenceJob()
    describe: InferenceJob = InferenceJob()
    internet: InferenceJob = InferenceJob()
    assignment: InferenceJob = InferenceJob()
    forwarder: InferenceForwarder = InferenceForwarder()

    @field_validator("forwarder", mode="before")
    @classmethod
    def _empty_forwarder(cls, value: Any) -> Any:
        return {} if value == "" else value

    @field_validator("base_url", mode="before")
    @classmethod
    def _check_url(cls, value: Any) -> Any:
        return _check_base_url(value)

    @field_validator(*INFERENCE_JOBS, mode="before")
    @classmethod
    def _empty_job(cls, value: Any) -> Any:
        # strictyaml reads a key with no value as an empty string.
        return {} if value == "" else value

    @model_validator(mode="after")
    def _check_tool_search(self) -> Inference:
        for name in INFERENCE_JOBS:
            if name in CONVERSATION_JOBS:
                continue
            if self.job(name).tool_search is not None:
                raise ValueError(
                    f"inference.{name}.tool_search is not allowed: tool_search is "
                    f"only for the conversation jobs {CONVERSATION_JOBS}"
                )
        return self

    def job(self, name: str) -> InferenceJob:
        """Return the block for job ``name``. Raises ``KeyError`` for an unknown job."""
        if name not in INFERENCE_JOBS:
            raise KeyError(f"unknown inference job '{name}'; valid: {INFERENCE_JOBS}")
        job: InferenceJob = getattr(self, name)
        return job


class GatewayConfig(_Model):
    """The gateway's own settings.

    ``person_header_callers`` names the fleet identities that may call the MCP
    routes and assert ``X-Joshua-Person``, ``X-Joshua-Role``,
    ``X-Joshua-Group``, and ``X-Joshua-Conversation``. Every other identity
    gets 403 on an MCP route. The list must hold ``core``. The snapshot route
    and the search route admit ``core`` only and do not read this list.
    """

    person_header_callers: list[str] = ["core", "assignments", "developer"]

    @field_validator("person_header_callers")
    @classmethod
    def _check_callers(cls, value: list[str]) -> list[str]:
        callers = list(dict.fromkeys(_callers(value)))
        if "core" not in callers:
            raise ValueError("person_header_callers must hold core")
        return callers


class JoshuaConfig(_Model):
    name: str
    timezone: str
    people: list[Person]
    groups: list[Group] = []
    channels: Channels = Channels()
    core: Core = Core()
    memory: Memory = Memory()
    attachments: Attachments = Attachments()
    internet: Internet = Internet()
    subagent: Subagent = Subagent()
    files: Files = Files()
    scratch: Scratch = Scratch()
    wiki: Wiki = Wiki()
    mcp: dict[str, McpServer] = {}
    modules: list[str] = []
    viewer: Viewer = Viewer()
    usage: UsageConfig = UsageConfig()
    workspaces: WorkspacesConfig = WorkspacesConfig()
    limits: LimitsConfig = LimitsConfig()
    inference: Inference = Inference()
    gateway: GatewayConfig = GatewayConfig()
    assignments: Assignments = Assignments()
    code_execution: CodeExecutionConfig = CodeExecutionConfig()

    # What is worth saying about this config without refusing to load it. The
    # validate command prints each line; a container reads the config and runs.
    _warnings: list[str] = PrivateAttr(default_factory=list)

    @field_validator(
        "limits",
        "gateway",
        "assignments",
        "workspaces",
        "code_execution",
        "subagent",
        "files",
        "scratch",
        mode="before",
    )
    @classmethod
    def _empty_limits(cls, value: Any) -> Any:
        # strictyaml reads a key with no value as an empty string.
        return {} if value in (None, "") else value

    @property
    def warnings(self) -> list[str]:
        """The warnings this config raised while it was validated."""
        return list(self._warnings)

    @model_validator(mode="after")
    def _check_owner(self) -> JoshuaConfig:
        """Warn, and never raise, when no person on the roster is the owner.

        An instance with no owner runs: an owner passes every check a member
        passes, so what is missing is the person who manages the roster, not a
        capability. Raising here would stop every container of an instance
        written before the role existed.
        """
        if not any(person.role == "owner" for person in self.people):
            self._warnings.append(NO_OWNER_WARNING)
        return self

    @model_validator(mode="after")
    def _check_unique(self) -> JoshuaConfig:
        seen_ids: set[str] = set()
        for person in self.people:
            if person.id in seen_ids:
                raise ValueError(f"duplicate person id '{person.id}'")
            seen_ids.add(person.id)
        seen_handles: set[tuple[str, str]] = set()
        for person in self.people:
            for handle_type, handle_ids in person.handles.items():
                for handle_id in handle_ids:
                    key = (handle_type, handle_id)
                    if key in seen_handles:
                        raise ValueError(f"duplicate handle {handle_type}:{handle_id}")
                    seen_handles.add(key)
        return self

    def _check_allowed_group(self, where: str, group_id: str) -> None:
        """Refuse a group id in an ``allow`` list that cannot be trusted.

        The id travels in a header, so it must match the person id pattern. It
        must name one group only. The group must list ``members``, because an
        empty list admits anybody in that chat.
        """
        matches = [group for group in self.groups if group.id == group_id]
        if not _PERSON_ID_RE.match(group_id):
            raise ValueError(f"{where}: group id '{group_id}' must match {PERSON_ID_PATTERN}")
        if len(matches) > 1:
            raise ValueError(f"{where}: group id '{group_id}' names more than one group")
        if not matches[0].members:
            raise ValueError(
                f"{where}: group '{group_id}' has no members, so anybody in that chat "
                "would reach the server"
            )

    @model_validator(mode="after")
    def _check_mcp(self) -> JoshuaConfig:
        person_ids = {person.id for person in self.people}
        group_ids = {group.id for group in self.groups}
        for name, server in self.mcp.items():
            if not _MCP_NAME_RE.match(name):
                raise ValueError(f"mcp.{name}: name must match {MCP_NAME_PATTERN}")
            if server.kind is not None and name not in BUILTIN_SERVER_NAMES:
                raise ValueError(
                    f"mcp.{name}: kind builtin is only valid for {BUILTIN_SERVER_NAMES}"
                )
            if isinstance(server.allow, list):
                for pid in server.allow:
                    if pid in person_ids and pid in group_ids:
                        raise ValueError(
                            f"mcp.{name}.allow: '{pid}' is both a person id and a group id"
                        )
                    if pid in group_ids:
                        self._check_allowed_group(f"mcp.{name}.allow", pid)
                    elif pid not in person_ids:
                        raise ValueError(f"mcp.{name}.allow: unknown person or group id '{pid}'")
            for pid in server.identities:
                if pid in group_ids and isinstance(server.allow, list) and pid in server.allow:
                    continue
                if pid not in person_ids:
                    raise ValueError(f"mcp.{name}.identities: unknown person id '{pid}'")
            if server.identities:
                if server.allow == "all":
                    raise ValueError(
                        f"mcp.{name}: identities need an explicit allow list, not 'all'"
                    )
                for pid in server.allow:
                    if pid not in server.identities:
                        raise ValueError(f"mcp.{name}: {pid} is allowed but has no identity")
        return self

    @model_validator(mode="after")
    def _check_snapshots(self) -> JoshuaConfig:
        person_ids = {person.id for person in self.people}
        seen: set[str] = set()
        for snap in self.memory.snapshots:
            where = f"memory.snapshots.{snap.name}"
            if snap.name in seen:
                raise ValueError(f"{where}: duplicate snapshot name")
            seen.add(snap.name)
            if snap.scope != "shared" and snap.scope not in person_ids:
                raise ValueError(f"{where}.scope: unknown person id '{snap.scope}'")
            if snap.in_core:
                if snap.tool not in SNAPSHOT_SCHEDULING_TOOLS:
                    raise ValueError(
                        f"{where}.tool: the scheduling server allows only "
                        f"{SNAPSHOT_SCHEDULING_TOOLS}"
                    )
                continue
            server = self.mcp.get(snap.server)
            if server is None:
                raise ValueError(f"{where}.server: unknown server '{snap.server}'")
            if server.allow == "all":
                continue
            if snap.person_id is None:
                raise ValueError(
                    f"{where}.scope: server '{snap.server}' is not open to all, "
                    "so the scope must be a person"
                )
            if snap.person_id not in server.allow:
                raise ValueError(
                    f"{where}.scope: '{snap.person_id}' is not allowed on '{snap.server}'"
                )
        return self

    @model_validator(mode="after")
    def _check_viewer(self) -> JoshuaConfig:
        person_ids = {person.id for person in self.people}
        for pid in self.viewer.users:
            if pid not in person_ids:
                raise ValueError(f"viewer.users: unknown person id '{pid}'")
        anonymous = self.viewer.anonymous
        if isinstance(anonymous, str):
            person = self.person(anonymous)
            if person is None:
                raise ValueError(f"viewer.anonymous: unknown person id '{anonymous}'")
            if not is_member(person.role):
                raise ValueError(
                    f"viewer.anonymous: '{anonymous}' is a {person.role}; it must name a member"
                )
        # The default of a fresh install: the viewer is on, it asks for no
        # secret, and it is not open either, so every page refuses every
        # request. The warning names the two settings that decide it.
        if self.viewer.enabled and self.viewer.auth.method == "anonymous" and anonymous is False:
            self._warnings.append(NO_VIEWER_ACCESS_WARNING)
        return self

    @model_validator(mode="after")
    def _check_code_execution(self) -> JoshuaConfig:
        if "code-execution" in self.mcp and not self.code_execution.enabled:
            self._warnings.append(CODE_EXECUTION_OFF_WARNING)
        return self

    @model_validator(mode="after")
    def _check_voice(self) -> JoshuaConfig:
        voice = self.channels.voice
        if voice is None:
            return self
        person_ids = {person.id for person in self.people}
        for device, pid in voice.device_defaults.items():
            if pid not in person_ids:
                raise ValueError(
                    f"channels.voice.device_defaults.{device}: unknown person id '{pid}'"
                )
        return self

    @model_validator(mode="after")
    def _check_assignments(self) -> JoshuaConfig:
        person_ids = {person.id for person in self.people}
        for pid in self.assignments.people:
            if pid not in person_ids:
                raise ValueError(f"assignments.people: unknown person id '{pid}'")
        return self

    def person(self, person_id: str) -> Person | None:
        """Return the person with this id, or None."""
        for person in self.people:
            if person.id == person_id:
                return person
        return None

    def group_role(self, group: Group) -> tuple[str, str | None]:
        """The role of a group chat, and the handle that lowered it.

        A group is a ``member`` chat only when ``members`` is not empty and every
        handle in it names a person who writes, a ``member`` or an ``owner``.
        Anything else is a ``guest`` chat: an empty list admits anybody, and a
        handle that names nobody carries no role to trust. A ``member`` chat is
        never an ``owner`` chat: the roster belongs to one person, not to a chat.

        The whole chat carries one role, because a session cannot change its role
        for one turn. So one guest in a family chat stops Joshua writing for the
        members too. That is the safe direction, and it is not obvious from the
        outside, which is why the second value names the handle that caused it
        and ``core`` logs it at start.
        """
        if not group.members:
            return "guest", None
        for handle in group.members:
            person = self.people_by_handle(group.channel, handle)
            if person is None or not is_member(person.role):
                return "guest", handle
        return "member", None

    def people_by_handle(self, handle_type: str, handle_id: str) -> Person | None:
        """Return the person who owns ``handle_type``:``handle_id``, or None.

        A ``cli`` handle is the person id. The terminal channel needs no entry in
        ``handles``, because a person who can run the command is already on the
        host.
        """
        if handle_type == "cli":
            return self.person(handle_id)
        for person in self.people:
            if person.has_handle(handle_type, handle_id):
                return person
        return None

    def groups_by_chat(self, channel: str, chat_id: str) -> Group | None:
        """Return the group for ``channel`` and ``chat_id``, or None."""
        for group in self.groups:
            if group.channel == channel and group.chat_id == chat_id:
                return group
        return None

    def destination(self, name: str) -> str:
        """Return the channel address for a destination alias.

        Raises ``KeyError`` when the alias is not defined.
        """
        return self.channels.destinations[name]


def _check_unknown_sender(value: str) -> str:
    if value not in ("reply", "drop"):
        raise ValueError("unknown_sender must be 'reply' or 'drop'")
    return value


# --- expansion and credential scan -----------------------------------------


def expand_env(text: str, env: dict[str, str], *, source: str) -> str:
    """Expand ``${VAR}`` and ``${VAR:-default}`` in ``text``.

    Raises ``ConfigError`` for an unset variable that has no default, naming the
    variable and ``source``.
    """

    def replace(match: re.Match[str]) -> str:
        name, default = match.group(1), match.group(2)
        if name in env:
            return env[name]
        if default is not None:
            return default
        raise ConfigError(f"{source}: environment variable ${{{name}}} is not set")

    return _ENV_REF_RE.sub(replace, text)


def _iter_string_leaves(data: Any, path: str = "") -> Any:
    if isinstance(data, dict):
        for key, value in data.items():
            child = f"{path}.{key}" if path else str(key)
            yield from _iter_string_leaves(value, child)
    elif isinstance(data, list):
        for index, value in enumerate(data):
            yield from _iter_string_leaves(value, f"{path}[{index}]")
    elif isinstance(data, str):
        yield path, data


def _refuse_literal_credentials(data: Any, raw_text: str, *, source: str) -> None:
    """Raise ``ConfigError`` for a credential value that was a literal.

    A credential injected through ``${VAR}`` never appears in the raw text, so a
    match that also occurs in ``raw_text`` came from a literal in the file.
    """
    for path, value in _iter_string_leaves(data):
        for match in _CREDENTIAL_RE.findall(value):
            if match in raw_text:
                raise ConfigError(f"{source}: {path}: credentials belong in .env, not joshua.yaml")


def _format_validation_error(exc: ValidationError, *, source: str) -> str:
    first = exc.errors()[0]
    path = ".".join(str(part) for part in first["loc"]) or "<root>"
    return f"{source}: {path}: {first['msg']}"


def parse(
    text: str,
    env: dict[str, str] | None = None,
    *,
    source: str = "<string>",
    file_people: list[dict[str, Any]] | None = None,
) -> JoshuaConfig:
    """Expand, scan, and validate config ``text`` into a ``JoshuaConfig``.

    ``file_people`` is the runtime roster from ``read_people_file``; the
    loader merges it over ``people`` before validation. Raises
    ``ConfigError`` on any failure, with a message that names the source and the
    YAML path.
    """
    env = dict(os.environ) if env is None else env
    expanded = expand_env(text, env, source=source)
    try:
        data = strictyaml.load(expanded).data
    except strictyaml.YAMLError as exc:
        raise ConfigError(f"{source}: invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{source}: top level must be a mapping")
    if "household" in data:
        raise ConfigError(
            f"{source}: 'household' is not a section. Put name, timezone, people, "
            "and groups at the top level."
        )
    _refuse_literal_credentials(data, text, source=source)
    if file_people:
        _merge_people_file(data, file_people)
    try:
        return JoshuaConfig.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(_format_validation_error(exc, source=source)) from exc


# --- people file --------------------------------------------------------


def people_file_path(env: Mapping[str, str] | None = None) -> Path:
    """The path of the runtime roster people, ``<data_dir>/people.yaml``."""
    source = os.environ if env is None else env
    return Path(source.get(DATA_DIR_ENV, DEFAULT_DATA_DIR)) / PEOPLE_FILE_NAME


def read_people_file(path: Path) -> list[dict[str, Any]]:
    """Return the ``people`` list from the people file.

    Returns [] when the file is absent or empty. Raises ``ConfigError`` when the
    file is present but not valid YAML.
    """
    try:
        text = path.read_text()
    except FileNotFoundError:
        return []
    if not text.strip():
        return []
    try:
        data = strictyaml.load(text).data
    except strictyaml.YAMLError as exc:
        raise ConfigError(f"{path}: invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        return []
    people = data.get("people")
    return people if isinstance(people, list) else []


def _union_handles(base: Any, extra: Any) -> dict[str, Any]:
    """Union two raw handle maps, one channel type at a time.

    A value is one handle or a list. Base handles come first, the others are
    appended, and no handle repeats.
    """
    base = base if isinstance(base, dict) else {}
    extra = extra if isinstance(extra, dict) else {}
    merged: dict[str, Any] = {}
    for handle_type in [*base, *(t for t in extra if t not in base)]:
        ids: list[str] = []
        for source in (base.get(handle_type), extra.get(handle_type)):
            values = [source] if isinstance(source, str) else list(source or [])
            ids.extend(v for v in values if v not in ids)
        merged[handle_type] = ids[0] if len(ids) == 1 else ids
    return merged


def _apply_people_file(
    base: list[dict[str, Any]], people: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Merge ``people file`` people over ``base`` by id.

    A people file entry overlays the base entry with the same id: each key it
    holds wins, and the keys it leaves out stay as the base has them. The
    ``handles`` of the two are the union, per channel type. A new id is
    appended as it is. An entry with ``role: removed`` drops that id from the
    roster.
    """
    result: list[dict[str, Any] | None] = [dict(person) for person in base]
    index = {p["id"]: i for i, p in enumerate(result) if isinstance(p, dict) and "id" in p}
    for entry in people:
        pid = entry.get("id")
        if pid is None:
            continue
        removed = str(entry.get("role", "")).strip().lower() == "removed"
        if pid in index:
            current = result[index[pid]]
            if removed:
                result[index[pid]] = None
            elif current is None:
                result[index[pid]] = entry
            else:
                merged = {**current, **entry}
                if "handles" in current or "handles" in entry:
                    merged["handles"] = _union_handles(current.get("handles"), entry.get("handles"))
                result[index[pid]] = merged
        elif not removed:
            index[pid] = len(result)
            result.append(entry)
    return [person for person in result if person is not None]


def _merge_people_file(data: dict[str, Any], people: list[dict[str, Any]]) -> None:
    base = data.get("people")
    data["people"] = _apply_people_file(base if isinstance(base, list) else [], people)


# --- load / cache ----------------------------------------------------------

_cache: JoshuaConfig | None = None
_cache_path: Path | None = None
# The people file mtime the cache was built from. `add_user` writes the people file from
# core, and every other container has to notice without a restart.
_cache_people_file_mtime: float | None = None


def _resolve_path(path: Path | str | None) -> Path:
    if path is not None:
        return Path(path)
    return Path(os.environ.get(CONFIG_ENV_VAR, DEFAULT_CONFIG_PATH))


def _people_file_mtime() -> float | None:
    """The people file's modification time, or None when it is not there."""
    try:
        return people_file_path().stat().st_mtime
    except OSError:
        return None


def _read(path: Path) -> JoshuaConfig:
    try:
        text = path.read_text()
    except FileNotFoundError as exc:
        raise ConfigError(f"config file not found: {path}") from exc
    people = read_people_file(people_file_path())
    return parse(text, source=str(path), file_people=people)


def load(path: Path | str | None = None) -> JoshuaConfig:
    """Return the config, reading and caching it on first call.

    The path comes from ``path``, else the ``JOSHUA_CONFIG`` env var, else
    ``/etc/joshua/joshua.yaml``. The cache belongs to that path: a call that
    names another path reads that file. Raises ``ConfigError`` on any failure.
    """
    global _cache, _cache_path, _cache_people_file_mtime
    resolved = _resolve_path(path)
    if _cache is None or (_cache_path is not None and resolved != _cache_path):
        _cache = _read(resolved)
        _cache_path = resolved
        _cache_people_file_mtime = _people_file_mtime()
        return _cache
    # A person added or removed at run time writes the people. Every container
    # reads the roster from its own cache, so each one has to see that write. A
    # `stat` per call is cheap; the file is re-read only when it changed.
    current = _people_file_mtime()
    if current != _cache_people_file_mtime:
        _cache = _read(_cache_path or resolved)
        _cache_people_file_mtime = current
    return _cache


def reload(path: Path | str | None = None) -> JoshuaConfig:
    """Clear the cache and read the config again."""
    global _cache, _cache_path, _cache_people_file_mtime
    resolved = _resolve_path(path if path is not None else _cache_path)
    _cache = _read(resolved)
    _cache_path = resolved
    _cache_people_file_mtime = _people_file_mtime()
    return _cache


# --- CLI -------------------------------------------------------------------


def _retired_viewer_passwords(config: JoshuaConfig) -> bool:
    """True when a viewer password still lives in the config or the environment.

    ``viewer.users`` is the config source, ``VIEWER_PASSWORDS`` and
    ``VIEWER_PW_<ID>`` the two environment ones: the same three the one-time
    import reads.
    """
    if config.viewer.users:
        return True
    if os.environ.get(VIEWER_PASSWORDS_ENV, "").strip():
        return True
    return any(name.startswith(VIEWER_PW_PREFIX) for name in os.environ)


def telegram_enabled(config: JoshuaConfig) -> bool:
    """True when the telegram section is present and its bot token is set."""
    telegram = config.channels.telegram
    return telegram is not None and bool(telegram.bot_token.strip())


def imessage_enabled(config: JoshuaConfig) -> bool:
    """True when the imessage section is present and its credentials are set."""
    imessage = config.channels.imessage
    if imessage is None:
        return False
    return bool(imessage.bluebubbles_password.strip() and imessage.webhook_path_secret.strip())


def _validate_cli(path: str) -> int:
    try:
        config = _read(Path(path))
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    # A section with an empty credential is off, so the summary names only
    # the channels that start. `make validate` passes the channel credentials.
    channels = [
        name
        for name, enabled in (("telegram", telegram_enabled), ("imessage", imessage_enabled))
        if enabled(config)
    ]
    warnings = [*config.warnings]
    if _retired_viewer_passwords(config):
        warnings.append(RETIRED_VIEWER_WARNING)
    print(f"ok: {path}")
    for warning in warnings:
        print(f"  warning: {warning}")
    print(f"  people: {len(config.people)}")
    print(f"  channels enabled: {', '.join(channels) or 'none'}")
    print(f"  mcp servers: {', '.join(config.mcp) or 'none'}")
    return 0


def _schema_cli() -> int:
    print(json.dumps(JoshuaConfig.model_json_schema(), indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="joshua_shared.config")
    sub = parser.add_subparsers(dest="command", required=True)
    validate = sub.add_parser("validate", help="validate a config file")
    validate.add_argument("file")
    sub.add_parser("schema", help="print the JSON schema")
    args = parser.parse_args(argv)
    if args.command == "validate":
        return _validate_cli(args.file)
    return _schema_cli()


if __name__ == "__main__":
    raise SystemExit(main())
