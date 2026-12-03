import contextlib
import io
import json
import tempfile
import unittest
import urllib.error

from app import llm
from app.events import Emitter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.stages import story


class LLMDiagnosticTests(unittest.TestCase):
    def test_http_long_body_is_read_once_and_logged_without_gui_detail(self):
        body = '错' * 1200 + 'HTTP_BODY_TAIL'
        stream = Mock(wraps=io.BytesIO(body.encode('utf-8')))
        error = urllib.error.HTTPError('https://example.invalid', 403, 'denied', {}, stream)
        with tempfile.TemporaryDirectory() as root, contextlib.redirect_stdout(io.StringIO()) as gui:
            log_path = Path(root) / 'run.log'
            emitter = Emitter(log_path)
            with patch.object(llm, '_post', side_effect=error), self.assertRaises(llm.LLMError) as caught:
                llm.chat_with_metadata({'api_key': 'offline'}, '', '', emitter, 'story')
            saved = log_path.read_text(encoding='utf-8')
        self.assertEqual(stream.read.call_count, 1)
        self.assertIn(body, saved)
        self.assertIn('Traceback', saved)
        self.assertNotIn('HTTP_BODY_TAIL', str(caught.exception))
        self.assertEqual(str(caught.exception), 'LLM HTTP 403: ' + body[:800])
        self.assertNotIn('HTTP_BODY_TAIL', gui.getvalue())

    def test_network_retry_success_retains_each_failure(self):
        errors = [TimeoutError('first_timeout'), OSError('second_network_failure')]
        response = {'choices': [{'message': {'content': '{"ok": true}'}, 'finish_reason': 'stop'}]}
        with tempfile.TemporaryDirectory() as root, contextlib.redirect_stdout(io.StringIO()) as gui:
            log_path = Path(root) / 'run.log'
            with patch.object(llm, '_post', side_effect=errors + [response]) as post, patch.object(llm.time, 'sleep') as sleep:
                result = llm.chat_with_metadata({'api_key': 'offline'}, '', '', Emitter(log_path), 'story')
            saved = log_path.read_text(encoding='utf-8')
        self.assertEqual(result[0], '{"ok": true}')
        self.assertEqual(post.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [2, 5])
        self.assertIn('first_timeout', saved)
        self.assertIn('second_network_failure', saved)
        self.assertEqual(saved.count('Traceback'), 2)
        self.assertEqual(gui.getvalue(), '')

    def test_http_retry_success_keeps_full_body_and_existing_backoff(self):
        body = 'x' * 2000 + 'RETRY_BODY_TAIL'
        error = urllib.error.HTTPError('https://example.invalid', 503, 'busy', {}, io.BytesIO(body.encode()))
        response = {'choices': [{'message': {'content': '{}'}}]}
        with tempfile.TemporaryDirectory() as root, contextlib.redirect_stdout(io.StringIO()):
            log_path = Path(root) / 'run.log'
            with patch.object(llm, '_post', side_effect=[error, response]), patch.object(llm.time, 'sleep') as sleep:
                self.assertEqual(llm.chat_with_metadata({'api_key': 'offline'}, '', '', Emitter(log_path), 'story')[0], '{}')
            self.assertIn(body, log_path.read_text(encoding='utf-8'))
            sleep.assert_called_once_with(3)

    def test_story_repair_success_keeps_original_parse_traceback(self):
        with tempfile.TemporaryDirectory() as root, contextlib.redirect_stdout(io.StringIO()) as gui:
            log_path = Path(root) / 'run.log'
            ctx = SimpleNamespace(emitter=Emitter(log_path), dir=lambda name: Path(root))
            with patch.object(story.llm, 'chat_with_metadata', side_effect=[('{invalid', '', 'stop'), ('{"ok": true}', '', 'stop')]):
                result, _ = story._request_story_json(ctx, {}, 'offline')
            saved = log_path.read_text(encoding='utf-8')
        self.assertEqual(result, {'ok': True})
        self.assertIn('JSONDecodeError', saved)
        self.assertIn('Traceback', saved)
        self.assertIn('WARN', gui.getvalue())
        self.assertNotIn('Traceback', gui.getvalue())



def test_story_prompt_and_report_omit_confidence_limitations_and_disclaimer():
    assert '"confidence"' not in story.prompts.STORY_USER
    assert '"limitations"' not in story.prompts.STORY_USER
    assert '"disclaimer"' not in story.prompts.STORY_USER
    report = story._render_report("Song", {
        "one_sentence": "A parting story.",
        "story_summary": "The narrator recalls a farewell.",
        "confidence": "low",
        "limitations": ["No artist context"],
        "disclaimer": "old disclaimer",
    })
    assert "A parting story." in report
    assert "## 置信度" not in report
    assert "## 局限" not in report
    assert "## 声明" not in report
    assert "old disclaimer" not in report


def test_story_run_discards_legacy_fields_from_model_output(tmp_path):
    def stage_dir(name):
        path = tmp_path / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    ctx = SimpleNamespace(
        emitter=Mock(),
        cfg={"llm": {"api_key": "test", "model": "test-model", "thinking": True}},
        input_path=Path("song.wav"),
        data={"prepare": {"duration": 10}, "rhythm": None, "harmony": None,
              "melody": None, "emotion": None, "asr": None},
        dir=stage_dir,
        save_json=Mock(),
    )
    response = json.dumps({
        "one_sentence": "A short story.",
        "confidence": "low",
        "limitations": ["not needed"],
        "disclaimer": "not needed",
    })
    with patch.object(story.llm, "chat_with_metadata", return_value=(response, "", "stop")):
        result = story.run(ctx)

    assert result["one_sentence"] == "A short story."
    assert not {"confidence", "limitations", "disclaimer"} & result.keys()
    ctx.save_json.assert_called_once_with("story", result)
    report = (tmp_path / "story" / "report.md").read_text(encoding="utf-8")
    assert "A short story." in report
    assert "置信度" not in report
    assert "局限" not in report
    assert "声明" not in report
    assert ctx.emitter.stage.call_args.args[2:4] == (1.0, "故事分析完成")
    assert (tmp_path / "story" / "llm_response.txt").read_text(encoding="utf-8") == response


def test_story_repairs_invalid_json_once_and_persists_both_responses(tmp_path):
    ctx = SimpleNamespace(
        emitter=Mock(),
        dir=lambda name: tmp_path / name,
    )
    (tmp_path / "story").mkdir()
    with patch.object(story.llm, "chat_with_metadata", side_effect=[
        ('{"one_sentence": "missing comma" "themes": []}', "", "stop"),
        ('{"one_sentence": "fixed", "themes": []}', "", "stop"),
    ]) as chat:
        parsed, _ = story._request_story_json(ctx, {}, "prompt")

    assert parsed["one_sentence"] == "fixed"
    assert chat.call_count == 2
    saved = (tmp_path / "story" / "llm_response.txt").read_text(encoding="utf-8")
    assert "missing comma" in saved and "--- 格式修复响应 ---" in saved


def test_story_does_not_repair_truncated_output(tmp_path):
    ctx = SimpleNamespace(emitter=Mock(), dir=lambda name: tmp_path / name)
    (tmp_path / "story").mkdir()
    with patch.object(story.llm, "chat_with_metadata", return_value=("{", "", "length")) as chat:
        try:
            story._request_story_json(ctx, {}, "prompt")
        except ValueError as exc:
            assert "被截断" in str(exc)
        else:
            raise AssertionError("expected a truncation error")
    chat.assert_called_once()


def test_json_extraction_accepts_fences_and_trailing_text():
    from app.llm import extract_json

    assert extract_json('```json\n{"ok": true}\n``` trailing') == {"ok": True}


def test_json_extraction_rejects_malformed_json():
    from app.llm import extract_json

    try:
        extract_json('{"one": 1 "two": 2}')
    except json.JSONDecodeError:
        pass
    else:
        raise AssertionError("expected invalid JSON to fail")
