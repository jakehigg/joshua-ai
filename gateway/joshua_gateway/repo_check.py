"""The repository map of a workspace, checked before a developer tool runs.

A workspace names the repositories of its work as ``repo`` items: the address,
the role it plays, and whether it is ``live`` or ``retired``
(``docs/workspaces.md``). A session of that workspace calls the developer tools
``develop`` and ``rework``, and each of them names a repository. The gateway
compares the two before the call leaves it:

- the map names it and the state is ``retired``: the call is refused, and the
  reason names the repository and the state;
- the map does not name it: the call runs and the reply carries one warning
  line;
- the map names it and the state is ``live``: nothing is added.

The check lives here, in the gateway, and not in the developer addon, because
the gateway owns the trust boundary the tool call crosses: it already reads
``X-Joshua-Workspace`` and stamps the workspace on every call
(``workspace_items.py``). The addon is another repository and another release,
so a check inside it would hold only for the version that knows about it.
Here it holds for every addon that serves ``develop`` and ``rework``.

The map comes from core, ``GET /v1/workspaces/by-id/<id>/repos``, with the
fleet token of the gateway, as the items of a tool call go the other way. A
map that cannot be read lets the call run with no warning: a check never fails
a tool call. ``workspaces.repo_check`` turns the whole check off.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx
from joshua_shared import config
from joshua_shared.http import FleetClient
from joshua_shared.log import get_logger
from joshua_shared.repo_address import normalize_repo_address

from joshua_gateway.workspace_items import TOKEN_ENV, core_url

logger = get_logger("gateway.repo_check")

REPOS_PATH = "/v1/workspaces/by-id/{workspace}/repos"
TIMEOUT_S = 5.0
RETIRED = "retired"

# The tools that name a repository, as ``(server, tool)`` the way the gateway
# sees them, and the argument that holds the address.
REPO_TOOLS = {("developer", "develop"), ("developer", "rework")}
REPO_ARG = "repo"

# The line the reply of a call carries when the map does not name the
# repository. The map is a map of the work, not a permission, so the call runs.
WARNING = "Warning: {address} is not in the repository map of this workspace."
# The reason of a refused call. It names the repository and its state.
REFUSAL_REASON = "repo_retired"
REFUSAL = (
    "{address} is {state} in the repository map of this workspace, so this "
    "call did not run. Name a live repository of the map, or make this one "
    "live again in the workspace."
)


@dataclass(frozen=True)
class CallCheck:
    """What a check before a tool call answers: a refusal that replaces the
    call, a warning line the reply carries, or neither."""

    refusal: dict[str, Any] | None = None
    warning: str | None = None


NO_CHECK = CallCheck()

# The transport of the call to core. None uses the network; a test sets it.
_transport: httpx.AsyncBaseTransport | None = None


def set_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    """Read the map through ``transport``, or over the network with None."""
    global _transport
    _transport = transport


def enabled() -> bool:
    """``workspaces.repo_check`` of the current config, read on each call.

    A config that cannot be read turns the check off, because a tool call
    never fails on this.
    """
    try:
        return config.load().workspaces.repo_check
    except Exception as exc:  # noqa: BLE001 — a tool call never fails on this
        logger.warning({"message": "repo check unavailable", "error": type(exc).__name__})
        return False


def decide(address: str, repos: Mapping[str, str]) -> CallCheck:
    """The answer for one address against the map, as ``address -> state``."""
    state = repos.get(address)
    if state == RETIRED:
        return CallCheck(
            refusal={
                "status": "rejected",
                "reason": REFUSAL_REASON,
                "message": REFUSAL.format(address=address, state=RETIRED),
                "repo": address,
                "state": RETIRED,
            }
        )
    if state is None:
        return CallCheck(warning=WARNING.format(address=address))
    return NO_CHECK


async def repo_map(workspace: str) -> dict[str, str] | None:
    """The map of the workspace as ``address -> state``, or None when core did
    not answer it."""
    token = os.environ.get(TOKEN_ENV)
    if not token:
        logger.info({"message": f"repo check is off: {TOKEN_ENV} is not set"})
        return None
    try:
        async with FleetClient(
            core_url(os.environ), token, TIMEOUT_S, transport=_transport
        ) as client:
            response = await client.get_json(REPOS_PATH.format(workspace=workspace))
        if response.status_code != 200:
            logger.warning(
                {"message": "core gave no repository map", "status": response.status_code}
            )
            return None
        rows = response.json().get("repos") or []
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning({"message": "repository map not read", "error": type(exc).__name__})
        return None
    return {
        normalize_repo_address(str(row.get("address") or "")): str(row.get("state") or "")
        for row in rows
        if isinstance(row, dict) and row.get("address")
    }


async def check(
    server: str, tool: str, args: Mapping[str, Any] | None, workspace: str
) -> CallCheck:
    """The check of one tool call from a workspace thread.

    A tool that names no repository, a call with no address, and a map that
    cannot be read all answer :data:`NO_CHECK`.
    """
    if (server, tool) not in REPO_TOOLS or not enabled():
        return NO_CHECK
    address = normalize_repo_address(str((args or {}).get(REPO_ARG) or ""))
    if not address:
        return NO_CHECK
    repos = await repo_map(workspace)
    if repos is None:
        return NO_CHECK
    answer = decide(address, repos)
    if answer.refusal is not None:
        logger.info(
            {
                "message": "refused a tool call for a retired repository",
                "server": server,
                "tool": tool,
                "state": RETIRED,
            }
        )
    return answer
