"""The cleanup of the scratch spaces: a file lives for a few days, then goes.

A scratch file is working material of one turn — a tool result too big for one
reply, a note the agent left itself — and it is of no use a week later. The
cleaner deletes every file older than ``scratch.expire_days`` and removes the
folder that holds no file any more, so the data volume does not grow with the
reading of every conversation.

It runs as soon as core starts, so a deployment that was down for a week loses
what expired while it was, and then every ``scratch.cleanup_every_s`` seconds. A
pass that fails is one log line and never stops the loop.

``joshua_shared.scratch.expire`` does the work, and
``joshua_shared.scratch.remove`` takes a whole folder when its workspace closes.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from joshua_shared import scratch
from joshua_shared.config import JoshuaConfig
from joshua_shared.log import get_logger

logger = get_logger("scratch_cleanup")


class ScratchCleaner:
    """The loop that runs :func:`joshua_shared.scratch.expire`, one per process."""

    def __init__(self, settings: JoshuaConfig, data_dir: Path | str | None = None) -> None:
        self._settings = settings
        self._data_dir = data_dir
        self._task: asyncio.Task[None] | None = None
        self._stopped = asyncio.Event()

    async def start(self) -> None:
        self._stopped.clear()
        self._task = asyncio.create_task(self._loop(), name="scratch-cleaner")

    async def stop(self) -> None:
        self._stopped.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    def sweep(self) -> int:
        """One pass: the files it deleted."""
        return scratch.expire(self._data_dir, settings=self._settings)

    async def _loop(self) -> None:
        every = float(self._settings.scratch.cleanup_every_s)
        while not self._stopped.is_set():
            try:
                await asyncio.to_thread(self.sweep)
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001 — a bad pass must not kill the loop
                logger.error({"message": "scratch cleanup error", "error": str(exc)})
            try:
                await asyncio.wait_for(self._stopped.wait(), timeout=every)
            except TimeoutError:
                pass
