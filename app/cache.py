from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .model_versions import ALLIN1_SOURCE_REVISION

CACHE_VERSION = 1
DEPENDENCIES = {
    "prepare": (), "separate": ("prepare",),
    "asr": ("separate",), "structure": ("prepare",),
    "rhythm": ("separate", "asr", "structure"),
    "harmony": ("separate",), "melody": ("separate",),
    "emotion": ("asr", "rhythm", "harmony", "melody", "structure"),
    "story": ("emotion", "asr", "rhythm", "harmony", "melody", "structure"),
}
PIPELINE_KEYS = {
    "prepare": (),
    "separate": ("separator", "demucs_model", "refine_stems", "roformer_model", "allow_no_separation", "device"),
    "structure": ("enable_structure", "model_python", "device"),
    "rhythm": ("use_beatnet",), "harmony": (), "melody": (),
    "asr": (), "emotion": ("enable_audio_emotion", "device"), "story": (),
}


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def file_digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(block)
    return hasher.hexdigest()


def stage_signature(ctx, stage_id: str) -> str:
    pipeline = {key: ctx.pipeline_cfg.get(key) for key in PIPELINE_KEYS[stage_id]}
    config = {"pipeline": pipeline}
    if stage_id == "asr":
        config["soniox"] = {k: v for k, v in ctx.cfg.get("soniox", {}).items() if k != "api_key"}
    if stage_id in {"emotion", "story"}:
        config["llm"] = {k: v for k, v in ctx.cfg.get("llm", {}).items() if k != "api_key"}
    if stage_id == "structure":
        config["source"] = ALLIN1_SOURCE_REVISION
    source = Path(__file__).parent / "stages" / f"{stage_id}.py"
    implementations = [source, Path(__file__), Path(__file__).parent / "audio.py"]
    if stage_id == "structure":
        implementations += [Path(__file__).parent / "model_worker.py", Path(__file__).parent / "model_runtime.py"]
    if stage_id in {"emotion", "story"}:
        implementations += [Path(__file__).parent / "prompts.py", Path(__file__).parent / "llm.py"]
    if stage_id == "emotion" and pipeline.get("enable_audio_emotion"):
        import importlib.util

        config["audio_emotion_dependencies"] = {
            name: importlib.util.find_spec(name) is not None for name in ("torch", "transformers")
        }
    return digest({
        "version": CACHE_VERSION, "input": ctx.input_sha256, "config": config,
        "implementation": [file_digest(path) for path in implementations],
        "upstream": {name: ctx.signatures.get(name) for name in DEPENDENCIES[stage_id]},
    })


def audio_valid(path, *, frames=None, sample_rate=None, channels=None) -> bool:
    if not path or not Path(path).is_file():
        return False
    try:
        import soundfile as sf
        info = sf.info(path)
        return (info.frames > 0 and (frames is None or info.frames == frames)
                and (sample_rate is None or info.samplerate == sample_rate)
                and (channels is None or info.channels == channels))
    except (OSError, RuntimeError, ValueError):
        return False


def cache_ok(stage_id: str, payload, signature: str) -> bool:
    if not isinstance(payload, dict) or payload.get("_signature") != signature:
        return False
    if payload.get("error") or payload.get("skipped") or payload.get("status") in {"partial", "blocked", "failed", "cancelled", "error"}:
        return False
    if stage_id == "emotion":
        audio = (payload.get("sources") or {}).get("audio") or {}
        if payload.get("audio_emotion_requested") and not audio.get("enabled"):
            return False
    if stage_id == "prepare":
        return audio_valid(payload.get("mix_path"))
    if stage_id == "separate":
        stems = payload.get("stems") or {}
        return bool(stems) and all(audio_valid(path) for path in stems.values())
    return True
