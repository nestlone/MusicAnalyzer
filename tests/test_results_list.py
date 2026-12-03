import json
import subprocess
import sys
from pathlib import Path
from threading import Event

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, QElapsedTimer, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QTableWidget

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


def test_structure_display_merges_adjacent_segments_and_parses_arc_times():
    from gui.result_window import _fmt_timeline_time, _merged_structure_segments, _parse_time_range, _structure_label_zh

    source = [
        {"start": 1.5, "end": 2.0, "label": "verse"},
        {"start": 0.0, "end": 1.5, "label": "VERSE"},
        {"start": 2.0, "end": 2.4, "label": "主歌"},
        {"start": 2.5, "end": 3.0, "label": "chorus"},
        {"start": 3.2, "end": 3.5, "label": "chorus"},
        {"start": 3.5, "end": 4.0, "label": "unknown"},
    ]
    merged = _merged_structure_segments(source)

    assert merged == [
        {"start": 0.0, "end": 2.4, "label": "主歌"},
        {"start": 2.5, "end": 3.0, "label": "副歌"},
        {"start": 3.2, "end": 3.5, "label": "副歌"},
        {"start": 3.5, "end": 4.0, "label": "unknown"},
    ]
    assert source[0]["label"] == "verse"
    assert _structure_label_zh("pre-chorus") == "预副歌"
    assert _fmt_timeline_time(1.5) == "00:01.5"
    assert _parse_time_range("0:30–1:02") == (30.0, 62.0)
    assert _parse_time_range("2:03:04") == (7384.0, 7384.0)
    assert _parse_time_range("not a time") is None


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
                      "beat_positions": [1, 2], "segments": [
                          {"start": 0, "end": 1.5, "label": "verse"},
                          {"start": 1.5, "end": 2.3, "label": "VERSE"},
                          {"start": 2.3, "end": 3, "label": "chorus"}]},
        "story": {
            "emotional_arc": [
                {"time": "0:00", "emotion": "平静", "valence": 0.2, "arousal": 0.3},
                {"time": "0:03", "emotion": "高涨", "valence": 0.8, "arousal": 0.7}],
            "narrative_arc": [
                {"section": "开端", "time": "0:00-0:01", "content": "故事开始"},
                {"section": "转折", "time": "0:01-0:03", "content": "情绪发生变化"}]},
        "lyrics": {"lines": [{"start": 1.2, "end": 2, "text": "测试"}]}
    }), encoding="utf-8")
    window = ResultWindow(path)
    try:
        window.show()
        assert QTest.qWaitForWindowExposed(window)
        window.tabs.setCurrentWidget(window.structure_tab)
        app.processEvents()
        screenshot = tmp_path / "song-timeline.png"
        assert app.primaryScreen().grabWindow(int(window.winId())).save(str(screenshot))
        print(f"Song timeline screenshot: {screenshot}")
        assert "unknown_track" in window.stem_rows
        references = [key for key in window.stems if key.startswith("instruments:")]
        assert len(references) == 1 and references[0] != "vocals"
        assert "参考" in window.stem_labels[references[0]]
        assert not window.structure_tab.findChildren(QTableWidget)
        assert window.structure_timeline.energy_envelope
        assert len(window.result["structure"]["segments"]) == 3
        assert window.result["structure"]["segments"][0]["label"] == "verse"
        assert len(window.structure_timeline.emotional_arc) == 2
        assert len(window.structure_timeline.narrative_arc) == 2
        timeline = window.structure_timeline
        assert timeline.boundary_times == [0.0, 1.0, 2.3, 3.0]
        timeline_left, _, timeline_width = timeline._plot()
        boundary_x = {timeline._time_x(value, timeline_left, timeline_width)
                      for value in timeline.boundary_times}
        segment_x = {timeline._time_x(value, timeline_left, timeline_width)
                     for segment in window.display_segments
                     for value in (segment["start"], segment["end"])}
        assert segment_x <= boundary_x
        structure_hints = [label for label in window.structure_tab.findChildren(QLabel)
                           if "情绪曲线为模型估计" in label.text()]
        assert len(structure_hints) == 1
        assert "点击图谱" in structure_hints[0].text()
        assert window.btn_copy_result_path.isEnabled()
        QTest.mouseClick(window.btn_copy_result_path, Qt.MouseButton.LeftButton)
        assert app.clipboard().text() == str(path.resolve())
        hover_x = timeline._time_x(0.5, timeline_left, timeline_width)
        timeline.mouseMoveEvent(SimpleNamespace(position=lambda: QPoint(hover_x, 243)))
        assert "故事开始" in timeline.toolTip()
        timeline.mouseMoveEvent(SimpleNamespace(position=lambda: QPoint(hover_x, 50)))
        assert "主歌" in timeline.toolTip()
        calls = []
        original = window.play_stem
        monkeypatch.setattr(window, "play_stem", lambda name, **kw: calls.append((name, kw)))
        window._play_lyric_row(0, 0)
        window.tabs.setCurrentWidget(window.structure_tab)
        app.processEvents()
        left, _, width = window.structure_timeline._plot()
        segment_x = window.structure_timeline._time_x(0.5, left, width)
        QTest.mouseClick(window.structure_timeline, Qt.MouseButton.LeftButton, pos=QPoint(segment_x, 50))
        assert calls[-1] == (window._mix_id, {"seconds": pytest.approx(0.5, abs=0.02)})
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
        alternate_path = tmp_path / "alternate" / "result.json"
        alternate_path.parent.mkdir()
        alternate_path.write_text(json.dumps({"filename": "Alternate"}), encoding="utf-8")
        window.load_result(alternate_path)
        QTest.mouseClick(window.btn_copy_result_path, Qt.MouseButton.LeftButton)
        assert app.clipboard().text() == str(alternate_path.resolve())
        app.processEvents()
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def test_story_disclaimer_stays_fixed_and_legacy_report_is_cleaned(tmp_path, app):
    from gui.result_window import ResultWindow

    path = tmp_path / "result.json"
    path.write_text(json.dumps({
        "filename": "Story test", "duration": 0,
        "story": {"one_sentence": "A supported reading.", "confidence": "high"},
    }), encoding="utf-8")
    report_dir = tmp_path / "story"
    report_dir.mkdir()
    (report_dir / "report.md").write_text(
        "# Report\n\n## 故事概要\n正文保留。\n\n"
        "## 置信度\nhigh\n\n## 局限\n旧局限\n\n## 声明\n旧声明\n",
        encoding="utf-8",
    )
    window = ResultWindow(path)
    try:
        window.show()
        assert QTest.qWaitForWindowExposed(window)
        assert "故事置信度" not in [label.text() for label in window.overview_tab.findChildren(QLabel)]
        assert "正文保留" in window.story_view.toPlainText()
        assert "置信度" not in window.story_view.toPlainText()
        assert "旧局限" not in window.story_view.toPlainText()
        assert "旧声明" not in window.story_view.toPlainText()
        assert window.disclaimer_label.text() == "以上为基于歌词文本与音频特征的解读，不代表作者真实经历。"
        window.tabs.setCurrentWidget(window.raw_tab)
        app.processEvents()
        assert window.disclaimer_label.isVisible()

        path.write_text(json.dumps({
            "filename": "Story test", "duration": 0,
            "story": {"status": "failed", "error": "invalid JSON"},
        }), encoding="utf-8")
        window.load_result(path)
        assert "故事分析失败" in window.story_view.toPlainText()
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
        assert version.current_label.text() == f"当前版本：{(Path(__file__).resolve().parents[1] / 'VERSION').read_text(encoding='utf-8-sig').strip()}"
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


def test_main_splitter_sizes_restore_and_invalid_state_falls_back(tmp_path, app, monkeypatch):
    from PySide6.QtCore import QSettings
    import gui.main_window as main_window

    settings_path = tmp_path / "ui.ini"
    monkeypatch.setattr(
        main_window, "QSettings",
        lambda: QSettings(str(settings_path), QSettings.Format.IniFormat),
    )
    for method in ("_check_dependencies", "_detect_device", "_ensure_ffmpeg"):
        monkeypatch.setattr(main_window.MainWindow, method, lambda self: None)

    first = main_window.MainWindow()
    try:
        first.show()
        assert QTest.qWaitForWindowExposed(first)
        default_sizes = first.main_splitter.sizes()
        assert abs(default_sizes[0] / sum(default_sizes) - 710 / 1210) < 0.01
        first.main_splitter.setSizes([900, 300])
        first._save_splitter_state()
        saved_sizes = first.main_splitter.sizes()
    finally:
        first.close()
        first.deleteLater()
        app.processEvents()

    second = main_window.MainWindow()
    try:
        second.show()
        assert QTest.qWaitForWindowExposed(second)
        assert second.main_splitter.sizes() == saved_sizes
    finally:
        second.close()
        second.deleteLater()
        app.processEvents()

    QSettings(str(settings_path), QSettings.Format.IniFormat).setValue(
        "ui/main_splitter_state", b"invalid"
    )
    third = main_window.MainWindow()
    try:
        third.show()
        assert QTest.qWaitForWindowExposed(third)
        assert third.main_splitter.sizes() == default_sizes
    finally:
        third.close()
        third.deleteLater()
        app.processEvents()


def test_gui_settings_stage_defaults_and_save(app, monkeypatch):
    from gui.settings_dialog import SettingsDialog
    import gui.settings_dialog as settings
    saved = []
    monkeypatch.setattr(settings, "save_config", lambda cfg: saved.append(cfg))
    dialog = SettingsDialog({"soniox": {}, "llm": {}, "pipeline": {}})
    assert dialog.llm_max_tokens.value() == 50000
    assert dialog.enable_structure.isChecked()
    dialog.model_python.setText(sys.executable)
    dialog._save()
    assert saved[0]["pipeline"]["enable_structure"] is True
    assert saved[0]["pipeline"]["model_python"] == sys.executable
    dialog.deleteLater()


def test_main_window_song_queue_progress_results_and_log_path(tmp_path, app, monkeypatch):
    from gui.main_window import MainWindow

    for method in ("_check_dependencies", "_detect_device", "_ensure_ffmpeg"):
        monkeypatch.setattr(MainWindow, method, lambda self: None)
    song = tmp_path / "song.wav"
    song.write_bytes(b"audio")
    window = MainWindow()
    opened = []
    try:
        monkeypatch.setattr(window, "open_result_viewer", lambda path=None: opened.append(path))
        window.show()
        assert QTest.qWaitForWindowExposed(window)
        window.add_files([str(song)])
        for index in range(30):
            extra_song = tmp_path / f"song-{index}.wav"
            extra_song.write_bytes(b"audio")
            window.add_files([str(extra_song)])
        assert window.batch_list.count() == 31
        assert not window.batch_group.isHidden()
        assert window.batch_list.verticalScrollMode() == window.batch_list.ScrollMode.ScrollPerPixel
        assert window.batch_list.verticalScrollBar().maximum() > 0
        assert window.batch_list.itemWidget(window.batch_list.item(0)).title_label.full_text == "song"
        assert window.batch_queue[0]["status"] == "pending"

        window._current_file = song
        window.batch_queue[0]["status"] = "running"
        window._set_stage_row("prepare", "running", 0.5, "处理中")
        card = window.batch_list.itemWidget(window.batch_list.item(0))
        assert card.progress.value == window.batch_queue[0]["progress"]
        assert card.progress.status == "running"
        assert card.progress.COLORS["done"] != card.progress.COLORS["error"]

        result = tmp_path / "result.json"
        result.write_text("{}", encoding="utf-8")
        window.batch_queue[0]["result"] = str(result)
        window._refresh_batch_table()
        assert card.open_button.isEnabled()
        card.open_button.click()
        assert opened == [str(result)]
        QTest.mouseDClick(card, Qt.MouseButton.LeftButton)
        assert opened[-1] == str(result)
        screenshot = tmp_path / "song-queue-cards.png"
        assert app.primaryScreen().grabWindow(int(window.winId())).save(str(screenshot))
        print(f"Song queue screenshot: {screenshot}")

        window.batch_list.setCurrentRow(1)
        window.remove_selected_batch()
        assert window.batch_list.count() == 30
        window.clear_batch()
        assert window.batch_list.count() == 0
        assert not window.btn_remove_batch.isEnabled()

        log_dir = tmp_path / "diagnostics"
        log_dir.mkdir()
        log_path = log_dir / ("run-20261203-000000-" + "a" * 32 + ".log")
        log_path.write_text("log", encoding="utf-8")
        window.log_path = log_path
        window._update_log_path_button()
        assert window.btn_copy_log.isEnabled()
        window.copy_log_path()
        assert app.clipboard().text() == str(log_path)
        window.log_path = None
        window._update_log_path_button()
        assert not window.btn_copy_log.isEnabled()
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def test_gui_stage_order_and_partial_event(app, monkeypatch):
    from gui.main_window import MainWindow, STAGES
    for method in ("_check_dependencies", "_detect_device", "_ensure_ffmpeg"):
        monkeypatch.setattr(MainWindow, method, lambda self: None)
    window = MainWindow()
    try:
        assert [key for key, _ in STAGES] == ["prepare", "separate", "asr", "structure", "rhythm", "harmony", "melody", "emotion", "story"]
        window._handle_event(json.dumps({"type": "stage", "id": "structure", "status": "blocked", "progress": 0.5}))
        assert window._result_partial
        assert window.table.item(3, 1).text() == "受阻"
        window.batch_files = [__import__('pathlib').Path("song.wav")]
        window._finish_batch(success=True)
        assert "部分完成" in window.status_label.text()
    finally:
        window.close()
        window.deleteLater()
