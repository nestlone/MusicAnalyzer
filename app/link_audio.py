from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from . import ffmpeg_tools

DEFAULT_API_BASE = "https://videoanalysis.api.nestlone.com"
_URL_CHARS = r"[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]"
_URL_RE = re.compile(rf"https?://{_URL_CHARS}+", re.IGNORECASE)
_BARE_HOST_RE = re.compile(
    rf"(?<![\w./])(?:v\.douyin\.com|www\.douyin\.com|www\.iesdouyin\.com)/{_URL_CHARS}+",
    re.IGNORECASE,
)
_USERNAME_RE = re.compile(r"^(?:抖音号\s*[:：]\s*)?([A-Za-z0-9_.\-]{4,32})$")
_TRAILING = '.,;:!?)]}>，。；：！？、）】》」』"'
_MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 "
    "Mobile/15E148 Safari/604.1"
)


def extract_url(text: str) -> str:
    """从分享文本中取出第一个 http(s) 链接或抖音短链。"""
    if not text:
        return ""
    match = _URL_RE.search(text)
    if match:
        return match.group(0).rstrip(_TRAILING)
    match = _BARE_HOST_RE.search(text)
    if match:
        return "https://" + match.group(0).rstrip(_TRAILING)
    return ""


def _is_http_url(value: str) -> bool:
    return bool(re.match(r"^https?://", (value or "").strip(), re.IGNORECASE))


def _is_douyin_host(host: str) -> bool:
    return any(host == domain or host.endswith("." + domain)
               for domain in ("douyin.com", "iesdouyin.com"))


def is_douyin_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return _is_douyin_host(host)


def is_douyin_homepage(url: str) -> bool:
    parsed = urlparse(url)
    if not _is_douyin_host((parsed.hostname or "").lower()):
        return False
    path = parsed.path.lower()
    return "/user/" in path or "/share/user/" in path


def _is_douyin_short_link(url: str) -> bool:
    return (urlparse(url).hostname or "").lower() == "v.douyin.com"


def extract_urls(text: str) -> list[str]:
    """按行识别链接并按出现顺序去重。"""
    urls: list[str] = []
    for line in (text or "").splitlines():
        found = [match.group(0).rstrip(_TRAILING) for match in _URL_RE.finditer(line)]
        if not found:
            found = ["https://" + match.group(0).rstrip(_TRAILING)
                     for match in _BARE_HOST_RE.finditer(line)]
        for url in found:
            if url and url not in urls:
                urls.append(url)
    return urls


def extract_inputs(text: str) -> list[str]:
    """按行提取链接或抖音号，按出现顺序去重。"""
    inputs: list[str] = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        found = [match.group(0).rstrip(_TRAILING) for match in _URL_RE.finditer(stripped)]
        if not found:
            found = ["https://" + match.group(0).rstrip(_TRAILING)
                     for match in _BARE_HOST_RE.finditer(stripped)]
        if not found:
            match = _USERNAME_RE.match(stripped)
            if match:
                username = match.group(1)
                if "抖音号" in stripped or any(char.isdigit() for char in username):
                    found = [username]
        for value in found:
            if value and value not in inputs:
                inputs.append(value)
    return inputs


def read_link_file(path: str | Path) -> list[str]:
    data = Path(path).read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16", "replace")
    else:
        for encoding in ("utf-8-sig", "gb18030"):
            try:
                text = data.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            text = data.decode("utf-8", "replace")
    return extract_inputs(text)


def _python_executable() -> str:
    exe = Path(sys.executable)
    if os.name == "nt" and exe.name.lower() == "pythonw.exe":
        console = exe.with_name("python.exe")
        if console.is_file():
            return str(console)
    return str(exe)


def _sanitize_name(text: str, limit: int = 60) -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", text)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if len(name) > limit:
        name = name[:limit].rstrip()
    return name or "douyin_audio"


def _api_post(path: str, payload: dict, api_base: str, api_key: str, *,
              timeout: float = 60) -> dict:
    api_key = (api_key or "").strip()
    if not api_key:
        raise RuntimeError("未配置视频解析 API Key，请在 设置 → API 与模型 中填写")
    endpoint = (api_base or DEFAULT_API_BASE).strip().rstrip("/") + path
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-API-Key": api_key,
            "User-Agent": "MusicAnalyzer/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        message = f"HTTP {exc.code}"
        try:
            error_payload = json.loads(exc.read().decode("utf-8", "replace"))
            message = str(error_payload.get("msg") or message)
        except Exception:
            pass
        raise RuntimeError(f"链接解析失败：{message}") from exc
    except Exception as exc:
        raise RuntimeError(f"链接解析请求失败：{type(exc).__name__}") from exc
    try:
        result = json.loads(raw.decode("utf-8", "replace"))
    except ValueError as exc:
        raise RuntimeError("链接解析接口返回无效数据") from exc
    if not isinstance(result, dict):
        raise RuntimeError("链接解析接口返回无效数据")
    if result.get("code") != 200:
        raise RuntimeError(f"链接解析失败：{result.get('msg') or result.get('code')}")
    data = result.get("data")
    if not isinstance(data, dict):
        raise RuntimeError("链接解析接口未返回音频")
    return data


def _parse_link_api(url: str, api_base: str, api_key: str, *, timeout: float = 60) -> dict:
    return _api_post("/api/parse", {"url": url}, api_base, api_key, timeout=timeout)


def fetch_user_works(target: str, api_base: str, api_key: str, *,
                     count: int = 50, timeout: float = 90) -> dict:
    count = max(1, min(200, int(count)))
    return _api_post("/api/user/works", {"target": target, "count": count},
                     api_base, api_key, timeout=timeout)


def parse_works_batch(urls: list[str], api_base: str, api_key: str, *,
                      timeout: float = 120) -> list[dict]:
    results: list[dict] = []
    for start in range(0, len(urls), 50):
        chunk = list(urls[start:start + 50])
        data = _api_post("/api/batch", {"urls": chunk}, api_base, api_key, timeout=timeout)
        items = data.get("results") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise RuntimeError("批量解析接口返回无效数据")
        by_index = {}
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("index"), int):
                by_index[item["index"]] = item
        for index in range(len(chunk)):
            item = by_index.get(index)
            if item is None:
                results.append({"code": 500, "msg": "批量解析缺少该条结果", "data": {}})
            else:
                results.append({
                    "code": item.get("code"),
                    "msg": str(item.get("msg") or ""),
                    "data": item.get("data") if isinstance(item.get("data"), dict) else {},
                })
    return results


def _work_to_task(data: dict, fallback_title: str = "") -> dict | None:
    aweme_id = str(data.get("aweme_id") or data.get("id") or "").strip()
    audio = data.get("audio") if isinstance(data.get("audio"), dict) else {}
    music = data.get("music") if isinstance(data.get("music"), dict) else {}
    title = str(
        data.get("title") or audio.get("title") or music.get("title")
        or aweme_id or fallback_title or "audio"
    )
    urls: list[str] = []
    for item in [audio.get("url"), *(audio.get("url_list") or []),
                 data.get("url"), *(data.get("url_list") or [])]:
        if isinstance(item, str) and item and item not in urls:
            urls.append(item)
    if not urls:
        return None
    return {"kind": "douyin", "title": title, "tooltip": title, "id": aweme_id,
            "audio": {"url_list": urls}}


def _error_task(value: str, message: str) -> dict:
    return {"kind": "error", "title": value, "tooltip": value, "error": message}


def _works_to_tasks(data: dict, source: str, log=None) -> list[dict]:
    works = data.get("works") if isinstance(data, dict) else None
    author = data.get("author") if isinstance(data.get("author"), dict) else {}
    tasks = []
    for work in works or []:
        if isinstance(work, dict):
            task = _work_to_task(work, source)
            if task is not None:
                tasks.append(task)
    if log:
        name = author.get("name") or author.get("username") or source
        extra = "（还有更多作品，游客仅取第一页）" if data.get("has_more") else ""
        log(f"{name}：解析到 {len(tasks)} 个作品{extra}")
    if not tasks:
        return [_error_task(source, "没有找到可下载的作品")]
    return tasks


def _resolve_user(target: str, api_base: str, api_key: str, count: int, log=None) -> list[dict]:
    try:
        data = fetch_user_works(target, api_base, api_key, count=count)
    except Exception as exc:  # noqa: BLE001
        return [_error_task(target, str(exc).strip() or type(exc).__name__)]
    return _works_to_tasks(data, target, log)


def resolve_inputs(inputs: list[str], api_base: str, api_key: str, *,
                   count: int = 50, log=None) -> list[dict]:
    values: list[str] = []
    for raw in inputs:
        value = (raw or "").strip()
        if value and value not in values:
            values.append(value)
    if not values:
        return []
    work_urls = [value for value in values
                 if _is_http_url(value) and is_douyin_url(value)
                 and not is_douyin_homepage(value)]
    batch_results: dict[str, dict] = {}
    if work_urls:
        results = parse_works_batch(work_urls, api_base, api_key)
        batch_results = dict(zip(work_urls, results))
    tasks: list[dict] = []
    for value in values:
        if not _is_http_url(value):
            tasks.extend(_resolve_user(value, api_base, api_key, count, log))
            continue
        if is_douyin_url(value) and not is_douyin_homepage(value):
            result = batch_results.get(value) or {}
            if result.get("code") == 200 and isinstance(result.get("data"), dict):
                task = _work_to_task(result["data"], value)
                tasks.append(task if task is not None
                             else _error_task(value, "解析成功但没有可下载的音频地址"))
                continue
            message = str(result.get("msg") or "链接解析失败")
            if _is_douyin_short_link(value):
                try:
                    data = fetch_user_works(value, api_base, api_key, count=count)
                except Exception:  # noqa: BLE001
                    tasks.append(_error_task(value, message))
                else:
                    tasks.extend(_works_to_tasks(data, value, log))
                continue
            tasks.append(_error_task(value, message))
            continue
        if is_douyin_url(value):
            tasks.extend(_resolve_user(value, api_base, api_key, count, log))
            continue
        tasks.append({"kind": "ytdlp", "title": value, "tooltip": value, "url": value})
    return tasks


def _download_audio_file(url: str, target: Path, on_progress) -> None:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": _MOBILE_UA,
            "Referer": "https://www.douyin.com/",
        },
    )
    with urllib.request.urlopen(request, timeout=60) as response, target.open("wb") as handle:
        total = int(response.headers.get("Content-Length") or 0)
        read = 0
        while True:
            chunk = response.read(256 * 1024)
            if not chunk:
                break
            handle.write(chunk)
            read += len(chunk)
            if total:
                on_progress(min(100, int(read * 100 / total)))


def _download_douyin_task(task: dict, dest: Path, progress=None, log=None) -> Path:
    aweme_id = str(task.get("id") or task.get("aweme_id") or "").strip()
    audio = task.get("audio") if isinstance(task.get("audio"), dict) else {}
    urls = [url for url in (audio.get("url_list") or []) if isinstance(url, str) and url]
    if not urls:
        raise RuntimeError("没有可下载的音频地址")
    title = str(task.get("title") or aweme_id or "audio")
    name = _sanitize_name(title)
    if aweme_id:
        name = f"{name} [{_sanitize_name(aweme_id, 32)}]"
    target = dest / f"{name}.mp3"
    if log:
        log(f"正在下载音频：{title}")
    last_percent = [-1]

    def report(percent: int) -> None:
        percent = max(0, min(100, int(percent)))
        if progress is not None and percent != last_percent[0]:
            last_percent[0] = percent
            progress(percent)

    last_error = None
    for candidate in urls:
        try:
            _download_audio_file(candidate, target, report)
            if target.is_file() and target.stat().st_size > 0:
                last_error = None
                break
        except Exception as exc:  # noqa: BLE001
            last_error = exc
        target.unlink(missing_ok=True)
    else:
        reason = type(last_error).__name__ if last_error is not None else "空文件"
        raise RuntimeError(f"音频下载失败：{reason}")
    if last_error is not None or not target.is_file():
        raise RuntimeError("音频下载失败")
    report(100)
    if log:
        log(f"音频已提取：{target.name}")
    return target


def _download_from_api(url: str, dest: Path, api_base: str, api_key: str,
                       progress=None, log=None) -> Path:
    if log:
        log("正在解析链接…")
    data = _parse_link_api(url, api_base, api_key)
    task = _work_to_task(data, url)
    if task is None:
        raise RuntimeError("链接解析成功但没有可下载的音频地址")
    if log:
        log(f"解析成功：{task['title']}")
    return _download_douyin_task(task, dest, progress=progress, log=log)


def download_task(task: dict, dest_dir: str | Path, progress=None, log=None,
                  api_base: str = "", api_key: str = "") -> Path:
    kind = task.get("kind") if isinstance(task, dict) else None
    if kind == "error":
        raise RuntimeError(str(task.get("error") or "链接解析失败"))
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    if kind == "douyin":
        return _download_douyin_task(task, dest, progress=progress, log=log)
    if kind == "ytdlp":
        return download_audio(task["url"], dest, progress=progress, log=log,
                              api_base=api_base, api_key=api_key)
    raise ValueError(f"unknown task kind: {kind}")


def ensure_ytdlp(log=None) -> None:
    if importlib.util.find_spec("yt_dlp") is not None:
        return
    if log:
        log("yt-dlp 未安装，正在当前 Python 环境中自动安装")
    from .net_sources import pick_pip

    index = os.environ.get("PIP_INDEX_URL", "").strip() or pick_pip("auto")
    result = subprocess.run(
        [_python_executable(), "-m", "pip", "install", "--disable-pip-version-check",
         "--no-input", "--index-url", index, "yt-dlp"],
        capture_output=True,
        text=True,
        timeout=600,
    )
    if result.returncode:
        raise RuntimeError(f"yt-dlp 自动安装失败（pip 退出码 {result.returncode}）")
    importlib.invalidate_caches()
    if importlib.util.find_spec("yt_dlp") is None:
        raise RuntimeError("yt-dlp 安装完成后仍无法导入")
    if log:
        log("yt-dlp 自动安装完成")


def _download_ytdlp(url: str, dest: Path, ffmpeg: str, progress=None, log=None) -> Path:
    ensure_ytdlp(log)
    import yt_dlp

    last = [-1]

    def on_progress(item):
        if progress is None or not isinstance(item, dict):
            return
        status = item.get("status")
        if status == "downloading":
            total = item.get("total_bytes") or item.get("total_bytes_estimate") or 0
            done = item.get("downloaded_bytes") or 0
            if total:
                pct = min(99, int(done * 100 / total))
                if pct != last[0]:
                    last[0] = pct
                    progress(pct)
        elif status == "finished":
            progress(100)

    options = {
        "format": "bestaudio/best",
        "outtmpl": str(dest / "%(title).120B [%(id)s].%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "overwrites": True,
        "windowsfilenames": True,
        "ffmpeg_location": ffmpeg,
        "progress_hooks": [on_progress],
        "postprocessors": [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "0",
        }],
    }
    if log:
        log("正在解析链接并下载音频…")
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=True)
    if not isinstance(info, dict):
        raise RuntimeError("链接解析未返回结果")
    candidates = []
    for item in info.get("requested_downloads") or []:
        if isinstance(item, dict):
            for key in ("filepath", "_filename"):
                if item.get(key):
                    candidates.append(Path(item[key]))
    for key in ("_filename", "filepath"):
        if info.get(key):
            candidates.append(Path(info[key]))
    if not candidates:
        raise RuntimeError("音频提取完成但未找到输出文件")
    path = None
    for candidate in candidates:
        if candidate.is_file():
            path = candidate
            break
    if path is None:
        for candidate in candidates:
            converted = candidate.with_suffix(".mp3")
            if converted.is_file():
                path = converted
                break
    if path is None:
        raise RuntimeError("音频提取完成但输出文件不存在")
    if log:
        log(f"音频已提取：{path.name}")
    return path


def download_audio(url: str, dest_dir: str | Path, progress=None, log=None,
                   api_base: str = "", api_key: str = "") -> Path:
    url = extract_url(url)
    if not url:
        raise ValueError("未识别到有效的链接")
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    if is_douyin_url(url):
        return _download_from_api(
            url, dest, api_base or DEFAULT_API_BASE, api_key, progress=progress, log=log
        )
    ffmpeg_tools.ensure_path()
    ffmpeg = ffmpeg_tools.find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("未找到 ffmpeg，无法提取音频")
    return _download_ytdlp(url, dest, ffmpeg, progress=progress, log=log)
