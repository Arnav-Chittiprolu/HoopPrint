from __future__ import annotations

import asyncio

import pytest

from app.services import clip_queue
from app.services.clip_queue import ClipWorker


class FakeStore:
    """In-memory stand-in for the Supabase queue RPCs, mirroring the SQL semantics."""

    def __init__(self, clips: list[dict] | None = None) -> None:
        self.clips = {c["id"]: dict(c) for c in clips or []}
        self.heartbeats: list[str] = []
        self.recover_calls = 0
        self.now = 0.0

    def add(self, clip_id: str, *, status: str = "queued", attempts: int = 0, **extra) -> None:
        self.clips[clip_id] = {
            "id": clip_id,
            "user_id": "u1",
            "status": status,
            "attempts": attempts,
            "locked_at": extra.get("locked_at"),
            "order": len(self.clips),
        }

    async def claim_next_clip(self) -> dict | None:
        queued = sorted(
            (c for c in self.clips.values() if c["status"] == "queued"), key=lambda c: c["order"]
        )
        if not queued:
            return None
        clip = queued[0]
        clip.update(status="processing", locked_at=self.now, attempts=clip["attempts"] + 1)
        return dict(clip)

    async def heartbeat_clip(self, clip_id: str) -> None:
        self.heartbeats.append(clip_id)
        if self.clips[clip_id]["status"] == "processing":
            self.clips[clip_id]["locked_at"] = self.now

    async def recover_stale_clips(self, *, stale_after_s: int, max_attempts: int) -> int:
        self.recover_calls += 1
        touched = 0
        for clip in self.clips.values():
            stale = clip["locked_at"] is None or clip["locked_at"] < self.now - stale_after_s
            if clip["status"] == "processing" and stale:
                clip["status"] = "queued" if clip["attempts"] < max_attempts else "failed"
                clip["locked_at"] = None
                touched += 1
        return touched


def make_process(store: FakeStore, *, fail: set[str] | None = None, crash: set[str] | None = None):
    ran: list[str] = []

    async def process(clip_id: str, user_id: str) -> dict:
        ran.append(clip_id)
        if crash and clip_id in crash:
            # Pipeline could not even mark the clip failed (e.g. Supabase down).
            raise RuntimeError("supabase unreachable")
        if fail and clip_id in fail:
            store.clips[clip_id]["status"] = "failed"
            raise RuntimeError("No person detected")
        store.clips[clip_id]["status"] = "done"
        return {"frame_count": 10}

    return process, ran


def run(coro):
    return asyncio.run(coro)


def test_claims_in_order_one_at_a_time():
    store = FakeStore()
    store.add("a")
    store.add("b")
    process, ran = make_process(store)
    worker = ClipWorker(store, process)

    assert run(worker.run_once()) is True
    assert ran == ["a"]
    assert store.clips["a"]["status"] == "done"
    assert store.clips["b"]["status"] == "queued"
    assert run(worker.run_once()) is True
    assert run(worker.run_once()) is False
    assert ran == ["a", "b"]


def test_empty_queue_returns_false():
    store = FakeStore()
    process, ran = make_process(store)
    assert run(ClipWorker(store, process).run_once()) is False
    assert ran == []


def test_pipeline_failure_does_not_stop_worker():
    store = FakeStore()
    store.add("bad")
    store.add("good")
    process, ran = make_process(store, fail={"bad"})
    worker = ClipWorker(store, process)
    run(worker.run_once())
    run(worker.run_once())
    assert ran == ["bad", "good"]
    assert store.clips["bad"]["status"] == "failed"
    assert store.clips["good"]["status"] == "done"


def test_crash_leaves_clip_for_recovery_then_requeues():
    store = FakeStore()
    store.add("c")
    process, _ = make_process(store, crash={"c"})
    worker = ClipWorker(store, process, stale_after_s=120)

    run(worker.run_once())
    assert store.clips["c"]["status"] == "processing"  # heartbeat stopped, row left as-is

    store.now = 121.0  # heartbeat now stale
    assert run(worker.recover()) == 1
    assert store.clips["c"]["status"] == "queued"
    assert store.clips["c"]["attempts"] == 1


def test_attempt_limit_fails_clip():
    store = FakeStore()
    store.add("c")
    process, ran = make_process(store, crash={"c"})
    worker = ClipWorker(store, process, stale_after_s=10, max_attempts=3)

    for attempt in range(1, 4):
        run(worker.run_once())
        assert store.clips["c"]["attempts"] == attempt
        store.now += 11
        run(worker.recover())

    assert store.clips["c"]["status"] == "failed"
    assert run(worker.run_once()) is False
    assert ran == ["c", "c", "c"]


def test_fresh_processing_clip_is_not_recovered():
    store = FakeStore()
    store.add("live", status="processing", attempts=1, locked_at=100.0)
    store.now = 150.0
    worker = ClipWorker(store, make_process(store)[0], stale_after_s=120)
    assert run(worker.recover()) == 0
    assert store.clips["live"]["status"] == "processing"


def test_legacy_processing_rows_without_lock_are_recovered():
    store = FakeStore()
    store.add("old", status="processing", attempts=0, locked_at=None)
    worker = ClipWorker(store, make_process(store)[0])
    assert run(worker.recover()) == 1
    assert store.clips["old"]["status"] == "queued"


def test_heartbeat_runs_during_long_job_and_stops_after():
    store = FakeStore()
    store.add("long")

    async def slow_process(clip_id: str, user_id: str) -> dict:
        await asyncio.sleep(0.05)
        store.clips[clip_id]["status"] = "done"
        return {}

    worker = ClipWorker(store, slow_process, heartbeat_s=0.01)

    async def scenario() -> int:
        await worker.run_once()
        beats = len(store.heartbeats)
        await asyncio.sleep(0.03)
        assert len(store.heartbeats) == beats  # cancelled with the job
        return beats

    assert run(scenario()) >= 2


def test_recovery_runs_periodically_not_every_poll():
    store = FakeStore()
    clock = {"t": 0.0}
    worker = ClipWorker(
        store, make_process(store)[0], recover_every_s=60, clock=lambda: clock["t"]
    )
    run(worker.run_once())
    run(worker.run_once())
    assert store.recover_calls == 1
    clock["t"] = 61
    run(worker.run_once())
    assert store.recover_calls == 2


def test_notify_wakes_idle_worker_before_poll_interval():
    store = FakeStore()
    process, ran = make_process(store)
    worker = ClipWorker(store, process, idle_poll_s=30)

    async def scenario() -> None:
        task = asyncio.create_task(worker.run_forever())
        await asyncio.sleep(0.02)  # worker is now idle-waiting up to 30s
        store.add("new")
        clip_queue.notify_worker()
        for _ in range(50):
            if ran:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(scenario())
    assert ran == ["new"]


def test_store_errors_do_not_kill_loop():
    class FlakyStore(FakeStore):
        def __init__(self) -> None:
            super().__init__()
            self.claims = 0

        async def claim_next_clip(self):
            self.claims += 1
            if self.claims == 1:
                raise RuntimeError("network blip")
            return await super().claim_next_clip()

    store = FlakyStore()
    store.add("a")
    process, ran = make_process(store)
    worker = ClipWorker(store, process, idle_poll_s=0.01)

    async def scenario() -> None:
        task = asyncio.create_task(worker.run_forever())
        for _ in range(100):
            if ran:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(scenario())
    assert ran == ["a"]
