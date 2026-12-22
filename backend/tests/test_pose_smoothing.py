from __future__ import annotations

import math
import random

from app.services.pose_job import FrameKeypoints
from app.services.pose_smoothing import RESET_GAP_S, smooth_frames


def _frame(index: int, x: float, y: float = 0.5, vis: float = 0.9) -> FrameKeypoints:
    return FrameKeypoints(
        frame_index=index,
        keypoints={
            "landmarks": [{"index": 16, "name": "right_wrist", "x": x, "y": y, "z": 0.1, "visibility": vis}],
            "confidence": vis,
        },
        track_confidence=vis,
    )


def _xs(frames) -> list[float]:
    return [f.keypoints["landmarks"][0]["x"] for f in frames]


def test_reduces_jitter_on_a_still_point():
    rng = random.Random(0)
    raw = [_frame(i, 0.5 + rng.uniform(-0.01, 0.01)) for i in range(60)]
    smoothed = smooth_frames(raw, fps=30)

    def spread(values):
        tail = values[10:]
        return max(tail) - min(tail)

    assert spread(_xs(smoothed)) < 0.5 * spread(_xs(raw))


def test_fast_motion_is_followed_closely():
    # A wrist sweeping 0.3 of the frame in a third of a second (a release).
    raw = [_frame(i, 0.3 + 0.03 * i) for i in range(11)]
    smoothed = smooth_frames(raw, fps=30)
    assert abs(_xs(smoothed)[-1] - _xs(raw)[-1]) < 0.05


def test_keeps_visibility_z_and_other_fields():
    raw = [_frame(i, 0.5, vis=0.42) for i in range(3)]
    out = smooth_frames(raw, fps=30)
    point = out[-1].keypoints["landmarks"][0]
    assert point["visibility"] == 0.42
    assert point["z"] == 0.1
    assert point["name"] == "right_wrist"
    assert out[-1].keypoints["confidence"] == 0.42
    assert [f.frame_index for f in out] == [0, 1, 2]


def test_gap_restarts_the_filter():
    fps = 30
    gap_frames = math.ceil(RESET_GAP_S * fps) + 5
    raw = [_frame(i, 0.2) for i in range(10)] + [_frame(10 + gap_frames, 0.8)]
    out = smooth_frames(raw, fps=fps)
    assert _xs(out)[-1] == 0.8


def test_no_fps_returns_input_unchanged():
    raw = [_frame(0, 0.1), _frame(1, 0.9)]
    assert smooth_frames(raw, fps=None) is raw
