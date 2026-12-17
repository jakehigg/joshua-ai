"""Point the MCP servers of a session at the gateway.

The gateway holds every upstream credential and enforces the per-person policy.
The caller (core for the agent, the assignments container for an assignment)
sends its own fleet bearer, the person header, and for a group chat the
group header. It opens only the servers that the person or the group may reach,
so the SDK does not start connections the gateway would 403. The gateway stays
the enforcement point.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from joshua_shared.config import JoshuaConfig, McpServer

# The servers a release renamed in the ``mcp`` section of the configuration.
# The key is the name a database can still hold, and the value the name the
# configuration has now. A stored name is not a reference: the servers of a
# workspace, the ``added_by`` of a workspace item, and the ``tools`` of an
# assignment hold the text, so a rename leaves them naming a server that is
# gone and the session loses that tool. Each store rewrites the old name at
# start (``joshua_core.store.db`` and ``joshua_assignments.store``), so an
# entry stays here for as long as a database can carry the old name.
SERVER_RENAMES: dict[str, str] = {"developer-addon": "developer"}


def _permits(server: McpServer, person_id: str | None, group_id: str | None) -> bool:
    """Mirror the gateway's gate: ``allow: all`` admits everyone; a scoped
    server admits only the named person ids and group ids, never an unknown
    caller."""
    if server.allow == "all":
        return True
    if group_id is not None and group_id in server.allow:
        return True
    if person_id is None or person_id == "unknown":
        return False
    return person_id in server.allow


def allowed_gateway_servers(
    cfg: JoshuaConfig, person_id: str | None, group_id: str | None = None
) -> list[str]:
    """The ``mcp`` section server names this person or group may reach, in
    config order."""
    return [name for name, server in cfg.mcp.items() if _permits(server, person_id, group_id)]


def gateway_servers(
    names: Iterable[str],
    gateway_url: str,
    token: str,
    person_id: str | None,
    conversation_id: str,
    role: str = "guest",
    group_id: str | None = None,
    workspace_id: str | None = None,
    workspace_people: Iterable[str] = (),
) -> dict[str, dict[str, Any]]:
    """Build the SDK ``mcp_servers`` map that routes each name through the gateway.

    Every entry carries the fleet bearer, the person header, the conversation
    header, and the role header. The gateway records the conversation header; a
    later trust policy uses it for URL grants and taint.

    **The role is the access control, and the person is not.** The corpus of
    Joshua is shared, so the role alone decides whether the agent writes. The
    person rides along for the audit trail. A direct message carries the role of
    that person; a group carries the role derived from its members.

    ``workspace_id`` is the id of the workspace when the session is a workspace
    thread. It rides in ``X-Joshua-Workspace`` and, like the conversation, is
    fixed for the session. ``workspace_people`` is everyone of a shared
    workspace, the owner first. It rides in ``X-Joshua-Workspace-People``, so
    an addon can let them all read a long job that started there.

    The role of a conversation cannot change inside a session. The SDK writes
    this whole map onto the command line of the CLI subprocess when the session
    starts, so a header set here holds until the session is rebuilt.
    """
    base = gateway_url.rstrip("/")
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Joshua-Person": person_id or "unknown",
        "X-Joshua-Conversation": conversation_id,
        "X-Joshua-Role": role,
    }
    if group_id is not None:
        headers["X-Joshua-Group"] = group_id
    if workspace_id is not None:
        # A workspace session: the gateway stamps ``_meta["joshua/workspace"]``
        # on each tool call from it, and records items for the workspace.
        headers["X-Joshua-Workspace"] = workspace_id
        people = [p for p in workspace_people if p]
        if people:
            headers["X-Joshua-Workspace-People"] = ",".join(people)
    return {
        name: {"type": "http", "url": f"{base}/{name}", "headers": dict(headers)} for name in names
    }
