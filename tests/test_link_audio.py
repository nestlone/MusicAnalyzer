import importlib.machinery
import sys
import types
from pathlib import Path

import pytest

from app import link_audio


@pytest.mark.parametrize(("text", "expected"), [
    (
        "8.72 复制打开抖音，看看【某人的作品】 https://v.douyin.com/iRNBho6u/ 复制此链接，打开Dou音搜索",
        "https://v.douyin.com/iRNBho6u/",
    ),
    (
        "看这个 https://www.bilibili.com/video/BV1ab，不错",
        "https://www.bilibili.com/video/BV1ab",
    ),
    (
        "https://www.douyin.com/video/123?from=copy_link。",
        "https://www.douyin.com/video/123?from=copy_link",
    ),
    ("v.douyin.com/abc123/ 复制此链接", "https://v.douyin.com/abc123/"),
    ("没有链接的普通文本", ""),
    ("", ""),
])
def test_extract_url(text, expected):
    assert link_audio.extract_url(text) == expected


def test_download_audio_extracts_mp3_and_reports_progress(tmp_path, monkeypatch):
    output = tmp_path / "song.mp3"
    output.write_bytes(b"audio")
    fake = types.ModuleType("yt_dlp")
    fake.__spec__ = importlib.machinery.ModuleSpec("yt_dlp", None)
    created = []

    class FakeYDL:
        def __init__(self, options):
            created.append(options)
            self.options = options

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download=True):
            assert url == "https://www.bilibili.com/video/BV1ab"
            assert download is True
            for hook in self.options["progress_hooks"]:
                hook({"status": "downloading", "downloaded_bytes": 50, "total_bytes": 100})
            for hook in self.options["progress_hooks"]:
                hook({"status": "finished"})
            return {"requested_downloads": [{"filepath": str(output)}]}

    fake.YoutubeDL = FakeYDL
    monkeypatch.setitem(sys.modules, "yt_dlp", fake)
    monkeypatch.setattr(link_audio.ffmpeg_tools, "ensure_path", lambda: None)
    monkeypatch.setattr(link_audio.ffmpeg_tools, "find_ffmpeg", lambda: r"C:\ffmpeg.exe")
    progress = []
    result = link_audio.download_audio(
        "分享文本 https://www.bilibili.com/video/BV1ab 复制", tmp_path / "in", progress=progress.append
    )
    assert result == output
    assert progress == [50, 100]
    options = created[0]
    assert options["format"] == "bestaudio/best"
    assert options["noplaylist"] is True
    assert options["ffmpeg_location"] == r"C:\ffmpeg.exe"
    assert options["postprocessors"] == [{
        "key": "FFmpegExtractAudio",
        "preferredcodec": "mp3",
        "preferredquality": "0",
    }]


def test_download_audio_requires_ffmpeg_and_link(tmp_path, monkeypatch):
    monkeypatch.setattr(link_audio, "ensure_ytdlp", lambda log=None: None)
    monkeypatch.setattr(link_audio.ffmpeg_tools, "ensure_path", lambda: None)
    monkeypatch.setattr(link_audio.ffmpeg_tools, "find_ffmpeg", lambda: None)
    with pytest.raises(ValueError):
        link_audio.download_audio("没有链接", tmp_path)
    with pytest.raises(RuntimeError, match="ffmpeg"):
        link_audio.download_audio("https://www.bilibili.com/video/BV1ab", tmp_path)


def test_douyin_download_requires_api_key(tmp_path):
    with pytest.raises(RuntimeError, match="API Key"):
        link_audio.download_audio(
            "https://www.douyin.com/jingxuan?modal_id=7717690500026797362", tmp_path, api_key=""
        )


def test_main_window_link_input_adds_extracted_audio(tmp_path, monkeypatch):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    import gui.main_window as main_window

    app = QApplication.instance() or QApplication([])
    for method in ("_check_dependencies", "_detect_device", "_ensure_ffmpeg"):
        monkeypatch.setattr(main_window.MainWindow, method, lambda self: None)
    audio = tmp_path / "song.mp3"
    audio.write_bytes(b"audio")
    resolved = []

    def fake_resolve(inputs, api_base, api_key, log=None):
        resolved.append(list(inputs))
        return [{"kind": "douyin", "title": "作品 1", "tooltip": "作品 1", "id": "1",
                 "audio": {"url_list": ["https://cdn.example.com/a.mp3"]}}]

    monkeypatch.setattr(main_window.link_audio, "resolve_inputs", fake_resolve)
    monkeypatch.setattr(main_window.link_audio, "download_task",
                        lambda task, dest_dir, **kwargs: audio)
    window = main_window.MainWindow()
    try:
        assert window.link_input.placeholderText()
        assert window.btn_extract_link.text() == "提取音频"

        window.link_input.setText("没有链接的普通文本")
        window.extract_link()
        assert not window.link_jobs
        assert "链接" in window.status_label.text()

        window.link_input.setText("分享 https://v.douyin.com/abc/ 复制")
        window.extract_link()
        for _ in range(500):
            if not window.link_jobs:
                break
            QTest.qWait(10)
        assert not window.link_jobs
        assert resolved == [["https://v.douyin.com/abc/"]]
        assert [entry["path"] for entry in window.batch_queue] == [audio.resolve()]
        assert window.link_input.text() == ""
        assert window.link_input.isEnabled()
        assert window.btn_extract_link.text() == "提取音频"
        assert "加入队列" in window.status_label.text()
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def test_main_window_accepts_douyin_username_input(tmp_path, monkeypatch):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    import gui.main_window as main_window

    app = QApplication.instance() or QApplication([])
    for method in ("_check_dependencies", "_detect_device", "_ensure_ffmpeg"):
        monkeypatch.setattr(main_window.MainWindow, method, lambda self: None)
    seen = []
    monkeypatch.setattr(
        main_window.link_audio, "resolve_inputs",
        lambda inputs, api_base, api_key, log=None: seen.append(list(inputs)) or [{
            "kind": "douyin", "title": "作品", "tooltip": "作品", "id": "1",
            "audio": {"url_list": ["https://cdn.example.com/a.mp3"]},
        }],
    )
    audio = tmp_path / "song.mp3"
    audio.write_bytes(b"audio")
    monkeypatch.setattr(main_window.link_audio, "download_task",
                        lambda task, dest_dir, **kwargs: audio)
    window = main_window.MainWindow()
    try:
        window.link_input.setText("抖音号：88308684735")
        window.extract_link()
        for _ in range(500):
            if not window.link_jobs:
                break
            QTest.qWait(10)
        assert seen == [["88308684735"]]
        assert [entry["path"] for entry in window.batch_queue] == [audio.resolve()]
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def test_main_window_link_thread_failure_shows_card_error_and_skips(monkeypatch):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    import gui.main_window as main_window

    app = QApplication.instance() or QApplication([])
    for method in ("_check_dependencies", "_detect_device", "_ensure_ffmpeg"):
        monkeypatch.setattr(main_window.MainWindow, method, lambda self: None)
    monkeypatch.setattr(
        main_window.link_audio, "resolve_inputs",
        lambda inputs, api_base, api_key, log=None: [{
            "kind": "douyin", "title": "作品", "tooltip": "作品", "id": "1",
            "audio": {"url_list": ["https://cdn.example.com/a.mp3"]},
        }],
    )

    def fail(task, dest_dir, **kwargs):
        raise RuntimeError("链接解析失败")

    monkeypatch.setattr(main_window.link_audio, "download_task", fail)
    window = main_window.MainWindow()
    try:
        window.link_input.setText("https://v.douyin.com/abc/")
        window.extract_link()
        for _ in range(500):
            if not window.link_jobs:
                break
            QTest.qWait(10)
        assert not window.link_jobs
        assert window.link_input.isEnabled()
        assert window.btn_extract_link.text() == "提取音频"
        entry = window.batch_queue[0]
        assert entry["status"] == "error"
        assert "链接解析失败" in entry["detail"]
        assert "失败 1" in window.status_label.text()
        card = window.batch_list.itemWidget(window.batch_list.item(0))
        assert "链接解析失败" in card.status_label.full_text
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()



def test_is_douyin_url():
    assert link_audio.is_douyin_url("https://www.douyin.com/jingxuan?modal_id=1")
    assert link_audio.is_douyin_url("https://v.douyin.com/abc/")
    assert link_audio.is_douyin_url("https://www.iesdouyin.com/share/video/1/")
    assert not link_audio.is_douyin_url("https://www.bilibili.com/video/BV1ab")


def test_parse_link_api_posts_url_and_key(monkeypatch):
    import json as json_module
    import urllib.request

    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return json_module.dumps({"code": 200, "msg": "解析成功", "data": {
                "aweme_id": "7717690500026797362", "title": "作品",
                "url": "https://cdn.example.com/a.mp3", "url_list": [],
            }}).encode("utf-8")

    def fake_urlopen(request, timeout=0):
        captured["url"] = request.full_url
        captured["method"] = request.get_method()
        captured["key"] = request.get_header("X-api-key")
        captured["body"] = json_module.loads(request.data.decode("utf-8"))
        return FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    data = link_audio._parse_link_api(
        "https://www.douyin.com/jingxuan?modal_id=7717690500026797362",
        "https://videoanalysis.api.nestlone.com/", "vpa_test",
    )
    assert data["aweme_id"] == "7717690500026797362"
    assert captured == {
        "url": "https://videoanalysis.api.nestlone.com/api/parse",
        "method": "POST",
        "key": "vpa_test",
        "body": {"url": "https://www.douyin.com/jingxuan?modal_id=7717690500026797362"},
    }


def test_parse_link_api_reports_server_message(monkeypatch):
    import io
    import json as json_module
    import urllib.error
    import urllib.request

    class FakeHTTPError(urllib.error.HTTPError):
        pass

    def fake_urlopen(request, timeout=0):
        body = json_module.dumps({"code": 401, "msg": "API Key 无效"}).encode("utf-8")
        raise FakeHTTPError(request.full_url, 401, "Unauthorized", {},
                            io.BytesIO(body))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(RuntimeError, match="API Key 无效"):
        link_audio._parse_link_api("https://www.douyin.com/video/1", "", "vpa_test")


def test_douyin_download_uses_api_audio_urls(tmp_path, monkeypatch):
    data = {
        "aweme_id": "7717690500026797362",
        "title": "测试 作品/标题",
        "url": "https://cdn.example.com/a.mp3",
        "url_list": ["https://cdn.example.com/a.mp3", "https://cdn.example.com/b.mp3"],
        "music": {"title": "@作者创作的原声"},
    }
    monkeypatch.setattr(link_audio, "_parse_link_api", lambda *a, **k: data)
    downloaded = []
    fail_first = [True]

    def fake_download(url, target, on_progress):
        downloaded.append(url)
        if fail_first[0]:
            fail_first[0] = False
            raise OSError("first link failed")
        target.write_bytes(b"mp3-data")
        on_progress(50)

    monkeypatch.setattr(link_audio, "_download_audio_file", fake_download)
    progress = []
    path = link_audio.download_audio(
        "https://www.douyin.com/jingxuan?modal_id=7717690500026797362",
        tmp_path, progress=progress.append, api_key="vpa_test",
    )
    assert path.suffix == ".mp3" and path.read_bytes() == b"mp3-data"
    assert "测试 作品 标题" in path.name and "7717690500026797362" in path.name
    assert downloaded == ["https://cdn.example.com/a.mp3", "https://cdn.example.com/b.mp3"]
    assert progress == [50, 100]


def test_douyin_download_supports_nested_audio_shape(tmp_path, monkeypatch):
    data = {
        "platform": "douyin",
        "id": "7717690500026797362",
        "title": "作品文案",
        "audio": {
            "url": "https://cdn.example.com/audio.mp3",
            "url_list": ["https://cdn.example.com/audio.mp3"],
            "title": "@作者创作的原声",
        },
    }
    monkeypatch.setattr(link_audio, "_parse_link_api", lambda *a, **k: data)

    def fake_download(url, target, on_progress):
        assert url == "https://cdn.example.com/audio.mp3"
        target.write_bytes(b"mp3")

    monkeypatch.setattr(link_audio, "_download_audio_file", fake_download)
    path = link_audio.download_audio("https://v.douyin.com/abc/", tmp_path, api_key="vpa_test")
    assert path.read_bytes() == b"mp3" and "7717690500026797362" in path.name


def test_extract_urls_per_line_and_dedupe():
    text = "\n".join([
        "复制打开抖音 https://v.douyin.com/aaa/ 看看",
        "",
        "https://www.douyin.com/video/123",
        "重复 https://v.douyin.com/aaa/",
        "看这个 https://www.bilibili.com/video/BV1ab，不错",
    ])
    assert link_audio.extract_urls(text) == [
        "https://v.douyin.com/aaa/",
        "https://www.douyin.com/video/123",
        "https://www.bilibili.com/video/BV1ab",
    ]


def test_read_link_file_handles_utf8_gbk_and_utf16(tmp_path):
    links = ["https://v.douyin.com/aaa/", "https://www.douyin.com/video/123"]
    content = "第一行说明\n" + "\n".join(links) + "\n"
    utf8 = tmp_path / "links-utf8.txt"
    utf8.write_text(content, encoding="utf-8")
    assert link_audio.read_link_file(utf8) == links
    gbk = tmp_path / "links-gbk.txt"
    gbk.write_bytes(content.encode("gb18030"))
    assert link_audio.read_link_file(gbk) == links
    utf16 = tmp_path / "links-utf16.txt"
    utf16.write_text(content, encoding="utf-16")
    assert link_audio.read_link_file(utf16) == links


def test_main_window_txt_drop_batch_extracts_links(tmp_path, monkeypatch):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    import gui.main_window as main_window

    app = QApplication.instance() or QApplication([])
    for method in ("_check_dependencies", "_detect_device", "_ensure_ffmpeg"):
        monkeypatch.setattr(main_window.MainWindow, method, lambda self: None)
    downloaded = []

    def fake_resolve(inputs, api_base, api_key, log=None):
        assert inputs == ["https://v.douyin.com/aaa/", "https://www.douyin.com/video/123"]
        return [
            {"kind": "douyin", "title": f"作品 {i}", "tooltip": f"作品 {i}", "id": str(i),
             "audio": {"url_list": [f"https://cdn.example.com/{i}.mp3"]}}
            for i in range(2)
        ]

    def fake_download(task, dest_dir, **kwargs):
        dest = Path(dest_dir)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / f"song-{len(downloaded)}.mp3"
        path.write_bytes(b"mp3")
        downloaded.append(task["id"])
        return path

    monkeypatch.setattr(main_window.link_audio, "resolve_inputs", fake_resolve)
    monkeypatch.setattr(main_window.link_audio, "download_task", fake_download)
    monkeypatch.setattr(main_window, "LINK_DOWNLOAD_DIR", tmp_path / "dl")
    window = main_window.MainWindow()
    try:
        txt = tmp_path / "links.txt"
        txt.write_text(
            "第一首 https://v.douyin.com/aaa/\n第二首 https://www.douyin.com/video/123\n",
            encoding="utf-8",
        )
        window._on_files_dropped([str(txt)])
        for _ in range(500):
            if not window.link_jobs:
                break
            QTest.qWait(10)
        assert not window.link_jobs
        assert downloaded == ["0", "1"]
        assert [entry["path"] for entry in window.batch_queue] == [
            (tmp_path / "dl" / "song-0.mp3").resolve(),
            (tmp_path / "dl" / "song-1.mp3").resolve(),
        ]
        assert [entry["status"] for entry in window.batch_queue] == ["pending", "pending"]
        assert "2 首" in window.status_label.text()
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def test_main_window_txt_drop_skips_failed_link_and_continues(tmp_path, monkeypatch):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    import gui.main_window as main_window

    app = QApplication.instance() or QApplication([])
    for method in ("_check_dependencies", "_detect_device", "_ensure_ffmpeg"):
        monkeypatch.setattr(main_window.MainWindow, method, lambda self: None)
    ok_file = tmp_path / "ok.mp3"
    ok_file.write_bytes(b"mp3")

    def fake_resolve(inputs, api_base, api_key, log=None):
        return [
            {"kind": "error", "title": "https://v.douyin.com/bad/",
             "tooltip": "https://v.douyin.com/bad/", "error": "该抖音视频不存在或无法访问"},
            {"kind": "douyin", "title": "作品", "tooltip": "作品", "id": "1",
             "audio": {"url_list": ["https://cdn.example.com/a.mp3"]}},
        ]

    def fake_download(task, dest_dir, **kwargs):
        if task["kind"] == "error":
            raise RuntimeError(task["error"])
        return ok_file

    monkeypatch.setattr(main_window.link_audio, "resolve_inputs", fake_resolve)
    monkeypatch.setattr(main_window.link_audio, "download_task", fake_download)
    monkeypatch.setattr(main_window, "LINK_DOWNLOAD_DIR", tmp_path / "dl")
    window = main_window.MainWindow()
    try:
        txt = tmp_path / "links.txt"
        txt.write_text(
            "https://v.douyin.com/bad/\nhttps://v.douyin.com/good/\n",
            encoding="utf-8",
        )
        window._on_files_dropped([str(txt)])
        for _ in range(500):
            if not window.link_jobs:
                break
            QTest.qWait(10)
        assert not window.link_jobs
        assert window.batch_queue[0]["status"] == "error"
        assert window.batch_queue[0]["path"] is None
        assert "不存在或无法访问" in window.batch_queue[0]["detail"]
        assert window.batch_queue[1]["status"] == "pending"
        assert window.batch_queue[1]["path"] == ok_file.resolve()
        assert "成功 1，失败 1" in window.status_label.text()
        assert window.btn_start.isEnabled()
        card = window.batch_list.itemWidget(window.batch_list.item(0))
        assert "不存在或无法访问" in card.status_label.full_text
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def test_main_window_link_input_stays_editable_for_next_task(tmp_path, monkeypatch):
    import threading
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    import gui.main_window as main_window

    app = QApplication.instance() or QApplication([])
    for method in ("_check_dependencies", "_detect_device", "_ensure_ffmpeg"):
        monkeypatch.setattr(main_window.MainWindow, method, lambda self: None)
    gate = threading.Event()
    started = threading.Event()
    calls = []

    def fake_resolve(inputs, api_base, api_key, log=None):
        value = inputs[0]
        return [{"kind": "douyin", "title": value, "tooltip": value, "id": value,
                 "audio": {"url_list": ["https://cdn.example.com/a.mp3"]}}]

    def fake_download(task, dest_dir, **kwargs):
        index = len(calls) + 1
        calls.append(task["id"])
        if index == 1:
            started.set()
            gate.wait(5)
        path = tmp_path / f"clip-{index}.mp3"
        path.write_bytes(b"mp3")
        return path

    monkeypatch.setattr(main_window.link_audio, "resolve_inputs", fake_resolve)
    monkeypatch.setattr(main_window.link_audio, "download_task", fake_download)
    window = main_window.MainWindow()
    try:
        window.link_input.setText("https://v.douyin.com/first/")
        window.extract_link()
        assert started.wait(2)
        assert window.link_input.isEnabled()
        assert window.btn_extract_link.isEnabled()
        assert window.link_input.text() == ""

        window.link_input.setText("https://v.douyin.com/second/")
        window.extract_link()
        assert len(window.link_jobs) == 2
        gate.set()
        for _ in range(500):
            if not window.link_jobs:
                break
            QTest.qWait(10)
        assert not window.link_jobs
        assert sorted(entry["path"] for entry in window.batch_queue) == sorted([
            (tmp_path / "clip-1.mp3").resolve(), (tmp_path / "clip-2.mp3").resolve(),
        ])
        assert all(entry["status"] == "pending" for entry in window.batch_queue)
    finally:
        gate.set()
        window.close()
        window.deleteLater()
        app.processEvents()


def test_extract_inputs_supports_links_and_douyin_usernames():
    text = "\n".join([
        "第一首 https://v.douyin.com/aaa/",
        "抖音号：88308684735",
        "88308684736",
        "随便一句普通文本",
        "hello",
        "https://www.douyin.com/user/MS4wLjABAAAAxyz",
        "重复 https://v.douyin.com/aaa/",
        "抖音号：abc_def",
    ])
    assert link_audio.extract_inputs(text) == [
        "https://v.douyin.com/aaa/",
        "88308684735",
        "88308684736",
        "https://www.douyin.com/user/MS4wLjABAAAAxyz",
        "abc_def",
    ]


def test_fetch_user_works_posts_target_and_count(monkeypatch):
    import json as json_module
    import urllib.request

    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return json_module.dumps({"code": 200, "msg": "解析成功", "data": {
                "author": {"name": "作者", "username": "88308684735"},
                "works": [{"id": "1", "title": "作品", "audio": {"url": "https://cdn/a.mp3"}}],
            }}).encode("utf-8")

    def fake_urlopen(request, timeout=0):
        captured["url"] = request.full_url
        captured["body"] = json_module.loads(request.data.decode("utf-8"))
        return FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    data = link_audio.fetch_user_works(
        "88308684735", "https://videoanalysis.api.nestlone.com", "vpa_test", count=5
    )
    assert data["works"][0]["id"] == "1"
    assert captured == {
        "url": "https://videoanalysis.api.nestlone.com/api/user/works",
        "body": {"target": "88308684735", "count": 5},
    }


def test_parse_works_batch_orders_results(monkeypatch):
    import json as json_module
    import urllib.request

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return json_module.dumps({"code": 200, "msg": "ok", "data": {"results": [
                {"index": 1, "code": 404, "msg": "未找到音频直链", "data": {}},
                {"index": 0, "code": 200, "msg": "解析成功", "data": {"id": "1"}},
            ]}}).encode("utf-8")

    def fake_urlopen(request, timeout=0):
        body = json_module.loads(request.data.decode("utf-8"))
        assert body["urls"] == ["u1", "u2"]
        return FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    results = link_audio.parse_works_batch(
        ["u1", "u2"], "https://videoanalysis.api.nestlone.com", "vpa_test"
    )
    assert [r["code"] for r in results] == [200, 404]
    assert results[0]["data"] == {"id": "1"}


def test_resolve_inputs_handles_work_link_and_username(monkeypatch):
    work = {"id": "1", "title": "作品一", "audio": {"url": "https://cdn/1.mp3"}}
    user_works = {
        "author": {"name": "作者", "username": "883"},
        "total": 1, "has_more": False,
        "works": [{"id": "2", "title": "作品二", "audio": {"url_list": ["https://cdn/2.mp3"]}}],
    }
    batch_calls = []
    monkeypatch.setattr(
        link_audio, "parse_works_batch",
        lambda urls, api_base, api_key: batch_calls.append(urls) or [
            {"code": 200, "msg": "解析成功", "data": work}
        ],
    )
    user_calls = []
    monkeypatch.setattr(
        link_audio, "fetch_user_works",
        lambda target, api_base, api_key, count=50: user_calls.append((target, count)) or user_works,
    )
    tasks = link_audio.resolve_inputs(
        ["https://www.douyin.com/video/1", "88308684735"], "", "vpa_test", count=3,
    )
    assert batch_calls == [["https://www.douyin.com/video/1"]]
    assert user_calls == [("88308684735", 3)]
    assert [(task["kind"], task["title"], task["id"]) for task in tasks] == [
        ("douyin", "作品一", "1"), ("douyin", "作品二", "2"),
    ]


def test_resolve_inputs_routes_homepage_link_to_user_works(monkeypatch):
    called = []
    monkeypatch.setattr(link_audio, "parse_works_batch",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("batch used")))
    monkeypatch.setattr(
        link_audio, "fetch_user_works",
        lambda target, api_base, api_key, count=50: called.append(target) or {
            "author": {"name": "作者"}, "works": [],
        },
    )
    tasks = link_audio.resolve_inputs(
        ["https://www.douyin.com/user/MS4wLjABAAAAxyz"], "", "vpa_test"
    )
    assert called == ["https://www.douyin.com/user/MS4wLjABAAAAxyz"]
    assert tasks[0]["kind"] == "error"
    assert "没有找到可下载的作品" in tasks[0]["error"]


def test_resolve_inputs_falls_back_to_user_works_for_short_link(monkeypatch):
    monkeypatch.setattr(link_audio, "parse_works_batch", lambda *a, **k: [
        {"code": 400, "msg": "未在文本中识别到有效链接", "data": {}}
    ])
    monkeypatch.setattr(link_audio, "fetch_user_works", lambda *a, **k: {
        "author": {"name": "作者"},
        "works": [{"id": "9", "title": "主页作品", "audio": {"url": "https://cdn/9.mp3"}}],
    })
    tasks = link_audio.resolve_inputs(["https://v.douyin.com/abc/"], "", "vpa_test")
    assert len(tasks) == 1 and tasks[0]["id"] == "9"


def test_resolve_inputs_routes_other_sites_to_ytdlp(monkeypatch):
    tasks = link_audio.resolve_inputs(
        ["https://www.bilibili.com/video/BV1ab"], "", "vpa_test"
    )
    assert tasks == [{
        "kind": "ytdlp",
        "title": "https://www.bilibili.com/video/BV1ab",
        "tooltip": "https://www.bilibili.com/video/BV1ab",
        "url": "https://www.bilibili.com/video/BV1ab",
    }]


def test_download_task_douyin_downloads_from_task_audio(tmp_path, monkeypatch):
    task = {"kind": "douyin", "title": "测试 作品", "id": "42",
            "audio": {"url_list": ["https://cdn.example.com/a.mp3"]}}

    def fake_download(url, target, on_progress):
        on_progress(40)
        target.write_bytes(b"mp3")

    monkeypatch.setattr(link_audio, "_download_audio_file", fake_download)
    progress = []
    path = link_audio.download_task(task, tmp_path, progress=progress.append)
    assert path.name == "测试 作品 [42].mp3"
    assert path.read_bytes() == b"mp3"
    assert progress == [40, 100]


def test_download_task_error_raises(tmp_path):
    with pytest.raises(RuntimeError, match="不存在或无法访问"):
        link_audio.download_task(
            {"kind": "error", "error": "该抖音视频不存在或无法访问"}, tmp_path
        )


def test_main_window_start_enabled_while_extracting_and_queues_auto_start(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    import gui.main_window as main_window

    app = QApplication.instance() or QApplication([])
    for method in ("_check_dependencies", "_detect_device", "_ensure_ffmpeg"):
        monkeypatch.setattr(main_window.MainWindow, method, lambda self: None)
    window = main_window.MainWindow()
    try:
        entry = {"path": None, "url": "https://v.douyin.com/abc/", "title": "作品",
                 "status": "extracting", "result": "", "progress": 10, "detail": ""}
        window.batch_queue.append(entry)
        window.link_jobs[object()] = {"entries": {0: entry}, "errors": [], "last_name": ""}
        window._update_queue_ui()
        assert window.btn_start.isEnabled()
        window.start_analysis()
        assert window._auto_analyze is True
        assert "等待" in window.status_label.text()
    finally:
        window.link_jobs.clear()
        window.close()
        window.deleteLater()
        app.processEvents()


def test_maybe_auto_start_analysis_after_extraction(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    import gui.main_window as main_window

    app = QApplication.instance() or QApplication([])
    for method in ("_check_dependencies", "_detect_device", "_ensure_ffmpeg"):
        monkeypatch.setattr(main_window.MainWindow, method, lambda self: None)
    audio = tmp_path / "song.mp3"
    audio.write_bytes(b"mp3")
    window = main_window.MainWindow()
    try:
        started = []
        monkeypatch.setattr(window, "start_analysis", lambda: started.append(True))
        window.batch_queue.append({
            "path": audio, "title": "song", "status": "pending",
            "result": "", "progress": 0, "detail": "",
        })
        window._auto_analyze = True
        window._maybe_auto_start_analysis()
        assert started == [True]
        assert window._auto_analyze is False

        started.clear()
        window._auto_analyze = True
        window.batch_queue.clear()
        window._maybe_auto_start_analysis()
        assert started == []
        assert window._auto_analyze is False
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()
