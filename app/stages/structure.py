from __future__ import annotations

import math

from ..model_versions import ALLIN1_SOURCE_REVISION
from ..model_runtime import run_worker
from .base import Context

STAGE_ID = "structure"
SEGMENT_END_TOLERANCE = 0.005


def _times(values, duration: float) -> tuple[list[float], bool]:
    if values is None:
        return [], False
    try:
        items = [float(value) for value in values]
    except (TypeError, ValueError, OverflowError):
        return [], True
    valid = all(math.isfinite(value) and 0 <= value <= duration for value in items)
    if not valid or any(right <= left for left, right in zip(items, items[1:])):
        return [], True
    return items, False


def _beat_positions(values, beat_count: int) -> tuple[list[int], bool]:
    if values is None:
        return [], False
    try:
        items = list(values)
        positions = [float(value) for value in items]
    except (TypeError, ValueError, OverflowError):
        return [], True
    if len(positions) != beat_count or any(
        isinstance(value, bool) or not math.isfinite(position) or position < 1 or not position.is_integer()
        for value, position in zip(items, positions)
    ):
        return [], True
    return [int(position) for position in positions], False


def _segments(values, duration: float) -> tuple[list[dict], bool]:
    if values is None:
        return [], False
    segments = []
    invalid = False
    for value in values:
        if not isinstance(value, dict):
            invalid = True
            continue
        try:
            start, end = float(value["start"]), float(value["end"])
        except (KeyError, TypeError, ValueError, OverflowError):
            invalid = True
            continue
        if (not math.isfinite(start) or not math.isfinite(end) or start < 0 or start > duration
                or end <= start or end > duration + SEGMENT_END_TOLERANCE):
            invalid = True
            continue
        segments.append({"start": start, "end": min(end, duration), "label": value.get("label")})
    segments.sort(key=lambda segment: segment["start"])
    if any(right["start"] < left["start"] for left, right in zip(segments, segments[1:])):
        invalid = True
    return segments, invalid


def run(ctx: Context) -> dict:
    prepared = ctx.data["prepare"]
    result = run_worker(ctx, STAGE_ID, {
        "kind": STAGE_ID,
        "mix_path": prepared["mix_path"],
        "output_dir": str(ctx.dir(STAGE_ID)),
        "device": ctx.pipeline_cfg.get("device", "auto"),
    })
    if result.get("status") != "done":
        ctx.save_json(STAGE_ID, result)
        return result

    duration = float(prepared["duration"])
    raw_bpm = result.get("bpm")
    try:
        bpm = float(raw_bpm) if raw_bpm is not None else None
    except (TypeError, ValueError, OverflowError):
        bpm = None
    invalid = raw_bpm is not None and (bpm is None or not math.isfinite(bpm) or bpm <= 0)
    if invalid:
        bpm = None

    beats, bad_beats = _times(result.get("beats"), duration)
    downbeats, bad_downbeats = _times(result.get("downbeats"), duration)
    beat_positions, bad_positions = _beat_positions(result.get("beat_positions"), len(beats))
    segments, bad_segments = _segments(result.get("segments"), duration)
    invalid = invalid or bad_beats or bad_downbeats or bad_positions or bad_segments

    normalized = {
        "status": "partial" if invalid else "done",
        "bpm": bpm,
        "beats": beats,
        "downbeats": downbeats,
        "beat_positions": beat_positions,
        "segments": segments,
        "duration": duration,
        "model": "harmonix-all",
        "provenance": result.get("provenance", {
            "model": "harmonix-all",
            "source_revision_expected": ALLIN1_SOURCE_REVISION,
            "source_revision_verified": False,
            "model_revision_verified": False,
        }),
        "source_revision_expected": ALLIN1_SOURCE_REVISION,
        "source_revision_verified": False,
    }
    if invalid:
        normalized["error"] = "曲式模型返回了无效时间或节拍数据"
    ctx.save_json(STAGE_ID, normalized)
    return normalized
