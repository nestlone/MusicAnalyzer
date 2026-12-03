import json
import subprocess
import sys
from threading import Event

import pytest
from PySide6.QtCore import QElapsedTimer, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from app.result_index import DB_NAME, ResultIndex
from gui.results_list import ResultsListWindow


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    instance.setQuitOnLastWindowClosed(False)
    yield instance


@pytest.fixture
def windows(app):
    opened = []

    def create(root):
        window = ResultsListWindow(root)
        opened.append(window)
        window.show()
        assert QTest.qWaitForWindowExposed(window)
        return window

    yield create
    for window in opened:
        window._shutdown()
        window.close()
        window.deleteLater()
    app.processEvents()


def wait_until(predicate, timeout=10000):
    timer = QElapsedTimer()
    timer.start()
    while not predicate() and timer.elapsed() < timeout:
        QTest.qWait(10)
    assert predicate()


def write_result(root, folder, name):
    path = root / folder / "result.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"filename": name, "duration": 125.5,
                               "created_at": "2026-12-02T12:00:00+08:00",
                               "harmony": {"key": {"key": "C", "scale": "major"}},
                               "rhythm": {"global": {"tempo_bpm": 120}},
                               "lyrics": {"line_count": 24},
                               "story": {"confidence": "high"}}, ensure_ascii=False), encoding="utf-8")
    return path


def replace_search(window, text):
    QTest.mouseClick(window.search, Qt.MouseButton.LeftButton)
    QTest.keyClick(window.search, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    window.search.insert(text)


def test_visible_search_refresh_selection_and_reopen(tmp_path, windows, app):
    write_result(tmp_path, "one", "中文歌曲.wav")
    write_result(tmp_path, "two", "100% Pure.wav")
    write_result(tmp_path, "three", "under_score.wav")
    window = windows(tmp_path)
    wait_until(lambda: window.btn_refresh.isEnabled() and len(window.rows) == 3)
    assert app.platformName() == "windows"
    assert window.table.item(0, 2).text() == "02:05"
    replace_search(window, "%")
    wait_until(lambda: len(window.rows) == 1)
    assert window.table.item(0, 0).text() == "100% Pure.wav"
    replace_search(window, "_")
    wait_until(lambda: len(window.rows) == 1 and window.rows[0]["name"] == "under_score.wav")
    replace_search(window, "中文")
    wait_until(lambda: len(window.rows) == 1 and window.rows[0]["name"] == "中文歌曲.wav")
    replace_search(window, "no-match")
    wait_until(lambda: not window.rows)
    assert window.table.rowCount() == 0
    replace_search(window, "")
    wait_until(lambda: len(window.rows) == 3)
    rect = window.table.visualItemRect(window.table.item(1, 0))
    QTest.mouseClick(window.table.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    selected = window._selected_row()["result"]
    QTest.mouseClick(window.btn_refresh, Qt.MouseButton.LeftButton)
    wait_until(lambda: window.btn_refresh.isEnabled())
    wait_until(lambda: window._selected_row()["result"] == selected)
    screenshot = tmp_path / "results-list-windows.png"
    assert app.primaryScreen().grabWindow(int(window.winId())).save(str(screenshot))
    print(f"Visible Windows screenshot: {screenshot}")
    window.close()
    assert not window.isVisible() and window._thread.isRunning()
    window.show()
    assert QTest.qWaitForWindowExposed(window)
    QTest.mouseClick(window.btn_refresh, Qt.MouseButton.LeftButton)
    wait_until(lambda: window.btn_refresh.isEnabled() and len(window.rows) == 3)


def test_background_scan_remains_responsive_and_discards_old_root(tmp_path, windows, monkeypatch):
    old, new = tmp_path / "old", tmp_path / "new"
    write_result(old, "one", "old song")
    write_result(new, "two", "new song")
    entered, release = Event(), Event()
    original = ResultIndex.scan

    def delayed_scan(index, cancelled=None):
        if index.root == old:
            entered.set()
            if not release.wait(10):
                raise TimeoutError("test did not release background scan")
        return original(index, cancelled)

    monkeypatch.setattr(ResultIndex, "scan", delayed_scan)
    window = windows(old)
    try:
        wait_until(entered.is_set)
        responded = []
        QTimer.singleShot(0, lambda: responded.append(True))
        replace_search(window, "new")
        wait_until(lambda: bool(responded))
        window.set_output_root(new)
        stale = [{"result": old / "one" / "result.json"}]
        window._show_rows((0, window._revision), stale)
        assert window.rows == []
    finally:
        release.set()
    wait_until(lambda: window.btn_refresh.isEnabled() and len(window.rows) == 1)
    assert window.rows[0]["name"] == "new song"
    assert window.path_label.text() == str(new)


def test_corrupt_index_rebuild_and_invalid_result_are_visible(tmp_path, windows):
    write_result(tmp_path, "valid", "可恢复歌曲.wav")
    bad = write_result(tmp_path, "bad", "bad")
    bad.write_text("{broken JSON", encoding="utf-8")
    corrupt = b"not a SQLite database"
    (tmp_path / DB_NAME).write_bytes(corrupt)
    window = windows(tmp_path)
    wait_until(lambda: window.btn_rebuild.isEnabled())
    assert window.rows == [] and window.index_status.toolTip()

    def approve():
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, QMessageBox)
        QTest.mouseClick(dialog.button(QMessageBox.StandardButton.Yes), Qt.MouseButton.LeftButton)

    QTimer.singleShot(100, approve)
    QTest.mouseClick(window.btn_rebuild, Qt.MouseButton.LeftButton)
    wait_until(lambda: window.btn_rebuild.isEnabled() and len(window.rows) == 2)
    invalid = next(i for i, row in enumerate(window.rows) if row["diagnostic"])
    assert window.table.item(invalid, 9).text() == "读取失败"
    assert window.table.item(invalid, 10).toolTip()
    assert any(path.read_bytes() == corrupt for path in tmp_path.glob(DB_NAME + ".corrupt-*"))


def test_shutdown_interrupts_scan_and_is_repeatable(tmp_path, windows, monkeypatch):
    write_result(tmp_path, "one", "song")
    entered, pause = Event(), Event()

    def scan_until_cancelled(index, cancelled=None):
        entered.set()
        deadline = QElapsedTimer()
        deadline.start()
        while not cancelled() and deadline.elapsed() < 5000:
            pause.wait(0.001)
        assert cancelled()
        return {"complete": False, "errors": []}

    monkeypatch.setattr(ResultIndex, "scan", scan_until_cancelled)
    window = windows(tmp_path)
    wait_until(entered.is_set)
    window._shutdown()
    assert not window._thread.isRunning()
    window._shutdown()


def test_application_quit_stops_hidden_window_thread(tmp_path):
    write_result(tmp_path, "one", "song")
    script = """
import sys
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from gui.results_list import ResultsListWindow

app = QApplication([])
app.setQuitOnLastWindowClosed(False)
window = ResultsListWindow(sys.argv[1])
window.show()
QTimer.singleShot(100, window.close)
QTimer.singleShot(300, app.quit)
assert app.exec() == 0
assert not window._thread.isRunning()
print("application quit stopped index thread")
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "application quit stopped index thread" in result.stdout


def test_result_dynamic_tracks_structure_and_reload(tmp_path, app, monkeypatch):
    import wave
    from gui.result_window import ResultWindow, QMediaPlayer

    audio = tmp_path / "tone.wav"
    with wave.open(str(audio), "wb") as stream:
        stream.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        stream.writeframes(b"\x00\x00" * 24000)
    path = tmp_path / "result.json"
    path.write_text(json.dumps({
        "filename": "GUI integration", "duration": 3, "status": "partial",
        "prepare": {"mix_path": str(audio)},
        "separate": {"stems": {"vocals": str(audio), "unknown_track": str(audio)}},
        "instruments": {"status": "partial", "targets": [
            {"id": "vocals", "label": "人声", "path": str(audio), "status": "done", "role": "reference"},
            {"id": "failed", "path": str(audio), "status": "failed"}]},
        "structure": {"status": "done", "bpm": 120, "beats": [0, 1], "downbeats": [0],
                      "beat_positions": [1, 2], "segments": [{"start": 1, "end": 3, "label": "主歌"}]},
        "lyrics": {"lines": [{"start": 1.2, "end": 2, "text": "测试"}]}
    }), encoding="utf-8")
    window = ResultWindow(path)
    try:
        window.show()
        assert QTest.qWaitForWindowExposed(window)
        assert "unknown_track" in window.stem_rows
        references = [key for key in window.stems if key.startswith("instruments:")]
        assert len(references) == 1 and references[0] != "vocals"
        assert "参考" in window.stem_labels[references[0]]
        assert window.segments_table.item(0, 2).text() == "主歌"
        calls = []
        original = window.play_stem
        monkeypatch.setattr(window, "play_stem", lambda name, **kw: calls.append((name, kw)))
        window._play_lyric_row(0, 0)
        window.tabs.setCurrentWidget(window.structure_tab)
        app.processEvents()
        rect = window.segments_table.visualItemRect(window.segments_table.item(0, 2))
        QTest.mouseClick(window.segments_table.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
        assert calls == [("vocals", {"seconds": 1.2}), (window._mix_id, {"seconds": 1})]
        window.tabs.setCurrentWidget(window.structure_tab)
        app.processEvents()
        QTest.mouseClick(window.structure_timeline, Qt.MouseButton.LeftButton, pos=window.structure_timeline.rect().center())
        assert calls[-1][0] == window._mix_id
        assert calls[-1][1]["seconds"] == pytest.approx(1.5, abs=0.02)
        assert "mix" not in window.stems
        monkeypatch.setattr(window, "play_stem", original)
        if window.player is not None:
            window.play_stem("vocals", seconds=1.2)
            wait_until(lambda: window._pending_seek is None)
            assert window.player.position() >= 1100
            window.load_result(path)
            assert window.player.source().isEmpty()
            assert window.player.playbackState() == QMediaPlayer.PlaybackState.StoppedState
        app.processEvents()
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def test_help_menu_version_and_contact_dialogs(tmp_path, app, monkeypatch):
    from PySide6.QtCore import QVersionNumber
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QMenu
    from gui.help_dialogs import _parse_version, _read_local_version
    from gui.main_window import MainWindow

    assert _parse_version("0.10.0") == QVersionNumber(0, 10, 0)
    assert QVersionNumber.compare(_parse_version("0.10.0"), _parse_version("0.9.0")) > 0
    assert _parse_version("v0.3.1", allow_prefix=True) == QVersionNumber(0, 3, 1)
    assert _parse_version("v0.3.1") is None
    assert _parse_version("0.3.1-beta") is None
    (tmp_path / "VERSION").write_text("0.3.0\n", encoding="utf-8")
    assert _read_local_version(tmp_path) == ("0.3.0", QVersionNumber(0, 3, 0))

    for method in ("_check_dependencies", "_detect_device", "_ensure_ffmpeg"):
        monkeypatch.setattr(MainWindow, method, lambda self: None)
    window = MainWindow()
    try:
        window.show()
        assert QTest.qWaitForWindowExposed(window)
        help_menu = next(menu for menu in window.menuBar().findChildren(QMenu) if menu.title() == "帮助")
        assert [action.text() for action in help_menu.actions()] == ["关于", "版本信息…", "联系我们…"]
        window.show_version_info()
        version = window.version_dialog
        assert version.current_label.text() == "当前版本：0.3.1"
        assert version._reply is None
        window.show_version_info()
        assert window.version_dialog is version
        version.close()
        app.processEvents()
        assert window.version_dialog is None

        opened = []
        monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()) or True)
        window.show_contact()
        contact = window.contact_dialog
        assert contact.email_label.text() == "nestlone@nestlone.com"
        contact.copy_email()
        assert app.clipboard().text() == "nestlone@nestlone.com"
        contact.open_email()
        assert opened == ["mailto:nestlone@nestlone.com"]
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def test_gui_settings_stage_defaults_and_save(app, monkeypatch):
    from gui.settings_dialog import SettingsDialog
    import gui.settings_dialog as settings
    saved = []
    monkeypatch.setattr(settings, "save_config", lambda cfg: saved.append(cfg))
    dialog = SettingsDialog({"soniox": {}, "llm": {}, "pipeline": {}})
    assert dialog.enable_instruments.isChecked()
    assert dialog.enable_structure.isChecked()
    dialog.enable_instruments.setChecked(False)
    dialog.model_python.setText(sys.executable)
    dialog._save()
    assert saved[0]["pipeline"]["enable_instruments"] is False
    assert saved[0]["pipeline"]["enable_structure"] is True
    assert saved[0]["pipeline"]["model_python"] == sys.executable
    dialog.deleteLater()


def test_gui_stage_order_and_partial_event(app, monkeypatch):
    from gui.main_window import MainWindow, STAGES
    for method in ("_check_dependencies", "_detect_device", "_ensure_ffmpeg"):
        monkeypatch.setattr(MainWindow, method, lambda self: None)
    window = MainWindow()
    try:
        assert [key for key, _ in STAGES] == ["prepare", "separate", "instruments", "asr", "structure", "rhythm", "harmony", "melody", "emotion", "story"]
        window._handle_event(json.dumps({"type": "stage", "id": "instruments", "status": "blocked", "target_id": "piano", "progress": 0.5}))
        assert window._result_partial
        assert window.table.item(2, 1).text() == "受阻"
        assert "piano" in window.table.item(2, 3).text()
        window.batch_files = [__import__('pathlib').Path("song.wav")]
        window._finish_batch(success=True)
        assert "部分完成" in window.status_label.text()
    finally:
        window.close()
        window.deleteLater()
