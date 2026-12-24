"""User answers for what happened in a shot clip (ground truth for the shot model).

The label is what the user says happened. The detector's answer at that moment is
stored next to it, so "was the detector right?" can be worked out later even after
the clip is reprocessed and its clip_events rows are replaced.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel

from app.models.role_profile import RoleDimension

# Bump when the shot rules (or, later, the shot model) change what they output.
SHOT_DETECTOR_VERSION = "shot_rules_v2"  # v2: full pose model + smoothing, 23.976 fps accepted


class ShotLabel(str, Enum):
    catch_and_shoot = "catch_and_shoot"
    pull_up = "pull_up"
    form_shot = "form_shot"
    not_a_shot = "not_a_shot"


class ShotPrediction(BaseModel):
    """What the detector said. label is None when it could not decide."""

    label: ShotLabel | None = None
    confidence: float | None = None
    rejection_reason: str | None = None
    event_time_s: float | None = None
    signal_values: dict[str, Any] = {}


def shot_prediction(events: list[dict[str, Any]]) -> ShotPrediction:
    """Read the detector's answer from a clip's clip_events rows."""
    event = next(
        (e for e in events if e.get("role_dimension") == RoleDimension.catch_readiness.value),
        None,
    )
    if event is None:
        return ShotPrediction()

    signals = event.get("signal_values") or {}
    reason = event.get("rejection_reason")
    label: ShotLabel | None = None
    if event.get("gate_passed"):
        origin = signals.get("shot_origin")
        if origin in (ShotLabel.catch_and_shoot.value, ShotLabel.pull_up.value):
            label = ShotLabel(origin)
    elif reason == ShotLabel.form_shot.value:
        label = ShotLabel.form_shot

    fps = event.get("fps")
    release = signals.get("release_frame_index")
    event_time_s = None
    if isinstance(release, (int, float)) and isinstance(fps, (int, float)) and fps > 0:
        event_time_s = float(release) / float(fps)

    return ShotPrediction(
        label=label,
        confidence=event.get("event_confidence"),
        rejection_reason=reason,
        event_time_s=event_time_s,
        signal_values=signals,
    )


def shot_label_row(
    *, clip_id: str, user_id: str, label: ShotLabel, prediction: ShotPrediction
) -> dict[str, Any]:
    return {
        "clip_id": clip_id,
        "user_id": user_id,
        "role_dimension": RoleDimension.catch_readiness.value,
        "label": label.value,
        "predicted_label": prediction.label.value if prediction.label else None,
        "predicted_confidence": prediction.confidence,
        "rejection_reason": prediction.rejection_reason,
        "event_time_s": prediction.event_time_s,
        "signal_values": prediction.signal_values,
        "detector_version": SHOT_DETECTOR_VERSION,
    }
