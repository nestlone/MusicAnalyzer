from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from . import audio

API = "https://api.soniox.com"


def _request(
    key: str,
    path: str,
    data=None,
    method: str | None = None,
    ctype: str = "application/json",
    retries: int = 6,
    timeout: int = 180,
    emitter=None,
    stage_id: str = "asr",
):
    body = data
    if data is not None and ctype == "application/json":
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    headers = {"Authorization": f"Bearer {key}"}
    if body is not None:
        headers["Content-Type"] = ctype

    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                API + path, data=body, headers=headers, method=method
            )
            with urllib.request.urlopen(req, timeout=timeout) as response:
                raw = response.read()
            if not raw:
                return {}
            return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw_detail = exc.read()
            full_detail = raw_detail.decode("utf-8", "replace")
            detail = raw_detail[:500].decode("utf-8", "replace")
            if emitter is not None:
                emitter.exception(
                    exc, f"Soniox HTTP {exc.code}，第 {attempt + 1} 次请求失败",
                    stage=stage_id, level="WARN", detail=full_detail,
                )
            last_error = RuntimeError(f"Soniox HTTP {exc.code}: {detail}")
            if exc.code == 429 or exc.code >= 500:
                time.sleep(2 + attempt * 3)
                continue
            raise last_error
        except Exception as exc:  # noqa: BLE001
            if emitter is not None:
                emitter.exception(
                    exc, f"Soniox 第 {attempt + 1} 次请求失败",
                    stage=stage_id, level="WARN",
                )
            last_error = exc
            if attempt == retries - 1:
                raise
            time.sleep(2 + attempt * 3)
    raise last_error or RuntimeError("Soniox request failed")


def upload(path: str | Path, key: str, emitter=None, stage_id: str = "asr") -> dict:
    path = Path(path)
    boundary = uuid.uuid4().hex
    content_type = {
        ".flac": "audio/flac",
        ".wav": "audio/wav",
        ".mp3": "audio/mpeg",
    }.get(path.suffix.lower(), "application/octet-stream")
    parts = [
        (
            f'--{boundary}\r\n'
            f'Content-Disposition: form-data; name="file"; filename="{path.name}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8")
        + path.read_bytes()
        + b"\r\n",
        f"--{boundary}--\r\n".encode("utf-8"),
    ]
    return _request(
        key,
        "/v1/files",
        b"".join(parts),
        method="POST",
        ctype=f"multipart/form-data; boundary={boundary}",
        emitter=emitter, stage_id=stage_id,
    )


def create_transcription(
    file_id: str,
    key: str,
    model: str,
    language_hints: list[str] | None,
    translate_to: str | None,
    emitter=None,
    stage_id: str = "asr",
) -> dict:
    payload: dict = {"file_id": file_id, "model": model}
    if language_hints:
        payload["language_hints"] = list(language_hints)
    if translate_to:
        payload["translation"] = {
            "type": "one_way",
            "target_language": translate_to,
        }
    return _request(
        key, "/v1/transcriptions", payload, emitter=emitter, stage_id=stage_id
    )


def wait_transcription(
    transcription_id: str,
    key: str,
    emitter=None,
    stage_id: str = "asr",
    timeout_seconds: int = 2700,
) -> dict:
    started = time.time()
    polls = 0
    while True:
        status = _request(
            key, f"/v1/transcriptions/{transcription_id}",
            emitter=emitter, stage_id=stage_id,
        )
        state = status.get("status", "")
        if state == "completed":
            return status
        if state in ("failed", "error"):
            raise RuntimeError(
                f"Soniox 转写失败: {status.get('error_type')} {status.get('error_message')}"
            )
        elapsed = time.time() - started
        if elapsed > timeout_seconds:
            raise RuntimeError("Soniox 转写超时")
        if emitter and polls % 4 == 0:
            emitter.log(
                "INFO",
                f"Soniox 转写中，状态={state or 'queued'}，已等待 {int(elapsed)}s",
                stage=stage_id,
            )
        polls += 1
        time.sleep(4)


def delete_remote(
    key: str, file_id: str | None, transcription_id: str | None,
    emitter=None, stage_id: str = "asr",
) -> None:
    if transcription_id:
        try:
            _request(
                key, f"/v1/transcriptions/{transcription_id}", method="DELETE",
                emitter=emitter, stage_id=stage_id,
            )
        except Exception as exc:
            if emitter is not None:
                emitter.exception(
                    exc, "Soniox 远端转写任务清理失败", stage=stage_id, level="WARN"
                )
    if file_id:
        try:
            _request(
                key, f"/v1/files/{file_id}", method="DELETE",
                emitter=emitter, stage_id=stage_id,
            )
        except Exception as exc:
            if emitter is not None:
                emitter.exception(
                    exc, "Soniox 远端文件清理失败", stage=stage_id, level="WARN"
                )


LINE_MERGE_VERSION = 2
PUNCT_CHARS = "，,。.！!？?；;：:、…—–-（）()《》〈〉“”\"'‘’"
SENTENCE_END = "。！？.!?；;"
LEADING_PUNCT = re.compile(r"^[\s，,。.！!？?；;：:、…—–\-]+")


def _normalize_text(text: str) -> str:
    cleaned = re.sub(r"[ \t]+", " ", text).strip()
    cleaned = re.sub(r"\s+([，,。.！!？?；;：:、])", r"\1", cleaned)
    cleaned = re.sub(r"(?<=[㐀-鿿])\s+(?=[㐀-鿿])", "", cleaned)
    cleaned = re.sub(r"([，,。.！!？?；;：:、])\1+", r"\1", cleaned)
    return LEADING_PUNCT.sub("", cleaned).strip()


def _is_punct(text: str) -> bool:
    stripped = text.strip()
    return bool(stripped) and all(ch in PUNCT_CHARS for ch in stripped)


def _has_content(text: str) -> bool:
    core = re.sub(r"[\s" + re.escape(PUNCT_CHARS) + "]", "", text)
    return bool(core)


def _flush(text: str, start_ms: float, end_ms: float, words: list[dict], languages: list[str]):
    cleaned = _normalize_text(text)
    if not cleaned or not _has_content(cleaned):
        return None
    langs = [lang for lang in languages if lang]
    lang = max(set(langs), key=langs.count) if langs else ""
    confidences = [w.get("confidence") for w in words if w.get("confidence") is not None]
    line = {
        "start": round(start_ms / 1000.0, 3),
        "end": round(max(end_ms, start_ms + 300) / 1000.0, 3),
        "text": cleaned,
        "language": lang,
        "confidence": round(sum(confidences) / len(confidences), 4) if confidences else None,
        "words": [
            {
                "text": w.get("text", ""),
                "start": round(w.get("start_ms", 0) / 1000.0, 3),
                "end": round(w.get("end_ms", 0) / 1000.0, 3),
            }
            for w in words
        ],
    }
    return line


def _append_to_line(line: dict, token: dict) -> None:
    text = token.get("text") or ""
    end_ms = float(token.get("end_ms", token.get("start_ms", 0)))
    line["text"] = _normalize_text(line["text"] + text)
    line["end"] = round(max(line["end"], end_ms / 1000.0), 3)
    line["words"].append(
        {
            "text": text,
            "start": round(token.get("start_ms", 0) / 1000.0, 3),
            "end": round(end_ms / 1000.0, 3),
        }
    )


def tokens_to_lines(
    tokens: list[dict],
    max_gap_ms: int = 1200,
    max_line_ms: int = 18000,
    max_chars_cjk: int = 40,
    max_chars_latin: int = 84,
) -> list[dict]:
    lines: list[dict] = []
    buf_text = ""
    buf_words: list[dict] = []
    buf_langs: list[str] = []
    buf_start = 0.0
    buf_end = 0.0
    leading_re = re.compile(
        r"^([" + re.escape(PUNCT_CHARS) + r"]+)(.*)$", re.S
    )

    def flush() -> None:
        nonlocal buf_text, buf_words, buf_langs, buf_start, buf_end
        line = _flush(buf_text, buf_start, buf_end, buf_words, buf_langs)
        if line:
            lines.append(line)
        buf_text = ""
        buf_words = []
        buf_langs = []
        buf_start = buf_end = 0.0

    for token in tokens:
        if token.get("is_audio_event"):
            continue
        if token.get("translation_status") == "translation":
            continue
        text = token.get("text") or ""
        if not text.strip():
            continue
        start_ms = float(token.get("start_ms", 0))
        end_ms = float(token.get("end_ms", start_ms))

        leading = ""
        rest = text
        match = leading_re.match(text)
        if match:
            leading = match.group(1).strip()
            rest = match.group(2)

        if leading:
            if buf_words and start_ms - buf_end > 2500:
                flush()
            if buf_words:
                buf_text += leading
                buf_words.append({**token, "text": leading})
                buf_langs.append(token.get("language") or "")
                buf_end = max(buf_end, end_ms)
                if leading[-1] in SENTENCE_END or (buf_end - buf_start) > max_line_ms:
                    flush()
            elif lines and start_ms - lines[-1]["end"] * 1000 <= 2500:
                _append_to_line(lines[-1], {**token, "text": leading})
            if not rest.strip():
                continue

        if not rest.strip():
            continue
        if buf_words and start_ms - buf_end > max_gap_ms:
            flush()
        if not buf_words:
            buf_start = start_ms
            if lines:
                buf_start = max(buf_start, lines[-1]["end"] * 1000 + 1)
        buf_text += rest
        buf_words.append({**token, "text": rest})
        buf_langs.append(token.get("language") or "")
        buf_end = max(buf_end, end_ms)

        cjk = len(re.findall(r"[㐀-鿿぀-ヿ가-힯]", buf_text))
        latin = len(re.findall(r"[A-Za-z0-9']", buf_text))
        too_long = cjk >= max_chars_cjk or latin >= max_chars_latin
        if rest.strip()[-1:] in SENTENCE_END:
            flush()
        elif too_long or (buf_end - buf_start) > max_line_ms:
            flush()

    flush()
    return lines


def process_audio(
    audio_path: str | Path,
    key: str,
    model: str,
    language_hints: list[str] | None,
    translate_to: str | None,
    workdir: str | Path,
    emitter,
    stage_id: str = "asr",
) -> dict:
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    upload_path = audio.convert_flac(audio_path, workdir / "vocals_for_soniox.flac")
    emitter.stage(stage_id, "running", 0.15, "上传人声到 Soniox")
    emitter.log("INFO", f"上传人声: {upload_path.name}", stage=stage_id)
    uploaded = upload(upload_path, key, emitter=emitter, stage_id=stage_id)
    file_id = uploaded["id"]
    transcription_id = None
    try:
        emitter.stage(stage_id, "running", 0.3, "创建转写任务")
        job = create_transcription(
            file_id, key, model, language_hints, translate_to,
            emitter=emitter, stage_id=stage_id,
        )
        transcription_id = job["id"]
        emitter.log("INFO", f"Soniox 任务已创建: {transcription_id}", stage=stage_id)
        emitter.stage(stage_id, "running", 0.4, "等待 Soniox 转写")
        final = wait_transcription(
            transcription_id, key, emitter=emitter, stage_id=stage_id
        )
        emitter.stage(stage_id, "running", 0.85, "拉取转写结果")
        transcript = _request(
            key, f"/v1/transcriptions/{transcription_id}/transcript",
            emitter=emitter, stage_id=stage_id,
        )
        tokens = transcript.get("tokens", [])
        original_tokens = [
            token
            for token in tokens
            if token.get("translation_status") != "translation"
        ]
        translation_tokens = [
            token
            for token in tokens
            if token.get("translation_status") == "translation"
        ]
        lines = tokens_to_lines(original_tokens)
        full_text = "\n".join(line["text"] for line in lines)
        translated_text = "".join(
            token.get("text", "") for token in translation_tokens
        ).strip()
        languages = sorted(
            {line.get("language") for line in lines if line.get("language")}
        )
        result = {
            "model": model,
            "token_count": len(original_tokens),
            "line_count": len(lines),
            "languages": languages,
            "text": full_text,
            "lines": lines,
            "transcription_id": transcription_id,
            "line_merge_version": LINE_MERGE_VERSION,
        }
        if translated_text:
            result["translation_text"] = translated_text
        emitter.log(
            "INFO",
            f"歌词转写完成：{len(lines)} 行，{len(tokens)} 个 token",
            stage=stage_id,
        )
        return result
    finally:
        delete_remote(
            key, file_id, transcription_id, emitter=emitter, stage_id=stage_id
        )
        try:
            upload_path.unlink(missing_ok=True)
        except OSError:
            pass
