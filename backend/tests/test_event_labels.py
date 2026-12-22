"""Shot labels: reading the detector's answer and the /shot-label endpoints."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api.clips import get_supabase
from app.auth import CurrentUser, get_current_user
from app.main import create_app
from app.services.event_labels import ShotLabel, shot_prediction


def shot_event(**overrides) -> dict:
    return {
        "role_dimension": "catch_readiness",
        "gate_passed": True,
        "rejection_reason": None,
        "event_confidence": 0.8,
        "fps": 30.0,
        "signal_values": {"shot_origin": "pull_up", "release_frame_index": 45},
        **overrides,
    }


def rejected(reason: str) -> dict:
    return shot_event(
        gate_passed=False, rejection_reason=reason, event_confidence=None, signal_values={}
    )


class FakeSupabase:
    def __init__(self, *, clip_type="shot", status="done", events=None):
        self.clip = {"id": "c1", "user_id": "u1", "clip_type": clip_type, "status": status}
        self.events = [shot_event()] if events is None else events
        self.labels: dict[tuple[str, str], dict] = {}

    async def get_clip(self, clip_id, user_id):
        return self.clip if (clip_id, user_id) == ("c1", "u1") else None

    async def list_clip_events(self, clip_id):
        return self.events

    async def get_event_label(self, clip_id, role_dimension):
        return self.labels.get((clip_id, role_dimension))

    async def upsert_event_label(self, row):
        self.labels[(row["clip_id"], row["role_dimension"])] = row
        return row


def client_for(store: FakeSupabase, user_id: str = "u1") -> TestClient:
    app = create_app()
    app.dependency_overrides[get_supabase] = lambda: store
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(id=user_id, email=None)
    return TestClient(app)  # no context manager: the queue worker must not start


@pytest.mark.parametrize("origin", ["catch_and_shoot", "pull_up"])
def test_prediction_from_passed_event(origin):
    p = shot_prediction([shot_event(signal_values={"shot_origin": origin, "release_frame_index": 45})])
    assert p.label == ShotLabel(origin)
    assert p.event_time_s == pytest.approx(1.5)


def test_prediction_form_shot_is_an_answer_but_other_rejections_are_not():
    assert shot_prediction([rejected("form_shot")]).label == ShotLabel.form_shot
    undecided = shot_prediction([rejected("low_pose_visibility")])
    assert undecided.label is None
    assert undecided.rejection_reason == "low_pose_visibility"


def test_prediction_ignores_events_from_other_clip_types():
    assert shot_prediction([shot_event(role_dimension="playmaking")]).label is None
    assert shot_prediction([]).label is None


def test_save_stores_answer_with_what_the_detector_said():
    store = FakeSupabase()
    client = client_for(store)
    assert client.get("/clips/c1/shot-label").json()["label"] is None

    res = client.put("/clips/c1/shot-label", json={"label": "catch_and_shoot"})
    assert res.status_code == 200
    row = store.labels[("c1", "catch_readiness")]
    assert (row["label"], row["predicted_label"]) == ("catch_and_shoot", "pull_up")
    assert row["user_id"] == "u1"
    assert row["event_time_s"] == pytest.approx(1.5)
    assert row["detector_version"]


def test_label_survives_reprocessing():
    store = FakeSupabase()
    client = client_for(store)
    client.put("/clips/c1/shot-label", json={"label": "form_shot"})
    store.events = [shot_event(signal_values={"shot_origin": "catch_and_shoot"})]
    body = client.get("/clips/c1/shot-label").json()
    assert (body["label"], body["predicted_label"]) == ("form_shot", "catch_and_shoot")


def test_answer_can_be_changed():
    store = FakeSupabase()
    client = client_for(store)
    client.put("/clips/c1/shot-label", json={"label": "form_shot"})
    client.put("/clips/c1/shot-label", json={"label": "not_a_shot"})
    assert client.get("/clips/c1/shot-label").json()["label"] == "not_a_shot"
    assert len(store.labels) == 1


@pytest.mark.parametrize(
    ("store", "user_id", "label", "code"),
    [
        (FakeSupabase(), "someone-else", "pull_up", 404),
        (FakeSupabase(clip_type="pass"), "u1", "pull_up", 400),
        (FakeSupabase(status="processing"), "u1", "pull_up", 409),
        (FakeSupabase(), "u1", "layup", 422),
    ],
)
def test_save_rejects_bad_requests(store, user_id, label, code):
    res = client_for(store, user_id).put("/clips/c1/shot-label", json={"label": label})
    assert res.status_code == code
    assert store.labels == {}
