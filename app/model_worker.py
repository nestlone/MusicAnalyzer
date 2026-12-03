from __future__ import annotations

import contextlib
import dataclasses
import importlib
import json
import math
import os
import re
import sys
import tempfile
from pathlib import Path

from .cache import audio_valid, digest, file_digest
from .instrument_targets import (ALLIN1_SOURCE_REVISION, SAM_MODEL,
                                SAM_MODEL_REVISION, SAM_SOURCE_REVISION, TARGETS)
from .model_runtime import CancelledError, check_cancelled
from .stages.base import atomic_write_json


class BlockedError(RuntimeError):
    pass


def event(progress, detail='', target_id=None):
    print('MUSIC_ANALYZER_EVENT ' + json.dumps({
        'type': 'stage', 'progress': max(0., min(1., progress)),
        'detail': detail, 'target_id': target_id,
    }, ensure_ascii=False), flush=True)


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


def is_global_error(exc):
    return isinstance(exc, (ImportError, BlockedError)) or any(
        token in (type(exc).__name__ + ' ' + str(exc)).lower()
        for token in ('gatedrepo', 'unauthorized', 'forbidden', '401', '403', 'access denied'))


def error_text(exc):
    # Third-party exception messages can contain credentials or signed URLs.
    return type(exc).__name__ + ': ' + ('dependency/access unavailable' if is_global_error(exc)
                                      else 'operation failed; inspect local model environment')


def load_sam(task):
    configure_endpoint(task)
    torch = importlib.import_module('torch')
    hub = importlib.import_module('huggingface_hub')
    sam = importlib.import_module('sam_audio')
    device = device_for(torch, task.get('device', 'auto'))
    snapshot = hub.snapshot_download(repo_id=SAM_MODEL, revision=SAM_MODEL_REVISION)
    processor = sam.SAMAudioProcessor.from_pretrained(snapshot)
    model = sam.SAMAudio.from_pretrained(snapshot).to(device).eval()
    return torch, processor, model, device


def extract_audio(task, target, runtime, destination):
    """Stream overlap-add output; memory is bounded by a few model chunks."""
    import numpy as np
    import soundfile as sf
    from scipy.signal import resample_poly

    torch, processor, model, device = runtime
    rate = int(processor.audio_sampling_rate)
    chunk = round(float(task.get('chunk_seconds', 30)) * rate)
    overlap = round(float(task.get('overlap_seconds', 2)) * rate)
    if rate <= 0 or chunk <= 0 or not 0 <= overlap < chunk:
        raise ValueError('invalid chunk/overlap parameters')
    step = chunk - overlap
    temporary = None
    try:
        with sf.SoundFile(task['mix_path']) as source:
            total = round(source.frames * rate / source.samplerate)
            if total <= 0:
                raise ValueError('empty input')
            fd, name = tempfile.mkstemp(dir=destination.parent, suffix='.wav')
            os.close(fd)
            temporary = Path(name)
            with sf.SoundFile(temporary, 'w', samplerate=rate, channels=1, subtype='FLOAT') as sink:
                pending = np.zeros(0, dtype=np.float32)
                weights = np.zeros(0, dtype=np.float32)
                written = 0
                for start in range(0, total, step):
                    check_cancelled(task.get('cancel_file'))
                    length = min(chunk, total - start)
                    # Read only this window, with resampling filter context on either side.
                    first = math.floor(start * source.samplerate / rate)
                    last = math.ceil((start + length) * source.samplerate / rate)
                    divisor = math.gcd(rate, source.samplerate)
                    up, down = rate // divisor, source.samplerate // divisor
                    left = max(0, first - 32 * down)
                    left -= left % down
                    source.seek(left)
                    raw = source.read(min(source.frames, last + 32 * down) - left,
                                      dtype='float32', always_2d=True).mean(axis=1)
                    resampled = resample_poly(raw, up, down) if up != down else raw
                    offset = start - left * up // down
                    audio = resampled[offset:offset + length]
                    audio = np.pad(audio, (0, max(0, length - len(audio))))
                    batch = processor(audios=[torch.from_numpy(audio[None, :].copy())],
                                      descriptions=[target['prompt']]).to(device)
                    with torch.inference_mode():
                        output = model.separate(batch, predict_spans=False, reranking_candidates=1).target[0]
                    output = output.detach().cpu().numpy()
                    if output.ndim > 1:
                        output = output.reshape(-1, output.shape[-1]).mean(axis=0)
                    output = np.asarray(output, dtype=np.float32).reshape(-1)[:length]
                    output = np.pad(output, (0, max(0, length - len(output))))
                    if not np.isfinite(output).all():
                        raise ValueError('nonfinite model output')
                    w = np.ones(length, dtype=np.float32)
                    fade = min(overlap, length)
                    if start and fade:
                        w[:fade] *= np.arange(1, fade + 1) / (fade + 1)
                    if start + length < total and fade:
                        w[-fade:] *= np.arange(fade, 0, -1) / (fade + 1)
                    pending = np.pad(pending, (0, max(0, length - len(pending))))
                    weights = np.pad(weights, (0, max(0, length - len(weights))))
                    pending[:length] += output * w
                    weights[:length] += w
                    count = min(step, total - start)
                    sink.write(pending[:count] / weights[:count])
                    written += count
                    pending, weights = pending[count:], weights[count:]
                    event(min(0.99, written / total), '提取参考轨', target['id'])
                if written != total:
                    raise ValueError('output length mismatch')
            check_cancelled(task.get('cancel_file'))
            if not audio_valid(temporary, frames=total, sample_rate=rate, channels=1):
                raise ValueError('invalid output WAV')
            os.replace(temporary, destination)
            return {'path': str(destination), 'frames': total, 'sample_rate': rate, 'channels': 1}
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def instruments(task):
    targets = [dict(t, role='reference', status='pending', path=None, frames=None,
                    sample_rate=None, channels=1, error=None) for t in task.get('targets', TARGETS)]
    result = {'status': 'done', 'targets': targets, 'model': SAM_MODEL,
              'revision': SAM_MODEL_REVISION, 'source_revision_expected': SAM_SOURCE_REVISION,
              'source_revision_verified': False}
    runtime = None
    out = Path(task['output_dir']).resolve()
    out.mkdir(parents=True, exist_ok=True)
    manifest_path = out / 'manifest.json'
    try:
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        if not isinstance(manifest, dict):
            manifest = {}
    except (OSError, ValueError):
        manifest = {}
    implementation = file_digest(Path(__file__))
    try:
        if task.get('model', SAM_MODEL) != SAM_MODEL or task.get('revision', SAM_MODEL_REVISION) != SAM_MODEL_REVISION:
            raise BlockedError('Only pinned official SAM model is supported')
        identifiers = [t['id'] for t in targets]
        if len(set(identifiers)) != len(identifiers) or any(not re.fullmatch(r'[a-zA-Z0-9_-]+', i) for i in identifiers):
            raise ValueError('invalid target ids')
        for index, target in enumerate(targets):
            check_cancelled(task.get('cancel_file'))
            signature = digest({'input': task['input_sha256'], 'model': SAM_MODEL,
                                'revision': SAM_MODEL_REVISION, 'source': SAM_SOURCE_REVISION,
                                'prompt': target['prompt'], 'prompt_version': target.get('prompt_version'),
                                'chunk': task.get('chunk_seconds', 30), 'overlap': task.get('overlap_seconds', 2),
                                'implementation': implementation})
            cached = manifest.get(target['id'], {})
            destination = out / (target['id'] + '.wav')
            if (not task.get('force') and isinstance(cached, dict) and cached.get('signature') == signature
                    and cached.get('status') == 'done' and cached.get('path') == str(destination)
                    and all(cached.get(k) is not None for k in ('frames', 'sample_rate', 'channels'))
                    and audio_valid(destination, frames=cached['frames'], sample_rate=cached['sample_rate'], channels=1)):
                target.update({k: cached[k] for k in ('path', 'frames', 'sample_rate', 'channels')}, status='done', cached=True)
                continue
            try:
                if runtime is None:
                    try:
                        runtime = load_sam(task)
                    except CancelledError:
                        raise
                    except Exception as exc:
                        raise BlockedError('SAM initialization unavailable') from exc
                target.update(extract_audio(task, target, runtime, destination), status='done')
                manifest[target['id']] = dict(target, signature=signature)
                atomic_write_json(manifest_path, manifest)
            except CancelledError:
                raise
            except Exception as exc:
                if is_global_error(exc):
                    raise BlockedError('SAM dependency/access unavailable') from exc
                target.update(status='failed', error=error_text(exc))
            event((index + 1) / max(1, len(targets)), '参考轨处理完成', target['id'])
        if any(t['status'] != 'done' for t in targets):
            result['status'] = 'partial'
    except (CancelledError, Exception) as exc:
        status = 'cancelled' if isinstance(exc, CancelledError) else 'blocked'
        result.update(status=status, error=error_text(exc))
        for target in targets:
            if target['status'] == 'pending':
                target['status'] = status
    return result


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
        # Keep third-party chatter off the structured stdout channel.
        if task['kind'] == 'instruments':
            return instruments(task)
        if task['kind'] == 'structure':
            return structure(task)
        raise ValueError('unknown task kind')
    except Exception as exc:
        result = {'status': 'cancelled' if isinstance(exc, CancelledError) else 'blocked',
                  'error': error_text(exc)}
        if task.get('kind') == 'instruments':
            result['targets'] = [dict(t, role='reference', status=result['status'], path=None,
                                      frames=None, sample_rate=None, channels=1, error=None)
                                 for t in task.get('targets', TARGETS)]
        return result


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
