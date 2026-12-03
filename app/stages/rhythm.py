from __future__ import annotations

import importlib
import importlib.util
import os
import re
import subprocess
import sys
import types
from pathlib import Path

import numpy as np

from .. import audio
from .base import Context

STAGE_ID = "rhythm"
ANALYSIS_SR = 22050


def _tempo(onset_env, sr: int, emitter=None) -> float | None:
    import librosa

    try:
        tempo = librosa.feature.rhythm.tempo
    except AttributeError:
        tempo = librosa.feature.tempo
    try:
        value = tempo(onset_envelope=onset_env, sr=sr)
    except Exception as exc:  # noqa: BLE001
        if emitter is not None:
            emitter.exception(exc, "节奏速度估计失败，回退兼容 API", stage=STAGE_ID, level="WARN")
        value = librosa.feature.tempo(onset_envelope=onset_env, sr=sr)
    arr = np.atleast_1d(value).astype(float)
    return float(arr[0]) if arr.size else None


def _beat_track(y, sr: int):
    import librosa

    tempo, beats = librosa.beat.beat_track(y=y, sr=sr, units="time")
    tempo_arr = np.atleast_1d(tempo).astype(float)
    return (
        float(tempo_arr[0]) if tempo_arr.size else None,
        np.asarray(beats, dtype=float),
    )


def _ensure_beatnet(emitter, downloads: dict) -> None:
    if importlib.util.find_spec("BeatNet") is not None:
        return
    emitter.log("INFO", "BeatNet 未安装，正在当前 Python 环境中自动安装", stage=STAGE_ID)
    pip_index = os.environ.get("PIP_INDEX_URL", "").strip()
    if not pip_index:
        from ..net_sources import pick_pip

        pip_index = pick_pip(downloads.get("mirror_mode", "auto"))
    result = subprocess.run(
        [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-input", "--index-url", pip_index, "BeatNet"],
        capture_output=True,
        text=True,
        timeout=600,
    )
    if result.returncode:
        raise RuntimeError(f"BeatNet 自动安装失败（pip 退出码 {result.returncode}）")
    importlib.invalidate_caches()
    if importlib.util.find_spec("BeatNet") is None:
        raise RuntimeError("BeatNet 安装完成后仍无法导入")
    emitter.log("INFO", "BeatNet 自动安装完成", stage=STAGE_ID)


def _beatnet_beats(path: str) -> list[dict]:
    sys.modules.setdefault("pyaudio", types.ModuleType("pyaudio"))
    from BeatNet.BeatNet import BeatNet

    model = BeatNet(1, mode="offline", inference_model="DBN", plot=[], thread=False)
    raw = model.process(path)
    out = []
    for item in raw:
        out.append({"t": round(float(item[0]), 4), "beat": int(item[1])})
    return out


def _band_onsets(y, sr: int, onsets: np.ndarray, hop: int = 512) -> dict:
    if not len(onsets):
        return {"low": 0, "mid": 0, "high": 0}
    import librosa

    spec = np.abs(librosa.stft(y, n_fft=2048, hop_length=hop))
    freqs = librosa.fft_frequencies(sr=sr, n_fft=2048)
    low = freqs < 150
    mid = (freqs >= 150) & (freqs < 2000)
    high = freqs >= 2000
    counts = {"low": 0, "mid": 0, "high": 0}
    for t in onsets:
        frame = min(spec.shape[1] - 1, max(0, int(t * sr / hop)))
        energies = {
            "low": float(spec[low, frame].sum()),
            "mid": float(spec[mid, frame].sum()),
            "high": float(spec[high, frame].sum()),
        }
        counts[max(energies, key=energies.get)] += 1
    return counts


def _analyze_stem(path: str, beats: np.ndarray, emitter=None) -> dict:
    import librosa

    y, sr = audio.load_mono(path, ANALYSIS_SR)
    duration = len(y) / sr if sr else 0.0
    onset_env = librosa.onset.onset_strength(y=y, sr=sr)
    onsets = librosa.onset.onset_detect(
        onset_envelope=onset_env, sr=sr, units="time", backtrack=True
    )
    onsets = np.asarray(onsets, dtype=float)
    tempo = _tempo(onset_env, sr, emitter=emitter)

    if len(beats) > 1:
        distances = np.abs(onsets[:, None] - beats[None, :]).min(axis=1)
        aligned = float(np.mean(distances < 0.05)) if onsets.size else None
        syncopation = float(np.mean(distances >= 0.05)) if onsets.size else None
        intervals = np.diff(beats)
        intervals = intervals[(intervals > 0.1) & (intervals < 3.0)]
        stability = (
            float(1 - np.std(intervals) / (np.mean(intervals) + 1e-9))
            if intervals.size > 1
            else None
        )
    else:
        aligned = None
        syncopation = None
        stability = None

    rms = librosa.feature.rms(y=y)[0]
    rms_db = 20 * np.log10(np.maximum(rms, 1e-8))
    return {
        "duration": round(float(duration), 3),
        "onset_count": int(len(onsets)),
        "onset_rate_per_sec": round(float(len(onsets) / duration), 3) if duration else 0.0,
        "tempo_bpm": round(tempo, 2) if tempo else None,
        "beat_aligned_ratio": round(aligned, 3) if aligned is not None else None,
        "syncopation_ratio": round(syncopation, 3) if syncopation is not None else None,
        "tempo_stability": round(stability, 3) if stability is not None else None,
        "rms_mean": round(float(rms.mean()), 5) if rms.size else None,
        "rms_db_p05": round(float(np.percentile(rms_db, 5)), 2) if rms_db.size else None,
        "rms_db_p95": round(float(np.percentile(rms_db, 95)), 2) if rms_db.size else None,
        "onsets": [round(float(x), 3) for x in onsets[:5000]],
        "band_onsets": _band_onsets(y, sr, onsets),
    }


def _vocal_rhythm(lyrics: dict | None, duration: float) -> dict | None:
    if not lyrics or not lyrics.get("lines") or not duration:
        return None
    lines = lyrics["lines"]
    total_units = 0
    for line in lines:
        text = line.get("text", "")
        total_units += len(re.findall(r"[㐀-鿿぀-ヿ가-힯]", text))
        total_units += len(re.findall(r"[A-Za-z0-9]+", text))
    gaps = []
    for prev, cur in zip(lines, lines[1:]):
        gap = float(cur.get("start", 0)) - float(prev.get("end", 0))
        if gap > 0:
            gaps.append(gap)
    voiced_duration = sum(
        max(0.0, float(line.get("end", 0)) - float(line.get("start", 0)))
        for line in lines
    )
    return {
        "line_count": len(lines),
        "units_per_sec": round(total_units / max(voiced_duration, 1e-6), 3),
        "phrases_per_min": round(len(lines) / max(duration, 1e-6) * 60, 2),
        "avg_phrase_sec": round(voiced_duration / max(len(lines), 1), 2),
        "pause_ratio": round(sum(gaps) / max(duration, 1e-6), 3),
        "avg_pause_sec": round(sum(gaps) / len(gaps), 2) if gaps else 0.0,
    }


def _structure_grid(structure: dict | None):
    """Only a completed, finite, increasing grid may replace fallback detection."""
    if not structure or structure.get("status") != "done":
        return None
    try:
        bpm = float(structure.get("bpm"))
        beats = np.asarray(structure.get("beats"), dtype=float)
        if (
            not np.isfinite(bpm) or bpm <= 0 or beats.ndim != 1
            or beats.size < 2 or not np.isfinite(beats).all()
            or (beats < 0).any() or not (np.diff(beats) > 0).all()
        ):
            return None
    except (TypeError, ValueError, OverflowError):
        return None
    return bpm, beats


def run(ctx: Context) -> dict:
    emitter = ctx.emitter
    separate = ctx.data.get("separate", {})
    stems = separate.get("stems") or {}
    mix = ctx.data["prepare"]["mix_path"]
    if not stems:
        stems = {"mix": mix}

    emitter.stage(STAGE_ID, "running", 0.05, "计算全曲节拍网格")
    y_mix, sr_mix = audio.load_mono(mix, ANALYSIS_SR)
    structure_grid = _structure_grid(ctx.data.get("structure"))
    if structure_grid is not None:
        global_tempo, global_beats = structure_grid
        beat_source = tempo_source = "allin1"
    else:
        global_tempo, global_beats = _beat_track(y_mix, sr_mix)
        beat_source = tempo_source = "librosa"
    emitter.log(
        "INFO",
        f"全曲节拍：{global_tempo or 0:.1f} BPM，{len(global_beats)} 个拍点",
        stage=STAGE_ID,
    )

    beatnet_beats = None
    if structure_grid is None and ctx.pipeline_cfg.get("use_beatnet") and "drums" in stems:
        try:
            emitter.log("INFO", "使用 BeatNet 检测鼓轨节拍", stage=STAGE_ID)
            _ensure_beatnet(emitter, ctx.cfg.get("downloads", {}))
            candidate = _beatnet_beats(stems["drums"])
            candidate_beats = np.asarray([b["t"] for b in candidate], dtype=float)
            if (candidate_beats.size < 2 or not np.isfinite(candidate_beats).all()
                    or (candidate_beats < 0).any() or not (np.diff(candidate_beats) > 0).all()):
                raise ValueError("无有效 BeatNet 节拍网格")
            beatnet_beats = candidate
            global_beats = candidate_beats
            beat_source = "BeatNet"
            emitter.log(
                "INFO", f"BeatNet 输出 {len(beatnet_beats)} 个拍点", stage=STAGE_ID
            )
        except Exception as exc:  # noqa: BLE001
            emitter.exception(exc, "BeatNet 检测失败，回退 librosa", stage=STAGE_ID, level="WARN")
            emitter.log("WARN", f"BeatNet 不可用（{exc}），回退 librosa", stage=STAGE_ID)

    analysis: dict[str, dict] = {}
    names = list(stems)
    for index, name in enumerate(names):
        base = 0.15 + 0.7 * index / max(len(names), 1)
        emitter.stage(STAGE_ID, "running", base, f"分析 {name} 轨节奏")
        emitter.log("INFO", f"分析 {name} 轨节奏", stage=STAGE_ID)
        analysis[name] = _analyze_stem(stems[name], global_beats, emitter=emitter)

    result = {
        "global": {
            "source": beat_source,
            "beat_source": beat_source,
            "tempo_source": tempo_source,
            "tempo_bpm": round(global_tempo, 2) if global_tempo else None,
            "beat_count": int(len(global_beats)),
            "beats": [round(float(x), 3) for x in global_beats[:5000]],
            "beatnet": beatnet_beats,
            "duration": round(len(y_mix) / sr_mix, 3),
        },
        "stems": analysis,
        "vocal_rhythm": _vocal_rhythm(ctx.data.get("asr"), len(y_mix) / sr_mix),
    }
    ctx.save_json(STAGE_ID, result)
    emitter.stage(STAGE_ID, "done", 1.0, f"{len(analysis)} 条轨道")
    return result
