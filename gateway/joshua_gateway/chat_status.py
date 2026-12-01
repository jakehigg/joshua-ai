"""The running charm of a workspace chat: ``POST /v1/chat/status``.

A long job of a workspace — a developer task, an assignment, anything a job
kind registers — lights one charm in the chat of that workspace while it runs
(``core/joshua_core/workspace_jobs.py``). Core owns the charm, and the gateway
owns the chat sockets, so core pushes the charm here on each start and each
end, and this route publishes it to every open screen of that thread
(``viewer_stream``).

The body is the id of the workspace and the charm, or ``null`` once nothing of
the workspace runs. Only ``core`` may call the route. A screen that was away
reads the charm from the thread instead, which carries it as ``running``, so a
push that reaches nobody loses nothing.
"""

from __future__ import annotations

from joshua_shared.contracts import ChatStatusRequest
from joshua_shared.fleet_auth import authenticate, load_fleet_tokens
from joshua_shared.log import get_logger
from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse

from joshua_gateway import viewer_stream

logger = get_logger("gateway.chat_status")

# Only core pushes the charm: it owns the jobs of a workspace.
STATUS_CALLERS = frozenset({"core"})


def _authorize(request: Request) -> JSONResponse | None:
    status, identity = authenticate(
        request.headers.get("authorization"), load_fleet_tokens(), allowed=STATUS_CALLERS
    )
    if status == 401:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if status == 403:
        return JSONResponse(
            {"error": f"caller {identity} not allowed on chat status"}, status_code=403
        )
    return None


async def chat_status_route(request: Request) -> JSONResponse:
    """Publish the running charm of one workspace thread to its chat screens."""
    denied = _authorize(request)
    if denied is not None:
        return denied
    try:
        body = ChatStatusRequest.model_validate(await request.json())
    except (ValueError, ValidationError):
        return JSONResponse({"error": "bad body"}, status_code=400)
    workspace = body.workspace.strip()
    running = body.running.model_dump() if body.running is not None else None
    payload = viewer_stream.event(
        viewer_stream.STATUS, person="", workspace=workspace, running=running
    )
    sent = viewer_stream.hub().publish(viewer_stream.thread_key("", workspace), payload)
    logger.info(
        {
            "message": "chat status published",
            "workspace": workspace,
            "running": running is not None,
            "sockets": sent,
        }
    )
    return JSONResponse({"ok": True, "sockets": sent})
