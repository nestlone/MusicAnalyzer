from __future__ import annotations

from pathlib import Path

from .. import audio
from .base import Context

STAGE_ID = "prepare"


def run(ctx: Context) -> dict:
    emitter = ctx.emitter
    emitter.stage(STAGE_ID, "running", 0.05, "读取音频信息")
    if not audio.ffmpeg():
        raise RuntimeError("未找到 ffmpeg，请安装并加入 PATH")

    duration = audio.probe_duration(ctx.input_path)
    emitter.log("INFO", f"音频时长: {duration:.1f} 秒", stage=STAGE_ID)
    emitter.stage(STAGE_ID, "running", 0.25, "统一转换为 44.1kHz 双声道 WAV")

    target = ctx.dir("prepare") / "mix.wav"
    audio.convert(ctx.input_path, target, sample_rate=44100, channels=2)
    emitter.stage(STAGE_ID, "running", 0.9, "预处理完成")
    result = {
        "duration": round(duration, 3),
        "mix_path": str(target),
        "source_path": str(ctx.input_path),
        "sample_rate": 44100,
        "channels": 2,
    }
    ctx.save_json(STAGE_ID, result)
    emitter.stage(STAGE_ID, "done", 1.0, f"{duration:.1f} 秒")
    return result
