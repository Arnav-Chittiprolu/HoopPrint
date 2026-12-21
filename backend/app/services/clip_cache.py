"""Short-lived on-disk cache of downloaded clip videos.

The bbox picker asks for a frame at a time, and processing usually follows
right after. Without this, every request downloaded the whole clip again.
Storage paths are unique per clip and never rewritten, so entries only need
to expire or be dropped when the clip is deleted.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import tempfile
import time
from functools import lru_cache
from pathlib import Path
from typing import Awaitable, Callable

from app.config import get_settings

logger = logging.getLogger(__name__)

# Never prune a file used this recently: a request may have just been handed its path.
IN_USE_GRACE_S = 60.0


class ClipFileCache:
    def __init__(self, root: Path, *, ttl_s: float, max_bytes: int):
        self.root = root
        self.ttl_s = ttl_s
        self.max_bytes = max_bytes
        self._locks: dict[str, asyncio.Lock] = {}

    def path_for(self, storage_path: str) -> Path:
        digest = hashlib.sha256(storage_path.encode("utf-8")).hexdigest()[:32]
        suffix = Path(storage_path).suffix.lower() or ".mp4"
        return self.root / f"{digest}{suffix}"

    async def get_path(
        self,
        storage_path: str,
        download: Callable[[str], Awaitable[bytes]],
    ) -> Path:
        """Return a local path for the clip, downloading it only on a miss."""
        path = self.path_for(storage_path)
        lock = self._locks.setdefault(str(path), asyncio.Lock())
        async with lock:
            if self._is_fresh(path):
                _touch(path)
                return path
            data = await download(storage_path)
            await asyncio.to_thread(self._write, path, data)
            del data
        await asyncio.to_thread(self.prune)
        return path

    def invalidate(self, storage_path: str) -> None:
        self.path_for(storage_path).unlink(missing_ok=True)

    def prune(self) -> None:
        """Drop expired entries, then least-recently-used ones over the size cap."""
        if not self.root.exists():
            return
        now = time.time()
        entries: list[tuple[float, int, Path]] = []
        for path in self.root.iterdir():
            if path.name.startswith(".tmp-"):
                # Leftover from a crashed write.
                if _age(path, now) > self.ttl_s:
                    path.unlink(missing_ok=True)
                continue
            try:
                stat = path.stat()
            except FileNotFoundError:
                continue
            if now - stat.st_mtime > self.ttl_s:
                path.unlink(missing_ok=True)
            else:
                entries.append((stat.st_mtime, stat.st_size, path))

        total = sum(size for _, size, _ in entries)
        for mtime, size, path in sorted(entries):
            if total <= self.max_bytes:
                break
            if now - mtime < IN_USE_GRACE_S:
                continue
            path.unlink(missing_ok=True)
            total -= size

    def _is_fresh(self, path: Path) -> bool:
        try:
            return time.time() - path.stat().st_mtime <= self.ttl_s
        except FileNotFoundError:
            return False

    def _write(self, path: Path, data: bytes) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=self.root, prefix=".tmp-", suffix=path.suffix)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(tmp_name, path)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise


def _touch(path: Path) -> None:
    try:
        os.utime(path)
    except FileNotFoundError:
        pass


def _age(path: Path, now: float) -> float:
    try:
        return now - path.stat().st_mtime
    except FileNotFoundError:
        return 0.0


@lru_cache(maxsize=1)
def get_clip_cache() -> ClipFileCache:
    settings = get_settings()
    root = Path(settings.clip_cache_dir) if settings.clip_cache_dir else (
        Path(tempfile.gettempdir()) / "hoopprint-clip-cache"
    )
    return ClipFileCache(
        root,
        ttl_s=settings.clip_cache_ttl_s,
        max_bytes=settings.clip_cache_max_mb * 1024 * 1024,
    )


def invalidate_clip_files(storage_paths: list[str]) -> None:
    """Best-effort removal of cached copies; never blocks a delete."""
    cache = get_clip_cache()
    for storage_path in storage_paths:
        try:
            cache.invalidate(storage_path)
        except OSError:
            logger.warning("clip_cache_invalidate_failed", exc_info=True)
