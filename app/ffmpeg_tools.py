from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN_DIR = ROOT / "tools" / "ffmpeg" / "bin"
URLS = [
    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
]


def ensure_path() -> None:
    if not BIN_DIR.is_dir():
        return
    value = str(BIN_DIR)
    parts = os.environ.get("PATH", "").split(os.pathsep)
    if value not in parts:
        os.environ["PATH"] = value + os.pathsep + os.environ.get("PATH", "")


def find_ffmpeg() -> str | None:
    env = os.environ.get("FFMPEG_BIN")
    if env and Path(env).is_file():
        return env
    found = shutil.which("ffmpeg")
    if found:
        return found
    local = BIN_DIR / "ffmpeg.exe"
    if local.is_file():
        return str(local)
    return None


def find_ffprobe() -> str | None:
    env = os.environ.get("FFPROBE_BIN")
    if env and Path(env).is_file():
        return env
    found = shutil.which("ffprobe")
    if found:
        return found
    local = BIN_DIR / "ffprobe.exe"
    if local.is_file():
        return str(local)
    return None


def is_available() -> bool:
    return bool(find_ffmpeg() and find_ffprobe())


def _download(url: str, dest: Path, progress=None, log=None) -> None:
    if log:
        log(f"下载 ffmpeg: {url}")
    request = urllib.request.Request(
        url, headers={"User-Agent": "MusicAnalyzer/1.0"}
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        total = int(response.headers.get("Content-Length") or 0)
        read = 0
        with dest.open("wb") as handle:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                handle.write(chunk)
                read += len(chunk)
                if progress and total:
                    progress(min(99, int(read * 100 / total)))


def _verify(exe: Path, log=None) -> None:
    result = subprocess.run(
        [str(exe), "-version"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode != 0:
        raise RuntimeError(f"{exe.name} 无法运行")
    if log:
        first = (result.stdout or result.stderr).splitlines()
        if first:
            log(first[0][:120])


def install(progress=None, log=None) -> bool:
    ensure_path()
    if is_available():
        if log:
            log("ffmpeg/ffprobe 已可用")
        return True
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    errors = []
    for url in URLS:
        tmp = Path(tempfile.mkdtemp(prefix="ma_ffmpeg_"))
        archive = tmp / "ffmpeg.zip"
        extract = tmp / "payload"
        try:
            _download(url, archive, progress=progress, log=log)
            if progress:
                progress(100)
            with zipfile.ZipFile(archive) as zf:
                zf.extractall(extract)
            for name in ("ffmpeg.exe", "ffprobe.exe"):
                matches = sorted(extract.rglob(name))
                if not matches:
                    raise RuntimeError(f"压缩包中没有 {name}")
                target = BIN_DIR / name
                shutil.copy2(matches[0], target)
            ensure_path()
            _verify(BIN_DIR / "ffmpeg.exe", log=log)
            _verify(BIN_DIR / "ffprobe.exe", log=log)
            if log:
                log(f"ffmpeg 已安装: {BIN_DIR}")
            return True
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{url}: {exc}")
            if log:
                log(f"下载源失败: {exc}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    raise RuntimeError("ffmpeg 自动安装失败；" + " | ".join(errors[-2:]))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="配置 Music Analyzer 的 ffmpeg")
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    ensure_path()
    if args.check or not args.install:
        print("ffmpeg:", find_ffmpeg() or "未找到")
        print("ffprobe:", find_ffprobe() or "未找到")
        return 0 if is_available() else 1
    try:
        last = [-1]

        def show_progress(percent: int) -> None:
            step = percent // 5
            if step != last[0]:
                last[0] = step
                print(f"  {percent}%", flush=True)

        install(
            progress=show_progress,
            log=lambda message: print(message, flush=True),
        )
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
