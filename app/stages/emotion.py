from __future__ import annotations

import importlib
import importlib.util
import json
import os
import subprocess
import sys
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


def _ensure_transformers(emitter, downloads: dict) -> None:
    if importlib.util.find_spec("transformers") is not None:
        return
    emitter.log("INFO", "音频情感分析需要 transformers，正在当前 Python 环境中安装", stage=STAGE_ID)
    pip_index = os.environ.get("PIP_INDEX_URL", "").strip()
    if not pip_index:
        from ..net_sources import pick_pip

        pip_index = pick_pip(downloads.get("mirror_mode", "auto"))
    result = subprocess.run(
        [sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
         "--no-input", "--index-url", pip_index, "transformers>=4.40,<5"],
        capture_output=True,
        text=True,
        timeout=600,
    )
    if result.returncode:
        raise RuntimeError(f"transformers 自动安装失败（pip 退出码 {result.returncode}）")
    importlib.invalidate_caches()
    if importlib.util.find_spec("transformers") is None:
        raise RuntimeError("transformers 安装完成后仍无法导入")
    emitter.log("INFO", "transformers 自动安装完成", stage=STAGE_ID)


def _load_audio_emotion_model(torch, transformers, model_id: str):
    from torch import nn

    class RegressionHead(nn.Module):
        def __init__(self, config):
            super().__init__()
            self.dense = nn.Linear(config.hidden_size, config.hidden_size)
            self.dropout = nn.Dropout(config.final_dropout)
            self.out_proj = nn.Linear(config.hidden_size, config.num_labels)

        def forward(self, features):
            hidden = self.dropout(features)
            hidden = self.dense(hidden)
            hidden = torch.tanh(hidden)
            hidden = self.dropout(hidden)
            return self.out_proj(hidden)

    class EmotionModel(transformers.Wav2Vec2PreTrainedModel):
        def __init__(self, config):
            super().__init__(config)
            self.wav2vec2 = transformers.Wav2Vec2Model(config)
            self.classifier = RegressionHead(config)
            self.post_init()

        def forward(self, input_values, attention_mask=None):
            output = self.wav2vec2(input_values, attention_mask=attention_mask)
            pooled = output.last_hidden_state.mean(dim=1)
            return (self.classifier(pooled),)

    config = transformers.AutoConfig.from_pretrained(model_id)
    extractor = transformers.AutoFeatureExtractor.from_pretrained(model_id)
    model = EmotionModel.from_pretrained(model_id, config=config)
    return extractor, model


def _audio_emotion(
    vocals_path: str,
    enabled: bool,
    requested_device: str = "auto",
    emitter=None,
    downloads: dict | None = None,
) -> dict:
    if not enabled:
        return {"enabled": False, "reason": "未启用音频情感模型"}
    try:
        import torch
    except ModuleNotFoundError as exc:
        if exc.name != "torch" and emitter is not None:
            emitter.exception(exc, "Torch 依赖加载失败", stage=STAGE_ID, level="WARN")
        return {"enabled": False, "reason": f"缺少 torch：{exc.name or 'torch'}"}
    except Exception as exc:  # noqa: BLE001
        if emitter is not None:
            emitter.exception(exc, "Torch 加载失败", stage=STAGE_ID, level="WARN")
        return {"enabled": False, "reason": f"torch 不可用：{exc}"}
    try:
        if emitter is not None:
            _ensure_transformers(emitter, downloads or {})
        transformers = importlib.import_module("transformers")
    except ModuleNotFoundError as exc:
        if exc.name != "transformers" and emitter is not None:
            emitter.exception(exc, "音频情感模型依赖加载失败", stage=STAGE_ID, level="WARN")
        return {"enabled": False, "reason": f"transformers 不可用：{exc}"}
    except Exception as exc:  # noqa: BLE001
        if emitter is not None:
            emitter.exception(exc, "音频情感模型初始化失败", stage=STAGE_ID, level="WARN")
        return {"enabled": False, "reason": f"transformers 不可用：{exc}"}

    try:
        if requested_device not in ("auto", "cpu", "cuda"):
            raise ValueError("device must be auto/cpu/cuda")
        if requested_device == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("配置要求 CUDA，但当前 Torch/CUDA 不可用")
        device = "cuda" if requested_device == "auto" and torch.cuda.is_available() else (
            "cpu" if requested_device == "auto" else requested_device
        )
        model_id = "audeering/wav2vec2-large-robust-12-ft-emotion-msp-dim"
        feature_extractor, model = _load_audio_emotion_model(torch, transformers, model_id)
        model.to(device)
        model.eval()

        y, _ = audio.load_mono(vocals_path, 16000)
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
                inputs = feature_extractor(piece, sampling_rate=16000, return_tensors="pt")
                inputs = {name: value.to(device) for name, value in inputs.items()}
                logits = model(**inputs)[0][0].detach().cpu().numpy()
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
            "device": device,
            "arousal": mapped.get("arousal"),
            "dominance": mapped.get("dominance"),
            "valence": mapped.get("valence"),
            "raw": mapped,
            "confidence": "medium",
            "note": "语音情感模型，唱腔属于域外数据，仅作参考",
        }
    except Exception as exc:  # noqa: BLE001
        if emitter is not None:
            emitter.exception(exc, "音频情感模型运行失败", stage=STAGE_ID, level="WARN")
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
        ctx.emitter.exception(exc, "歌词情绪分析失败", stage=STAGE_ID, level="WARN")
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
        structure=ctx.data.get("structure"),
    )
    lyrics_emotion = _lyrics_emotion(ctx, features, title, duration)

    separate = ctx.data.get("separate", {})
    vocals = separate.get("vocals") or ctx.data["prepare"]["mix_path"]
    emitter.stage(STAGE_ID, "running", 0.7, "检查人声情感模型")
    voice = _audio_emotion(
        vocals,
        bool(ctx.pipeline_cfg.get("enable_audio_emotion")),
        requested_device=ctx.pipeline_cfg.get("device", "auto"),
        emitter=emitter,
        downloads=ctx.cfg.get("downloads", {}),
    )

    sources = {"music": music, "lyrics": lyrics_emotion, "audio": voice}
    audio_requested = bool(ctx.pipeline_cfg.get("enable_audio_emotion"))
    result = {
        "audio_emotion_requested": audio_requested,
        "sources": sources,
        "fused": _fuse(sources),
    }
    if audio_requested and not voice.get("enabled"):
        result["status"] = "partial"
        emitter.stage(
            STAGE_ID,
            "partial",
            1.0,
            f"音频情感模型不可用：{voice.get('reason') or '未知原因'}；保留其他情绪分析",
        )
    else:
        emitter.stage(
            STAGE_ID,
            "done",
            1.0,
            f"valence={result['fused'].get('valence')} arousal={result['fused'].get('arousal')}",
        )
    ctx.save_json(STAGE_ID, result)
    return result
