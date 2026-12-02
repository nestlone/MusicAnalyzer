from __future__ import annotations

import json
import math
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


@dataclass
class Context:
    input_path: Path
    workdir: Path
    cfg: dict
    emitter: Emitter
    data: dict = field(default_factory=dict)

    def dir(self, name: str) -> Path:
        path = self.workdir / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def save_json(self, name: str, payload: dict) -> Path:
        path = self.workdir / f"{name}.json"
        path.write_text(
            json.dumps(clean_json(payload), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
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
