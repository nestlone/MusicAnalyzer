from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app import runner


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.input = self.root / "song.wav"
        self.input.write_bytes(b"audio")
        self.emitter = Mock()

    def run_with_stages(self, stages, *, allow_no_separation=False):
        cfg = {"pipeline": {"output_dir": str(self.root / "outputs"),
                             "allow_no_separation": allow_no_separation}}
        args = SimpleNamespace(config=None, outdir=None, input=str(self.input),
                               cancel_file=None, skip="", force=False)
        with patch.object(runner, "load_config", return_value=cfg), \
             patch.object(runner, "file_digest", return_value="input-digest"), \
             patch.object(runner, "stage_signature", side_effect=lambda ctx, stage: f"sig-{stage}"), \
             patch.object(runner, "ResultIndex"), \
             patch.object(runner, "Emitter", return_value=self.emitter), \
             patch.object(runner, "new_log_path", return_value=self.root / "diagnostics" / ("run-20261203-000000-" + "0" * 32 + ".log")), \
             patch.object(runner, "cleanup_logs", return_value=[]), \
             patch.object(runner, "STAGES", stages):
            status = runner.run(args)
        return status, Path(cfg["pipeline"]["output_dir"])

    def test_default_pipeline_excludes_sam_and_ignores_legacy_settings(self):
        from app.config import load_config
        from app.cache import DEPENDENCIES, PIPELINE_KEYS

        self.assertNotIn("instruments", [stage_id for stage_id, _, _ in runner.STAGES])
        self.assertNotIn("instruments", DEPENDENCIES)
        self.assertNotIn("instruments", DEPENDENCIES["rhythm"])
        self.assertNotIn("instruments", DEPENDENCIES["emotion"])
        self.assertNotIn("instruments", DEPENDENCIES["story"])
        self.assertNotIn("instruments", PIPELINE_KEYS)
        config_path = self.root / "legacy-config.json"
        config_path.write_text(json.dumps({"pipeline": {
            "enable_instruments": True, "sam_model": "old", "sam_revision": "old",
            "sam_chunk_seconds": 30, "sam_overlap_seconds": 2,
        }}), encoding="utf-8")
        cfg = load_config(config_path)
        self.assertNotIn("enable_instruments", cfg["pipeline"])
        self.assertNotIn("sam_model", cfg["pipeline"])
        self.assertNotIn("sam_revision", cfg["pipeline"])
        self.assertNotIn("sam_chunk_seconds", cfg["pipeline"])
        self.assertNotIn("sam_overlap_seconds", cfg["pipeline"])

    def test_new_results_omit_instruments(self):
        prepare = lambda ctx: {"mix_path": str(self.input), "duration": 3.0}
        _, output = self.run_with_stages([("prepare", "预处理", prepare)])
        result_path = next(output.glob("*/result.json"))
        result = json.loads(result_path.read_text(encoding="utf-8"))
        self.assertNotIn("instruments", result)
        self.assertNotIn("instruments", result["stages"])

    def test_separate_fallback_is_persisted_and_reports_partial(self):
        prepare = lambda ctx: {"mix_path": str(self.input), "duration": 3.0}

        def fail_separation(ctx):
            raise RuntimeError("separator unavailable")

        code, output = self.run_with_stages(
            [("prepare", "预处理", prepare), ("separate", "分轨", fail_separation)],
            allow_no_separation=True,
        )
        result_path = next(output.glob("*/result.json"))
        result = json.loads(result_path.read_text(encoding="utf-8"))
        separate_path = result_path.parent / "separate.json"
        separate = json.loads(separate_path.read_text(encoding="utf-8"))

        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(separate["status"], "partial")
        self.assertNotIn("_signature", separate)
        self.assertEqual(separate["stems"], {"mix": str(self.input), "vocals": str(self.input)})
        self.emitter.done.assert_called_once_with("partial")
        self.assertTrue(any(call.args[:2] == ("separate", "partial")
                            for call in self.emitter.stage.call_args_list))

    def test_cancelled_stage_sets_final_event_status(self):
        stages = [("prepare", "预处理", lambda ctx: {"status": "cancelled"})]
        code, output = self.run_with_stages(stages)
        result_path = next(output.glob("*/result.json"))
        result = json.loads(result_path.read_text(encoding="utf-8"))

        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "cancelled")
        self.emitter.done.assert_called_once_with("cancelled")


class RunnerDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.input = self.root / 'song.wav'
        self.input.write_bytes(b'audio')
        self.output = self.root / 'outputs'
        self.cfg = {'pipeline': {'output_dir': str(self.output)},
                    'llm': {'api_key': 'configured-runner-key'}}
        self.args = SimpleNamespace(config=None, outdir=None, input=str(self.input),
                                    cancel_file=None, skip='', force=False)
        self.gui = io.StringIO()

    def run_logged(self, stages, index_error=None, publish_error=None):
        with redirect_stdout(self.gui), \
             patch.object(runner, 'load_config', return_value=self.cfg), \
             patch.object(runner, 'file_digest', return_value='digest'), \
             patch.object(runner, 'stage_signature', return_value='signature'), \
             patch.object(runner, 'ResultIndex') as index, \
             patch.object(runner, 'new_log_path', return_value=self.root / 'diagnostics' / ('run-20261203-000000-' + '1' * 32 + '.log')), \
             patch.object(runner, 'cleanup_logs', return_value=[]), \
             patch.object(runner, 'STAGES', stages):
            if index_error:
                index.return_value.upsert.side_effect = index_error
            if publish_error:
                with patch.object(runner, 'atomic_write_json', side_effect=publish_error):
                    return runner.run(self.args)
            return runner.run(self.args)

    def log_text(self):
        return next((self.root / 'diagnostics').glob('run-*.log')).read_text(encoding='utf-8')

    def test_stage_exception_is_complete_locally_but_result_and_gui_are_redacted(self):
        long_stderr = 'configured-runner-key ' + 'details' * 3000 + 'STDERR_END'

        def fail(ctx):
            raise subprocess.CalledProcessError(4, ['demucs', '--api-key=hidden-token'],
                                                output='stdout evidence', stderr=long_stderr)

        self.assertEqual(self.run_logged([('structure', '曲式结构', fail)]), 0)
        log = self.log_text()
        result_path = next(self.output.glob('*/result.json'))
        result = result_path.read_text(encoding='utf-8')
        self.assertFalse((result_path.parent / 'run.log').exists())
        events = [json.loads(line) for line in self.gui.getvalue().splitlines()]
        start = next(event for event in events if event.get('type') == 'start')
        self.assertEqual(Path(start['log_path']).parent, self.root / 'diagnostics')
        self.assertTrue(Path(start['log_path']).is_file())
        self.assertIn('Traceback (most recent call last)', log)
        self.assertIn('returncode: 4', log)
        self.assertIn('stdout evidence', log)
        self.assertIn('details' * 3000 + 'STDERR_END', log)
        self.assertEqual(json.loads(result)['status'], 'partial')
        for value in (log, result, self.gui.getvalue()):
            self.assertNotIn('configured-runner-key', value)
            self.assertNotIn('hidden-token', value)
        self.assertNotIn('Traceback (most recent call last)', result + self.gui.getvalue())
        self.assertNotIn('STDERR_END', result + self.gui.getvalue())

    def test_blocked_return_is_logged_without_fabricated_traceback(self):
        self.run_logged([('structure', '曲式结构', lambda ctx: {
            'status': 'blocked', 'error': 'CalledProcessError: subprocess exited with code 1'})])
        self.assertIn('曲式结构 blocked: CalledProcessError', self.log_text())
        self.assertNotIn('Traceback', self.log_text())

    def test_fatal_prepare_exception_is_logged_once(self):
        failure = RuntimeError('fatal configured-runner-key')

        def fail(ctx):
            raise failure

        with self.assertRaises(RuntimeError) as caught:
            self.run_logged([('prepare', '预处理', fail)])
        self.assertIs(caught.exception, failure)
        self.assertEqual(self.log_text().count('--- 诊断结束 ---'), 1)
        self.assertIn('fatal [REDACTED]', self.log_text())

    def test_result_publish_error_is_logged(self):
        failure = PermissionError('publish denied')
        with self.assertRaises(PermissionError):
            self.run_logged([], publish_error=failure)
        self.assertIn('PermissionError: publish denied', self.log_text())

    def test_index_failure_keeps_result_and_full_local_traceback(self):
        self.assertEqual(self.run_logged([], index_error=RuntimeError('index failed')), 0)
        self.assertIn('RuntimeError: index failed', self.log_text())
        self.assertIn('结果摘要索引更新失败', self.log_text())
        self.assertTrue(next(self.output.glob('*/result.json')).is_file())

    def test_cancellation_is_info_without_failure_diagnostic(self):
        from app.model_runtime import CancelledError

        def cancel(ctx):
            raise CancelledError('分析已取消')

        self.assertEqual(self.run_logged([('prepare', '预处理', cancel)]), 0)
        log = self.log_text()
        self.assertIn('[INFO] 预处理 已取消', log)
        self.assertNotIn('Traceback', log)
        self.assertNotIn('[ERROR]', log)
        result = json.loads(next(self.output.glob('*/result.json')).read_text(encoding='utf-8'))
        self.assertEqual(result['status'], 'cancelled')


if __name__ == "__main__":
    unittest.main()
