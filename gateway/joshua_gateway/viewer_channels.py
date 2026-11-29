"""The client of the Joshua channels service, for the chat routes of the viewer.

The base URL is ``CHANNELS_URL`` and the bearer is ``JOSHUA_TOKEN_VIEWER``;
``from_env`` gives None when either is missing, so the chat routes answer 503
and the rest of the viewer is not affected. Three settings have defaults and
can be set in the environment: ``CHANNELS_CONNECT_TIMEOUT_S``,
``OUTBOX_TIMEOUT_S`` and ``SSE_KEEPALIVE_S``. The cap of one upload comes
from the config, ``channels.limits.max_attachment_bytes``, and from nowhere
else.

One ``httpx.AsyncClient`` holds the base URL and the bearer token. A turn is
``POST /v1/cli/turns/stream``; the answer is ``text/event-stream``. The
history is ``GET /v1/cli/transcript``, the hold of a thread (the messages
written while a turn ran) is ``/v1/cli/held``, and the draft of a composer
(the text that is not sent yet) is ``/v1/cli/draft``. The stream
has no read timeout, because a turn can take minutes. A refusal before the
stream starts raises ``ChannelsError``; a connection failure raises
``ChannelsUnavailable``. Neither error carries the token.

A turn with a file is ``multipart/form-data``: the fields ``person`` and
``text`` beside one ``file`` part. httpx reads the file in chunks while it
sends the request, so the body is never held in memory. A held message with a
file goes the same way, to ``POST /v1/cli/held``. A turn that sends what the
hold released carries ``held_take``, the ticket of the take.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import IO, Any

import httpx
from joshua_shared import config
from joshua_shared.config import Limits

CHANNELS_URL_ENV = "CHANNELS_URL"
VIEWER_TOKEN_ENV = "JOSHUA_TOKEN_VIEWER"
TURN_PATH = "/v1/cli/turns/stream"
TRANSCRIPT_PATH = "/v1/cli/transcript"
HELD_PATH = "/v1/cli/held"
DRAFT_PATH = "/v1/cli/draft"
HEALTH_PATH = "/healthz"
LINE_END = re.compile(r"[\r\n]")


def _number(env: Mapping[str, str], name: str, default: float) -> float:
    """A positive number from the environment, or ``default`` when it is unset or bad."""
    try:
        value = float(env.get(name, ""))
    except ValueError:
        return default
    return value if value > 0 else default


@dataclass(frozen=True)
class ChatSettings:
    """The numbers of the chat: three from the environment, one from the config."""

    connect_timeout_s: float = 10.0
    outbox_timeout_s: float = 10.0
    sse_keepalive_s: float = 20.0
    # One turn body, the text and one file together. The default is the
    # default of the config key the limit comes from.
    turn_max_bytes: int = Limits().max_attachment_bytes

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> ChatSettings:
        return cls(
            connect_timeout_s=_number(env, "CHANNELS_CONNECT_TIMEOUT_S", 10.0),
            outbox_timeout_s=_number(env, "OUTBOX_TIMEOUT_S", 10.0),
            sse_keepalive_s=_number(env, "SSE_KEEPALIVE_S", 20.0),
            turn_max_bytes=upload_limit(),
        )


def upload_limit() -> int:
    """The largest upload of the chat, ``channels.limits.max_attachment_bytes``.

    One config key caps the chat page, this route, and the body the viewer
    ingress accepts (the chart renders the annotation from the same key).
    """
    return config.load().channels.limits.max_attachment_bytes


# A file to send beside the text: its name, its bytes as a stream, its type.
Attachment = tuple[str, IO[bytes], str]


class ChannelsError(Exception):
    """Channels answered a call with a non-2xx status."""

    def __init__(self, status: int, reason: str, detail: str = "") -> None:
        super().__init__(f"channels answered {status} {reason}")
        self.status = status
        self.reason = reason
        self.detail = detail


class ChannelsUnavailable(Exception):
    """Channels could not be reached, or the connection failed before an answer."""


class SseParser:
    """An incremental parser of ``text/event-stream``.

    ``feed`` takes decoded text in chunks of any size and returns the frames
    that each chunk completes, as ``(event, data)``. ``data`` is the parsed
    JSON value, or the raw string when it is not JSON. A frame with no
    ``event:`` line is ``message``. Lines end with ``\\n``, ``\\r\\n``, or ``\\r``.
    Comment lines and the ``id`` and ``retry`` fields are ignored.
    """

    def __init__(self) -> None:
        self._buffer = ""
        self._event = ""
        self._data: list[str] = []

    def feed(self, chunk: str) -> list[tuple[str, Any]]:
        self._buffer += chunk
        frames: list[tuple[str, Any]] = []
        while True:
            match = LINE_END.search(self._buffer)
            if match is None:
                break
            start = match.start()
            if self._buffer[start] == "\r":
                if start + 1 == len(self._buffer):
                    break  # a "\n" can still follow in the next chunk
                end = start + 2 if self._buffer[start + 1] == "\n" else start + 1
            else:
                end = start + 1
            line = self._buffer[:start]
            self._buffer = self._buffer[end:]
            frame = self._line(line)
            if frame is not None:
                frames.append(frame)
        return frames

    def close(self) -> list[tuple[str, Any]]:
        """Finish the stream. A frame with no blank line after it is dropped, as in SSE."""
        frames: list[tuple[str, Any]] = []
        if self._buffer.endswith("\r"):
            frame = self._line(self._buffer[:-1])
            if frame is not None:
                frames.append(frame)
        self._buffer = ""
        self._event = ""
        self._data = []
        return frames

    def _line(self, line: str) -> tuple[str, Any] | None:
        if line == "":
            return self._dispatch()
        if line.startswith(":"):
            return None
        field, _, value = line.partition(":")
        if value.startswith(" "):
            value = value[1:]
        if field == "event":
            self._event = value
        elif field == "data":
            self._data.append(value)
        return None

    def _dispatch(self) -> tuple[str, Any] | None:
        if not self._data:
            self._event = ""
            return None
        raw = "\n".join(self._data)
        event = self._event or "message"
        self._event = ""
        self._data = []
        try:
            return event, json.loads(raw)
        except ValueError:
            return event, raw


def _refusal(response: httpx.Response, body: bytes) -> ChannelsError:
    reason, detail = "", ""
    try:
        payload = json.loads(body)
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        reason = str(payload.get("reason") or "")
        detail = str(payload.get("detail") or "")
    return ChannelsError(response.status_code, reason or f"http_{response.status_code}", detail)


class TurnStream:
    """An open turn stream. Read it with ``events()``; ``aclose()`` ends it."""

    def __init__(self, response: httpx.Response) -> None:
        self._response = response

    async def events(self) -> AsyncIterator[tuple[str, Any]]:
        parser = SseParser()
        try:
            async for chunk in self._response.aiter_text():
                for frame in parser.feed(chunk):
                    yield frame
            for frame in parser.close():
                yield frame
        finally:
            await self._response.aclose()

    async def aclose(self) -> None:
        await self._response.aclose()


class ChannelsClient:
    """Calls channels with ``Authorization: Bearer <JOSHUA_TOKEN_VIEWER>``."""

    def __init__(
        self,
        base_url: str,
        token: str,
        settings: ChatSettings | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings or ChatSettings()
        connect = self.settings.connect_timeout_s
        self._health_timeout = httpx.Timeout(connect)
        self._outbox_timeout = httpx.Timeout(self.settings.outbox_timeout_s, connect=connect)
        # No read timeout: a turn can take minutes.
        self._stream_timeout = httpx.Timeout(
            connect=connect, read=None, write=connect, pool=connect
        )
        self._client = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {token}"},
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def open_turn(
        self,
        person: str,
        text: str,
        attachment: Attachment | None = None,
        workspace: str = "",
        held_take: str = "",
    ) -> TurnStream:
        """Start a turn and return its stream once channels has accepted it.

        With an ``attachment`` the call is ``multipart/form-data``, else JSON.
        The attachment is read in chunks as the request goes out; the caller
        owns its stream and closes it once this call returns. ``held_take`` is
        the ticket of a hold take, on a turn that sends what the hold
        released.
        """
        headers = {"Accept": "text/event-stream"}
        fields = {
            "person": person,
            "text": text,
            **({"workspace": workspace} if workspace else {}),
            **({"held_take": held_take} if held_take else {}),
        }
        if attachment is None:
            request = self._client.build_request(
                "POST",
                TURN_PATH,
                json=fields,
                headers=headers,
                timeout=self._stream_timeout,
            )
        else:
            request = self._client.build_request(
                "POST",
                TURN_PATH,
                data=fields,
                files={"file": attachment},
                headers=headers,
                timeout=self._stream_timeout,
            )
        try:
            response = await self._client.send(request, stream=True)
        except httpx.HTTPError as exc:
            raise ChannelsUnavailable(type(exc).__name__) from None
        if not response.is_success:
            try:
                body = await response.aread()
            except httpx.HTTPError:
                body = b""
            finally:
                await response.aclose()
            raise _refusal(response, body)
        return TurnStream(response)

    async def transcript(
        self,
        person: str,
        limit: int | None = None,
        before: int | None = None,
        workspace: str = "",
    ) -> dict[str, Any]:
        """Return one page of the conversation of ``person``, oldest first.

        The answer is ``{"conversation_id", "messages", "next_before"}``. The
        call uses the outbox timeout.
        """
        params: dict[str, str | int] = {"person": person}
        if limit is not None:
            params["limit"] = limit
        if before is not None:
            params["before"] = before
        if workspace:
            params["workspace"] = workspace
        try:
            response = await self._client.get(
                TRANSCRIPT_PATH, params=params, timeout=self._outbox_timeout
            )
        except httpx.HTTPError as exc:
            raise ChannelsUnavailable(type(exc).__name__) from None
        if not response.is_success:
            raise _refusal(response, response.content)
        try:
            page = response.json()
        except ValueError:
            raise ChannelsError(response.status_code, "bad_answer") from None
        if not isinstance(page, dict):
            raise ChannelsError(response.status_code, "bad_answer")
        return page

    async def held(
        self,
        method: str,
        person: str,
        *,
        path: str = "",
        text: str | None = None,
        workspace: str = "",
        attachment: Attachment | None = None,
    ) -> dict[str, Any]:
        """Call one of the hold routes of channels and return its answer.

        ``path`` is what follows ``/v1/cli/held`` (``/take`` or ``/<hold id>``).
        A read sends the person and the workspace as query values, a write
        sends them in the body, as the turn route takes them. A write with an
        ``attachment`` is ``multipart/form-data``, as a turn with a file is.
        The call uses the outbox timeout.
        """
        return await self._thread_call(
            HELD_PATH,
            method,
            person,
            path=path,
            text=text,
            workspace=workspace,
            attachment=attachment,
        )

    async def draft(
        self, method: str, person: str, *, text: str | None = None, workspace: str = ""
    ) -> dict[str, Any]:
        """Call the draft route of channels and return its answer: the unsent
        text of that person's composer in that thread. A ``POST`` keeps the
        text, and an empty text clears the draft."""
        return await self._thread_call(DRAFT_PATH, method, person, text=text, workspace=workspace)

    async def _thread_call(
        self,
        base: str,
        method: str,
        person: str,
        *,
        path: str = "",
        text: str | None = None,
        workspace: str = "",
        attachment: Attachment | None = None,
    ) -> dict[str, Any]:
        thread: dict[str, str] = {
            "person": person,
            **({"workspace": workspace} if workspace else {}),
        }
        body = {**thread, **({"text": text} if text is not None else {})}
        if method != "POST":
            send: dict[str, Any] = {"params": thread}
        elif attachment is None:
            send = {"json": body}
        else:
            send = {"data": body, "files": {"file": attachment}}
        try:
            response = await self._client.request(
                method,
                f"{base}{path}",
                # An upload gets the stream timeout: the bytes take as long as
                # the line needs, and channels lands the file before it answers.
                timeout=self._stream_timeout if attachment is not None else self._outbox_timeout,
                **send,
            )
        except httpx.HTTPError as exc:
            raise ChannelsUnavailable(type(exc).__name__) from None
        if not response.is_success:
            raise _refusal(response, response.content)
        try:
            answer = response.json()
        except ValueError:
            raise ChannelsError(response.status_code, "bad_answer") from None
        if not isinstance(answer, dict):
            raise ChannelsError(response.status_code, "bad_answer")
        return answer

    async def healthz(self) -> bool:
        """Return True when channels answers ``/healthz`` with 200 and ``{"ok": true}``."""
        try:
            response = await self._client.get(HEALTH_PATH, timeout=self._health_timeout)
            return response.status_code == 200 and response.json().get("ok") is True
        except (httpx.HTTPError, ValueError, AttributeError):
            return False


def from_env(env: Mapping[str, str] | None = None) -> ChannelsClient | None:
    """A client from ``CHANNELS_URL`` and ``JOSHUA_TOKEN_VIEWER``, or None."""
    env = os.environ if env is None else env
    base_url = env.get(CHANNELS_URL_ENV)
    token = env.get(VIEWER_TOKEN_ENV)
    if not base_url or not token:
        return None
    return ChannelsClient(base_url, token, ChatSettings.from_env(env))
