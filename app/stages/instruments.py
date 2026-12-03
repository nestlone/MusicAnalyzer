from __future__ import annotations

from ..instrument_targets import SAM_MODEL, SAM_MODEL_REVISION, TARGETS
from ..model_runtime import run_worker
from .base import Context

STAGE_ID = "instruments"


def run(ctx: Context) -> dict:
    prepared = ctx.data["prepare"]
    result = run_worker(ctx, STAGE_ID, {
        "kind": STAGE_ID,
        "input_sha256": ctx.input_sha256,
        "mix_path": prepared["mix_path"],
        "output_dir": str(ctx.dir(STAGE_ID) / "audio"),
        "device": ctx.pipeline_cfg.get("device", "auto"),
        "chunk_seconds": ctx.pipeline_cfg.get("sam_chunk_seconds", 30),
        "overlap_seconds": ctx.pipeline_cfg.get("sam_overlap_seconds", 2),
        "model": SAM_MODEL,
        "revision": SAM_MODEL_REVISION,
        "targets": [dict(target) for target in TARGETS],
    })
    ctx.save_json(STAGE_ID, result)
    return result
