from __future__ import annotations

import io
import json
import subprocess
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from app.events import Emitter, cleanup_logs, exception_details, new_log_path, redact_text


class EventDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / 'run.log'
        self.stdout = io.StringIO()
        self.capture = redirect_stdout(self.stdout)
        self.capture.__enter__()
        self.addCleanup(self.capture.__exit__, None, None, None)
        self.emitter = Emitter(self.path, secrets=('configured-key-value',))

    def test_chained_subprocess_error_is_complete_and_local_only(self):
        output = '中文诊断' * 2000 + 'STDOUT_END'
        try:
            try:
                raise subprocess.CalledProcessError(7, ['demucs', '--token', 'sensitive-token'],
                                                     output=output.encode('utf-8'),
                                                     stderr=b'error configured-key-value STDERR_END')
            except subprocess.CalledProcessError as cause:
                raise RuntimeError('outer failure') from cause
        except RuntimeError as exc:
            self.assertTrue(self.emitter.exception(exc, '结构失败', stage='structure'))
        log = self.path.read_text(encoding='utf-8')
        for text in ('Traceback (most recent call last)', 'direct cause', 'outer failure',
                     'returncode: 7', 'cmd:', 'demucs', output, 'STDERR_END', '[structure]'):
            self.assertIn(text, log)
        self.assertNotIn('sensitive-token', log)
        self.assertNotIn('configured-key-value', log)
        self.assertEqual(self.stdout.getvalue(), '')

    def test_timeout_and_uncaptured_outputs_are_explicit(self):
        detail = exception_details(subprocess.TimeoutExpired(['python', 'worker.py'], 20,
                                                            output=b'last output'))
        self.assertIn('timeout: 20', detail)
        self.assertIn('last output', detail)
        self.assertIn('未单独捕获', detail)
        self.assertIn('stderr:', detail)

    def test_redacts_credentials_in_all_supported_forms(self):
        samples = {
            'token=secret-value': 'secret-value',
            '--api-key secret-value': 'secret-value',
            "['--token', 'secret-value']": 'secret-value',
            "{'api_key': 'secret-value'}": 'secret-value',
            'Authorization: Bearer secret-value': 'secret-value',
            'Authorization: Basic secret-value': 'secret-value',
            'https://user:secret-value@host/path': 'secret-value',
            'https://host/file?signature=secret-value&ok=1': 'secret-value',
            'X-Amz-Credential=secret-value&ok=1': 'secret-value',
            'configured-key-value': 'configured-key-value',
        }
        for text, secret in samples.items():
            with self.subTest(text=text):
                safe = self.emitter.redact(text)
                self.assertNotIn(secret, safe)
                self.assertIn('[REDACTED]', safe)
                self.assertEqual(self.emitter.redact(safe), safe)
        self.assertIn('host/path', redact_text('https://host/path'))

    def test_normal_logs_and_nested_gui_events_are_redacted(self):
        self.emitter.log('ERROR', 'failed configured-key-value token=another-secret')
        self.emitter.stage('asr', 'failed', detail='configured-key-value',
                           extra={'nested': ['configured-key-value']})
        log = self.path.read_text(encoding='utf-8')
        gui = self.stdout.getvalue()
        self.assertNotIn('configured-key-value', log + gui)
        self.assertNotIn('another-secret', log + gui)
        self.assertEqual(len([json.loads(line) for line in gui.splitlines()]), 2)

    def test_new_run_preserves_old_log(self):
        self.emitter.log('INFO', 'previous run evidence')
        Emitter(self.path).log('INFO', 'next run evidence')
        text = self.path.read_text(encoding='utf-8')
        self.assertIn('previous run evidence', text)
        self.assertIn('next run evidence', text)
        self.assertEqual(text.count('=== 分析运行 '), 2)

    def test_log_paths_are_unique_and_match_cleanup_pattern(self):
        first = new_log_path(self.root, datetime(2026, 12, 3, 15, 30, 0))
        second = new_log_path(self.root, datetime(2026, 12, 3, 15, 30, 0))
        self.assertNotEqual(first, second)
        self.assertEqual(first.parent, self.root)
        self.assertTrue(first.name.startswith('run-20261203-153000-'))
        self.assertTrue(first.name.endswith('.log'))

    def test_cleanup_removes_expired_logs_and_oldest_to_enforce_size_limit(self):
        now = datetime(2026, 12, 3, 15, 30)
        old = self.root / ('run-20260101-000000-' + '1' * 32 + '.log')
        recent_oldest = self.root / ('run-20261201-000000-' + '2' * 32 + '.log')
        recent_newer = self.root / ('run-20261202-000000-' + '3' * 32 + '.log')
        active = self.root / ('run-20261203-153000-' + '4' * 32 + '.log')
        unrelated = self.root / 'keep.txt'
        for path, content in ((old, b'old'), (recent_oldest, b'12345'),
                              (recent_newer, b'67890'), (active, b'active'),
                              (unrelated, b'keep')):
            path.write_bytes(content)
        cutoff = now.timestamp()
        for path, age in ((old, 31), (recent_oldest, 2), (recent_newer, 1), (active, 0)):
            import os
            timestamp = cutoff - age * 86400
            os.utime(path, (timestamp, timestamp))
        errors = cleanup_logs(self.root, now=now, max_age_days=30, max_bytes=12, active_path=active)
        self.assertEqual(errors, [])
        self.assertFalse(old.exists())
        self.assertFalse(recent_oldest.exists())
        self.assertTrue(recent_newer.exists())
        self.assertTrue(active.exists())
        self.assertTrue(unrelated.exists())

    def test_cleanup_ignores_nested_symlinks_and_non_log_files(self):
        nested = self.root / 'nested'
        nested.mkdir()
        protected = nested / ('run-20260101-000000-' + '5' * 32 + '.log')
        protected.write_text('protected', encoding='utf-8')
        unrelated = self.root / 'run-not-a-valid-name.log'
        unrelated.write_text('protected', encoding='utf-8')
        errors = cleanup_logs(self.root, now=datetime(2026, 12, 3), max_age_days=1,
                              max_bytes=0)
        self.assertEqual(errors, [])
        self.assertTrue(protected.exists())
        self.assertTrue(unrelated.exists())

    def test_cleanup_failure_returns_warning_and_does_not_raise(self):
        with patch('app.events.Path.mkdir', side_effect=PermissionError('denied')):
            errors = cleanup_logs(self.root / 'locked')
        self.assertEqual(len(errors), 1)
        self.assertIn('PermissionError', errors[0])

    def test_concurrent_diagnostics_are_written_as_whole_blocks(self):
        threads = [threading.Thread(target=self.emitter.diagnostic,
                                    args=(f'BEGIN-{i}\n' + 'x' * 5000 + f'\nEND-{i}',))
                   for i in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())
        text = self.path.read_text(encoding='utf-8')
        for i in range(12):
            self.assertIn(f'BEGIN-{i}\n' + 'x' * 5000 + f'\nEND-{i}', text)
        self.assertEqual(text.count('--- 诊断结束 ---'), 12)

    def test_log_write_failure_does_not_replace_original_error(self):
        failure = ValueError('original analysis failure')
        with patch.object(Path, 'open', side_effect=PermissionError('denied')):
            self.assertFalse(self.emitter.exception(failure))
            self.assertFalse(self.emitter.exception(failure))
            self.emitter.log('ERROR', 'analysis failed')
        events = [json.loads(line) for line in self.stdout.getvalue().splitlines()]
        self.assertEqual(sum('详细日志写入失败' in event.get('message', '') for event in events), 1)
        self.assertEqual(str(failure), 'original analysis failure')


if __name__ == '__main__':
    unittest.main()
