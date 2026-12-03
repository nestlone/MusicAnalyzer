from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app import audio
from app.events import Emitter, exception_details
from app.model_runtime import CancelledError


class AudioSubprocessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.log = self.root / 'run.log'
        self.emitter = Emitter(self.log)
        self.emitter.emit = Mock()
        self.processes = []
        self.real_popen = subprocess.Popen

    def spawn(self, *args, **kwargs):
        proc = self.real_popen(*args, **kwargs)
        self.processes.append(proc)
        self.addCleanup(self.reap, proc)
        return proc

    @staticmethod
    def reap(proc):
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    def command(self, script):
        return [sys.executable, '-B', '-X', 'utf8', '-u', '-c', script]

    def run_child(self, script, **kwargs):
        with patch.object(audio.subprocess, 'Popen', side_effect=self.spawn):
            return audio.run_streamed(self.command(script), self.emitter, 'audio', **kwargs)

    def test_captured_failures_keep_command_and_full_text_or_bytes(self):
        for name in ('probe_duration', 'convert', 'convert_flac'):
            for as_bytes in (False, True):
                with self.subTest(function=name, bytes=as_bytes):
                    stdout = '输出起点' + '长中文输出' * 3000 + '输出终点'
                    stderr = '错误起点' + '完整诊断' * 3000 + '错误终点'
                    if as_bytes:
                        stdout, stderr = stdout.encode(), stderr.encode() + b'\xff'
                    commands = []

                    def completed(cmd, **kwargs):
                        commands.append(cmd)
                        return subprocess.CompletedProcess(cmd, 7, stdout, stderr)

                    with patch.object(audio, 'ffmpeg', return_value='actual-ffmpeg'), \
                         patch.object(audio, 'ffprobe', return_value='actual-ffprobe'), \
                         patch.object(audio.subprocess, 'run', side_effect=completed):
                        args = ['input.wav'] if name == 'probe_duration' else ['input.wav', self.root / 'out.wav']
                        with self.assertRaises(subprocess.CalledProcessError) as raised:
                            getattr(audio, name)(*args)
                    exc = raised.exception
                    self.assertEqual(exc.returncode, 7)
                    self.assertIs(exc.cmd, commands[0])
                    self.assertIs(exc.stdout, stdout)
                    self.assertIs(exc.stderr, stderr)
                    details = exception_details(exc)
                    for value in (stdout, stderr):
                        text = value.decode('utf-8', 'replace') if isinstance(value, bytes) else value
                        self.assertIn(text, details)
                    self.emitter.exception(exc, stage='audio')
                    self.assertIn(details, self.log.read_text(encoding='utf-8'))
        self.emitter.emit.assert_not_called()

    def test_real_nonzero_exit_logs_both_streams_and_final_unterminated_line(self):
        code = self.run_child(
            "import sys; print('输出起点'); print('错误起点', file=sys.stderr); "
            "[print('行-%d'%i) for i in range(500)]; "
            "sys.stderr.write('末尾中文无换行'); sys.stderr.flush(); sys.exit(9)"
        )
        self.assertEqual(code, 9)
        text = self.log.read_text(encoding='utf-8')
        for line in ('输出起点', '错误起点', '行-0', '行-250', '行-499', '末尾中文无换行'):
            self.assertIn(line, text)
        self.assertEqual(self.processes[0].poll(), 9)
        self.assertTrue(self.emitter.emit.called)

    def test_timeout_keeps_command_and_reaps_process(self):
        script = ("import sys, time; print('超时前输出', flush=True); "
                  "sys.stderr.write('超时末尾无换行'); sys.stderr.flush(); time.sleep(30)")
        with self.assertRaises(subprocess.TimeoutExpired) as raised:
            self.run_child(script, timeout=0.5)
        self.assertEqual(raised.exception.cmd, self.command(script))
        self.assertEqual(raised.exception.timeout, 0.5)
        self.assertIsNotNone(self.processes[0].poll())
        self.assertIn('超时前输出', self.log.read_text(encoding='utf-8'))
        self.assertIn('超时末尾无换行', self.log.read_text(encoding='utf-8'))

    def test_cancel_reaps_process_and_keeps_output(self):
        cancel = self.root / 'cancel'

        def on_line(line):
            if line == 'ready':
                cancel.touch()
            return False

        with self.assertRaises(CancelledError):
            self.run_child("import time; print('ready', flush=True); time.sleep(30)",
                           cancel_file=cancel, on_line=on_line)
        self.assertIsNotNone(self.processes[0].poll())
        self.assertIn('ready', self.log.read_text(encoding='utf-8'))

    def test_abnormal_exit_drains_tail_through_same_line_handler(self):
        original = ValueError('original callback failure')
        seen = []

        def on_line(line):
            seen.append(line)
            if line == 'first':
                self.processes[0].wait(timeout=5)
                raise original
            return line.startswith('DIAGNOSTIC:')

        with self.assertRaises(ValueError) as raised:
            self.run_child("print('first'); print('DIAGNOSTIC:末尾帧'); print('普通末尾')",
                           on_line=on_line)
        self.assertIs(raised.exception, original)
        self.assertIn('DIAGNOSTIC:末尾帧', seen)
        text = self.log.read_text(encoding='utf-8')
        self.assertIn('普通末尾', text)
        self.assertNotIn('[INFO] DIAGNOSTIC:末尾帧', text)

    def test_cleanup_failures_do_not_replace_timeout_or_cancel(self):
        for cancel_requested in (False, True):
            with self.subTest(cancel=cancel_requested):
                cancel = self.root / 'cleanup-cancel'
                cancel.unlink(missing_ok=True)
                real_spawn = self.spawn
                failures = {}

                def faulty_spawn(*args, **kwargs):
                    proc = real_spawn(*args, **kwargs)
                    for method in ('kill', 'wait'):
                        real_method = getattr(proc, method)
                        failures[method] = 0

                        def flaky(*a, _method=method, _real=real_method, **kw):
                            failures[_method] += 1
                            if failures[_method] == 1:
                                raise OSError('injected ' + _method + ' failure')
                            return _real(*a, **kw)

                        setattr(proc, method, flaky)
                    return proc

                def on_line(line):
                    if cancel_requested and line == 'ready':
                        cancel.touch()
                    return False

                tree_target = 'subprocess.run' if audio.os.name == 'nt' else 'os.killpg'
                expected = CancelledError if cancel_requested else subprocess.TimeoutExpired
                with patch.object(audio.subprocess, 'Popen', side_effect=faulty_spawn), \
                     patch('app.audio.' + tree_target, side_effect=OSError('injected tree failure')):
                    with self.assertRaises(expected):
                        audio.run_streamed(
                            self.command("import time; print('ready', flush=True); time.sleep(30)"),
                            self.emitter, 'audio', timeout=0.5, cancel_file=cancel, on_line=on_line,
                        )
                self.assertIsNotNone(self.processes[-1].poll())
                self.assertGreaterEqual(failures['kill'], 2)
                text = self.log.read_text(encoding='utf-8')
                for message in ('injected tree failure', 'injected kill failure', 'injected wait failure'):
                    self.assertIn(message, text)

    def test_cleanup_diagnostic_failure_does_not_replace_original(self):
        original = LookupError('original failure')

        def fail_line(line):
            raise original

        tree_target = 'subprocess.run' if audio.os.name == 'nt' else 'os.killpg'
        with patch.object(self.emitter, 'exception', side_effect=OSError('diagnostic unavailable')), \
             patch('app.audio.' + tree_target, side_effect=OSError('cleanup unavailable')):
            with self.assertRaises(LookupError) as raised:
                self.run_child("import time; print('ready', flush=True); time.sleep(30)", on_line=fail_line)
        self.assertIs(raised.exception, original)
        self.assertIsNotNone(self.processes[-1].poll())
        self.assertIn('cleanup unavailable', self.log.read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
