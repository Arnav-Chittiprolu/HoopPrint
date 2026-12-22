"""Offline evaluation of pose quality and role-event gates.

    cd backend
    PYTHONPATH=. .venv/bin/python -m app.scripts.eval_pipeline            # local manifest
    PYTHONPATH=. .venv/bin/python -m app.scripts.eval_pipeline --db       # + Supabase clips
    POSE_MODEL=heavy PYTHONPATH=. .venv/bin/python -m app.scripts.eval_pipeline --out heavy.json

Runs the production pose entry point (`extract_pose_for_source`) and the role gates
on each clip and prints one row per clip plus totals. Pose settings come from the
same env vars / .env as the API. Read-only: nothing is written to Supabase.

Clip sources
- `../datasets/eval_manifest.json`: local clips (path, clip_type, source, box, expect).
- `--db`: processed clips in Supabase with their player boxes (cached in .eval_cache/).

Pose metrics (higher is better unless noted)
- detect: share of sampled frames with an accepted pose
- wrist_vis / elbow_vis: mean MediaPipe visibility of the dominant-side joint
- jitter (lower is better): median frame-to-frame wrist acceleration in body
  lengths. Real motion is smooth; detector noise is not.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path

import certifi
import cv2
import httpx
import numpy as np

from app.config import get_settings
from app.services import pose_extraction
from app.services.pose_job import FrameKeypoints as JobFrame
from app.services.features.geometry import parse_frames, side_names
from app.services.features.heuristics import mean_standing_height
from app.services.role_profile.extract_events import extract_clip_events
from app.services.video_meta import probe_video_fps

BACKEND_DIR = Path(__file__).resolve().parents[2]
CACHE_DIR = BACKEND_DIR / ".eval_cache"
DEFAULT_MANIFEST = BACKEND_DIR.parent / "datasets" / "eval_manifest.json"
EVAL_USER = "00000000-0000-0000-0000-000000000000"


def load_manifest(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows = json.loads(path.read_text())
    clips = []
    for row in rows:
        local = (path.parent / row["path"]).resolve()
        clips.append(
            {
                "id": row["path"],
                "label": Path(row["path"]).stem[-28:],
                "clip_type": row["clip_type"],
                "source_type": row.get("source", "individual"),
                "box": row.get("box"),
                "dominant_hand": row.get("hand", "right"),
                "expect": row.get("expect"),
                "local_path": str(local),
            }
        )
    return clips


async def load_db_clips() -> list[dict]:
    from app.services.supabase_client import SupabaseService

    settings = get_settings()
    headers = {
        "apikey": settings.supabase_service_role_key,
        "Authorization": f"Bearer {settings.supabase_service_role_key}",
    }
    base = settings.supabase_url.rstrip("/")
    async with httpx.AsyncClient(timeout=30.0, verify=certifi.where()) as client:
        r = await client.get(f"{base}/rest/v1/clips?status=eq.done&select=*&order=created_at", headers=headers)
        r.raise_for_status()
        rows = r.json()
    supabase = SupabaseService(settings)
    CACHE_DIR.mkdir(exist_ok=True)
    clips = []
    for row in rows:
        box = await supabase.get_player_box(row["id"])
        profile = await supabase.get_profile(row["user_id"]) or {}
        local = CACHE_DIR / f"{row['id']}{Path(row['storage_path']).suffix or '.mp4'}"
        if not local.is_file():
            local.write_bytes(await supabase.download_clip_file(row["storage_path"]))
        clips.append(
            {
                "id": row["id"],
                "label": "db:" + row["id"][:8],
                "clip_type": row["clip_type"],
                "source_type": row.get("source_type") or "individual",
                "box": box,
                "dominant_hand": profile.get("dominant_hand") or "right",
                "expect": None,
                "local_path": str(local),
            }
        )
    return clips


def pose_metrics(frames, dominant_hand: str, sampled: int) -> dict:
    parsed = parse_frames(frames)
    names = side_names(dominant_hand)
    vis: dict[str, list[float]] = {"wrist": [], "elbow": []}
    for _, lk in parsed:
        for k in vis:
            p = lk.get(names[k])
            vis[k].append(float(p.get("visibility") or 0.0) if p else 0.0)

    standing = mean_standing_height(parsed) or 1.0
    pts: list[tuple[int, np.ndarray]] = []
    for idx, lk in parsed:
        xy = lk.xy(names["wrist"])
        if xy is not None:
            pts.append((idx, np.asarray(xy, dtype=float)))
    # Steps between samples vary with frame_step; compare per-frame acceleration.
    jerks = []
    for (i0, a), (i1, b), (i2, c) in zip(pts, pts[1:], pts[2:]):
        d1, d2 = i1 - i0, i2 - i1
        if 0 < d1 <= 4 and d1 == d2:
            jerks.append(float(np.linalg.norm(a - 2 * b + c)) / (d1 * d1) / standing)
    return {
        "detect": round(min(1.0, len(frames) / max(sampled, 1)), 2),
        "wrist_vis": round(statistics.mean(vis["wrist"]), 2) if vis["wrist"] else 0.0,
        "elbow_vis": round(statistics.mean(vis["elbow"]), 2) if vis["elbow"] else 0.0,
        "jitter": round(statistics.median(jerks), 4) if jerks else None,
    }


def run_clip(clip: dict) -> dict:
    cap = cv2.VideoCapture(clip["local_path"])
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    cap.release()
    fps = probe_video_fps(clip["local_path"])

    box = clip.get("box")
    bbox = None
    start_s = 0.0
    if clip["source_type"] == "gameplay":
        if not box:
            return {**_head(clip), "error": "gameplay clip without a box"}
        bbox = (float(box["x"]), float(box["y"]), float(box["w"]), float(box["h"]))
        start_s = float(box.get("start_s") or 0.0)

    t0 = time.perf_counter()
    try:
        frames = pose_extraction.extract_pose_for_source(
            clip["local_path"], source=clip["source_type"], bbox=bbox, start_s=start_s
        )
    except Exception as exc:  # report and keep going
        return {**_head(clip), "error": f"{type(exc).__name__}: {exc}"}
    elapsed = time.perf_counter() - t0
    # Same conversion production does when reading the pose subprocess's JSON.
    frames = [
        JobFrame(frame_index=f.frame_index, keypoints=f.keypoints, track_confidence=f.track_confidence)
        for f in frames
    ]

    step = pose_extraction.FRAME_STEP
    sampled = max(1, (total - int(start_s * (fps or 0))) // step)
    events = extract_clip_events(
        frames,
        clip_id="00000000-0000-0000-0000-000000000001",
        user_id=EVAL_USER,
        clip_type=clip["clip_type"],
        dominant_hand=clip["dominant_hand"],
        video_fps=fps,
    )
    return {
        **_head(clip),
        "secs": round(elapsed, 1),
        **pose_metrics(frames, clip["dominant_hand"], sampled),
        "events": [
            {
                "pass": e.gate_passed,
                "reason": e.rejection_reason,
                "conf": None if e.event_confidence is None else round(e.event_confidence, 2),
                "signals": {
                    k: (round(v, 3) if isinstance(v, float) else v)
                    for k, v in (e.signal_values or {}).items()
                },
            }
            for e in events
        ],
    }


def _head(clip: dict) -> dict:
    return {
        "id": clip["id"],
        "label": clip["label"],
        "type": clip["clip_type"],
        "source": clip["source_type"],
        "expect": clip.get("expect"),
    }


def summarize(rows: list[dict]) -> dict:
    ok = [r for r in rows if "error" not in r]

    def mean(key):
        vals = [r[key] for r in ok if r.get(key) is not None]
        return round(statistics.mean(vals), 3) if vals else None

    events = [e for r in ok for e in r["events"]]
    expected = [r for r in ok if r.get("expect")]
    agree = sum(
        1
        for r in expected
        if (r["expect"] == "pass") == any(e["pass"] for e in r["events"])
    )
    reasons: dict[str, int] = {}
    for e in events:
        if e["reason"]:
            reasons[e["reason"]] = reasons.get(e["reason"], 0) + 1
    return {
        "clips": len(rows),
        "errors": len(rows) - len(ok),
        "detect": mean("detect"),
        "wrist_vis": mean("wrist_vis"),
        "elbow_vis": mean("elbow_vis"),
        "jitter": mean("jitter"),
        "secs_total": round(sum(r["secs"] for r in ok), 1),
        "events_passed": f"{sum(e['pass'] for e in events)}/{len(events)}",
        "expect_agree": f"{agree}/{len(expected)}",
        "rejections": dict(sorted(reasons.items(), key=lambda kv: -kv[1])),
    }


def settings_line() -> str:
    pe = pose_extraction
    return " ".join(
        f"{k}={getattr(pe, k)}"
        for k in ("POSE_MODEL", "FRAME_STEP", "WORK_MAX_SIDE", "POSE_INPUT_MAX_SIDE", "POSE_SMOOTHING")
        if hasattr(pe, k)
    )


async def _main(args) -> None:
    clips = load_manifest(Path(args.manifest))
    if args.db:
        clips += await load_db_clips()
    if args.only:
        clips = [c for c in clips if any(o in c["id"] for o in args.only)]
    print(f"# {settings_line()} clips={len(clips)}", flush=True)

    rows = []
    for clip in clips:
        row = await asyncio.to_thread(run_clip, clip)
        rows.append(row)
        if "error" in row:
            print(f"{row['label']:<30} {row['type']:<5} ERROR {row['error']}", flush=True)
            continue
        passed = sum(e["pass"] for e in row["events"])
        reasons = sorted({e["reason"] for e in row["events"] if e["reason"]})
        exp = f" expect={row['expect']}" if row["expect"] else ""
        print(
            f"{row['label']:<30} {row['type']:<5} {row['secs']:>5}s detect={row['detect']:.2f} "
            f"wrist={row['wrist_vis']:.2f} elbow={row['elbow_vis']:.2f} jitter={row['jitter']} "
            f"events={passed}/{len(row['events'])}{exp} {','.join(reasons)}",
            flush=True,
        )
    summary = summarize(rows)
    print("# summary", json.dumps(summary))
    if args.out:
        Path(args.out).write_text(json.dumps({"settings": settings_line(), "summary": summary, "rows": rows}, indent=1))


def main() -> None:
    p = argparse.ArgumentParser(description="Evaluate pose quality and role gates on clips")
    p.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    p.add_argument("--db", action="store_true", help="also evaluate processed Supabase clips")
    p.add_argument("--only", nargs="*", help="substrings of clip paths / ids to run")
    p.add_argument("--out", help="write full results JSON here")
    asyncio.run(_main(p.parse_args()))


if __name__ == "__main__":
    main()
