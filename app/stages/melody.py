from __future__ import annotations

import numpy as np

from .. import audio
from .base import Context

STAGE_ID = "melody"
ANALYSIS_SR = 22050


def run(ctx: Context) -> dict:
    emitter = ctx.emitter
    separate = ctx.data.get("separate", {})
    stems = separate.get("stems") or {}
    if "vocals" in stems:
        source_name = "vocals"
    elif "other" in stems:
        source_name = "other"
    else:
        source_name = "mix"
    source = stems.get(source_name) or ctx.data["prepare"]["mix_path"]

    emitter.stage(STAGE_ID, "running", 0.1, f"提取旋律音高（{source_name}）")
    y, sr = audio.load_mono(source, ANALYSIS_SR)
    if len(y) > sr * 420:
        y = y[: sr * 420]
        emitter.log("INFO", "旋律分析仅取前 7 分钟", stage=STAGE_ID)

    import librosa

    f0, voiced_flag, voiced_prob = librosa.pyin(
        y,
        fmin=librosa.note_to_hz("C2"),
        fmax=librosa.note_to_hz("C7"),
        sr=sr,
        frame_length=2048,
        hop_length=512,
    )
    emitter.stage(STAGE_ID, "running", 0.85, "汇总旋律统计")
    times = librosa.times_like(f0, sr=sr, hop_length=512)
    voiced = f0[np.isfinite(f0)]
    if voiced.size:
        semitone_range = 12 * np.log2(float(voiced.max()) / float(voiced.min()) + 1e-9)
        prob = voiced_prob[np.isfinite(voiced_prob)]
        stats = {
            "pitch_mean_hz": round(float(voiced.mean()), 2),
            "pitch_median_hz": round(float(np.median(voiced)), 2),
            "pitch_min_hz": round(float(voiced.min()), 2),
            "pitch_max_hz": round(float(voiced.max())),
            "range_semitones": round(float(semitone_range), 2),
            "voiced_ratio": round(float(np.isfinite(f0).mean()), 3),
            "confidence_mean": round(float(prob.mean()), 3) if prob.size else 0.0,
        }
    else:
        stats = {
            "pitch_mean_hz": None,
            "pitch_median_hz": None,
            "pitch_min_hz": None,
            "pitch_max_hz": None,
            "range_semitones": None,
            "voiced_ratio": 0.0,
            "confidence_mean": 0.0,
        }

    contour = []
    step = max(1, len(f0) // 3000)
    for index in range(0, len(f0), step):
        value = f0[index]
        if not np.isfinite(value):
            continue
        contour.append(
            {
                "t": round(float(times[index]), 3),
                "hz": round(float(value), 2),
                "note": librosa.hz_to_note(float(value)),
            }
        )

    result = {"source": source_name, **stats, "contour": contour}
    ctx.save_json(STAGE_ID, result)
    emitter.stage(STAGE_ID, "done", 1.0, f"平均音高 {stats['pitch_mean_hz'] or 'N/A'} Hz")
    return result
