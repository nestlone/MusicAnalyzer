import json
from argparse import Namespace
from pathlib import Path

import pytest

from app.stages import base
from app.stages.base import Context, atomic_write_json


def test_atomic_write_path_destination_and_nested_nonfinite_payload(tmp_path):
    path = tmp_path / "result.json"
    payload = {"中文": "歌词", "finite": 1.25,
               "nested": [float("nan"), {"positive": float("inf")},
                          (float("-inf"), 2)], "boolean": True, "null": None}
    atomic_write_json(path, payload)
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "中文": "歌词", "finite": 1.25, "nested": [None, {"positive": None}, [None, 2]],
        "boolean": True, "null": None,
    }
    assert "歌词" in path.read_text(encoding="utf-8")
    assert not list(tmp_path.glob("*.tmp"))
    assert payload["nested"][1]["positive"] == float("inf")


@pytest.mark.parametrize("failure", ["serialize", "fsync", "replace"])
@pytest.mark.parametrize("existing", [False, True])
def test_failure_preserves_destination_and_cleans_temporary(tmp_path, monkeypatch, failure, existing):
    path = tmp_path / "result.json"
    original = b'{"previous":"keep exactly"}\r\n'
    if existing:
        path.write_bytes(original)
    payload = {"new": "value"}
    def fail(*args, **kwargs):
        raise OSError(f"injected {failure} failure")
    if failure == "serialize":
        payload["unsupported"] = object()
        expected = TypeError
    else:
        monkeypatch.setattr(base.os, failure, fail)
        expected = OSError
    with pytest.raises(expected):
        atomic_write_json(path, payload)
    if existing:
        assert path.read_bytes() == original
    else:
        assert not path.exists()
    assert set(tmp_path.iterdir()) == ({path} if existing else set())


def test_success_replaces_existing_content(tmp_path):
    path = tmp_path / "result.json"
    path.write_text("previous", encoding="utf-8")
    atomic_write_json(path, {"next": 2})
    assert json.loads(path.read_text(encoding="utf-8")) == {"next": 2}
    assert set(tmp_path.iterdir()) == {path}


def test_context_save_json_uses_atomic_cleaning(tmp_path):
    ctx = Context(input_path=tmp_path / "input.wav", workdir=tmp_path, cfg={}, emitter=None)
    path = ctx.save_json("stage", {"value": float("nan")})
    assert path == tmp_path / "stage.json"
    assert ctx.load_json("stage") == {"value": None}


def test_runner_index_failure_still_publishes_saved_result(tmp_path, monkeypatch, capsys):
    from app import runner
    source = tmp_path / "input.wav"
    source.write_bytes(b"placeholder; no audio decoding")
    output = tmp_path / "outputs"
    workdir = output / "fake-song"
    monkeypatch.setattr(runner, "load_config", lambda _: {"pipeline": {"output_dir": str(output)}})
    monkeypatch.setattr(runner, "redacted_config", lambda _: {})
    monkeypatch.setattr(runner.audio, "workdir_for", lambda *_: workdir)
    monkeypatch.setattr(runner, "STAGES", [
        ("prepare", "fake prepare", lambda ctx: {"duration": 3.5}),
        ("story", "fake story", lambda ctx: {"confidence": "high"}),
    ])
    indexed = []
    class BrokenIndex:
        def __init__(self, root):
            assert root == output
        def upsert(self, path):
            assert json.loads(path.read_text(encoding="utf-8"))["filename"] == source.name
            indexed.append(path)
            raise RuntimeError("injected index failure")
    monkeypatch.setattr(runner, "ResultIndex", BrokenIndex)
    args = Namespace(config=None, input=str(source), outdir=str(output), skip="", force=True)
    assert runner.run(args) == 0
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    result, = [event for event in events if event["type"] == "result"]
    assert indexed == [workdir / "result.json"]
    assert Path(result["path"]) == indexed[0] and indexed[0].is_file()
    assert result["summary"]["duration"] == 3.5
    assert any(event["type"] == "log" and event["level"] == "WARN"
               and "injected index failure" in event["message"] for event in events)
    assert events[-1]["type"] == "done"
