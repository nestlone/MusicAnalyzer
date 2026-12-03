from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from .. import audio, llm, prompts
from .base import Context

STAGE_ID = "emotion"


def _heuristic(rhythm: dict | None, harmony: dict | None) -> dict | None:
    if not rhythm and not harmony:
        return None
    tempo = None
    if rhythm:
        tempo = rhythm.get("global", {}).get("tempo_bpm")
        drums = rhythm.get("stems", {}).get("drums", {})
        tempo = tempo or drums.get("tempo_bpm")
    scale = (harmony or {}).get("key", {}).get("scale")
    energy_db = None
    if rhythm:
        mix = rhythm.get("stems", {}).get("mix", {}) or rhythm.get("stems", {}).get("drums", {})
        energy_db = mix.get("rms_db_p95")

    tempo_norm = float(np.clip(((tempo or 90) - 50) / 130, 0, 1))
    mode = 1.0 if scale == "major" else (-1.0 if scale == "minor" else 0.0)
    energy_norm = float(np.clip(((energy_db if energy_db is not None else -18) + 30) / 30, 0, 1))
    valence = float(np.clip(0.5 + 0.16 * mode + 0.14 * (tempo_norm - 0.5) + 0.10 * (energy_norm - 0.5), 0, 1))
    arousal = float(np.clip(0.25 + 0.45 * tempo_norm + 0.30 * energy_norm, 0, 1))
    tags = []
    if scale == "major":
        tags.append("明亮")
    elif scale == "minor":
        tags.append("低沉")
    if tempo and tempo >= 120:
        tags.append("偏快")
    elif tempo and tempo <= 80:
        tags.append("偏慢")
    if arousal >= 0.65:
        tags.append("高能")
    elif arousal <= 0.35:
        tags.append("安静")
    return {
        "method": "heuristic",
        "valence": round(valence, 3),
        "arousal": round(arousal, 3),
        "tags": tags,
        "inputs": {"tempo_bpm": tempo, "scale": scale, "energy_db": energy_db},
        "confidence": "low",
        "note": "基于速度、调式和响度的粗略估计，仅作参考",
    }


def _audio_emotion(vocals_path: str, enabled: bool) -> dict:
    if not enabled:
        return {"enabled": False, "reason": "未启用音频情感模型"}
    try:
        import torch
        from transformers import AutoFeatureExtractor, AutoModelForAudioClassification
    except Exception as exc:  # noqa: BLE001
        return {"enabled": False, "reason": f"缺少 transformers/torch: {exc}"}

    try:
        model_id = "audeering/wav2vec2-large-robust-12-ft-emotion-msp-dim"
        feature_extractor = AutoFeatureExtractor.from_pretrained(model_id)
        model = AutoModelForAudioClassification.from_pretrained(model_id)
        model.eval()

        y, sr = audio.load_mono(vocals_path, 16000)
        max_samples = 16000 * 120
        if len(y) > max_samples:
            y = y[:max_samples]
        chunk = 16000 * 30
        values = []
        with torch.inference_mode():
            for start in range(0, len(y), chunk):
                piece = y[start : start + chunk]
                if len(piece) < 16000:
                    continue
                inputs = feature_extractor(
                    piece, sampling_rate=16000, return_tensors="pt"
                )
                logits = model(**inputs).logits[0].detach().cpu().numpy()
                values.append(logits)
        if not values:
            return {"enabled": False, "reason": "音频过短"}
        mean = np.mean(np.stack(values), axis=0)
        labels = model.config.id2label or {0: "arousal", 1: "dominance", 2: "valence"}
        mapped = {}
        for index, value in enumerate(mean.tolist()):
            mapped[str(labels.get(index, index)).lower()] = round(float(value), 4)
        return {
            "enabled": True,
            "model": model_id,
            "arousal": mapped.get("arousal"),
            "dominance": mapped.get("dominance"),
            "valence": mapped.get("valence"),
            "raw": mapped,
            "confidence": "medium",
            "note": "语音情感模型，唱腔属于域外数据，仅作参考",
        }
    except Exception as exc:  # noqa: BLE001
        return {"enabled": False, "reason": str(exc)}


def _lyrics_emotion(ctx: Context, features: str, title: str, duration: float) -> dict:
    llm_cfg = ctx.cfg.get("llm", {})
    if not (llm_cfg.get("api_key") or "").strip():
        return {"enabled": False, "reason": "未配置 LLM API Key"}
    lyrics = ctx.data.get("asr")
    if not lyrics or not lyrics.get("lines"):
        return {"enabled": False, "reason": "没有可用歌词"}
    try:
        content, reasoning = llm.chat(
            llm_cfg,
            prompts.EMOTION_SYSTEM,
            prompts.emotion_prompt(title, duration, features, lyrics),
            emitter=ctx.emitter,
            stage=STAGE_ID,
        )
        if reasoning:
            Path(ctx.dir(STAGE_ID) / "emotion_reasoning.txt").write_text(
                reasoning, encoding="utf-8"
            )
            ctx.emitter.log(
                "INFO",
                f"情绪思考过程已保存（{len(reasoning)} 字）",
                stage=STAGE_ID,
            )
        parsed = llm.extract_json(content)
        parsed["enabled"] = True
        return parsed
    except Exception as exc:  # noqa: BLE001
        ctx.emitter.log("WARN", f"歌词情绪分析失败: {exc}", stage=STAGE_ID)
        return {"enabled": False, "reason": str(exc)}


def _fuse(sources: dict) -> dict:
    weights = {"music": 0.25, "audio": 0.45, "lyrics": 0.30}
    vals = []
    arcs = []
    tags = set()
    for name, weight in weights.items():
        source = sources.get(name) or {}
        if name == "lyrics" and source.get("enabled"):
            overall = source.get("overall") or {}
            valence = overall.get("valence")
            arousal = overall.get("arousal")
            tags.update(overall.get("tags") or [])
        else:
            valence = source.get("valence")
            arousal = source.get("arousal")
            tags.update(source.get("tags") or [])
        if isinstance(valence, (int, float)) and isinstance(arousal, (int, float)):
            vals.append((float(valence), float(arousal), weight))
        if isinstance(valence, (int, float)):
            arcs.append((float(valence), weight))
    if not vals:
        return {"tags": sorted(tags), "valence": None, "arousal": None}
    total = sum(weight for _, _, weight in vals)
    return {
        "tags": sorted(tags),
        "valence": round(sum(v * w for v, _, w in vals) / total, 3),
        "arousal": round(sum(a * w for _, a, w in vals) / total, 3),
    }


def run(ctx: Context) -> dict:
    emitter = ctx.emitter
    rhythm = ctx.data.get("rhythm")
    harmony = ctx.data.get("harmony")
    melody = ctx.data.get("melody")
    duration = ctx.data["prepare"]["duration"]
    title = ctx.input_path.stem

    emitter.stage(STAGE_ID, "running", 0.1, "汇总音频情绪特征")
    music = _heuristic(rhythm, harmony)

    emitter.stage(STAGE_ID, "running", 0.35, "分析歌词情绪")
    features = prompts.build_features_block(
        rhythm, harmony, melody,
        structure=ctx.data.get("structure"), instruments=ctx.data.get("instruments"),
    )
    lyrics_emotion = _lyrics_emotion(ctx, features, title, duration)

    separate = ctx.data.get("separate", {})
    vocals = separate.get("vocals") or ctx.data["prepare"]["mix_path"]
    emitter.stage(STAGE_ID, "running", 0.7, "检查人声情感模型")
    voice = _audio_emotion(
        vocals, bool(ctx.pipeline_cfg.get("enable_audio_emotion"))
    )

    sources = {"music": music, "lyrics": lyrics_emotion, "audio": voice}
    result = {
        "sources": sources,
        "fused": _fuse(sources),
    }
    ctx.save_json(STAGE_ID, result)
    emitter.stage(
        STAGE_ID,
        "done",
        1.0,
        f"valence={result['fused'].get('valence')} arousal={result['fused'].get('arousal')}",
    )
    return result
