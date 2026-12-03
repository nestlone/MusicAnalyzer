from __future__ import annotations

import io
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from app import soniox
from app.events import Emitter


class SonioxDiagnosticTests(unittest.TestCase):
    def response(self, body=b'{}'):
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = body
        return response

    def http_error(self, code, body):
        error = urllib.error.HTTPError('https://api.soniox.com/v1/files', code,
                                       'request failed', {}, io.BytesIO(body))
        error.read = Mock(wraps=error.read)
        return error

    def test_full_http_body_is_local_redacted_and_read_once(self):
        body = ('中文诊断' * 1000 + ' token=hidden-token configured-key BODY_END').encode()
        error = self.http_error(400, body)
        with tempfile.TemporaryDirectory() as directory, redirect_stdout(io.StringIO()) as stdout:
            log_path = Path(directory) / 'run.log'
            emitter = Emitter(log_path, secrets=('configured-key',))
            with patch.object(soniox.urllib.request, 'urlopen', side_effect=error):
                with self.assertRaises(RuntimeError) as caught:
                    soniox._request('configured-key', '/v1/files', emitter=emitter,
                                    stage_id='custom-asr')
            self.assertEqual(str(caught.exception),
                             'Soniox HTTP 400: ' + body[:500].decode('utf-8', 'replace'))
            error.read.assert_called_once_with()
            log = log_path.read_text(encoding='utf-8')
            self.assertIn('中文诊断' * 1000, log)
            self.assertIn('BODY_END', log)
            self.assertIn('[WARN]', log)
            self.assertIn('[custom-asr]', log)
            self.assertNotIn('hidden-token', log)
            self.assertNotIn('configured-key', log)
            self.assertEqual(stdout.getvalue(), '')

    def test_retry_success_keeps_http_and_network_diagnostics(self):
        for failure in (self.http_error(503, b'x' * 3000 + b'BODY_END'),
                        urllib.error.URLError('network unavailable')):
            with self.subTest(failure=type(failure).__name__):
                emitter = Mock()
                with patch.object(soniox.urllib.request, 'urlopen',
                                  side_effect=[failure, self.response(b'{"ok": true}')]) as request, \
                     patch.object(soniox.time, 'sleep') as sleep:
                    result = soniox._request('key', '/v1/files', emitter=emitter,
                                             stage_id='custom-asr')
                self.assertEqual(result, {'ok': True})
                self.assertEqual(request.call_count, 2)
                sleep.assert_called_once_with(2)
                emitter.exception.assert_called_once()
                args, kwargs = emitter.exception.call_args
                self.assertIs(args[0], failure)
                self.assertEqual(kwargs['level'], 'WARN')
                self.assertEqual(kwargs['stage'], 'custom-asr')
                if isinstance(failure, urllib.error.HTTPError):
                    self.assertEqual(kwargs['detail'], 'x' * 3000 + 'BODY_END')
                    failure.read.assert_called_once_with()

    def test_legacy_calls_without_emitter_and_exhausted_retries(self):
        failure = urllib.error.URLError('offline')
        with patch.object(soniox.urllib.request, 'urlopen', side_effect=failure) as request, \
             patch.object(soniox.time, 'sleep') as sleep:
            with self.assertRaises(urllib.error.URLError) as caught:
                soniox._request('key', '/v1/files', retries=2)
        self.assertIs(caught.exception, failure)
        self.assertEqual(request.call_count, 2)
        sleep.assert_called_once_with(2)
        with patch.object(soniox, '_request', side_effect=failure) as request:
            self.assertIsNone(soniox.delete_remote('key', 'file', 'job'))
        self.assertEqual(request.call_count, 2)

    def test_helpers_forward_emitter_and_stage(self):
        emitter = Mock()
        with tempfile.TemporaryDirectory() as directory:
            audio_path = Path(directory) / 'audio.flac'
            audio_path.write_bytes(b'offline-audio')
            with patch.object(soniox, '_request', return_value={'status': 'completed'}) as request:
                soniox.upload(audio_path, 'key', emitter=emitter, stage_id='custom-asr')
                soniox.create_transcription('file', 'key', 'model', ['zh'], 'en',
                                            emitter=emitter, stage_id='custom-asr')
                soniox.wait_transcription('job', 'key', emitter=emitter, stage_id='custom-asr')
                soniox.delete_remote('key', 'file', 'job', emitter=emitter, stage_id='custom-asr')
        self.assertEqual(request.call_count, 5)
        for call in request.call_args_list:
            self.assertIs(call.kwargs['emitter'], emitter)
            self.assertEqual(call.kwargs['stage_id'], 'custom-asr')

    def run_process(self, fail=False):
        emitter = Mock()
        primary = RuntimeError('primary transcription failure')
        cleanup = OSError('remote cleanup failure')
        with tempfile.TemporaryDirectory() as directory:
            upload_path = Path(directory) / 'audio.flac'
            upload_path.write_bytes(b'offline-audio')
            with patch.object(soniox.audio, 'convert_flac', return_value=upload_path), \
                 patch.object(soniox, 'upload', return_value={'id': 'file'}) as upload, \
                 patch.object(soniox, 'create_transcription', return_value={'id': 'job'}) as create, \
                 patch.object(soniox, 'wait_transcription',
                              side_effect=primary if fail else None, return_value={}) as wait, \
                 patch.object(soniox, '_request', side_effect=([cleanup, cleanup] if fail else
                              [{'tokens': []}, cleanup, cleanup])) as request:
                if fail:
                    with self.assertRaises(RuntimeError) as caught:
                        soniox.process_audio('input.wav', 'key', 'model', None, None,
                                             directory, emitter, stage_id='custom-asr')
                    self.assertIs(caught.exception, primary)
                else:
                    result = soniox.process_audio('input.wav', 'key', 'model', None, None,
                                                  directory, emitter, stage_id='custom-asr')
                    self.assertEqual(result['line_count'], 0)
                    self.assertEqual(result['transcription_id'], 'job')
                for helper in (upload, create, wait):
                    self.assertIs(helper.call_args.kwargs['emitter'], emitter)
                    self.assertEqual(helper.call_args.kwargs['stage_id'], 'custom-asr')
                for call in request.call_args_list:
                    self.assertIs(call.kwargs['emitter'], emitter)
                    self.assertEqual(call.kwargs['stage_id'], 'custom-asr')
                self.assertEqual(request.call_count, 2 if fail else 3)
                self.assertFalse(upload_path.exists())
        self.assertEqual(emitter.exception.call_count, 2)
        for call in emitter.exception.call_args_list:
            self.assertIs(call.args[0], cleanup)
            self.assertEqual(call.kwargs['level'], 'WARN')
            self.assertEqual(call.kwargs['stage'], 'custom-asr')

    def test_process_cleanup_failure_does_not_override_success(self):
        self.run_process()

    def test_process_cleanup_failure_does_not_override_primary_error(self):
        self.run_process(fail=True)


if __name__ == '__main__':
    unittest.main()
