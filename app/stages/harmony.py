from __future__ import annotations

import numpy as np

from .. import audio
from .base import Context

STAGE_ID = "harmony"
ANALYSIS_SR = 22050
KEY_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

MAJOR_PROFILE = np.array(
    [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
)
MINOR_PROFILE = np.array(
    [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]
)


def _corr(a: np.ndarray, b: np.ndarray) -> float:
    if np.std(a) == 0 or np.std(b) == 0:
        return 0.0
    return float(np.corrcoef(a, b)[0, 1])


def _detect_key(chroma_mean: np.ndarray) -> dict:
    chroma = chroma_mean / (chroma_mean.max() + 1e-9)
    candidates = []
    for tonic in range(12):
        major = np.roll(MAJOR_PROFILE, tonic)
        minor = np.roll(MINOR_PROFILE, tonic)
        candidates.append(
            {"key": KEY_NAMES[tonic], "scale": "major", "score": _corr(chroma, major)}
        )
        candidates.append(
            {"key": KEY_NAMES[tonic], "scale": "minor", "score": _corr(chroma, minor)}
        )
    candidates.sort(key=lambda item: item["score"], reverse=True)
    best = candidates[0]
    return {
        "key": best["key"],
        "scale": best["scale"],
        "strength": round(best["score"], 4),
        "candidates": [
            {**item, "score": round(item["score"], 4)} for item in candidates[:5]
        ],
    }


def _template_chords(y, sr: int) -> list[dict]:
    import librosa
    from scipy.ndimage import median_filter

    hop = 2048
    chroma = librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=hop)
    chroma = median_filter(chroma, size=(1, 9))
    times = librosa.frames_to_time(
        np.arange(chroma.shape[1]), sr=sr, hop_length=hop
    )

    templates = []
    names = []
    for root in range(12):
        for scale, intervals in (
            ("maj", (0, 4, 7)),
            ("min", (0, 3, 7)),
        ):
            vec = np.zeros(12, dtype=float)
            for interval in intervals:
                vec[(root + interval) % 12] = 1.0
            vec /= np.linalg.norm(vec)
            templates.append(vec)
            names.append(KEY_NAMES[root] + ("" if scale == "maj" else "m"))
    templates = np.stack(templates)
    names.append("N")

    norms = np.linalg.norm(chroma, axis=0)
    valid = norms > 1e-6
    normalized = np.zeros_like(chroma)
    normalized[:, valid] = chroma[:, valid] / norms[valid]
    sims = templates @ normalized
    labels = np.argmax(sims, axis=0)
    scores = sims.max(axis=0)
    labels[~valid] = len(names) - 1
    labels[scores < 0.32] = len(names) - 1
    labels = median_filter(labels, size=5)

    segments = []
    if len(labels) == 0:
        return segments
    start_index = 0
    for index in range(1, len(labels) + 1):
        if index == len(labels) or labels[index] != labels[start_index]:
            start = float(times[start_index])
            end = float(times[index]) if index < len(times) else float(times[-1])
            chord = names[int(labels[start_index])]
            if chord != "N" and end - start >= 0.25:
                if segments and segments[-1]["chord"] == chord:
                    segments[-1]["end"] = round(end, 3)
                else:
                    segments.append(
                        {"start": round(start, 3), "end": round(end, 3), "chord": chord}
                    )
            start_index = index
    return segments


def _chordino(path: str, emitter=None) -> list[dict] | None:
    try:
        from chord_extractor.extractors import Chordino
    except ModuleNotFoundError as exc:
        if exc.name not in ("chord_extractor", "chord_extractor.extractors") and emitter is not None:
            emitter.exception(exc, "Chordino 依赖加载失败，回退模板和弦", stage=STAGE_ID, level="WARN")
        return None
    except Exception as exc:  # noqa: BLE001
        if emitter is not None:
            emitter.exception(exc, "Chordino 加载失败，回退模板和弦", stage=STAGE_ID, level="WARN")
        return None
    try:
        extractor = Chordino()
        raw = extractor.extract(str(path))
    except Exception as exc:  # noqa: BLE001
        if emitter is not None:
            emitter.exception(exc, "Chordino 运行失败，回退模板和弦", stage=STAGE_ID, level="WARN")
        return None
    items = [
        {"start": float(item.timestamp), "chord": item.chord}
        for item in raw
        if getattr(item, "chord", None) not in (None, "N")
    ]
    if not items:
        return None
    for index, item in enumerate(items):
        end = items[index + 1]["start"] if index + 1 < len(items) else item["start"] + 1.0
        item["end"] = round(end, 3)
        item["start"] = round(item["start"], 3)
    return items


def run(ctx: Context) -> dict:
    emitter = ctx.emitter
    separate = ctx.data.get("separate", {})
    stems = separate.get("stems") or {}
    source_name = "other" if "other" in stems else ("instrumental" if "instrumental" in stems else "mix")
    source = stems.get(source_name) or ctx.data["prepare"]["mix_path"]

    emitter.stage(STAGE_ID, "running", 0.1, f"分析调式与和弦（{source_name}）")
    y, sr = audio.load_mono(source, ANALYSIS_SR)

    import librosa

    chroma = librosa.feature.chroma_cqt(y=y, sr=sr)
    key_info = _detect_key(chroma.mean(axis=1))
    emitter.log(
        "INFO",
        f"调式：{key_info['key']} {key_info['scale']}（{key_info['strength']}）",
        stage=STAGE_ID,
    )
    emitter.stage(STAGE_ID, "running", 0.55, "识别和弦")

    chords = _chordino(source, emitter=emitter)
    method = "chordino"
    if not chords:
        chords = _template_chords(y, sr)
        method = "chroma_template"

    progression = []
    for segment in chords:
        if not progression or progression[-1] != segment["chord"]:
            progression.append(segment["chord"])

    result = {
        "source": source_name,
        "key": key_info,
        "method": method,
        "chord_count": len(chords),
        "progression": progression[:200],
        "chords": chords[:2000],
    }
    ctx.save_json(STAGE_ID, result)
    emitter.stage(STAGE_ID, "done", 1.0, f"{key_info['key']} {key_info['scale']}，{len(chords)} 个和弦段")
    return result
