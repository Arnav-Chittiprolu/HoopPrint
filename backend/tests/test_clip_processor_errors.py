"""Secondary-step failures must be logged and recorded on the clip, not swallowed."""

from __future__ import annotations

import asyncio
import logging
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import clip_processor
from app.services.clip_cache import ClipFileCache


class FakeSupabase:
    def __init__(self, fail: set[str]):
        self.fail = fail
        self.updates: list[dict] = []

    def _maybe_fail(self, step: str):
        if step in self.fail:
            raise RuntimeError(f"{step} boom")

    async def get_clip_by_id(self, clip_id):
        return {
            "id": clip_id,
            "user_id": "user-1",
            "source_type": "individual",
            "status": "queued",
            "storage_path": "user-1/clip.mp4",
            "clip_type": "shooting",
            "created_at": None,
        }

    async def update_clip(self, clip_id, fields):
        self.updates.append(fields)
        return {"id": clip_id, **fields}

    async def download_clip_file(self, path):
        return b"video"

    async def get_profile(self, user_id):
        return None

    async def delete_keypoints_for_clip(self, clip_id): ...
    async def insert_keypoints(self, rows): ...
    async def delete_clip_features(self, clip_id): ...
    async def insert_clip_features(self, rows): ...

    async def delete_clip_events(self, clip_id):
        self._maybe_fail("events")

    async def insert_clip_events(self, rows): ...

    async def list_clip_events(self, **kwargs):
        self._maybe_fail("role_profile")
        return []

    async def upsert_user_role_profile(self, row): ...

    async def upload_clip_file(self, *args, **kwargs):
        self._maybe_fail("overlay")

    async def list_done_clip_features_for_user(self, user_id):
        self._maybe_fail("profile_agg")
        return []

    async def replace_user_profile_agg(self, user_id, aggregated): ...


def _run(monkeypatch, fail: set[str]):
    store = FakeSupabase(fail)
    frame = SimpleNamespace(frame_index=0, keypoints=[], track_confidence=1.0)

    async def fake_extract_pose(*args, **kwargs):
        return [frame]

    patches = {
        "get_settings": lambda: None,
        "SupabaseService": lambda settings: store,
        "prepare_working_video": lambda path: path,
        "extract_pose_isolated": fake_extract_pose,
        "extract_clip_features": lambda *a, **k: [{"feature_name": "f", "value": 1.0}],
        "probe_video_fps": lambda path: 30.0,
        "extract_clip_events": lambda *a, **k: [],
        "aggregate_role_profile": lambda *a, **k: object(),
        "user_role_profile_to_row": lambda record: {},
        "render_pose_overlay_video": lambda *a, **k: b"overlay",
        "average_features_by_name": lambda rows: {},
    }
    for name, value in patches.items():
        monkeypatch.setattr(clip_processor, name, value)
    cache = ClipFileCache(Path(tempfile.mkdtemp()), ttl_s=600, max_bytes=10_000_000)
    monkeypatch.setattr(clip_processor, "get_clip_cache", lambda: cache)

    result = asyncio.run(clip_processor.process_clip("clip-1"))
    return result, store.updates[-1]


def test_clean_run_has_no_error_message(monkeypatch):
    result, final = _run(monkeypatch, set())
    assert final == {"status": "done", "error_message": None}
    assert result["failed_steps"] == []


@pytest.mark.parametrize("step", ["events", "role_profile", "overlay", "profile_agg"])
def test_step_failure_is_logged_and_recorded(monkeypatch, caplog, step):
    with caplog.at_level(logging.ERROR, logger=clip_processor.__name__):
        result, final = _run(monkeypatch, {step})

    assert final["status"] == "done"
    assert clip_processor.PARTIAL_STEP_MESSAGES[step] in final["error_message"]
    assert result["failed_steps"] == [step]

    records = [r for r in caplog.records if getattr(r, "step", None) == step]
    assert records and records[0].exc_info is not None


def test_multiple_failures_are_all_reported(monkeypatch):
    result, final = _run(monkeypatch, {"overlay", "profile_agg"})
    assert result["failed_steps"] == ["overlay", "profile_agg"]
    for step in ("overlay", "profile_agg"):
        assert clip_processor.PARTIAL_STEP_MESSAGES[step] in final["error_message"]
