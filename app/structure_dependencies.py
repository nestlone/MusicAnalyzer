from __future__ import annotations

import argparse
import importlib
from importlib.metadata import version
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from .model_versions import ALLIN1_SOURCE_REVISION

MADMOM_SOURCE_REVISION = "27f032e8947204902c675e5e341a3faf5dc86dae"
NATTEN_TAG = "v0.14.6"
GITHUB = "https://github.com"
BUILD_TOOLS_URL = "https://aka.ms/vs/17/release/vs_buildtools.exe"
VC_TOOLS_COMPONENT = "Microsoft.VisualStudio.Component.VC.Tools.x86.x64"


def _run(command: list[str], *, cwd: Path | None = None, env: dict | None = None) -> None:
    print("$ " + subprocess.list2cmdline(command), flush=True)
    subprocess.run(command, cwd=cwd, env=env, check=True)


def _clone(repo: str, revision: str, destination: Path, *, submodules: bool = False) -> None:
    _run(["git", "clone", "--no-checkout", f"{GITHUB}/{repo}.git", str(destination)])
    _run(["git", "checkout", "--detach", revision], cwd=destination)
    if submodules:
        _run(["git", "submodule", "update", "--init", "--recursive"], cwd=destination)
    if len(revision) == 40:
        actual = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=destination, check=True,
            capture_output=True, text=True,
        ).stdout.strip()
    else:
        actual = subprocess.run(
            ["git", "describe", "--tags", "--exact-match", "HEAD"], cwd=destination,
            check=True, capture_output=True, text=True,
        ).stdout.strip()
    if actual != revision:
        raise RuntimeError(f"源码版本校验失败：{repo} {actual}")


def _find_vswhere() -> Path | None:
    candidates = []
    for name in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(name)
        if base:
            candidates.append(Path(base) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe")
    candidates.append(Path(r"C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe"))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _msvc_installed() -> bool:
    if os.name != "nt":
        return True
    if shutil.which("cl"):
        return True
    vswhere = _find_vswhere()
    if vswhere is None:
        return False
    try:
        result = subprocess.run(
            [str(vswhere), "-latest", "-products", "*", "-requires", VC_TOOLS_COMPONENT,
             "-property", "installationPath"],
            capture_output=True, text=True, timeout=60,
        )
    except Exception:  # noqa: BLE001
        return False
    return bool(result.stdout.strip())


def _ensure_build_tools() -> None:
    if _msvc_installed():
        return
    print("未检测到 Microsoft C++ Build Tools（编译 madmom/NATTEN 需要 C++ 工具链）。", flush=True)
    print("将自动下载并安装 Visual Studio Build Tools 的“使用 C++ 的桌面开发”工作负载；"
          "文件较大且会弹出管理员授权（UAC），请稍候…", flush=True)
    with tempfile.TemporaryDirectory(prefix="musicanalyzer-buildtools-") as temp:
        installer = Path(temp) / "vs_buildtools.exe"
        try:
            request = urllib.request.Request(BUILD_TOOLS_URL, headers={"User-Agent": "MusicAnalyzer/1.0"})
            with urllib.request.urlopen(request, timeout=120) as response, installer.open("wb") as handle:
                shutil.copyfileobj(response, handle, length=1024 * 1024)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                "无法下载 Microsoft C++ Build Tools；请手动安装 Visual Studio Build Tools"
                "（勾选“使用 C++ 的桌面开发”）后重新运行 setup.bat。"
            ) from exc
        arguments = (
            "--passive --wait --norestart --nocache "
            "--add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"
        )
        command = (
            f"$p = Start-Process -FilePath '{installer}' -ArgumentList '{arguments}' "
            "-Verb RunAs -Wait -PassThru; exit $p.ExitCode"
        )
        try:
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
                timeout=14400,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("Microsoft C++ Build Tools 安装超时；请手动完成后重试。") from exc
        if result.returncode not in (0, 3010):
            raise RuntimeError(
                "自动安装 Microsoft C++ Build Tools 失败或已取消；请手动安装 Visual Studio Build Tools"
                "（勾选“使用 C++ 的桌面开发”）后重新运行 setup.bat。"
            )
    if not _msvc_installed():
        raise RuntimeError(
            "Build Tools 安装后仍未检测到 C++ 工具链；"
            "请确认已安装“使用 C++ 的桌面开发”工作负载后重试。"
        )
    print("Microsoft C++ Build Tools 安装完成。", flush=True)


def _pip(*args: str, timeout: int = 3600, env: dict | None = None) -> None:
    command = [sys.executable, "-m", "pip", "install", *args]
    print("$ " + subprocess.list2cmdline(command), flush=True)
    subprocess.run(command, check=True, timeout=timeout, env=env)


def _base_version(distribution: str) -> str:
    return version(distribution).split("+", 1)[0]


def _verify() -> bool:
    try:
        if _base_version("allin1") != "1.1.0" or _base_version("natten") != "0.14.6":
            return False
        allin1 = importlib.import_module("allin1")
        madmom = importlib.import_module("madmom")
        natten = importlib.import_module("natten.functional")
        from natten.functional import natten1dav, natten1dqkrpb, natten2dav, natten2dqkrpb

        return all((allin1, madmom, natten, natten1dav, natten1dqkrpb,
                    natten2dav, natten2dqkrpb))
    except Exception as exc:
        print(f"曲式分析依赖检查未通过：{type(exc).__name__}: {exc}", flush=True)
        return False


def ensure() -> None:
    if _verify():
        print("allin1 曲式分析依赖已就绪。", flush=True)
        return
    if os.name != "nt":
        raise RuntimeError("自动构建当前仅配置 Windows 依赖栈。")
    if shutil.which("git") is None:
        raise RuntimeError("需要安装 Git for Windows 后重新运行 setup.bat。")

    _ensure_build_tools()

    torch = importlib.import_module("torch")
    print(f"使用现有 PyTorch {torch.__version__}；不会重装 Torch。", flush=True)
    build_env = os.environ.copy()
    scripts = str(Path(sys.executable).parent)
    build_env["PATH"] = scripts + os.pathsep + build_env.get("PATH", "")
    pip_index = os.environ.get("PIP_INDEX_URL")
    index_args = ("--index-url", pip_index) if pip_index else ()
    _pip(*index_args, "cython>=3,<4", "cmake", "ninja", "pytest-runner")

    with tempfile.TemporaryDirectory(prefix="musicanalyzer-structure-") as temp:
        root = Path(temp)
        allin1_src = root / "all-in-one"
        madmom_src = root / "madmom"
        natten_src = root / "natten"
        _clone("mir-aidj/all-in-one", ALLIN1_SOURCE_REVISION, allin1_src)
        _clone("CPJKU/madmom", MADMOM_SOURCE_REVISION, madmom_src, submodules=True)
        _clone("SHI-Labs/NATTEN", NATTEN_TAG, natten_src)

        patch = Path(__file__).resolve().parents[1] / "model_compat" / "natten-0.14.6-msvc.patch"
        _run(["git", "apply", str(patch)], cwd=natten_src)

        _pip(*index_args, "mido>=1.2.6", "hydra-core", "omegaconf",
             "huggingface_hub", "matplotlib")
        _pip(*index_args, "--no-deps", str(allin1_src))
        _pip(*index_args, "--no-build-isolation", "--no-deps", str(madmom_src),
             timeout=3600, env=build_env)
        _pip(*index_args, "--no-build-isolation", "--no-deps", str(natten_src),
             timeout=7200, env=build_env)

    if not _verify():
        raise RuntimeError("allin1 依赖安装后仍无法导入；请查看上方构建日志并重试。")
    print("allin1 曲式分析依赖安装并通过导入检查。首次分析时才会下载模型权重。", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ensure", action="store_true")
    args = parser.parse_args()
    if not args.ensure:
        parser.error("必须指定 --ensure")
    try:
        ensure()
    except Exception as exc:
        print(f"[ERROR] {exc}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
