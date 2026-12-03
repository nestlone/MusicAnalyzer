from __future__ import annotations

import hashlib
import os
import queue
import re
import signal
import threading
import time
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
        raise subprocess.CalledProcessError(
            proc.returncode, proc.args, output=proc.stdout, stderr=proc.stderr
        )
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
        raise subprocess.CalledProcessError(
            proc.returncode, proc.args, output=proc.stdout, stderr=proc.stderr
        )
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
        raise subprocess.CalledProcessError(
            proc.returncode, proc.args, output=proc.stdout, stderr=proc.stderr
        )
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
    on_line=None,
    cancel_file: str | Path | None = None,
) -> int:
    from .model_runtime import check_cancelled

    cancel_file = cancel_file or getattr(emitter, "cancel_file", None)
    check_cancelled(cancel_file)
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
        start_new_session=os.name != "nt",
    )
    lines = queue.Queue()

    def read_output():
        try:
            for line in proc.stdout:
                lines.put(line)
        finally:
            lines.put(None)

    reader = threading.Thread(target=read_output, daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout if timeout is not None else None
    last_percent = -1

    def handle_line(raw_line):
        nonlocal last_percent
        line = raw_line.rstrip()
        if not line or (on_line is not None and on_line(line)):
            return
        if progress_from_percent:
            match = re.search(r"(\d{1,3})%", line)
            if match:
                percent = min(100, int(match.group(1)))
                if percent != last_percent:
                    last_percent = percent
                    emitter.stage(stage_id, "running", 0.1 + 0.8 * percent / 100.0)
                return
        emitter.log("INFO", line, stage=stage_id)

    def cleanup_failure(exc, operation):
        # Diagnostics must never replace the timeout/cancellation being handled.
        try:
            emitter.exception(exc, message=f"子进程清理失败：{operation}", stage=stage_id)
        except BaseException:
            try:
                emitter.log("ERROR", f"子进程清理失败：{operation}: {exc!r}", stage=stage_id)
            except BaseException:
                pass

    def cleanup_attempt(operation, action):
        try:
            return action()
        except BaseException as exc:
            cleanup_failure(exc, operation)

    try:
        output_closed = False
        while not output_closed or proc.poll() is None:
            check_cancelled(cancel_file)
            if deadline is not None and time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(cmd, timeout)
            try:
                raw_line = lines.get(timeout=0.1)
            except queue.Empty:
                continue
            if raw_line is None:
                output_closed = True
                continue
            handle_line(raw_line)
        return proc.wait()
    except BaseException:
        if cleanup_attempt("poll", proc.poll) is None:
            if os.name == "nt":
                def kill_tree():
                    result = subprocess.run(
                        ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                        capture_output=True, timeout=10, creationflags=CREATE_NO_WINDOW,
                    )
                    result.check_returncode()
                cleanup_attempt("taskkill", kill_tree)
            else:
                def kill_tree():
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                cleanup_attempt("killpg", kill_tree)
            if cleanup_attempt("poll", proc.poll) is None:
                cleanup_attempt("kill", proc.kill)
            cleanup_attempt("wait", lambda: proc.wait(timeout=10))
            if cleanup_attempt("poll", proc.poll) is None:
                cleanup_attempt("kill retry", proc.kill)
                cleanup_attempt("wait retry", lambda: proc.wait(timeout=1))
        cleanup_attempt("reader join", lambda: reader.join(timeout=1))
        # A surviving descendant may retain the pipe: never await EOF indefinitely.
        drain_deadline = time.monotonic() + 1
        while time.monotonic() < drain_deadline:
            try:
                raw_line = lines.get_nowait()
            except queue.Empty:
                break
            if raw_line is None:
                continue
            try:
                handle_line(raw_line)
            except BaseException as exc:
                cleanup_failure(exc, "处理末尾输出")
                cleanup_attempt(
                    "记录末尾输出",
                    lambda: emitter.log("INFO", raw_line.rstrip(), stage=stage_id),
                )
        raise
    finally:
        cleanup_attempt("reader join", lambda: reader.join(timeout=1))
        if not reader.is_alive():
            cleanup_attempt("stdout close", proc.stdout.close)
