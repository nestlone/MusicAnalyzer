from __future__ import annotations

import dataclasses
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app import model_worker as worker


class ModelWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.mix = self.root / 'mix.wav'
        self.mix.touch()

    def test_auto_device_falls_back_when_natten_cuda_kernels_are_missing(self):
        torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: True))
        with patch.object(worker, '_natten_cuda_available', return_value=False):
            self.assertEqual(worker.device_for(torch, 'auto'), 'cpu')

    def test_explicit_cuda_requires_natten_cuda_kernels(self):
        torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: True))
        with patch.object(worker, '_natten_cuda_available', return_value=False):
            with self.assertRaisesRegex(worker.BlockedError, 'NATTEN CUDA kernels'):
                worker.device_for(torch, 'cuda')

    def test_structure_returns_serialized_allin1_result(self):
        @dataclasses.dataclass
        class Result:
            path: Path
            bpm: int
            beats: list

        analyze = Mock(return_value=Result(self.mix, 120, [.5]))
        modules = {
            'torch': SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False)),
            'allin1': SimpleNamespace(analyze=analyze),
        }
        task = {'kind': 'structure', 'mix_path': str(self.mix), 'output_dir': str(self.root / 'out')}
        with patch.object(worker, 'configure_endpoint'), \
             patch.object(worker.importlib, 'import_module', side_effect=modules.__getitem__):
            result = worker.run(task)
        self.assertEqual(result['status'], 'done')
        self.assertEqual(result['path'], str(self.mix))
        self.assertEqual(result['beats'], [.5])
        self.assertFalse(result['provenance']['model_revision_verified'])
        args, kwargs = analyze.call_args
        self.assertEqual(args, (str(self.mix),))
        self.assertEqual(kwargs['model'], 'harmonix-all')
        self.assertFalse(kwargs['multiprocess'])
        self.assertEqual(kwargs['device'], 'cpu')

    def test_missing_module_name_is_reported_without_exception_text(self):
        exc = ModuleNotFoundError('token=secret https://host/file?signature=secret', name='natten')
        with patch.object(worker, 'configure_endpoint'), \
             patch.object(worker.importlib, 'import_module', side_effect=exc):
            result = worker.run({'kind': 'structure', 'mix_path': str(self.mix),
                                 'output_dir': str(self.root / 'out')})
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['error'], 'ModuleNotFoundError: missing module natten')
        self.assertNotIn('secret', result['error'])
        self.assertNotIn('https://', result['error'])

    def test_other_exception_text_is_not_exposed(self):
        message = 'token=secret https://host/file?signature=secret'
        with patch.object(worker, 'configure_endpoint'), \
             patch.object(worker.importlib, 'import_module', side_effect=RuntimeError(message)):
            result = worker.run({'kind': 'structure', 'mix_path': str(self.mix),
                                 'output_dir': str(self.root / 'out')})
        self.assertEqual(result['error'], 'RuntimeError: dependency/access unavailable')
        self.assertNotIn('secret', result['error'])
        self.assertNotIn('https://', result['error'])

    def test_called_process_error_reports_exit_code_without_command_details(self):
        exc = worker.subprocess.CalledProcessError(
            1, ['demucs', '--token=secret'], stderr='https://host/file?signature=secret'
        )
        with patch.object(worker, 'configure_endpoint'), \
             patch.object(worker.importlib, 'import_module', side_effect=exc):
            result = worker.run({'kind': 'structure', 'mix_path': str(self.mix),
                                 'output_dir': str(self.root / 'out')})
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['error'], 'CalledProcessError: subprocess exited with code 1')
        self.assertNotIn('secret', result['error'])
        self.assertNotIn('demucs', result['error'])

    def test_sam_task_kind_is_not_supported(self):
        result = worker.run({'kind': 'instruments'})
        self.assertEqual(result['status'], 'blocked')
        self.assertNotIn('targets', result)

    def test_worker_result_is_atomically_published(self):
        task_path = self.root / 'task.json'
        result_path = self.root / 'result.json'
        task_path.write_text(json.dumps({'kind': 'unknown', 'result_path': str(result_path)}), encoding='utf-8')
        with redirect_stdout(io.StringIO()):
            self.assertEqual(worker.main([str(task_path)]), 0)
        result = json.loads(result_path.read_text(encoding='utf-8'))
        self.assertEqual(result['status'], 'blocked')
        self.assertNotIn('targets', result)


if __name__ == '__main__':
    unittest.main()
