from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import ffmpeg_tools

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def ffmpeg() -> str | None:
    ffmpeg_tools.ensure_path()
    return ffmpeg_tools.find_ffmpeg()


def ffprobe() -> str | None:
    ffmpeg_tools.ensure_path()
    return ffmpeg_tools.find_ffprobe()


def probe_duration(path: str | Path) -> float:
    exe = ffprobe()
    if not exe:
        raise RuntimeError("未找到 ffprobe，请把 ffmpeg 加入 PATH")
    proc = subprocess.run(
        [
            exe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=nw=1:nk=1",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        creationflags=CREATE_NO_WINDOW,
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or "ffprobe failed")[-500:])
    return float(proc.stdout.strip())


def convert(
    src: str | Path,
    dst: str | Path,
    sample_rate: int = 44100,
    channels: int = 2,
    codec: str = "pcm_s16le",
) -> Path:
    exe = ffmpeg()
    if not exe:
        raise RuntimeError("未找到 ffmpeg，请把 ffmpeg 加入 PATH")
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            exe,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(src),
            "-vn",
            "-ac",
            str(channels),
            "-ar",
            str(sample_rate),
            "-c:a",
            codec,
            str(dst),
        ],
        capture_output=True,
        timeout=1800,
        creationflags=CREATE_NO_WINDOW,
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr.decode("utf-8", "replace") or "ffmpeg failed")[-800:])
    return dst


def convert_flac(src: str | Path, dst: str | Path, sample_rate: int = 16000) -> Path:
    exe = ffmpeg()
    if not exe:
        raise RuntimeError("未找到 ffmpeg")
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            exe,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(src),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(sample_rate),
            "-c:a",
            "flac",
            str(dst),
        ],
        capture_output=True,
        timeout=1800,
        creationflags=CREATE_NO_WINDOW,
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr.decode("utf-8", "replace") or "ffmpeg failed")[-800:])
    return dst


def load_mono(path: str | Path, sample_rate: int = 22050):
    import librosa

    y, sr = librosa.load(str(path), sr=sample_rate, mono=True)
    return y, sr


def workdir_for(output_root: str | Path, input_path: str | Path) -> Path:
    input_path = Path(input_path)
    stat = input_path.stat()
    raw = f"{input_path.name}:{stat.st_size}:{int(stat.st_mtime)}".encode("utf-8")
    digest = hashlib.sha1(raw).hexdigest()[:10]
    return Path(output_root) / f"{input_path.stem}_{digest}"


def run_streamed(
    cmd: list[str],
    emitter,
    stage_id: str,
    cwd: str | Path | None = None,
    timeout: int | None = None,
    progress_from_percent: bool = False,
) -> int:
    """运行子进程，逐行转成日志/进度事件。"""
    emitter.log("INFO", "执行: " + " ".join(cmd), stage=stage_id)
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd) if cwd else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=CREATE_NO_WINDOW,
    )
    assert proc.stdout is not None
    last_percent = -1
    for raw_line in iter(proc.stdout.readline, ""):
        line = raw_line.rstrip()
        if not line:
            continue
        if progress_from_percent:
            match = re.search(r"(\d{1,3})%", line)
            if match:
                percent = min(100, int(match.group(1)))
                if percent != last_percent:
                    last_percent = percent
                    emitter.stage(
                        stage_id, "running", 0.1 + 0.8 * percent / 100.0
                    )
                continue
        emitter.log("INFO", line, stage=stage_id)
    try:
        return proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise RuntimeError(f"子进程超时：{' '.join(cmd)}")
