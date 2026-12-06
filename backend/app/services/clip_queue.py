"""Postgres-backed clip queue worker.

Endpoints only mark clips 'queued'. This worker, started from the FastAPI
lifespan, claims one clip at a time (claim_next_clip, FOR UPDATE SKIP LOCKED),
runs the existing pipeline, and refreshes locked_at as a heartbeat while it
works. One job at a time is deliberate: several MediaPipe subprocesses at once
run a 512MB Render instance out of memory.

If the server sleeps or dies mid-job the heartbeat stops, and
recover_stale_clips requeues the clip (or fails it after MAX_ATTEMPTS).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

logger = logging.getLogger(__name__)

IDLE_POLL_S = 2.0
HEARTBEAT_S = 30.0
STALE_AFTER_S = 120
RECOVER_EVERY_S = 60.0
MAX_ATTEMPTS = 3

# Wake event of the running worker. Created inside run_forever so it is bound to
# the loop the worker actually runs on.
_wake: asyncio.Event | None = None


def notify_worker() -> None:
    """Wake the worker now instead of waiting for the next idle poll."""
    if _wake is not None:
        _wake.set()


class QueueStore(Protocol):
    async def claim_next_clip(self) -> dict | None: ...
    async def heartbeat_clip(self, clip_id: str) -> None: ...
    async def recover_stale_clips(self, *, stale_after_s: int, max_attempts: int) -> int: ...


ProcessFn = Callable[[str, str], Awaitable[Any]]


class ClipWorker:
    def __init__(
        self,
        store: QueueStore,
        process: ProcessFn,
        *,
        idle_poll_s: float = IDLE_POLL_S,
        heartbeat_s: float = HEARTBEAT_S,
        stale_after_s: int = STALE_AFTER_S,
        recover_every_s: float = RECOVER_EVERY_S,
        max_attempts: int = MAX_ATTEMPTS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.store = store
        self.process = process
        self.idle_poll_s = idle_poll_s
        self.heartbeat_s = heartbeat_s
        self.stale_after_s = stale_after_s
        self.recover_every_s = recover_every_s
        self.max_attempts = max_attempts
        self._clock = clock or (lambda: asyncio.get_running_loop().time())
        self._last_recover: float | None = None

    async def recover(self) -> int:
        try:
            count = await self.store.recover_stale_clips(
                stale_after_s=self.stale_after_s, max_attempts=self.max_attempts
            )
        except Exception:
            logger.warning("clip_queue_recover_failed", exc_info=True)
            return 0
        finally:
            self._last_recover = self._clock()
        if count:
            logger.info(
                "clip_queue_recovered", extra={"event": "clip_queue_recovered", "count": count}
            )
        return count

    async def _maybe_recover(self) -> None:
        if self._last_recover is None or self._clock() - self._last_recover >= self.recover_every_s:
            await self.recover()

    async def _heartbeat(self, clip_id: str) -> None:
        while True:
            await asyncio.sleep(self.heartbeat_s)
            try:
                await self.store.heartbeat_clip(clip_id)
            except Exception:
                logger.warning(
                    "clip_queue_heartbeat_failed",
                    extra={"event": "clip_queue_heartbeat_failed", "clip_id": clip_id},
                    exc_info=True,
                )

    async def run_once(self) -> bool:
        """Claim and run one clip. Returns False if the queue was empty."""
        await self._maybe_recover()
        clip = await self.store.claim_next_clip()
        if clip is None:
            return False

        clip_id = str(clip["id"])
        user_id = str(clip["user_id"])
        logger.info(
            "clip_queue_claimed",
            extra={
                "event": "clip_queue_claimed",
                "clip_id": clip_id,
                "user_id": user_id,
                "attempt": clip.get("attempts"),
            },
        )
        beat = asyncio.create_task(self._heartbeat(clip_id))
        try:
            result = await self.process(clip_id, user_id)
            logger.info(
                "clip_process_done",
                extra={
                    "event": "clip_process_done",
                    "clip_id": clip_id,
                    "user_id": user_id,
                    "frames": (result or {}).get("frame_count"),
                    "features": (result or {}).get("feature_count", 0),
                },
            )
        except Exception as exc:
            # The pipeline marks the clip failed itself. If it could not (e.g. Supabase
            # was down), the heartbeat stops here and recovery requeues the clip.
            logger.warning(
                "clip_process_failed",
                extra={
                    "event": "clip_process_failed",
                    "clip_id": clip_id,
                    "user_id": user_id,
                    "reason": str(exc)[:500],
                },
            )
        finally:
            beat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await beat
        return True

    async def run_forever(self) -> None:
        global _wake
        wake = _wake = asyncio.Event()
        logger.info("clip_queue_started", extra={"event": "clip_queue_started"})
        await self.recover()
        while True:
            # Clear before claiming so a notify that lands mid-claim is not lost.
            wake.clear()
            try:
                ran = await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("clip_queue_loop_error", exc_info=True)
                ran = False
            if ran:
                continue
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(wake.wait(), timeout=self.idle_poll_s)
