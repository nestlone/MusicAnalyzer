from __future__ import annotations

import json

from .. import soniox
from .base import Context

STAGE_ID = "asr"


def run(ctx: Context) -> dict:
    emitter = ctx.emitter
    cfg = ctx.cfg.get("soniox", {})
    key = (cfg.get("api_key") or "").strip()
    if not key:
        emitter.stage(STAGE_ID, "skipped", detail="未配置 Soniox API Key")
        emitter.log("WARN", "未配置 Soniox API Key，跳过歌词转写", stage=STAGE_ID)
        return {"skipped": True, "reason": "missing_soniox_key", "lines": [], "text": ""}

    separate = ctx.data.get("separate", {})
    vocals = separate.get("vocals") or ctx.data["prepare"]["mix_path"]
    source = "vocals" if separate.get("method") not in (None, "none") else "mix"

    model = cfg.get("model") or "stt-async-v6"
    language_hints = cfg.get("language_hints") or []
    if isinstance(language_hints, str):
        language_hints = [x.strip() for x in language_hints.split(",") if x.strip()]
    translate_to = (cfg.get("translate_to") or "").strip() or None

    emitter.stage(STAGE_ID, "running", 0.05, f"Soniox 转写（{model}）")
    result = soniox.process_audio(
        vocals,
        key=key,
        model=model,
        language_hints=language_hints,
        translate_to=translate_to,
        workdir=ctx.dir(STAGE_ID),
        emitter=emitter,
        stage_id=STAGE_ID,
    )
    result["source"] = source
    result["language_hints"] = language_hints
    if translate_to:
        result["translate_to"] = translate_to

    ctx.save_json(STAGE_ID, result)
    ctx.dir(STAGE_ID).joinpath("lyrics.txt").write_text(
        result.get("text", ""), encoding="utf-8"
    )
    emitter.stage(
        STAGE_ID,
        "done",
        1.0,
        f"{result.get('line_count', 0)} 行，{result.get('token_count', 0)} tokens",
    )
    return result
