import contextlib
import dataclasses
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import soundfile as sf

from app import model_worker as w


class Tensor:
    def __init__(self, value):
        self.value = value
    def detach(self):
        return self
    def cpu(self):
        return self
    def numpy(self):
        return self.value


class Processor:
    audio_sampling_rate = 8000
    def __call__(self, *, audios, descriptions):
        self.audio = audios[0].copy()
        return self
    def to(self, device):
        return self


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.mix = self.root / 'mix.wav'
        sf.write(self.mix, np.ones((913, 2), dtype=np.float32) * .25, 8000, subtype='FLOAT')
        self.task = dict(kind='instruments', mix_path=str(self.mix), output_dir=str(self.root / 'out'),
                         input_sha256='abc', chunk_seconds=.04, overlap_seconds=.015,
                         targets=[dict(id=i, label=i, prompt=i, prompt_version=1) for i in ('a', 'b')])
        self.processor = Processor()
        self.calls = []
        def separate(batch, **kwargs):
            self.calls.append((batch.audio.copy(), kwargs))
            return SimpleNamespace(target=[Tensor(np.pad(batch.audio, ((0, 0), (0, 17))))])
        self.runtime = (SimpleNamespace(from_numpy=lambda a: a, inference_mode=contextlib.nullcontext),
                        self.processor, SimpleNamespace(separate=separate), 'cpu')
        self.stdout = patch('sys.stdout', new_callable=io.StringIO)
        self.stdout.start()
        self.addCleanup(self.stdout.stop)

    def test_overlap_exact_mono_and_independent_targets(self):
        with patch.object(w, 'load_sam', return_value=self.runtime) as load:
            result = w.run(self.task)
        self.assertEqual(result['status'], 'done')
        load.assert_called_once()
        for target in result['targets']:
            data, rate = sf.read(target['path'])
            self.assertEqual((len(data), rate, data.ndim), (913, 8000, 1))
            np.testing.assert_allclose(data, .25, atol=1e-6)
        self.assertTrue(all(k == dict(predict_spans=False, reranking_candidates=1) for _, k in self.calls))

    def test_cache_force_signature_and_corruption(self):
        with patch.object(w, 'load_sam', return_value=self.runtime) as load:
            w.run(self.task)
            self.assertTrue(all(t['cached'] for t in w.run(self.task)['targets']))
            self.assertEqual(load.call_count, 1)
            w.run(dict(self.task, force=True))
            self.assertEqual(load.call_count, 2)
            sf.write(self.root / 'out/a.wav', [0.], 8000)
            w.run(self.task)
            self.assertEqual(load.call_count, 3)
            changed = dict(self.task, chunk_seconds=.05)
            w.run(changed)
            self.assertEqual(load.call_count, 4)

    def test_single_failure_continues(self):
        def extract(task, target, runtime, destination):
            if target['id'] == 'a':
                raise RuntimeError('failed')
            return dict(path=str(destination), frames=1, sample_rate=8000, channels=1)
        with patch.object(w, 'load_sam', return_value=self.runtime), patch.object(w, 'extract_audio', side_effect=extract):
            result = w.run(self.task)
        self.assertEqual(result['status'], 'partial')
        self.assertEqual([t['status'] for t in result['targets']], ['failed', 'done'])

    def test_cancel_preserves_success(self):
        cancel = self.root / 'cancel'
        real = w.extract_audio
        def extract(*args):
            result = real(*args)
            cancel.touch()
            return result
        with patch.object(w, 'load_sam', return_value=self.runtime), patch.object(w, 'extract_audio', side_effect=extract):
            result = w.run(dict(self.task, cancel_file=str(cancel)))
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual([t['status'] for t in result['targets']], ['done', 'cancelled'])
        self.assertTrue((self.root / 'out/manifest.json').is_file())

    def test_blocked_published_once(self):
        task = dict(self.task, result_path=str(self.root / 'result.json'))
        path = self.root / 'task.json'
        path.write_text(json.dumps(task), encoding='utf-8')
        with patch.object(w, 'load_sam', side_effect=ImportError('no sam')) as load:
            self.assertEqual(w.main([str(path)]), 0)
        load.assert_called_once()
        result = json.loads((self.root / 'result.json').read_text())
        self.assertEqual(result['status'], 'blocked')
        self.assertTrue(all(t['status'] == 'blocked' for t in result['targets']))

    def test_atomic_failure_removes_temporary(self):
        out = self.root / 'output.wav'
        with patch.object(self.runtime[2], 'separate', side_effect=RuntimeError('bad')):
            with self.assertRaises(RuntimeError):
                w.extract_audio(self.task, self.task['targets'][0], self.runtime, out)
        self.assertFalse(out.exists())
        self.assertEqual(list(self.root.glob('*.wav')), [self.mix])

    def test_resample(self):
        self.processor.audio_sampling_rate = 11025
        out = self.root / 'output.wav'
        result = w.extract_audio(self.task, self.task['targets'][0], self.runtime, out)
        self.assertEqual(result['frames'], round(913 * 11025 / 8000))
        self.assertEqual(sf.info(out).frames, result['frames'])

    def test_pinned_local_loading_and_endpoint_order(self):
        calls = []
        model = SimpleNamespace(to=lambda device: SimpleNamespace(eval=lambda: 'model'))
        sam = SimpleNamespace(SAMAudio=SimpleNamespace(from_pretrained=lambda p: calls.append(('model', p)) or model),
                              SAMAudioProcessor=SimpleNamespace(from_pretrained=lambda p: calls.append(('processor', p)) or self.processor))
        hub = SimpleNamespace(snapshot_download=lambda **kw: calls.append(('snapshot', kw)) or '/local/snapshot')
        torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False))
        def module(name):
            self.assertEqual(__import__('os').environ['HF_ENDPOINT'], 'https://example.test')
            return {'torch': torch, 'sam_audio': sam, 'huggingface_hub': hub}[name]
        with patch.dict('os.environ'), patch.object(w.importlib, 'import_module', side_effect=module):
            runtime = w.load_sam(dict(downloads={'hf_endpoint': 'https://example.test'}))
        self.assertEqual(runtime[-1], 'cpu')
        self.assertEqual(calls, [('snapshot', dict(repo_id=w.SAM_MODEL, revision=w.SAM_MODEL_REVISION)),
                                 ('processor', '/local/snapshot'), ('model', '/local/snapshot')])

    def test_mirror_mode_selects_hugging_face_endpoint(self):
        picker = __import__('unittest.mock', fromlist=['Mock']).Mock(return_value='https://mirror.test')
        with patch.dict('os.environ'), patch.dict('sys.modules', {'app.net_sources': SimpleNamespace(pick_hf=picker)}):
            w.configure_endpoint({'downloads': {'mirror_mode': 'china'}})
            self.assertEqual(__import__('os').environ['HF_ENDPOINT'], 'https://mirror.test')
        picker.assert_called_once_with('china')

    def test_structure_dataclass_and_official_arguments(self):
        @dataclasses.dataclass
        class Result:
            path: Path
            bpm: int
            beats: list
        analyze = __import__('unittest.mock', fromlist=['Mock']).Mock(return_value=Result(self.mix, 120, [.5]))
        modules = {'torch': SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False)),
                   'allin1': SimpleNamespace(analyze=analyze)}
        with patch.object(w, 'configure_endpoint'), patch.object(w.importlib, 'import_module', side_effect=modules.__getitem__):
            result = w.run(dict(self.task, kind='structure'))
        self.assertEqual(result['beats'], [.5])
        self.assertFalse(result['provenance']['model_revision_verified'])
        args, kw = analyze.call_args
        self.assertEqual(args, (str(self.mix),))
        self.assertEqual(kw['model'], 'harmonix-all')
        self.assertFalse(kw['multiprocess'])
        self.assertTrue(kw['overwrite'] and kw['keep_byproducts'])
        self.assertEqual(kw['demix_dir'], Path(self.task['output_dir']).resolve() / 'demix')

    def test_event_protocol(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            w.event(2, 'ok', 'piano')
        line = output.getvalue().strip()
        self.assertTrue(line.startswith('MUSIC_ANALYZER_EVENT '))
        self.assertEqual(json.loads(line.split(' ', 1)[1])['progress'], 1.)


if __name__ == '__main__':
    unittest.main()
