from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path

from . import audio
from .stages.base import atomic_write_json


class CancelledError(RuntimeError):
    pass


def check_cancelled(path) -> None:
    if path and Path(path).is_file():
        raise CancelledError("分析已取消")


def attach_process_job():
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [("ProcessTime", ctypes.c_int64), ("JobTime", ctypes.c_int64),
                    ("Flags", wintypes.DWORD), ("MinWorkingSet", ctypes.c_size_t),
                    ("MaxWorkingSet", ctypes.c_size_t), ("ActiveProcesses", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("Priority", wintypes.DWORD),
                    ("Scheduling", wintypes.DWORD)]

    class IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in
                    ("ReadOps", "WriteOps", "OtherOps", "ReadBytes", "WriteBytes", "OtherBytes")]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [("Basic", BasicLimits), ("Io", IoCounters),
                    ("ProcessMemory", ctypes.c_size_t), ("JobMemory", ctypes.c_size_t),
                    ("PeakProcessMemory", ctypes.c_size_t), ("PeakJobMemory", ctypes.c_size_t)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateJobObjectW(None, None)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    limits = ExtendedLimits()
    limits.Basic.Flags = 0x2000
    if not kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        error = ctypes.get_last_error()
        kernel.CloseHandle(handle)
        raise ctypes.WinError(error)
    if not kernel.AssignProcessToJobObject(handle, kernel.GetCurrentProcess()):
        error = ctypes.get_last_error()
        kernel.CloseHandle(handle)
        raise ctypes.WinError(error)
    return handle


def run_worker(ctx, stage_id: str, task: dict, timeout: int = 86400) -> dict:
    task_path = ctx.dir(stage_id) / "worker_task.json"
    result_path = ctx.dir(stage_id) / "worker_result.json"
    result_path.unlink(missing_ok=True)
    task = {**task, "result_path": str(result_path), "force": ctx.force,
            "cancel_file": str(ctx.cancel_file) if ctx.cancel_file else None,
            "downloads": ctx.cfg.get("downloads", {})}
    atomic_write_json(task_path, task)
    python = Path(ctx.pipeline_cfg.get("model_python") or sys.executable)
    if os.name == "nt" and python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    if not python.is_file():
        raise RuntimeError(f"模型 Python 不存在：{python}")
    python = str(python)

    def on_line(line):
        if not line.startswith("MUSIC_ANALYZER_EVENT "):
            return False
        try:
            event = json.loads(line.split(" ", 1)[1])
        except (ValueError, TypeError):
            return False
        if not isinstance(event, dict):
            return True
        if event.get("type") == "diagnostic":
            ctx.emitter.diagnostic(str(event.get("detail") or ""),
                                   message=str(event.get("message") or "模型工作进程异常"),
                                   stage=stage_id)
        elif event.get("type") == "stage":
            ctx.emitter.stage(stage_id, "running", event.get("progress"), event.get("detail", ""),
                              target_id=event.get("target_id"))
        return True

    code = audio.run_streamed([python, "-u", "-m", "app.model_worker", str(task_path)],
                              ctx.emitter, stage_id, cwd=Path(__file__).resolve().parent.parent,
                              timeout=timeout, on_line=on_line)
    check_cancelled(ctx.cancel_file)
    if code != 0:
        raise RuntimeError(f"模型工作进程退出码 {code}，请查看阶段日志")
    if not result_path.is_file():
        raise RuntimeError("模型工作进程没有发布结果")
    result = json.loads(result_path.read_text(encoding="utf-8"))
    if not isinstance(result, dict):
        raise RuntimeError("模型工作进程返回无效结果")
    return result
