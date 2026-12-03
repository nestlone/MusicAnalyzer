from __future__ import annotations

import dataclasses
import importlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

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


def device_for(torch, requested):
    if requested not in ('auto', 'cpu', 'cuda'):
        raise ValueError('device must be auto/cpu/cuda')
    if requested == 'cuda' and not torch.cuda.is_available():
        raise BlockedError('CUDA requested but unavailable')
    return ('cuda' if torch.cuda.is_available() else 'cpu') if requested == 'auto' else requested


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


def run(task):
    try:
        check_cancelled(task.get('cancel_file'))
        if task['kind'] == 'structure':
            return structure(task)
        raise ValueError('unknown task kind')
    except Exception as exc:
        return {'status': 'cancelled' if isinstance(exc, CancelledError) else 'blocked',
                'error': error_text(exc)}


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    task = json.loads(Path(args[0]).read_text(encoding='utf-8'))
    result = run(task)
    path = Path(task['result_path'])
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, result)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
