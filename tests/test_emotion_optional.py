import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app import cache
from app.stages import emotion


class EmotionDiagnosticTests(unittest.TestCase):
    def test_model_failure_is_diagnosed_without_downloads(self):
        emitter = Mock()
        error = RuntimeError('emotion inference failed')
        torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False))
        with patch.dict(sys.modules, {'torch': torch}), \
             patch.object(emotion, '_ensure_transformers'), \
             patch.object(emotion.importlib, 'import_module', return_value=Mock()), \
             patch.object(emotion, '_load_audio_emotion_model', side_effect=error):
            result = emotion._audio_emotion('unused.wav', True, 'cpu', emitter)
        self.assertFalse(result['enabled'])
        self.assertEqual(result['reason'], str(error))
        emitter.exception.assert_called_once_with(error, '音频情感模型运行失败', stage='emotion', level='WARN')

    def test_disabled_model_has_no_diagnostic(self):
        emitter = Mock()
        self.assertFalse(emotion._audio_emotion('unused.wav', False, emitter=emitter)['enabled'])
        emitter.exception.assert_not_called()

    def test_lyrics_failure_preserves_short_warning_and_diagnostic(self):
        error = ValueError('invalid response')
        ctx = SimpleNamespace(cfg={'llm': {'api_key': 'offline'}},
                              data={'asr': {'lines': [{'text': 'test'}]}}, emitter=Mock())
        with patch.object(emotion.llm, 'chat', side_effect=error):
            result = emotion._lyrics_emotion(ctx, '', 'song', 10)
        self.assertFalse(result['enabled'])
        ctx.emitter.exception.assert_called_once_with(error, '歌词情绪分析失败', stage='emotion', level='WARN')
        ctx.emitter.log.assert_called_once()



def test_transformers_installs_on_demand_without_reinstalling_torch(monkeypatch):
    monkeypatch.setenv("PIP_INDEX_URL", "https://pypi.org/simple")
    with patch.object(emotion.importlib.util, "find_spec", side_effect=[None, object()]), \
         patch.object(emotion.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
        emotion._ensure_transformers(Mock(), {})

    command = run.call_args.args[0]
    assert command[0] == emotion.sys.executable
    assert command[-1] == "transformers>=4.40,<5"
    assert "torch" not in command
    assert run.call_args.kwargs["timeout"] == 600


def test_transformers_install_failure_is_reported(monkeypatch):
    monkeypatch.setenv("PIP_INDEX_URL", "https://pypi.org/simple")
    with patch.object(emotion.importlib.util, "find_spec", return_value=None), \
         patch.object(emotion.subprocess, "run", return_value=SimpleNamespace(returncode=1)):
        try:
            emotion._ensure_transformers(Mock(), {})
        except RuntimeError as exc:
            assert "退出码 1" in str(exc)
        else:
            raise AssertionError("expected the failed install to be reported")


def test_disabled_audio_emotion_does_not_attempt_optional_install():
    with patch.object(emotion, "_ensure_transformers") as ensure:
        result = emotion._audio_emotion("unused.wav", False)
    assert result == {"enabled": False, "reason": "未启用音频情感模型"}
    ensure.assert_not_called()


def test_requested_audio_emotion_failure_marks_stage_partial(monkeypatch):
    emitter = Mock()
    ctx = SimpleNamespace(
        emitter=emitter,
        input_path=SimpleNamespace(stem="song"),
        pipeline_cfg={"enable_audio_emotion": True, "device": "auto"},
        cfg={"downloads": {}},
        data={
            "prepare": {"duration": 30, "mix_path": "mix.wav"},
            "rhythm": {},
            "harmony": {},
            "melody": {},
            "structure": {},
            "separate": {},
        },
        save_json=Mock(),
    )
    monkeypatch.setattr(emotion, "_heuristic", lambda *args: {"valence": 0.5, "arousal": 0.5})
    monkeypatch.setattr(emotion, "_lyrics_emotion", lambda *args: {"enabled": False})
    monkeypatch.setattr(
        emotion,
        "_audio_emotion",
        lambda *args, **kwargs: {"enabled": False, "reason": "model unavailable"},
    )

    result = emotion.run(ctx)

    assert result["status"] == "partial"
    assert result["sources"]["audio"]["reason"] == "model unavailable"
    assert emitter.stage.call_args.args[:2] == (emotion.STAGE_ID, "partial")
    ctx.save_json.assert_called_once_with(emotion.STAGE_ID, result)


def test_failed_requested_emotion_result_is_not_cached():
    payload = {
        "status": "done",
        "audio_emotion_requested": True,
        "sources": {"audio": {"enabled": False, "reason": "transformers unavailable"}},
        "_signature": "signature",
    }
    assert not cache.cache_ok("emotion", payload, "signature")
