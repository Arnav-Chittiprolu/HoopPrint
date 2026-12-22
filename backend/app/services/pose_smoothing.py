"""Temporal smoothing of pose landmarks (One Euro filter).

MediaPipe runs on each sampled frame on its own, so landmarks jitter a few pixels
between frames even when the player is still. Gates that look for a release
peak or a catch on wrist height then trip on noise. The One Euro filter
(Casiez et al., CHI 2012) smooths hard when a point moves slowly and barely at
all when it moves fast, so a quick release is not delayed or flattened.

Coordinates are normalized image units; time comes from frame_index / fps.
A gap longer than RESET_GAP_S (missed detections, tracker lost) restarts the
filter so a landmark never slides across the gap.
"""

from __future__ import annotations

import math
from dataclasses import replace
from typing import TypeVar

# Tuned for normalized coordinates at 24-60 fps: min_cutoff sets smoothing at
# rest (lower = smoother), beta how fast it opens up with speed.
MIN_CUTOFF_HZ = 1.5
BETA = 8.0
D_CUTOFF_HZ = 1.0
RESET_GAP_S = 0.25

T = TypeVar("T")


def _alpha(cutoff_hz: float, dt: float) -> float:
    tau = 1.0 / (2.0 * math.pi * cutoff_hz)
    return 1.0 / (1.0 + tau / dt)


class OneEuro:
    def __init__(self, min_cutoff: float = MIN_CUTOFF_HZ, beta: float = BETA, d_cutoff: float = D_CUTOFF_HZ):
        self.min_cutoff = min_cutoff
        self.beta = beta
        self.d_cutoff = d_cutoff
        self.x: float | None = None
        self.dx = 0.0
        self.t: float | None = None

    def __call__(self, value: float, t: float) -> float:
        if self.x is None or self.t is None or t <= self.t:
            self.x, self.dx, self.t = value, 0.0, t
            return value
        dt = t - self.t
        dx = (value - self.x) / dt
        self.dx = self.dx + _alpha(self.d_cutoff, dt) * (dx - self.dx)
        cutoff = self.min_cutoff + self.beta * abs(self.dx)
        self.x = self.x + _alpha(cutoff, dt) * (value - self.x)
        self.t = t
        return self.x


def smooth_frames(frames: list[T], fps: float | None) -> list[T]:
    """Return frames (FrameKeypoints-like, ordered by frame_index) with smoothed x/y.

    Visibility, z and every other field are kept as-is.
    """
    if not frames or not fps or fps <= 0:
        return frames
    filters: dict[tuple[str, str], OneEuro] = {}
    last_t: float | None = None
    out: list[T] = []
    for frame in frames:
        t = frame.frame_index / fps  # type: ignore[attr-defined]
        if last_t is not None and t - last_t > RESET_GAP_S:
            filters.clear()
        last_t = t
        keypoints = frame.keypoints  # type: ignore[attr-defined]
        points = []
        for point in keypoints.get("landmarks") or []:
            name = str(point.get("name", point.get("index")))
            new = dict(point)
            for axis in ("x", "y"):
                f = filters.setdefault((name, axis), OneEuro())
                new[axis] = f(float(point[axis]), t)
            points.append(new)
        out.append(replace(frame, keypoints={**keypoints, "landmarks": points}))  # type: ignore[type-var]
    return out
