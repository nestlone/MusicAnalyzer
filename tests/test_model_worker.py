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

    def test_worker_uses_console_python_when_launched_from_pythonw(self):
        from app import model_runtime

        pythonw = self.root / 'pythonw.exe'
        python = self.root / 'python.exe'
        pythonw.touch()
        python.touch()
        task = {'kind': 'structure', 'mix_path': str(self.mix)}
        ctx = SimpleNamespace(dir=lambda stage: self.root, force=False, cancel_file=None,
                              cfg={}, pipeline_cfg={}, emitter=Mock())

        def fake_stream(cmd, emitter, stage_id, **kwargs):
            self.assertEqual(cmd[0], str(python))
            (self.root / 'worker_result.json').write_text(json.dumps({'status': 'done'}), encoding='utf-8')
            return 0

        with patch.object(model_runtime.sys, 'executable', str(pythonw)), \
             patch.object(model_runtime.audio, 'run_streamed', side_effect=fake_stream):
            result = model_runtime.run_worker(ctx, 'structure', task)

        self.assertEqual(result, {'status': 'done'})

    def test_worker_diagnostic_is_consumed_locally_by_parent(self):
        from app import model_runtime
        from app.events import Emitter

        output = io.StringIO()
        task = {'kind': 'structure', 'mix_path': str(self.mix),
                'output_dir': str(self.root / 'structure')}
        error = worker.subprocess.CalledProcessError(9, ['demucs', '--token=worker-secret'],
                                                      output=b'full child output',
                                                      stderr=b'stderr configured-secret END')
        with redirect_stdout(output), patch.object(worker, 'structure', side_effect=error):
            result = worker.run(task)
        frame = output.getvalue().strip()
        diagnostic = json.loads(frame.split(' ', 1)[1])
        self.assertEqual(diagnostic['type'], 'diagnostic')
        self.assertIn('returncode: 9', diagnostic['detail'])
        self.assertIn('Traceback', diagnostic['detail'])
        self.assertNotIn('worker-secret', frame)
        self.assertNotIn('Traceback', json.dumps(result))

        gui = io.StringIO()
        ctx = SimpleNamespace(dir=lambda stage: self.root, force=False, cancel_file=None,
                              cfg={}, pipeline_cfg={})

        def fake_stream(cmd, emitter, stage_id, **kwargs):
            self.assertTrue(kwargs['on_line'](frame))
            (self.root / 'worker_result.json').write_text(json.dumps(result), encoding='utf-8')
            return 0

        with redirect_stdout(gui):
            ctx.emitter = Emitter(self.root / 'run.log', secrets=('configured-secret',))
            with patch.object(model_runtime.audio, 'run_streamed', side_effect=fake_stream):
                returned = model_runtime.run_worker(ctx, 'structure', task)
        log = (self.root / 'run.log').read_text(encoding='utf-8')
        self.assertEqual(returned, result)
        self.assertIn('full child output', log)
        self.assertIn('stderr [REDACTED] END', log)
        self.assertIn('[structure]', log)
        self.assertNotIn('configured-secret', log + gui.getvalue())
        self.assertNotIn('Traceback', gui.getvalue())
        self.assertNotIn('diagnostic', gui.getvalue())

    def test_real_worker_subprocess_routes_diagnostic_without_loading_models(self):
        from app import model_runtime
        from app.events import Emitter

        gui = io.StringIO()
        ctx = SimpleNamespace(dir=lambda stage: self.root, force=False, cancel_file=None,
                              cfg={}, pipeline_cfg={})
        with redirect_stdout(gui):
            ctx.emitter = Emitter(self.root / 'run.log')
            result = model_runtime.run_worker(ctx, 'structure', {'kind': 'unknown'})
        log = (self.root / 'run.log').read_text(encoding='utf-8')
        self.assertEqual(result['status'], 'blocked')
        self.assertIn('ValueError: unknown task kind', log)
        self.assertIn('Traceback (most recent call last)', log)
        self.assertIn('模型工作进程分析失败', log)
        self.assertNotIn('MUSIC_ANALYZER_EVENT', gui.getvalue())
        self.assertNotIn('Traceback', gui.getvalue())
        self.assertNotIn('Traceback', (self.root / 'worker_result.json').read_text(encoding='utf-8'))

    def test_cancelled_worker_does_not_emit_failure_diagnostic(self):
        output = io.StringIO()
        with redirect_stdout(output), patch.object(worker, 'check_cancelled',
                                                    side_effect=worker.CancelledError('cancel')):
            result = worker.run({'kind': 'structure'})
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual(output.getvalue(), '')

    def test_task_read_and_result_write_errors_emit_diagnostics(self):
        with self.subTest('task read'), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(worker.main([str(self.root / 'missing-task.json')]), 1)
            self.assertIn('FileNotFoundError', output.getvalue())
        task_path = self.root / 'task.json'
        task_path.write_text(json.dumps({'kind': 'structure',
                                        'result_path': str(self.root / 'result.json')}), encoding='utf-8')
        with self.subTest('result publish'), redirect_stdout(io.StringIO()) as output, \
             patch.object(worker, 'run', return_value={'status': 'done'}), \
             patch.object(worker, 'atomic_write_json', side_effect=PermissionError('write denied')):
            self.assertEqual(worker.main([str(task_path)]), 1)
            self.assertIn('PermissionError', output.getvalue())
        self.assertFalse((self.root / 'result.json').exists())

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
