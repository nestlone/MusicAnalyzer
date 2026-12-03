import json
import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from app import result_index
from app.result_index import DB_NAME, IndexUnavailable, ResultIndex


def write_result(root, folder="song", **payload):
    path = root / folder / "result.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_legacy_summary_and_path_contract(tmp_path):
    path = write_result(
        tmp_path, filename="旧歌曲.wav", created_at="2025-01-01", duration="123.5",
        harmony={"key": {"key": "C", "scale": "major"}},
        rhythm={"global": {"tempo_bpm": "120"}}, lyrics={"line_count": 12},
        story={"confidence": "high"}, structure={"segments": [{}]},
        instruments={"targets": {"a": {"status": "done", "path": "a.wav"},
                                  "b": {"status": "failed", "path": "b.wav"}}},
        stages={"emotion": {"status": "partial"}},
    )
    index = ResultIndex(tmp_path)
    assert index.scan() == dict(updated=1, unchanged=0, deleted=0, errors=[], complete=True)
    row, = index.query()
    expected = dict(name="旧歌曲.wav", created="2025-01-01", duration=123.5,
                    key="C major", bpm=120, lyrics=12, story="完成", structure="完成",
                    references_count=1, status="partial", diagnostic="",
                    result=path, workdir=path.parent)
    assert {key: row[key] for key in expected} == expected
    assert isinstance(row["result"], type(tmp_path))
    assert isinstance(row["workdir"], type(tmp_path))


def test_story_summary_does_not_require_confidence(tmp_path):
    path = tmp_path / "result.json"
    summary = result_index.summarize(
        {"filename": "new story", "story": {"status": "done", "story_summary": "A story."}}, path
    )
    assert summary["story"] == "完成"

    failed = result_index.summarize(
        {"filename": "failed story", "story": {"status": "failed", "error": "parse error"}}, path
    )
    assert failed["story"] == "故事失败"

    skipped = result_index.summarize(
        {"filename": "skipped story", "story": {"skipped": True}}, path
    )
    assert skipped["story"] == "无故事"


def test_unchanged_scan_does_not_decode_json(tmp_path, monkeypatch):
    write_result(tmp_path, filename="cached")
    index = ResultIndex(tmp_path)
    index.scan()
    def forbidden(*args, **kwargs):
        pytest.fail("unchanged scan decoded JSON")
    monkeypatch.setattr(result_index.json, "loads", forbidden)
    assert index.scan() == dict(updated=0, unchanged=1, deleted=0, errors=[], complete=True)
    assert index.scan()["unchanged"] == 1


@pytest.mark.parametrize("needle,expected", [
    ("%", "100% Pure"), ("_", "under_score"), ("STRASSE", "Straße"),
    ("中文", "中文歌曲"), ("  strasse  ", "Straße"),
    ("' OR 1=1 --", None),
])
def test_literal_and_unicode_search(tmp_path, needle, expected):
    for number, name in enumerate(["100% Pure", "under_score", "Straße", "中文歌曲", "ordinary"]):
        write_result(tmp_path, str(number), filename=name)
    index = ResultIndex(tmp_path)
    index.scan()
    assert [row["name"] for row in index.query(needle)] == ([] if expected is None else [expected])


def test_modified_deleted_and_bad_json(tmp_path):
    changed = write_result(tmp_path, "changed", filename="old")
    deleted = write_result(tmp_path, "deleted", filename="gone")
    bad = write_result(tmp_path, "bad", filename="valid")
    index = ResultIndex(tmp_path)
    index.scan()
    changed.write_text('{"filename":"new longer name"}', encoding="utf-8")
    deleted.unlink()
    bad.write_text('{broken JSON', encoding="utf-8")
    report = index.scan()
    assert report["complete"] is True
    assert (report["updated"], report["unchanged"], report["deleted"]) == (2, 0, 1)
    assert len(report["errors"]) == 1 and str(bad) in report["errors"][0]
    rows = {row["workdir"].name: row for row in index.query()}
    assert set(rows) == {"changed", "bad"}
    assert rows["changed"]["name"] == "new longer name"
    assert rows["bad"]["status"] == "invalid"
    assert rows["bad"]["diagnostic"] and rows["bad"]["story"] == "读取失败"


@pytest.mark.parametrize("contents", ["[]", "null", '{"lyrics":{"line_count":"NaN"}}'])
def test_non_object_and_nonfinite_input(tmp_path, contents):
    path = write_result(tmp_path)
    path.write_text(contents, encoding="utf-8")
    index = ResultIndex(tmp_path)
    report = index.scan()
    row, = index.query()
    if contents.startswith('{'):
        assert report["errors"] == [] and row["lyrics"] is None
    else:
        assert report["errors"] and row["status"] == "invalid" and row["diagnostic"]


def test_cancelled_scan_never_deletes_unseen_rows(tmp_path):
    path = write_result(tmp_path, filename="retained")
    index = ResultIndex(tmp_path)
    index.scan()
    path.unlink()
    report = index.scan(cancelled=lambda: True)
    assert report["complete"] is False and report["deleted"] == 0
    assert len(index.query()) == 1
    assert index.scan()["deleted"] == 1


def test_failed_traversal_never_deletes_unseen_rows(tmp_path, monkeypatch):
    path = write_result(tmp_path, filename="retained")
    index = ResultIndex(tmp_path)
    index.scan()
    path.unlink()
    def fail(*args, **kwargs):
        raise PermissionError("traversal denied")
    with monkeypatch.context() as patch:
        patch.setattr(result_index.os, "scandir", fail)
        report = index.scan()
    assert report["complete"] is False and report["deleted"] == 0
    assert any("traversal denied" in error for error in report["errors"])
    assert len(index.query()) == 1


def test_moving_root_resolves_stored_relative_paths(tmp_path):
    root = tmp_path / "old"
    path = write_result(root, filename="portable")
    ResultIndex(root).scan()
    moved = tmp_path / "new"
    shutil.move(str(root), moved)
    index = ResultIndex(moved)
    row, = index.query()
    assert row["result"] == moved / path.relative_to(root)
    assert row["workdir"] == moved / "song"
    assert row["result"].is_file()
    with sqlite3.connect(moved / DB_NAME) as connection:
        assert connection.execute("SELECT result_key FROM results").fetchone() == ("song/result.json",)


def test_unknown_version_requires_explicit_rebuild(tmp_path):
    write_result(tmp_path, filename="recoverable")
    index = ResultIndex(tmp_path)
    index.scan()
    with sqlite3.connect(tmp_path / DB_NAME) as connection:
        connection.execute("PRAGMA user_version=999")
    for operation in (index.query, index.scan):
        with pytest.raises(IndexUnavailable, match="999"):
            operation()
    with sqlite3.connect(tmp_path / DB_NAME) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 999
    assert index.rebuild()["updated"] == 1
    assert index.query()[0]["name"] == "recoverable"


def test_corrupt_database_requires_rebuild_and_preserves_backup(tmp_path):
    path = write_result(tmp_path, filename="recoverable")
    corrupt = b"not a sqlite database\x00original evidence"
    (tmp_path / DB_NAME).write_bytes(corrupt)
    index = ResultIndex(tmp_path)
    for operation in (index.query, index.scan, lambda: index.upsert(path)):
        with pytest.raises(IndexUnavailable):
            operation()
    assert (tmp_path / DB_NAME).read_bytes() == corrupt
    assert not list(tmp_path.glob(DB_NAME + ".corrupt-*"))
    assert index.rebuild()["updated"] == 1
    backups = list(tmp_path.glob(DB_NAME + ".corrupt-*"))
    assert len(backups) == 1 and backups[0].read_bytes() == corrupt
    assert index.query()[0]["name"] == "recoverable"


def test_concurrent_separate_instances_query_scan_upsert(tmp_path):
    paths = [write_result(tmp_path, str(i), filename=f"song-{i}") for i in range(8)]
    ResultIndex(tmp_path).scan()
    barrier = Barrier(3)
    def exercise(operation):
        index = ResultIndex(tmp_path)
        barrier.wait(timeout=10)
        for _ in range(8):
            if operation == "query":
                assert len(index.query()) == len(paths)
            elif operation == "scan":
                report = index.scan()
                assert report["complete"] and not report["errors"]
            else:
                for path in paths:
                    index.upsert(path)
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(exercise, operation) for operation in ("query", "scan", "upsert")]
        for future in futures:
            future.result(timeout=40)
    assert len(ResultIndex(tmp_path).query()) == len(paths)


def test_sqlite_summaries_do_not_store_payload_secrets(tmp_path):
    secrets = ["api-key-secret-123", "verbatim-private-lyrics", "private-story-text"]
    write_result(tmp_path, filename="safe title", config={"api_key": secrets[0]},
                 lyrics={"line_count": 1, "text": secrets[1]},
                 story={"confidence": "high", "text": secrets[2]})
    index = ResultIndex(tmp_path)
    index.scan()
    with sqlite3.connect(tmp_path / DB_NAME) as connection:
        dump = "\n".join(connection.iterdump())
    raw = (tmp_path / DB_NAME).read_bytes()
    for secret in secrets:
        assert secret not in dump and secret.encode() not in raw
        assert secret not in repr(index.query())


def test_upsert_invalid_json_records_diagnostic_and_raises(tmp_path):
    path = write_result(tmp_path)
    path.write_text("{invalid", encoding="utf-8")
    index = ResultIndex(tmp_path)
    with pytest.raises(IndexUnavailable):
        index.upsert(path)
    assert index.query()[0]["status"] == "invalid"
    assert index.query()[0]["diagnostic"]


def test_cancelled_rebuild_returns_incomplete_report(tmp_path):
    write_result(tmp_path, filename="song")
    index = ResultIndex(tmp_path)
    index.scan()
    report = index.rebuild(cancelled=lambda: True)
    assert report["complete"] is False and report["deleted"] == 0
