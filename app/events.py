from __future__ import annotations

import json
import re
import subprocess
import threading
import traceback
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from .config import ROOT

DIAGNOSTICS_DIR = ROOT / 'diagnostics'
LOG_RETENTION_DAYS = 30
LOG_MAX_BYTES = 200 * 1024 * 1024
_LOG_NAME = re.compile(r'^run-\d{8}-\d{6}-[0-9a-f]{32}\.log$')


def new_log_path(directory: str | Path = DIAGNOSTICS_DIR, now: datetime | None = None) -> Path:
    stamp = (now or datetime.now()).strftime('%Y%m%d-%H%M%S')
    return Path(directory) / f'run-{stamp}-{uuid.uuid4().hex}.log'


def cleanup_logs(directory: str | Path = DIAGNOSTICS_DIR, *, now: datetime | None = None,
                 max_age_days: int = LOG_RETENTION_DAYS, max_bytes: int = LOG_MAX_BYTES,
                 active_path: str | Path | None = None) -> list[str]:
    root = Path(directory)
    try:
        root.mkdir(parents=True, exist_ok=True)
        root = root.resolve()
        active = Path(active_path).resolve() if active_path else None
        candidates = []
        errors = []
        cutoff = (now or datetime.now()).timestamp() - timedelta(days=max_age_days).total_seconds()
        for path in root.iterdir():
            if not _LOG_NAME.fullmatch(path.name) or path.is_symlink() or not path.is_file():
                continue
            try:
                stat = path.stat()
                candidates.append((path, stat.st_mtime, stat.st_size))
                if stat.st_mtime < cutoff and path != active:
                    path.unlink()
            except OSError as exc:
                errors.append(f'{path.name}: {type(exc).__name__}: {exc}')
        candidates = [(path, mtime, size) for path, mtime, size in candidates
                      if path.exists()]
        total = sum(size for _, _, size in candidates)
        for path, _, size in sorted(candidates, key=lambda item: item[1]):
            if total <= max_bytes:
                break
            if path == active:
                continue
            try:
                path.unlink()
                total -= size
            except OSError as exc:
                errors.append(f'{path.name}: {type(exc).__name__}: {exc}')
        return errors
    except OSError as exc:
        return [f'{root}: {type(exc).__name__}: {exc}']


_SECRET_NAME = r'(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|secret|password|passwd|signature|sig|x-amz-signature|x-amz-credential)'


def redact_text(value: str, secrets=()) -> str:
    text = str(value)
    for secret in sorted({str(s) for s in secrets if s}, key=len, reverse=True):
        text = text.replace(secret, '[REDACTED]')
    text = re.sub(r'(?i)(https?://)[^/\s@]+@', r'\1[REDACTED]@', text)
    text = re.sub(r'(?i)(\b(?:Bearer|Basic)\s+)[^\s\x22\x27,;\[\]]+', r'\1[REDACTED]', text)
    text = re.sub(
        r'(?i)(\bAuthorization[\x22\x27]?\s*[:=]\s*)(?!\s*\[REDACTED\])'
        r'(?:\x22[^\x22]*\x22|\x27[^\x27]*\x27|[^\s\r\n,}][^\r\n,}]*)',
        r'\1[REDACTED]', text,
    )
    text = re.sub(
        rf'(?i)((?<![\w-])(?:--)?{_SECRET_NAME}[\x22\x27]?\s*(?:[:=]\s*|[\x22\x27]?\s*,\s*|\s+))'
        r'(?:\x22[^\x22]*\x22|\x27[^\x27]*\x27|[^\s&\x22\x27,;\[\]}]+)',
        r'\1[REDACTED]', text,
    )
    return text


def exception_details(exc: BaseException) -> str:
    parts = [''.join(traceback.TracebackException.from_exception(exc, capture_locals=False).format(chain=True))]
    pending = [exc]
    seen = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if current.__context__ is not None:
            pending.append(current.__context__)
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        if isinstance(current, (subprocess.CalledProcessError, subprocess.TimeoutExpired)):
            parts.append(f'\n{type(current).__name__} subprocess details:\ncmd: {current.cmd!r}\n')
            if isinstance(current, subprocess.CalledProcessError):
                parts.append(f'returncode: {current.returncode}\n')
            else:
                parts.append(f'timeout: {current.timeout}\n')
            for field in ('stdout', 'stderr'):
                value = getattr(current, field, None)
                if isinstance(value, bytes):
                    value = value.decode('utf-8', errors='replace')
                if value is None:
                    value = '(未单独捕获；若输出被继承，见前文进程日志)'
                parts.append(f'{field}:\n{value}\n')
    return ''.join(parts)


class Emitter:
    """把进度、日志和结果以 JSON Lines 写到 stdout，GUI 逐行解析。"""

    def __init__(self, log_path: str | Path | None = None, cancel_file: str | Path | None = None,
                 secrets=()) -> None:
        self._lock = threading.Lock()
        self.cancel_file = Path(cancel_file) if cancel_file else None
        self.log_path = Path(log_path) if log_path else None
        self._secrets = tuple(secrets)
        self._log_failure_reported = False
        if self.log_path:
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
            except OSError:
                self._log_failure()
            self._write(f'\n=== 分析运行 {datetime.now().astimezone().isoformat(timespec="seconds")} ===\n')

    def _stamp(self) -> str:
        return datetime.now().strftime('%H:%M:%S')

    def redact(self, value: str) -> str:
        return redact_text(value, self._secrets)

    def _clean(self, value):
        if isinstance(value, str):
            return self.redact(value)
        if isinstance(value, dict):
            return {key: self._clean(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._clean(item) for item in value]
        return value

    def _log_failure(self) -> None:
        if self._log_failure_reported:
            return
        self._log_failure_reported = True
        try:
            self.emit('log', level='WARN', message='详细日志写入失败，请检查安装目录 diagnostics 的权限和磁盘空间',
                      stage=None, time=self._stamp())
        except (OSError, ValueError):
            pass

    def _write(self, text: str) -> bool:
        if not self.log_path:
            return False
        try:
            with self._lock:
                with self.log_path.open('a', encoding='utf-8', errors='backslashreplace') as fh:
                    fh.write(self.redact(text))
            return True
        except OSError:
            self._log_failure()
            return False

    def emit(self, event_type: str, **fields) -> None:
        payload = self._clean({'type': event_type, **fields})
        line = json.dumps(payload, ensure_ascii=False)
        with self._lock:
            print(line, flush=True)

    def log(self, level: str, message: str, stage: str | None = None) -> None:
        level = (level or 'INFO').upper()
        stamp = self._stamp()
        message = self.redact(message)
        self._write(f'{stamp} [{level}] {message}\n')
        self.emit('log', level=level, message=message, stage=stage, time=stamp)

    def diagnostic(self, text: str, message: str = '', stage: str | None = None,
                   level: str = 'ERROR') -> bool:
        stamp = datetime.now().astimezone().isoformat(timespec='seconds')
        return self._write(f'\n{stamp} [{level}] 详细诊断 [{stage or "pipeline"}] {message}\n'
                           f'{text}\n--- 诊断结束 ---\n')

    def exception(self, exc: BaseException, message: str = '', stage: str | None = None,
                  level: str = 'ERROR', detail: str | None = None) -> bool:
        text = exception_details(exc)
        if detail is not None:
            text += f'\n附加诊断:\n{detail}\n'
        return self.diagnostic(text, message=message, stage=stage, level=level)

    def stage(
        self,
        stage_id: str,
        status: str,
        progress: float | None = None,
        detail: str | None = None,
        **extra,
    ) -> None:
        payload = {'id': stage_id, 'status': status}
        if progress is not None:
            payload['progress'] = max(0.0, min(1.0, float(progress)))
        if detail:
            payload['detail'] = detail
        payload.update(extra)
        self.emit('stage', **payload)

    def result(self, path: str, summary: dict | None = None) -> None:
        self.emit('result', path=path, summary=summary or {})

    def done(self, status: str = 'done') -> None:
        self.emit('done', status=status)
