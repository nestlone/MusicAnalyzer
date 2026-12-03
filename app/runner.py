from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from . import audio, ffmpeg_tools
from .config import load_config, redacted_config
from .events import Emitter
from .cache import cache_ok, file_digest, stage_signature
from .stages import (asr, emotion, harmony, instruments, melody, prepare, rhythm,
                     separate, story, structure)
from .result_index import ResultIndex
from .stages.base import Context, atomic_write_json

STAGES = [
    ("prepare", "预处理", prepare.run),
    ("separate", "分轨", separate.run),
    ("instruments", "乐器参考轨", instruments.run),
    ("asr", "歌词转写", asr.run),
    ("structure", "曲式结构", structure.run),
    ("rhythm", "节奏/节拍", rhythm.run),
    ("harmony", "调式/和弦", harmony.run),
    ("melody", "旋律", melody.run),
    ("emotion", "情感", emotion.run),
    ("story", "故事分析", story.run),
]
OPTIONAL = {"asr", "instruments", "structure", "emotion", "story"}
DISABLED = {"instruments": "enable_instruments", "structure": "enable_structure"}


def _fallback_separate(ctx: Context, error: str) -> dict:
    mix = ctx.data["prepare"]["mix_path"]
    return {
        "status": "partial",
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
    cancel_file = getattr(args, "cancel_file", None)
    emitter = Emitter(workdir / "run.log", cancel_file=cancel_file)
    ctx = Context(input_path=input_path, workdir=workdir, cfg=cfg, emitter=emitter,
                  input_sha256=file_digest(input_path), force=args.force,
                  cancel_file=Path(cancel_file) if cancel_file else None)
    skip = {item.strip() for item in (args.skip or "").split(",") if item.strip()}
    cancelled = False

    emitter.emit(
        "start",
        input=str(input_path),
        workdir=str(workdir),
        output_root=str(output_root),
    )
    emitter.log("INFO", f"输入: {input_path}")
    emitter.log("INFO", f"工作目录: {workdir}")

    for stage_id, label, func in STAGES:
        signature = stage_signature(ctx, stage_id)
        disabled_by = DISABLED.get(stage_id)
        if stage_id in skip or (disabled_by and not ctx.pipeline_cfg.get(disabled_by, True)):
            reason = "命令行跳过" if stage_id in skip else "设置中已关闭"
            result = {"status": "skipped", "skipped": True, "reason": reason,
                      "_signature": signature}
            ctx.data[stage_id] = result
            ctx.signatures[stage_id] = signature
            ctx.save_json(stage_id, result)
            emitter.stage(stage_id, "skipped", detail=reason)
            continue

        if not args.force:
            cached = ctx.load_json(stage_id)
            if cache_ok(stage_id, cached, signature):
                ctx.data[stage_id] = cached
                ctx.signatures[stage_id] = signature
                emitter.stage(stage_id, "done", 1.0, "缓存")
                emitter.log("INFO", f"{label}: 使用缓存", stage=stage_id)
                continue

        emitter.stage(stage_id, "running", 0.0, "开始")
        try:
            result = func(ctx) or {}
            if not isinstance(result, dict):
                raise RuntimeError(f"{label} 返回了无效结果")
            status = result.get("status", "done")
            if status not in {"done", "partial", "blocked", "failed", "cancelled", "skipped"}:
                status = "failed"
                result["error"] = "阶段返回了未知状态"
            result["status"] = status
            if status == "done":
                result["_signature"] = signature
                ctx.signatures[stage_id] = signature
            ctx.data[stage_id] = result
            ctx.save_json(stage_id, result)
            emitter.stage(stage_id, status, 1.0 if status == "done" else None,
                          result.get("error") or result.get("reason"))
            if status == "cancelled":
                cancelled = True
                break
        except Exception as exc:  # noqa: BLE001
            message = str(exc) or exc.__class__.__name__
            is_cancelled = exc.__class__.__name__ == "CancelledError"
            status = "cancelled" if is_cancelled else "failed"
            emitter.stage(stage_id, status, detail=message)
            emitter.log("ERROR", f"{label} 失败: {message}", stage=stage_id)
            if stage_id == "prepare":
                raise
            if stage_id == "separate":
                if ctx.pipeline_cfg.get("allow_no_separation"):
                    result = _fallback_separate(ctx, message)
                    ctx.data[stage_id] = result
                    ctx.save_json(stage_id, result)
                    emitter.stage(stage_id, "partial", detail=message)
                    emitter.log("WARN", "分轨失败，后续使用原曲继续分析", stage=stage_id)
                    continue
                raise
            ctx.data[stage_id] = {"status": status, "error": message}
            if is_cancelled:
                cancelled = True
                break

    duration = (ctx.data.get("prepare") or {}).get("duration")
    statuses = [stage.get("status") for stage in ctx.data.values() if isinstance(stage, dict)]
    overall_status = "cancelled" if cancelled or "cancelled" in statuses else (
        "partial" if any(status in {"partial", "blocked", "failed"} for status in statuses) else "done"
    )
    result_payload = {
        "status": overall_status,
        "input_sha256": ctx.input_sha256,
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
        "instruments": ctx.data.get("instruments"),
        "structure": ctx.data.get("structure"),
        "config": redacted_config(cfg),
    }
    result_path = workdir / "result.json"
    atomic_write_json(result_path, result_payload)
    try:
        ResultIndex(output_root).upsert(result_path)
    except Exception as exc:
        emitter.log("WARN", f"结果已保存，但摘要索引更新失败：{exc}")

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
    emitter.done(overall_status)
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
