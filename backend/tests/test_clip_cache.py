"""The clip file cache should download each clip once and clean up after itself."""

from __future__ import annotations

import asyncio
import os
import time
from types import SimpleNamespace

import pytest

from app.api import clips as clips_api
from app.services import clip_cache as clip_cache_module
from app.services.clip_cache import ClipFileCache


class CountingDownloader:
    def __init__(self, data: bytes = b"video-bytes"):
        self.data = data
        self.calls: list[str] = []

    async def __call__(self, storage_path: str) -> bytes:
        self.calls.append(storage_path)
        await asyncio.sleep(0)
        return self.data


def _age_file(path, seconds: float) -> None:
    past = time.time() - seconds
    os.utime(path, (past, past))


def test_downloads_once_then_hits_cache(tmp_path):
    cache = ClipFileCache(tmp_path, ttl_s=600, max_bytes=10_000)
    download = CountingDownloader()

    async def run():
        first = await cache.get_path("u/clip.mp4", download)
        second = await cache.get_path("u/clip.mp4", download)
        return first, second

    first, second = asyncio.run(run())
    assert first == second
    assert first.read_bytes() == b"video-bytes"
    assert first.suffix == ".mp4"
    assert download.calls == ["u/clip.mp4"]


def test_concurrent_misses_share_one_download(tmp_path):
    cache = ClipFileCache(tmp_path, ttl_s=600, max_bytes=10_000)
    download = CountingDownloader()

    async def run():
        return await asyncio.gather(*(cache.get_path("u/clip.mov", download) for _ in range(5)))

    paths = asyncio.run(run())
    assert len(set(paths)) == 1
    assert paths[0].suffix == ".mov"
    assert download.calls == ["u/clip.mov"]


def test_expired_entry_is_downloaded_again(tmp_path):
    cache = ClipFileCache(tmp_path, ttl_s=600, max_bytes=10_000)
    download = CountingDownloader()
    path = asyncio.run(cache.get_path("u/clip.mp4", download))
    _age_file(path, 601)

    asyncio.run(cache.get_path("u/clip.mp4", download))
    assert download.calls == ["u/clip.mp4", "u/clip.mp4"]


def test_prune_removes_expired_and_lru_over_cap(tmp_path):
    cache = ClipFileCache(tmp_path, ttl_s=600, max_bytes=25)
    download = CountingDownloader(b"x" * 10)

    async def fill():
        return [await cache.get_path(f"u/{name}.mp4", download) for name in ("old", "a", "b", "c")]

    old, a, b, c = asyncio.run(fill())
    _age_file(old, 700)  # past the TTL
    _age_file(a, 300)  # least recently used, still fresh
    _age_file(b, 200)
    # c was just used, so it is protected by the in-use grace period.

    cache.prune()
    assert not old.exists()
    assert not a.exists()
    assert b.exists() and c.exists()


def test_recently_used_files_survive_size_cap(tmp_path):
    cache = ClipFileCache(tmp_path, ttl_s=600, max_bytes=5)
    path = asyncio.run(cache.get_path("u/big.mp4", CountingDownloader(b"x" * 50)))
    assert path.exists()


def test_invalidate_removes_cached_copy(tmp_path, monkeypatch):
    cache = ClipFileCache(tmp_path, ttl_s=600, max_bytes=10_000)
    monkeypatch.setattr(clip_cache_module, "get_clip_cache", lambda: cache)
    path = asyncio.run(cache.get_path("u/clip.mp4", CountingDownloader()))

    clip_cache_module.invalidate_clip_files(["u/clip.mp4", "u/never-cached.mp4"])
    assert not path.exists()


def test_failed_download_leaves_no_file(tmp_path):
    cache = ClipFileCache(tmp_path, ttl_s=600, max_bytes=10_000)

    async def broken(storage_path):
        raise RuntimeError("storage down")

    with pytest.raises(RuntimeError):
        asyncio.run(cache.get_path("u/clip.mp4", broken))
    assert list(tmp_path.iterdir()) == []


def test_first_frame_endpoint_downloads_clip_once(tmp_path, monkeypatch):
    cache = ClipFileCache(tmp_path, ttl_s=600, max_bytes=10_000)
    monkeypatch.setattr(clips_api, "get_clip_cache", lambda: cache)
    seen_paths: list[str] = []

    def fake_extract(path, *, at_s):
        seen_paths.append(path)
        return b"jpeg", 12.0

    monkeypatch.setattr(clips_api, "extract_frame_jpeg_from_path", fake_extract)
    download = CountingDownloader()

    class FakeSupabase:
        async def get_clip(self, clip_id, user_id):
            return {"id": clip_id, "storage_path": "u/clip.mp4"}

        download_clip_file = staticmethod(download)

    user = SimpleNamespace(id="u")

    async def scrub():
        for t in (0, 1.5, 4, 9):
            response = await clips_api.get_first_frame("clip-1", user=user, supabase=FakeSupabase(), t=t)
            assert response.body == b"jpeg"
            assert response.headers["X-Video-Duration"] == "12.000"

    asyncio.run(scrub())
    assert download.calls == ["u/clip.mp4"]
    assert len(set(seen_paths)) == 1
