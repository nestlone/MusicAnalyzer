from __future__ import annotations

import importlib.util
import re
import shutil
import sys
from pathlib import Path

from .. import audio
from ..model_runtime import CancelledError
from .base import Context

STAGE_ID = "separate"
STEM_NAMES = ("vocals", "drums", "bass", "other", "piano", "guitar")


class _MissingSeparatorDependency(RuntimeError):
    """Expected optional separator dependency absence, not a model failure."""


def _device(ctx: Context) -> str:
    requested = str(ctx.pipeline_cfg.get("device", "auto")).lower()
    if requested in ("cpu", "cuda"):
        return requested
    try:
        import torch

        return "cuda" if torch.cuda.is_available() else "cpu"
    except ModuleNotFoundError as exc:
        if exc.name != "torch":
            ctx.emitter.exception(exc, "设备探测失败，回退 CPU", stage=STAGE_ID, level="WARN")
        return "cpu"
    except Exception as exc:  # noqa: BLE001
        ctx.emitter.exception(exc, "设备探测失败，回退 CPU", stage=STAGE_ID, level="WARN")
        return "cpu"


def _no_separation(ctx: Context, reason: str, status: str = "warning") -> dict:
    mix = ctx.data["prepare"]["mix_path"]
    ctx.emitter.log("WARN", f"未分轨：{reason}；后续分析将使用原曲，人声质量会下降", stage=STAGE_ID)
    ctx.emitter.stage(STAGE_ID, status, 1.0, "使用原曲")
    return {
        "method": "none",
        "reason": reason,
        "stems": {"mix": mix, "vocals": mix},
        "vocals": mix,
    }


def _find_stems(root: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    for name in STEM_NAMES:
        matches = sorted(root.rglob(f"{name}.wav"))
        if matches:
            found[name] = str(matches[0])
    return found


def _run_demucs(
    ctx: Context,
    mix: str,
    model: str | None = None,
    out_subdir: str = "demucs",
    detail: str | None = None,
) -> dict[str, str]:
    if importlib.util.find_spec("demucs") is None:
        raise _MissingSeparatorDependency("未安装 demucs，请执行: pip install demucs")
    model = model or ctx.pipeline_cfg.get("demucs_model") or "htdemucs_ft"
    out = ctx.dir("separate") / out_subdir
    device = _device(ctx)
    ctx.emitter.log("INFO", f"Demucs 模型={model}，设备={device}", stage=STAGE_ID)
    ctx.emitter.stage(
        STAGE_ID, "running", 0.1, detail or f"Demucs 分轨（{model} / {device}）"
    )
    cmd = [
        sys.executable,
        "-m",
        "demucs.separate",
        "-n",
        model,
        "--device",
        device,
        "-o",
        str(out),
        mix,
    ]
    code = audio.run_streamed(
        cmd,
        ctx.emitter,
        STAGE_ID,
        timeout=7200,
        progress_from_percent=True,
    )
    if code != 0:
        raise RuntimeError(f"Demucs 退出码 {code}")
    stems = _find_stems(out)
    if "vocals" not in stems:
        raise RuntimeError("Demucs 未输出 vocals.wav")
    return stems


def _refine_stems(ctx: Context, mix: str, stems: dict[str, str]) -> tuple[dict[str, str], bool]:
    if not bool(ctx.pipeline_cfg.get("refine_stems")):
        return stems, False
    if "piano" in stems and "guitar" in stems:
        return stems, False
    primary = ctx.pipeline_cfg.get("demucs_model") or "htdemucs_ft"
    if primary == "htdemucs_6s":
        return stems, False
    try:
        ctx.emitter.log(
            "WARN",
            "追加 htdemucs_6s：钢琴/吉他轨质量有限，可能有串音和伪影",
            stage=STAGE_ID,
        )
        extra = _run_demucs(
            ctx,
            mix,
            model="htdemucs_6s",
            out_subdir="demucs_6s",
            detail="追加钢琴/吉他分轨（htdemucs_6s）",
        )
        for name in ("piano", "guitar"):
            if name in extra:
                stems[name] = extra[name]
        return stems, True
    except CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        if not isinstance(exc, _MissingSeparatorDependency):
            ctx.emitter.exception(exc, "追加钢琴/吉他分轨失败", stage=STAGE_ID, level="WARN")
        ctx.emitter.log("WARN", f"追加钢琴/吉他分轨失败: {exc}", stage=STAGE_ID)
        return stems, False


def _audio_separator_exe() -> str | None:
    found = shutil.which("audio-separator") or shutil.which("audio-separator.exe")
    if found:
        return found
    scripts = Path(sys.executable).parent / "Scripts"
    for name in ("audio-separator.exe", "audio-separator"):
        candidate = scripts / name
        if candidate.exists():
            return str(candidate)
    return None


def _run_roformer(ctx: Context, mix: str) -> dict[str, str]:
    exe = _audio_separator_exe()
    if not exe:
        raise _MissingSeparatorDependency("未找到 audio-separator，请执行: pip install audio-separator")
    model = ctx.pipeline_cfg.get(
        "roformer_model", "model_bs_roformer_ep_317_sdr_12.9755.ckpt"
    )
    out = ctx.dir("separate") / "roformer"
    ctx.emitter.stage(STAGE_ID, "running", 0.1, f"RoFormer 人声分离（{model}）")
    cmd = [exe, mix, "--model_filename", model, "--output_dir", str(out)]
    code = audio.run_streamed(
        cmd, ctx.emitter, STAGE_ID, timeout=7200, progress_from_percent=True
    )
    if code != 0:
        raise RuntimeError(f"audio-separator 退出码 {code}")

    vocals = None
    instrumental = None
    for path in out.rglob("*"):
        if path.suffix.lower() not in (".wav", ".flac", ".mp3"):
            continue
        name = path.name.lower()
        if "vocal" in name and vocals is None:
            vocals = str(path)
        if "instrumental" in name and instrumental is None:
            instrumental = str(path)
    if not vocals:
        raise RuntimeError("RoFormer 未输出 vocals 文件")
    stems = {"vocals": vocals, "mix": mix}
    if instrumental:
        stems["instrumental"] = instrumental
    return stems


def run(ctx: Context) -> dict:
    emitter = ctx.emitter
    mix = ctx.data["prepare"]["mix_path"]
    backend = str(ctx.pipeline_cfg.get("separator", "demucs")).lower()
    allow_fallback = bool(ctx.pipeline_cfg.get("allow_no_separation"))

    if backend in ("none", "off", "skip"):
        result = _no_separation(ctx, "设置中选择不分轨", status="skipped")
        ctx.save_json(STAGE_ID, result)
        return result

    stems: dict[str, str] = {}
    method = backend
    try:
        if backend in ("roformer", "hybrid", "best"):
            try:
                roformer = _run_roformer(ctx, mix)
                stems.update(roformer)
                method = "roformer"
                if backend == "hybrid":
                    demucs = _run_demucs(ctx, mix)
                    for name, path in demucs.items():
                        if name != "vocals":
                            stems[name] = path
                    method = "roformer+demucs"
            except CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if not isinstance(exc, _MissingSeparatorDependency):
                    emitter.exception(exc, "RoFormer 失败，回退到 Demucs", stage=STAGE_ID, level="WARN")
                emitter.log(
                    "WARN",
                    f"RoFormer 失败（{exc}），回退到 Demucs",
                    stage=STAGE_ID,
                )
                stems = _run_demucs(ctx, mix)
                method = "demucs_fallback"
        else:
            stems = _run_demucs(ctx, mix)
            method = "demucs"

        if "vocals" not in stems:
            raise RuntimeError("分轨结果缺少 vocals")
        stems, refined = _refine_stems(ctx, mix, stems)
        if refined:
            method = method + "+6s"
        vocals = stems["vocals"]
        emitter.stage(STAGE_ID, "running", 0.98, "分轨完成")
        result = {"method": method, "stems": stems, "vocals": vocals}
        ctx.save_json(STAGE_ID, result)
        emitter.stage(STAGE_ID, "done", 1.0, f"{method}，{len(stems)} 轨")
        return result
    except CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        if allow_fallback:
            if not isinstance(exc, _MissingSeparatorDependency):
                emitter.exception(exc, "分轨失败，回退原曲", stage=STAGE_ID, level="WARN")
            result = _no_separation(ctx, str(exc))
            ctx.save_json(STAGE_ID, result)
            return result
        raise
