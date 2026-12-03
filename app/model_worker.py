from __future__ import annotations

import dataclasses
import importlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from .events import exception_details, redact_text
from .model_versions import ALLIN1_SOURCE_REVISION
from .model_runtime import CancelledError, check_cancelled
from .stages.base import atomic_write_json


class BlockedError(RuntimeError):
    pass


def configure_endpoint(task):
    downloads = task.get('downloads') or {}
    endpoint = downloads.get('hf_endpoint')
    if not endpoint:
        from .net_sources import pick_hf
        endpoint = pick_hf(downloads.get('mirror_mode', 'auto'))
    os.environ['HF_ENDPOINT'] = endpoint


def _natten_cuda_available(torch):
    try:
        from natten.functional import natten1dqkrpb

        query = torch.zeros((1, 1, 3, 1), device='cuda')
        bias = torch.zeros((1, 5), device='cuda')
        natten1dqkrpb(query, query, bias, 3, 1)
        return True
    except Exception:
        return False


def device_for(torch, requested):
    if requested not in ('auto', 'cpu', 'cuda'):
        raise ValueError('device must be auto/cpu/cuda')
    if requested == 'cpu':
        return 'cpu'
    if not torch.cuda.is_available():
        if requested == 'cuda':
            raise BlockedError('CUDA requested but unavailable')
        return 'cpu'
    if not _natten_cuda_available(torch):
        if requested == 'cuda':
            raise BlockedError('CUDA requested but NATTEN CUDA kernels are unavailable')
        return 'cpu'
    return 'cuda'


def error_text(exc):
    if isinstance(exc, ModuleNotFoundError):
        name = exc.name
        if name and re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*', name):
            return f'ModuleNotFoundError: missing module {name}'
        return 'ModuleNotFoundError: dependency unavailable'
    if isinstance(exc, subprocess.CalledProcessError):
        return f'CalledProcessError: subprocess exited with code {exc.returncode}'
    return type(exc).__name__ + ': dependency/access unavailable'


def serializable(value):
    if dataclasses.is_dataclass(value):
        return {f.name: serializable(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {k: serializable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [serializable(v) for v in value]
    if hasattr(value, 'tolist'):
        return value.tolist()
    return value


def structure(task):
    configure_endpoint(task)
    torch = importlib.import_module('torch')
    allin1 = importlib.import_module('allin1')
    device = device_for(torch, task.get('device', 'auto'))
    out = Path(task['output_dir']).resolve()
    out.mkdir(parents=True, exist_ok=True)
    check_cancelled(task.get('cancel_file'))
    result = allin1.analyze(str(task['mix_path']), model='harmonix-all', out_dir=out,
                           demix_dir=out / 'demix', spec_dir=out / 'spec',
                           keep_byproducts=True, overwrite=True, multiprocess=False, device=device)
    check_cancelled(task.get('cancel_file'))
    if not dataclasses.is_dataclass(result):
        raise ValueError('allin1 did not return its AnalysisResult dataclass')
    return {**serializable(result), 'status': 'done', 'provenance': {
        'model': 'harmonix-all', 'source_revision_expected': ALLIN1_SOURCE_REVISION,
        'source_revision_verified': False, 'model_revision_verified': False}}


def report_exception(exc, message):
    event = {'type': 'diagnostic', 'message': message,
             'detail': redact_text(exception_details(exc))}
    try:
        print('MUSIC_ANALYZER_EVENT ' + json.dumps(event, ensure_ascii=True), flush=True)
    except (OSError, ValueError):
        pass


def run(task):
    try:
        check_cancelled(task.get('cancel_file'))
        if task['kind'] == 'structure':
            return structure(task)
        raise ValueError('unknown task kind')
    except Exception as exc:
        cancelled = isinstance(exc, CancelledError)
        if not cancelled:
            report_exception(exc, '模型工作进程分析失败')
        return {'status': 'cancelled' if cancelled else 'blocked',
                'error': '分析已取消' if cancelled else error_text(exc)}


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    try:
        task = json.loads(Path(args[0]).read_text(encoding='utf-8'))
        result = run(task)
        path = Path(task['result_path'])
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, result)
    except Exception as exc:
        report_exception(exc, '模型工作进程任务读取或结果发布失败')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
