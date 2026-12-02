from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from . import audio, ffmpeg_tools
from .config import load_config, redacted_config
from .events import Emitter
from .soniox import LINE_MERGE_VERSION
from .stages import asr, emotion, harmony, melody, prepare, rhythm, separate, story
from .stages.base import Context, clean_json

STAGES = [
    ("prepare", "预处理", prepare.run),
    ("separate", "分轨", separate.run),
    ("asr", "歌词转写", asr.run),
    ("rhythm", "节奏/节拍", rhythm.run),
    ("harmony", "调式/和弦", harmony.run),
    ("melody", "旋律", melody.run),
    ("emotion", "情感", emotion.run),
    ("story", "故事分析", story.run),
]
OPTIONAL = {"asr", "emotion", "story"}


def _cache_ok(stage_id: str, payload: dict | None) -> bool:
    if not payload:
        return False
    if stage_id == "prepare":
        return Path(payload.get("mix_path", "")).exists()
    if stage_id == "separate":
        return Path(payload.get("vocals", "")).exists()
    if stage_id == "asr":
        return payload.get("line_merge_version") == LINE_MERGE_VERSION
    return True


def _fallback_separate(ctx: Context, error: str) -> dict:
    mix = ctx.data["prepare"]["mix_path"]
    return {
        "method": "none",
        "error": error,
        "stems": {"mix": mix, "vocals": mix},
        "vocals": mix,
    }


def run(args) -> int:
    cfg = load_config(args.config)
    output_root = Path(args.outdir or cfg["pipeline"]["output_dir"]).expanduser().resolve()
    input_path = Path(args.input).expanduser().resolve()
    if not input_path.exists():
        raise SystemExit(f"文件不存在: {input_path}")

    workdir = audio.workdir_for(output_root, input_path)
    workdir.mkdir(parents=True, exist_ok=True)
    emitter = Emitter(workdir / "run.log")
    ctx = Context(input_path=input_path, workdir=workdir, cfg=cfg, emitter=emitter)
    skip = {item.strip() for item in (args.skip or "").split(",") if item.strip()}

    emitter.emit(
        "start",
        input=str(input_path),
        workdir=str(workdir),
        output_root=str(output_root),
    )
    emitter.log("INFO", f"输入: {input_path}")
    emitter.log("INFO", f"工作目录: {workdir}")

    for stage_id, label, func in STAGES:
        if stage_id in skip:
            emitter.stage(stage_id, "skipped", detail="命令行跳过")
            continue

        cached = None
        if not args.force:
            cached = ctx.load_json(stage_id)
            if _cache_ok(stage_id, cached):
                ctx.data[stage_id] = cached
                emitter.stage(stage_id, "done", 1.0, "缓存")
                emitter.log("INFO", f"{label}: 使用缓存", stage=stage_id)
                continue

        emitter.stage(stage_id, "running", 0.0, "开始")
        try:
            result = func(ctx) or {}
            if result.get("skipped"):
                emitter.stage(
                    stage_id,
                    "skipped",
                    detail=result.get("reason", "跳过"),
                )
            ctx.data[stage_id] = result
        except Exception as exc:  # noqa: BLE001
            message = str(exc) or exc.__class__.__name__
            emitter.stage(stage_id, "error", detail=message)
            emitter.log("ERROR", f"{label} 失败: {message}", stage=stage_id)
            if stage_id == "prepare":
                raise
            if stage_id == "separate":
                if ctx.pipeline_cfg.get("allow_no_separation"):
                    result = _fallback_separate(ctx, message)
                    ctx.data[stage_id] = result
                    emitter.log(
                        "WARN", "分轨失败，后续使用原曲继续分析", stage=stage_id
                    )
                    continue
                raise
            ctx.data[stage_id] = {"error": message}

    duration = (ctx.data.get("prepare") or {}).get("duration")
    result_payload = {
        "input": str(input_path),
        "filename": input_path.name,
        "workdir": str(workdir),
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "duration": duration,
        "stages": ctx.data,
        "lyrics": ctx.data.get("asr"),
        "rhythm": ctx.data.get("rhythm"),
        "harmony": ctx.data.get("harmony"),
        "melody": ctx.data.get("melody"),
        "emotion": ctx.data.get("emotion"),
        "story": ctx.data.get("story"),
        "separate": ctx.data.get("separate"),
        "config": redacted_config(cfg),
    }
    result_path = workdir / "result.json"
    result_path.write_text(
        json.dumps(clean_json(result_payload), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    story_data = ctx.data.get("story") or {}
    summary = {
        "duration": duration,
        "key": ((ctx.data.get("harmony") or {}).get("key") or {}).get("key"),
        "scale": ((ctx.data.get("harmony") or {}).get("key") or {}).get("scale"),
        "bpm": ((ctx.data.get("rhythm") or {}).get("global") or {}).get("tempo_bpm"),
        "lyrics_lines": (ctx.data.get("asr") or {}).get("line_count"),
        "story_confidence": story_data.get("confidence"),
        "report": str(workdir / "story" / "report.md")
        if (workdir / "story" / "report.md").exists()
        else None,
    }
    emitter.result(str(result_path), summary)
    emitter.log("INFO", f"分析完成: {result_path}")
    emitter.done()
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ffmpeg_tools.ensure_path()
    parser = argparse.ArgumentParser(description="音乐分析流水线")
    parser.add_argument("--input", required=True, help="音频文件")
    parser.add_argument("--outdir", default=None, help="输出根目录")
    parser.add_argument("--config", default=None, help="config.json 路径")
    parser.add_argument("--skip", default="", help="逗号分隔的阶段 id")
    parser.add_argument("--force", action="store_true", help="忽略缓存重新分析")
    args = parser.parse_args(argv)
    try:
        return run(args)
    except Exception as exc:  # noqa: BLE001
        print(
            json.dumps(
                {"type": "error", "message": str(exc)},
                ensure_ascii=False,
            ),
            flush=True,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
