from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path


class Emitter:
    """把进度、日志和结果以 JSON Lines 写到 stdout，GUI 逐行解析。"""

    def __init__(self, log_path: str | Path | None = None, cancel_file: str | Path | None = None) -> None:
        self._lock = threading.Lock()
        self.cancel_file = Path(cancel_file) if cancel_file else None
        self.log_path = Path(log_path) if log_path else None
        if self.log_path:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_path.write_text("", encoding="utf-8")

    def _stamp(self) -> str:
        return datetime.now().strftime("%H:%M:%S")

    def emit(self, event_type: str, **fields) -> None:
        payload = {"type": event_type, **fields}
        line = json.dumps(payload, ensure_ascii=False)
        with self._lock:
            print(line, flush=True)

    def log(self, level: str, message: str, stage: str | None = None) -> None:
        level = (level or "INFO").upper()
        stamp = self._stamp()
        with self._lock:
            if self.log_path:
                with self.log_path.open("a", encoding="utf-8") as fh:
                    fh.write(f"{stamp} [{level}] {message}\n")
        self.emit("log", level=level, message=message, stage=stage, time=stamp)

    def stage(
        self,
        stage_id: str,
        status: str,
        progress: float | None = None,
        detail: str | None = None,
        **extra,
    ) -> None:
        payload = {"id": stage_id, "status": status}
        if progress is not None:
            payload["progress"] = max(0.0, min(1.0, float(progress)))
        if detail:
            payload["detail"] = detail
        payload.update(extra)
        self.emit("stage", **payload)

    def result(self, path: str, summary: dict | None = None) -> None:
        self.emit("result", path=path, summary=summary or {})

    def done(self, status: str = "done") -> None:
        self.emit("done", status=status)
