from __future__ import annotations

import json
import math
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

DB_NAME = ".result_index.sqlite3"
SCHEMA_VERSION = 1
COLUMNS = (
    "result_key", "mtime_ns", "size", "name", "created", "duration", "key",
    "bpm", "lyrics", "story", "structure", "references_count", "status", "diagnostic",
)
SCHEMA = """
CREATE TABLE results (
    result_key TEXT PRIMARY KEY,
    mtime_ns INTEGER NOT NULL,
    size INTEGER NOT NULL,
    name TEXT NOT NULL,
    created TEXT NOT NULL,
    duration REAL,
    key TEXT NOT NULL,
    bpm REAL,
    lyrics INTEGER,
    story TEXT NOT NULL,
    structure TEXT NOT NULL,
    references_count INTEGER NOT NULL,
    status TEXT NOT NULL,
    diagnostic TEXT NOT NULL
)
"""


class IndexUnavailable(RuntimeError):
    pass


def _mapping(value) -> dict:
    return value if isinstance(value, dict) else {}


def _number(value) -> float | None:
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def summarize(data: dict, path: Path) -> dict:
    story = _mapping(data.get("story"))
    harmony = _mapping(data.get("harmony"))
    rhythm = _mapping(data.get("rhythm"))
    lyrics = _mapping(data.get("lyrics"))
    structure = _mapping(data.get("structure"))
    instruments = _mapping(data.get("instruments"))
    key = _mapping(harmony.get("key"))
    if story.get("error"):
        story_status = "故事失败"
    elif story.get("skipped"):
        story_status = "无故事"
    elif story.get("status") == "done" or story.get("confidence") or any(
        story.get(field) for field in ("one_sentence", "story_summary", "themes", "narrative_arc")
    ):
        story_status = "完成"
    else:
        story_status = "部分完成"
    if structure.get("error") or structure.get("status") in {"error", "blocked", "failed"}:
        structure_status = "失败"
    elif structure.get("skipped"):
        structure_status = "已关闭"
    elif structure.get("segments"):
        structure_status = "完成"
    else:
        structure_status = "未分析"
    targets = instruments.get("targets") or []
    if isinstance(targets, dict):
        targets = list(targets.values())
    references = sum(
        1 for target in targets if isinstance(target, dict)
        and target.get("status") in {"done", "success"} and target.get("path")
    ) if isinstance(targets, list) else 0
    stages = _mapping(data.get("stages"))
    partial = any(
        isinstance(stage, dict) and (
            stage.get("error") or stage.get("status") in {"error", "blocked", "failed", "partial"}
        ) for stage in stages.values()
    )
    line_count = _number(lyrics.get("line_count"))
    return {
        "name": str(data.get("filename") or data.get("input") or path.parent.name),
        "created": str(data.get("created_at") or ""),
        "duration": _number(data.get("duration")),
        "key": f"{key.get('key') or '—'} {key.get('scale') or ''}".strip(),
        "bpm": _number(_mapping(rhythm.get("global")).get("tempo_bpm")),
        "lyrics": int(line_count) if line_count is not None else None,
        "story": story_status,
        "structure": structure_status,
        "references_count": references,
        "status": str(data.get("status") or ("partial" if partial else "done")),
        "diagnostic": "",
    }


class ResultIndex:
    def __init__(self, output_root: str | Path) -> None:
        self.root = Path(output_root).expanduser().resolve()
        self.path = self.root / DB_NAME

    @contextmanager
    def _connect(self):
        if not self.root.is_dir():
            raise IndexUnavailable(f"输出目录不存在：{self.root}")
        connection = None
        try:
            connection = sqlite3.connect(self.path, timeout=5)
            connection.row_factory = sqlite3.Row
            connection.create_function("casefold", 1, lambda text: str(text).casefold(), deterministic=True)
            connection.execute("PRAGMA busy_timeout=5000")
            with connection:
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version == 0:
                    connection.execute("BEGIN IMMEDIATE")
                    version = connection.execute("PRAGMA user_version").fetchone()[0]
                    if version == 0:
                        connection.execute(SCHEMA)
                        connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                if version not in {0, SCHEMA_VERSION}:
                    raise IndexUnavailable(f"索引版本 {version} 不兼容，请使用“重建索引”。")
            yield connection
        except sqlite3.DatabaseError as exc:
            raise IndexUnavailable(f"结果索引不可用：{exc}；可使用“重建索引”。") from exc
        finally:
            if connection is not None:
                connection.close()

    def _key(self, path: Path) -> str:
        relative = path.resolve().relative_to(self.root)
        if len(relative.parts) != 2 or relative.name != "result.json":
            raise ValueError("只索引输出目录下一层的 result.json")
        return os.path.normcase(relative.as_posix()).replace("\\", "/")

    def _upsert(self, connection, path: Path, key: str) -> tuple[bool, str]:
        try:
            before = path.stat()
        except OSError as exc:
            return False, str(exc)
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict):
                raise ValueError("result.json 顶层必须是对象")
            summary = summarize(data, path)
        except (OSError, ValueError, TypeError, OverflowError) as exc:
            if not path.is_file():
                return False, str(exc)
            summary = summarize({}, path)
            summary.update(status="invalid", diagnostic=str(exc), story="读取失败")
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                after = path.stat()
            except OSError as exc:
                return False, str(exc)
            if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
                return False, "结果在读取期间发生变化，留待下次刷新"
            record = dict(result_key=key, mtime_ns=after.st_mtime_ns, size=after.st_size, **summary)
            names = ",".join(COLUMNS)
            assignments = ",".join(f"{name}=excluded.{name}" for name in COLUMNS[1:])
            placeholders = ",".join("?" for _ in COLUMNS)
            connection.execute(
                f"INSERT INTO results ({names}) VALUES ({placeholders}) "
                f"ON CONFLICT(result_key) DO UPDATE SET {assignments}",
                [record[name] for name in COLUMNS],
            )
        return True, summary["diagnostic"]

    def upsert(self, result_path: str | Path) -> None:
        path = Path(result_path)
        key = self._key(path)
        with self._connect() as connection:
            saved, diagnostic = self._upsert(connection, path, key)
        if not saved or diagnostic:
            raise IndexUnavailable(diagnostic or "索引更新未完成")

    def scan(self, cancelled: Callable[[], bool] | None = None) -> dict:
        report = {"updated": 0, "unchanged": 0, "deleted": 0, "errors": [], "complete": True}
        if not self.root.is_dir():
            report.update(complete=False, errors=[f"输出目录不存在：{self.root}"])
            return report
        with self._connect() as connection:
            previous = {
                row["result_key"]: (row["mtime_ns"], row["size"])
                for row in connection.execute("SELECT result_key,mtime_ns,size FROM results")
            }
            seen = set()
            try:
                with os.scandir(self.root) as directories:
                    for entry in directories:
                        if cancelled and cancelled():
                            report["complete"] = False
                            break
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        path = Path(entry.path) / "result.json"
                        if path.is_symlink():
                            report["complete"] = False
                            report["errors"].append(f"不索引符号链接：{path}")
                            continue
                        key = self._key(path)
                        try:
                            stat = path.stat()
                        except FileNotFoundError:
                            continue
                        except OSError as exc:
                            report["complete"] = False
                            report["errors"].append(f"{path}: {exc}")
                            continue
                        seen.add(key)
                        if previous.get(key) == (stat.st_mtime_ns, stat.st_size):
                            report["unchanged"] += 1
                            continue
                        saved, diagnostic = self._upsert(connection, path, key)
                        report["updated"] += int(saved)
                        if diagnostic:
                            report["errors"].append(f"{path}: {diagnostic}")
            except OSError as exc:
                report["complete"] = False
                report["errors"].append(str(exc))
            if report["complete"]:
                with connection:
                    for key in previous.keys() - seen:
                        if (self.root / key).exists():
                            continue
                        cursor = connection.execute(
                            "DELETE FROM results WHERE result_key=? AND mtime_ns=? AND size=?",
                            (key, *previous[key]),
                        )
                        report["deleted"] += cursor.rowcount
        return report

    def query(self, needle: str = "") -> list[dict]:
        if not self.root.is_dir():
            return []
        with self._connect() as connection:
            records = connection.execute(
                "SELECT * FROM results WHERE instr(casefold(name), ?) > 0 "
                "ORDER BY created DESC,mtime_ns DESC,result_key",
                (needle.strip().casefold(),),
            ).fetchall()
        rows = []
        for record in records:
            row = dict(record)
            result = self.root / row.pop("result_key")
            row.update(result=result, workdir=result.parent, mtime=row["mtime_ns"] / 1e9)
            rows.append(row)
        return rows

    def rebuild(self, cancelled: Callable[[], bool] | None = None) -> dict:
        if not self.root.is_dir():
            return self.scan(cancelled)
        connection = sqlite3.connect(self.path, timeout=5)
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute("DROP TABLE IF EXISTS results")
                connection.execute(SCHEMA)
                connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        except sqlite3.DatabaseError as exc:
            if getattr(exc, "sqlite_errorcode", None) not in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}:
                raise IndexUnavailable(f"无法重建索引：{exc}") from exc
            connection.close()
            backup = self.path.with_name(f"{DB_NAME}.corrupt-{time.time_ns()}")
            os.replace(self.path, backup)
        finally:
            connection.close()
        return self.scan(cancelled)
