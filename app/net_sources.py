from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

PROBE_SNIPPET = r"""
import sys, time, urllib.request
url = sys.argv[1]
timeout = float(sys.argv[2])
started = time.perf_counter()
try:
    request = urllib.request.Request(url, headers={"User-Agent": "MusicAnalyzer/1.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        response.read(256)
        if not (200 <= response.status < 400):
            raise SystemExit(1)
except Exception:
    raise SystemExit(1)
print(time.perf_counter() - started)
"""

CANDIDATES = {
    "pip": [
        ("official", "https://pypi.org/simple"),
        ("tsinghua", "https://pypi.tuna.tsinghua.edu.cn/simple"),
        ("aliyun", "https://mirrors.aliyun.com/pypi/simple"),
        ("tencent", "https://mirrors.cloud.tencent.com/pypi/simple"),
    ],
    "hf": [
        ("official", "https://huggingface.co"),
        ("mirror", "https://hf-mirror.com"),
    ],
    "torch_cuda": [
        ("official", "https://download.pytorch.org/whl/cu128"),
        ("nju", "https://mirrors.nju.edu.cn/pytorch/whl/cu128"),
        ("sjtu", "https://mirror.sjtu.edu.cn/pytorch-wheels/cu128"),
        ("aliyun", "https://mirrors.aliyun.com/pytorch-wheels/cu128"),
    ],
}


def _probe(url: str, timeout: float) -> float | None:
    try:
        proc = subprocess.run(
            [sys.executable, "-c", PROBE_SNIPPET, url, str(timeout)],
            capture_output=True,
            text=True,
            timeout=timeout + 2,
            creationflags=CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return None
    if proc.returncode != 0:
        return None
    try:
        return float(proc.stdout.strip())
    except ValueError:
        return None


def _pick(group: str, mode: str, timeout: float) -> tuple[str, str]:
    candidates = CANDIDATES[group]
    if mode == "official":
        return candidates[0]
    pool = candidates if mode != "china" else [
        item for item in candidates if item[0] != "official"
    ]
    results: list[tuple[float, str, str]] = []
    with ThreadPoolExecutor(max_workers=max(1, len(pool))) as executor:
        futures = {
            executor.submit(_probe, url, timeout): (name, url)
            for name, url in pool
        }
        for future in as_completed(futures):
            latency = future.result()
            name, url = futures[future]
            if latency is not None:
                results.append((latency, name, url))
    if results:
        results.sort()
        return results[0][1], results[0][2]
    return candidates[0]


def resolve(mode: str = "auto", timeout: float = 3.0) -> dict:
    pip_name, pip_url = _pick("pip", mode, timeout)
    hf_name, hf_url = _pick("hf", mode, timeout)
    torch_name, torch_url = _pick("torch_cuda", mode, timeout)
    return {
        "mode": mode,
        "pip_name": pip_name,
        "pip_index": pip_url,
        "hf_name": hf_name,
        "hf_endpoint": hf_url,
        "torch_name": torch_name,
        "torch_index_cuda": torch_url,
    }


def pick_pip(mode: str = "auto", timeout: float = 2.5) -> str:
    return _pick("pip", mode, timeout)[1]


def pick_hf(mode: str = "auto", timeout: float = 2.5) -> str:
    return _pick("hf", mode, timeout)[1]


def write_env(path: str | Path, result: dict) -> None:
    lines = [
        f'set "PIP_INDEX_URL={result["pip_index"]}"',
        f'set "TORCH_INDEX={result["torch_index_cuda"]}"',
        f'set "HF_ENDPOINT={result["hf_endpoint"]}"',
    ]
    Path(path).write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="选择下载镜像源")
    parser.add_argument("--mode", choices=["auto", "official", "china"], default="auto")
    parser.add_argument("--timeout", type=float, default=3.0)
    parser.add_argument("--write-env", default="")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    result = resolve(args.mode, args.timeout)
    if args.write_env:
        write_env(args.write_env, result)
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(
            "pip:", result["pip_name"], result["pip_index"], "\n"
            "hf :", result["hf_name"], result["hf_endpoint"], "\n"
            "torch:", result["torch_name"], result["torch_index_cuda"]
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
