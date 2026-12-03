from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from ..events import Emitter


def clean_json(value):
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: clean_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean_json(item) for item in value]
    return value


def atomic_write_json(path: Path, payload: dict) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False,
        ) as stream:
            temporary = Path(stream.name)
            json.dump(clean_json(payload), stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@dataclass
class Context:
    input_path: Path
    workdir: Path
    cfg: dict
    emitter: Emitter
    data: dict = field(default_factory=dict)
    input_sha256: str = ""
    signatures: dict = field(default_factory=dict)
    force: bool = False
    cancel_file: Path | None = None

    def dir(self, name: str) -> Path:
        path = self.workdir / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def save_json(self, name: str, payload: dict) -> Path:
        path = self.workdir / f"{name}.json"
        atomic_write_json(path, payload)
        return path

    def load_json(self, name: str) -> dict | None:
        path = self.workdir / f"{name}.json"
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None

    @property
    def pipeline_cfg(self) -> dict:
        return self.cfg.get("pipeline", {})
