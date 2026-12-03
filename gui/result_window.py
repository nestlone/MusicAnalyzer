from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from gui.styles import APP_QSS

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

    MULTIMEDIA_AVAILABLE = True
except Exception:
    QAudioOutput = None
    QMediaPlayer = None
    MULTIMEDIA_AVAILABLE = False

STEM_LABELS = {
    "vocals": "人声",
    "drums": "鼓",
    "bass": "贝斯",
    "other": "其他乐器",
    "piano": "钢琴",
    "guitar": "吉他",
    "instrumental": "伴奏",
    "mix": "原曲",
}
STEM_ORDER = ["vocals", "drums", "bass", "other", "piano", "guitar", "instrumental", "mix"]
STAGE_LABELS = {
    "prepare": "预处理",
    "separate": "分轨",
    "instruments": "乐器参考轨",
    "asr": "歌词转写",
    "structure": "曲式结构",
    "rhythm": "节奏/节拍",
    "harmony": "调式/和弦",
    "melody": "旋律",
    "emotion": "情感",
    "story": "故事分析",
}


def _fmt_time(seconds) -> str:
    if seconds is None:
        return "--:--"
    seconds = max(0, int(float(seconds)))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def _fmt(value, digits=3) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


class WaveformWidget(QWidget):
    seekRequested = Signal(float)

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumHeight(120)
        self.peaks: np.ndarray | None = None
        self.duration = 0.0
        self.position_ratio = 0.0
        self.message = "选择轨道后显示波形"
        self.setSizePolicy(self.sizePolicy().horizontalPolicy(), self.sizePolicy().verticalPolicy())

    def load(self, path: str | Path) -> None:
        self.peaks = None
        self.duration = 0.0
        self.position_ratio = 0.0
        try:
            import soundfile as sf

            # Bounded preview: at most 128 * 512 frames, regardless of file size.
            # Sparse samples are a preview, not a full-file amplitude envelope.
            with sf.SoundFile(str(path)) as audio:
                self.duration = len(audio) / audio.samplerate if audio.samplerate else 0.0
                peaks = []
                for offset in np.linspace(0, max(0, len(audio) - 512), min(128, len(audio)), dtype=int):
                    audio.seek(int(offset))
                    y = audio.read(512, dtype="float32", always_2d=True).mean(axis=1)
                    if len(y):
                        peaks.append((y.min(), y.max()))
                self.peaks = np.asarray(peaks) if peaks else None
            self.message = "" if peaks else "音频为空"
            self.setToolTip("有界采样波形预览（非全文件峰值）")
        except Exception as exc:  # noqa: BLE001
            self.message = f"无法读取波形：{exc}"
        self.update()

    def set_position(self, ms: int) -> None:
        duration_ms = self.duration * 1000
        if duration_ms > 0:
            self.position_ratio = max(0.0, min(1.0, ms / duration_ms))
            self.update()

    def set_ratio(self, ratio: float) -> None:
        self.position_ratio = max(0.0, min(1.0, float(ratio)))
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)
        painter.setPen(QPen(QColor("#dfe4ef"), 1))
        painter.setBrush(QColor("#f4f6fb"))
        painter.drawRoundedRect(rect, 8, 8)

        if self.peaks is None or len(self.peaks) == 0:
            painter.setPen(QColor("#8a91a3"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.message)
            return

        width = max(1, rect.width())
        height = rect.height()
        mid = rect.top() + height / 2
        amp = height * 0.42
        played = QColor("#4b7bec")
        pending = QColor("#b8c7e8")
        for x in range(width):
            idx = min(len(self.peaks) - 1, int(x / width * len(self.peaks)))
            low, high = float(self.peaks[idx, 0]), float(self.peaks[idx, 1])
            y1 = mid - high * amp
            y2 = mid - low * amp
            painter.setPen(played if x / width <= self.position_ratio else pending)
            painter.drawLine(rect.left() + x, int(y1), rect.left() + x, int(y2))
        painter.setPen(QPen(QColor("#c9d2e4"), 1))
        painter.drawLine(rect.left(), int(mid), rect.right(), int(mid))

    def mousePressEvent(self, event) -> None:
        if self.peaks is None:
            return
        ratio = event.position().x() / max(1, self.width())
        self.seekRequested.emit(max(0.0, min(1.0, ratio)))


class StructureTimeline(QWidget):
    seekRequested = Signal(float)

    def __init__(self, segments, duration):
        super().__init__()
        self.segments = segments
        self.duration = max(float(duration or 0), max((float(s.get("end", 0)) for s in segments), default=0))
        self.setMinimumHeight(72)
        self.setToolTip("点击时间条，从原曲对应秒数播放")

    def paintEvent(self, event):
        painter = QPainter(self)
        for i, segment in enumerate(self.segments):
            start = float(segment.get("start", 0)) / (self.duration or 1)
            end = float(segment.get("end", 0)) / (self.duration or 1)
            x, width = int(start * self.width()), max(1, int((end - start) * self.width()))
            painter.fillRect(x, 8, width, 45, QColor.fromHsv((i * 53) % 360, 80, 235))
            painter.drawText(x + 3, 34, str(segment.get("label", "")))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.duration:
            self.seekRequested.emit(max(0., min(1., event.position().x() / max(1, self.width()))) * self.duration)


class StemRow(QFrame):
    playRequested = Signal(str)
    seekRequested = Signal(str, float)
    openRequested = Signal(str)

    def __init__(self, name: str, label: str, path: str) -> None:
        super().__init__()
        self.name = name
        self.path = path
        self.duration = 0.0
        self.setObjectName("StemRow")
        self.setProperty("active", "false")
        self.setStyleSheet(
            "QFrame#StemRow { background: #ffffff; border: 1px solid #e1e5ef; "
            "border-radius: 10px; } "
            "QFrame#StemRow[active=\"true\"] { border: 1px solid #4b7bec; "
            "background: #f7f9ff; }"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(8)

        name_label = QLabel(label)
        name_label.setFixedWidth(180)
        name_label.setWordWrap(True)
        name_label.setStyleSheet("font-weight: 600;")
        self.btn_play = QPushButton("播放")
        self.btn_play.setFixedWidth(70)
        self.btn_play.clicked.connect(lambda: self.playRequested.emit(self.name))
        self.waveform = WaveformWidget()
        self.waveform.setMinimumHeight(64)
        self.waveform.setMaximumHeight(78)
        self.waveform.seekRequested.connect(
            lambda ratio: self.seekRequested.emit(self.name, ratio)
        )
        self.time_label = QLabel("00:00 / --:--")
        self.time_label.setFixedWidth(120)
        self.btn_open = QPushButton("系统打开")
        self.btn_open.setFixedWidth(90)
        self.btn_open.clicked.connect(lambda: self.openRequested.emit(self.name))

        layout.addWidget(name_label)
        layout.addWidget(self.btn_play)
        layout.addWidget(self.waveform, 1)
        layout.addWidget(self.time_label)
        layout.addWidget(self.btn_open)

    def load_waveform(self) -> None:
        self.waveform.load(self.path)
        self.duration = self.waveform.duration
        self.time_label.setText(f"00:00 / {_fmt_time(self.duration)}")

    def set_active(self, active: bool) -> None:
        self.setProperty("active", "true" if active else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    def set_playing(self, playing: bool) -> None:
        self.btn_play.setText("暂停" if playing else "播放")

    def set_position(self, ms: int) -> None:
        self.waveform.set_position(ms)
        duration = self.duration or self.waveform.duration
        self.time_label.setText(
            f"{_fmt_time(ms / 1000)} / {_fmt_time(duration)}"
        )

    def reset_position(self) -> None:
        self.waveform.set_ratio(0)
        duration = self.duration or self.waveform.duration
        self.time_label.setText(f"00:00 / {_fmt_time(duration)}")


class ResultWindow(QMainWindow):
    def __init__(self, result_path: str | Path | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("分析结果")
        self.resize(1180, 780)
        self.setStyleSheet(APP_QSS)
        self.result: dict = {}
        self.workdir = Path(".")
        self.result_path = Path(".")
        self.stems: dict[str, str] = {}
        self.lyric_lines: list[dict] = []
        self.stem_rows: dict[str, StemRow] = {}
        self.active_stem: str | None = None
        self._pending_seek: tuple[str, float] | None = None
        self._pending_waveforms: list[str] = []
        self.player = None
        self.audio_output = None

        self._build_ui()
        self._init_player()
        if result_path:
            self.load_result(result_path)

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(14, 12, 14, 10)

        header = QHBoxLayout()
        self.title_label = QLabel("分析结果")
        self.title_label.setObjectName("Title")
        self.path_label = QLabel("")
        self.path_label.setObjectName("Hint")
        btn_output = QPushButton("打开输出目录")
        btn_output.clicked.connect(self.open_output)
        btn_json = QPushButton("打开 result.json")
        btn_json.clicked.connect(self.open_json)
        header.addWidget(self.title_label)
        header.addSpacing(12)
        header.addWidget(self.path_label, 1)
        header.addWidget(btn_output)
        header.addWidget(btn_json)
        layout.addLayout(header)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)

        self.overview_tab = QWidget()
        self.player_tab = QWidget()
        self.lyrics_tab = QWidget()
        self.rhythm_tab = QWidget()
        self.harmony_tab = QWidget()
        self.melody_tab = QWidget()
        self.emotion_tab = QWidget()
        self.story_tab = QWidget()
        self.raw_tab = QWidget()

        self.tabs.addTab(self.overview_tab, "概览")
        self.tabs.addTab(self.player_tab, "分轨与播放")
        self.tabs.addTab(self.lyrics_tab, "歌词")
        self.structure_tab = QWidget()
        self.tabs.addTab(self.structure_tab, "曲式结构")
        self.tabs.addTab(self.rhythm_tab, "节奏/节拍")
        self.tabs.addTab(self.harmony_tab, "调式/和弦")
        self.tabs.addTab(self.melody_tab, "旋律")
        self.tabs.addTab(self.emotion_tab, "情感")
        self.tabs.addTab(self.story_tab, "故事报告")
        self.tabs.addTab(self.raw_tab, "原始 JSON")

        self._build_player_tab()
        self._build_lyrics_tab()
        self._build_story_tab()

    def _build_player_tab(self) -> None:
        layout = QVBoxLayout(self.player_tab)
        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("当前："))
        self.now_label = QLabel("未选择")
        self.now_label.setStyleSheet("font-weight: 600;")
        toolbar.addWidget(self.now_label)
        toolbar.addSpacing(12)
        self.btn_stop_all = QPushButton("全部停止")
        self.btn_stop_all.clicked.connect(self.stop_playback)
        toolbar.addWidget(self.btn_stop_all)
        toolbar.addStretch(1)
        self.player_hint = QLabel("")
        self.player_hint.setObjectName("Hint")
        toolbar.addWidget(self.player_hint)
        toolbar.addWidget(QLabel("音量"))
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(80)
        self.volume.setFixedWidth(130)
        self.volume.valueChanged.connect(self._on_volume)
        toolbar.addWidget(self.volume)
        layout.addLayout(toolbar)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        container = QWidget()
        self.stem_layout = QVBoxLayout(container)
        self.stem_layout.setContentsMargins(0, 0, 0, 0)
        self.stem_layout.setSpacing(8)
        self.stem_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(container)
        layout.addWidget(scroll, 1)

        if not MULTIMEDIA_AVAILABLE:
            self.player_hint.setText("QtMultimedia 不可用，请用各轨的“系统打开”。")

    def _build_lyrics_tab(self) -> None:
        layout = QVBoxLayout(self.lyrics_tab)
        self.lyrics_table = QTableWidget(0, 5)
        self.lyrics_table.setHorizontalHeaderLabels(["#", "开始", "结束", "置信度", "歌词"])
        self.lyrics_table.verticalHeader().setVisible(False)
        self.lyrics_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.lyrics_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.lyrics_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.lyrics_table.setColumnWidth(0, 50)
        self.lyrics_table.setColumnWidth(1, 80)
        self.lyrics_table.setColumnWidth(2, 80)
        self.lyrics_table.setColumnWidth(3, 80)
        self.lyrics_table.cellDoubleClicked.connect(self._play_lyric_row)
        layout.addWidget(self.lyrics_table, 1)
        hint = QLabel("双击某一行会切换到“分轨与播放”，从该句开始播放人声。")
        hint.setObjectName("Hint")
        layout.addWidget(hint)

    def _build_story_tab(self) -> None:
        layout = QVBoxLayout(self.story_tab)
        row = QHBoxLayout()
        row.addStretch(1)
        btn_open_report = QPushButton("在外部打开 report.md")
        btn_open_report.clicked.connect(self.open_report_external)
        row.addWidget(btn_open_report)
        layout.addLayout(row)
        self.story_view = QTextBrowser()
        self.story_view.setOpenExternalLinks(True)
        self.story_view.setStyleSheet(
            "QTextBrowser { background: #ffffff; color: #1f2430; "
            "border: 1px solid #e1e5ef; border-radius: 10px; padding: 14px; "
            "font-family: 'Microsoft YaHei UI'; font-size: 13px; }"
        )
        layout.addWidget(self.story_view, 1)

    def _init_player(self) -> None:
        if not MULTIMEDIA_AVAILABLE:
            return
        try:
            self.player = QMediaPlayer(self)
            self.audio_output = QAudioOutput(self)
            self.player.setAudioOutput(self.audio_output)
            self.audio_output.setVolume(0.8)
            self.player.positionChanged.connect(self._on_position)
            self.player.durationChanged.connect(self._on_duration)
            self.player.mediaStatusChanged.connect(lambda _: self._apply_pending_seek())
            self.player.playbackStateChanged.connect(self._on_state)
            self.player.errorOccurred.connect(self._on_player_error)
        except Exception as exc:  # noqa: BLE001
            self.player = None
            self.player_hint.setText(f"播放器初始化失败：{exc}")

    def load_result(self, result_path: str | Path) -> None:
        path = Path(result_path).expanduser().resolve()
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or "filename" not in data and "stages" not in data:
            raise ValueError("不是 MusicAnalyzer 的 result.json")
        self.stop_playback()
        if self.player is not None:
            self.player.setSource(QUrl())
        self.result = data
        self.result_path = path
        self.workdir = Path(data.get("workdir") or path.parent)
        self.setWindowTitle(f"分析结果 · {data.get('filename', path.stem)}")
        self.title_label.setText(data.get("filename", path.stem))
        self.path_label.setText(str(path))
        self._populate_overview()
        self._populate_player()
        self._populate_lyrics()
        self._populate_structure()
        self._populate_rhythm()
        self._populate_harmony()
        self._populate_melody()
        self._populate_emotion()
        self._populate_story()
        self._populate_raw(data)

    def _prepare(self) -> dict:
        return self.result.get("prepare") or (self.result.get("stages") or {}).get("prepare") or {}

    def _separate(self) -> dict:
        return self.result.get("separate") or (self.result.get("stages") or {}).get("separate") or {}

    def _populate_overview(self) -> None:
        old = self.overview_tab.layout()
        if old is not None:
            QWidget().setLayout(old)
        layout = QVBoxLayout(self.overview_tab)

        harmony = self.result.get("harmony") or {}
        rhythm = self.result.get("rhythm") or {}
        lyrics = self.result.get("lyrics") or {}
        story = self.result.get("story") or {}
        emotion = (self.result.get("emotion") or {}).get("fused") or {}
        key = harmony.get("key") or {}

        grid = QGridLayout()
        rows = [
            ("结果状态", str(self.result.get("status") or "—")),
            ("文件", str(self.result.get("filename", "—"))),
            ("时长", _fmt_time(self.result.get("duration"))),
            ("分轨方式", str((self._separate() or {}).get("method", "—"))),
            ("调式", f"{key.get('key', '—')} {key.get('scale', '')}".strip()),
            ("BPM", _fmt((rhythm.get("global") or {}).get("tempo_bpm"), 1)),
            ("歌词行数", _fmt((lyrics or {}).get("line_count"))),
            ("情绪 valence", _fmt(emotion.get("valence"))),
            ("情绪 arousal", _fmt(emotion.get("arousal"))),
            ("情绪标签", "、".join(emotion.get("tags") or []) or "—"),
            ("故事置信度", story.get("confidence") or "—"),
        ]
        for row, (label, value) in enumerate(rows):
            key_label = QLabel(label)
            key_label.setObjectName("Hint")
            value_label = QLabel(value)
            value_label.setWordWrap(True)
            grid.addWidget(key_label, row, 0)
            grid.addWidget(value_label, row, 1)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)

        layout.addWidget(QLabel("<b>阶段状态</b>"))
        stages = self.result.get("stages") or {}
        table = QTableWidget(len(STAGE_LABELS), 3)
        table.setHorizontalHeaderLabels(["阶段", "状态", "说明"])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        table.setColumnWidth(0, 140)
        table.setColumnWidth(1, 100)
        for row, (stage_id, label) in enumerate(STAGE_LABELS.items()):
            payload = stages.get(stage_id, self.result.get(stage_id))
            if payload is None:
                status, detail = "未运行", ""
            elif isinstance(payload, dict) and payload.get("status") in ("partial", "blocked", "failed", "error"):
                status = {"partial": "部分完成", "blocked": "受阻", "failed": "失败", "error": "失败"}[payload["status"]]
                detail = str(payload.get("reason") or payload.get("error") or "")
            elif isinstance(payload, dict) and payload.get("error"):
                status, detail = "失败", str(payload.get("error"))
            elif isinstance(payload, dict) and payload.get("skipped"):
                status, detail = "跳过", str(payload.get("reason", ""))
            else:
                status, detail = "完成", ""
            table.setItem(row, 0, QTableWidgetItem(label))
            table.setItem(row, 1, QTableWidgetItem(status))
            detail_item = QTableWidgetItem(detail)
            detail_item.setToolTip(detail)
            table.setItem(row, 2, detail_item)
        table.resizeRowsToContents()
        layout.addWidget(table, 1)

    def _populate_player(self) -> None:
        self.stem_rows.clear()
        self.active_stem = None
        self._pending_seek = None
        self._pending_waveforms = []
        while self.stem_layout.count():
            item = self.stem_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()

        self.stems = {}
        prepare_mix = (self._prepare() or {}).get("mix_path")
        separate = self._separate() or {}
        for name, path in (separate.get("stems") or {}).items():
            if path and Path(path).exists():
                self.stems[name] = str(path)
        self.stem_labels = {name: STEM_LABELS.get(name, name) for name in self.stems}
        self._mix_id = "mix" if "mix" in self.stems else None
        if prepare_mix and Path(prepare_mix).exists():
            self._mix_id = "original:mix"
            self.stems[self._mix_id] = str(prepare_mix)
            self.stem_labels[self._mix_id] = "原曲"
        instruments = self.result.get("instruments") or (self.result.get("stages") or {}).get("instruments") or {}
        for index, target in enumerate(instruments.get("targets") or []):
            path = target.get("path")
            if target.get("status") != "done" or not path or not Path(path).exists():
                continue
            # Namespace + occurrence prevent canonical/reference or duplicate label collisions.
            name = f"instruments:{index}:{target.get('id', index)}"
            self.stems[name] = str(path)
            role = "参考，可与其他轨重叠" if target.get("role") == "reference" else "乐器目标"
            self.stem_labels[name] = f"{target.get('label') or target.get('id', index)}（{role}）"

        if not self.stems:
            self.now_label.setText("没有可用分轨")
            self.player_hint.setText("没有找到可播放的分轨文件。")
            return

        for name in sorted(self.stems, key=lambda key: (STEM_ORDER.index(key) if key in STEM_ORDER else len(STEM_ORDER))):
            row = StemRow(name, self.stem_labels[name], self.stems[name])
            row.setToolTip(f"ID: {name}\n{self.stem_labels[name]}\n{self.stems[name]}")
            row.playRequested.connect(self.play_stem)
            row.seekRequested.connect(self.seek_stem)
            row.openRequested.connect(self.open_stem_external)
            self.stem_layout.addWidget(row)
            self.stem_rows[name] = row
            self._pending_waveforms.append(name)
            if self.player is None:
                row.btn_play.setEnabled(False)
                row.btn_play.setToolTip("QtMultimedia 不可用，请使用系统打开")

        default = "vocals" if "vocals" in self.stems else next(iter(self.stems))
        self._set_active(default)
        QTimer.singleShot(0, self._load_next_waveform)

    def _load_next_waveform(self) -> None:
        while self._pending_waveforms:
            name = self._pending_waveforms.pop(0)
            row = self.stem_rows.get(name)
            if row is not None:
                row.load_waveform()
                break
        if self._pending_waveforms:
            QTimer.singleShot(10, self._load_next_waveform)
        else:
            self.player_hint.setText("")

    def _set_active(self, name: str) -> None:
        if name not in self.stem_rows:
            return
        self.active_stem = name
        for key, row in self.stem_rows.items():
            row.set_active(key == name)
        self.now_label.setText(self.stem_labels.get(name, name))

    def _active_row(self) -> StemRow | None:
        return self.stem_rows.get(self.active_stem) if self.active_stem else None

    def play_stem(self, name: str, seek_ratio: float | None = None, *, seconds: float | None = None) -> None:
        row = self.stem_rows.get(name)
        if row is None:
            return
        if self.player is None:
            _open_path(row.path)
            return
        source = QUrl.fromLocalFile(str(Path(row.path).resolve()))
        changing = self.player.source() != source
        if changing:
            self._pending_seek = None
            self.player.stop()
            self.player.setSource(QUrl())
        self._set_active(name)
        if seconds is not None:
            self._pending_seek = ("seconds", max(0., float(seconds)))
        elif seek_ratio is not None:
            self._pending_seek = ("ratio", max(0., min(1., float(seek_ratio))))
        if changing:
            self.player.setSource(source)
        if not changing and seconds is None and seek_ratio is None and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
            return
        self._apply_pending_seek()
        self.player.play()

    def _apply_pending_seek(self) -> None:
        if self.player is None or self._pending_seek is None:
            return
        row = self._active_row()
        if row is None or self.player.source() != QUrl.fromLocalFile(str(Path(row.path).resolve())):
            return
        if self.player.mediaStatus() not in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia):
            return
        kind, value = self._pending_seek
        duration = self.player.duration()
        if not duration:
            return
        self._pending_seek = None
        position = int(value * 1000) if kind == "seconds" else int(value * duration)
        self.player.setPosition(min(duration, position))


    def seek_stem(self, name: str, ratio: float) -> None:
        self.play_stem(name, seek_ratio=ratio)

    def _seek_row(self, row: StemRow, ratio: float) -> None:
        duration = self.player.duration() if self.player else 0
        if not duration:
            duration = int(row.duration * 1000)
        if duration:
            self.player.setPosition(int(max(0.0, min(1.0, ratio)) * duration))
            row.waveform.set_ratio(ratio)

    def stop_playback(self) -> None:
        if self.player is not None:
            self.player.stop()
        self._pending_seek = None
        for row in self.stem_rows.values():
            row.set_playing(False)
            row.reset_position()

    def _on_state(self, state) -> None:
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        for name, row in self.stem_rows.items():
            row.set_playing(playing and name == self.active_stem)

    def _on_duration(self, duration: int) -> None:
        row = self._active_row()
        if row is None:
            return
        if duration and not row.duration:
            row.duration = duration / 1000.0
        self._apply_pending_seek()
        row.set_position(self.player.position() if self.player else 0)

    def _on_position(self, position: int) -> None:
        row = self._active_row()
        if row is not None:
            row.set_position(position)

    def _on_volume(self, value: int) -> None:
        if self.audio_output is not None:
            self.audio_output.setVolume(value / 100)

    def _on_player_error(self, error, message) -> None:
        self.player_hint.setText(f"播放失败：{message or error}；可用“系统打开”。")

    def open_stem_external(self, name: str | None = None) -> None:
        target = name or self.active_stem
        if not target:
            return
        path = self.stems.get(target)
        if path:
            _open_path(path)

    def _populate_lyrics(self) -> None:
        lyrics = self.result.get("lyrics") or (self.result.get("stages") or {}).get("asr") or {}
        self.lyric_lines = lyrics.get("lines") or []
        self.lyrics_table.setRowCount(len(self.lyric_lines))
        for row, line in enumerate(self.lyric_lines):
            values = [
                str(row + 1),
                _fmt_time(line.get("start")),
                _fmt_time(line.get("end")),
                _fmt(line.get("confidence"), 3),
                str(line.get("text", "")),
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.lyrics_table.setItem(row, col, item)
        self.lyrics_table.resizeRowsToContents()

    def _play_lyric_row(self, row: int, column: int) -> None:
        if row < 0 or row >= len(self.lyric_lines):
            return
        start = float(self.lyric_lines[row].get("start") or 0)
        target = "vocals" if "vocals" in self.stem_rows else self._mix_id
        if target:
            self._play_seconds(target, start)

    def _play_seconds(self, target: str, seconds: float) -> None:
        self.tabs.setCurrentWidget(self.player_tab)
        self.play_stem(target, seconds=seconds)

    def _populate_structure(self) -> None:
        old = self.structure_tab.layout()
        if old is not None:
            QWidget().setLayout(old)
        layout = QVBoxLayout(self.structure_tab)
        structure = self.result.get("structure") or (self.result.get("stages") or {}).get("structure") or {}
        self.segments = structure.get("segments") or []
        summary = QLabel(f"状态：{structure.get('status', '未运行')}　BPM：{_fmt(structure.get('bpm'), 1)}　"
                         f"拍点：{len(structure.get('beats') or [])}　强拍：{len(structure.get('downbeats') or [])}　"
                         f"拍位：{len(structure.get('beat_positions') or [])}\n"
                         f"{structure.get('reason') or structure.get('error') or ''}")
        summary.setWordWrap(True)
        layout.addWidget(summary)
        self.structure_timeline = StructureTimeline(self.segments, self.result.get("duration"))
        self.structure_timeline.seekRequested.connect(self._play_structure_seconds)
        layout.addWidget(self.structure_timeline)
        self.segments_table = QTableWidget(len(self.segments), 3)
        self.segments_table.setHorizontalHeaderLabels(["开始", "结束", "片段"])
        self.segments_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.segments_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for row, segment in enumerate(self.segments):
            for col, value in enumerate((_fmt_time(segment.get("start")), _fmt_time(segment.get("end")), str(segment.get("label", "")))):
                self.segments_table.setItem(row, col, QTableWidgetItem(value))
        self.segments_table.cellClicked.connect(lambda row, col: self._play_structure_seconds(float(self.segments[row].get("start") or 0)))
        layout.addWidget(self.segments_table)
        layout.addWidget(QLabel("点击片段或时间条，在原曲中定位播放。" if self._mix_id else "原曲不可用，无法定位播放。"))

    def _play_structure_seconds(self, seconds: float) -> None:
        if self._mix_id:
            self._play_seconds(self._mix_id, seconds)


    def _populate_rhythm(self) -> None:
        old = self.rhythm_tab.layout()
        if old is not None:
            QWidget().setLayout(old)
        layout = QVBoxLayout(self.rhythm_tab)
        rhythm = self.result.get("rhythm") or {}
        stems = rhythm.get("stems") or {}
        global_info = rhythm.get("global") or {}
        table = QTableWidget(len(stems) + 1, 8)
        table.setHorizontalHeaderLabels(
            ["轨道", "BPM", "onset 数", "onset/秒", "拍点对齐", "切分", "速度稳定", "RMS p95(dB)"]
        )
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 8):
            table.setColumnWidth(col, 105)
        values = [("全曲", global_info.get("tempo_bpm"), None, None, None, None, None, None)]
        for name, data in stems.items():
            values.append(
                (
                    STEM_LABELS.get(name, name),
                    data.get("tempo_bpm"),
                    data.get("onset_count"),
                    data.get("onset_rate_per_sec"),
                    data.get("beat_aligned_ratio"),
                    data.get("syncopation_ratio"),
                    data.get("tempo_stability"),
                    data.get("rms_db_p95"),
                )
            )
        for row, row_values in enumerate(values):
            for col, value in enumerate(row_values):
                item = QTableWidgetItem(_fmt(value, 3) if col else str(value))
                table.setItem(row, col, item)
        layout.addWidget(table, 1)
        vocal = rhythm.get("vocal_rhythm")
        if vocal:
            text = QLabel(
                f"人声节奏：{vocal.get('line_count')} 句，"
                f"{vocal.get('units_per_sec')} 字/词每秒，"
                f"停顿占比 {vocal.get('pause_ratio')}，"
                f"平均句长 {vocal.get('avg_phrase_sec')} 秒"
            )
            text.setWordWrap(True)
            layout.addWidget(text)

    def _populate_harmony(self) -> None:
        old = self.harmony_tab.layout()
        if old is not None:
            QWidget().setLayout(old)
        layout = QVBoxLayout(self.harmony_tab)
        harmony = self.result.get("harmony") or {}
        key = harmony.get("key") or {}
        head = QLabel(
            f"<b>{key.get('key', '—')} {key.get('scale', '')}</b>　"
            f"方法：{harmony.get('method', '—')}　和弦段：{harmony.get('chord_count', '—')}"
        )
        layout.addWidget(head)
        progression = harmony.get("progression") or []
        prog_label = QLabel("进行：" + (" → ".join(progression[:60]) or "—"))
        prog_label.setWordWrap(True)
        layout.addWidget(prog_label)
        chords = harmony.get("chords") or []
        table = QTableWidget(min(len(chords), 2000), 3)
        table.setHorizontalHeaderLabels(["开始", "结束", "和弦"])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        table.setColumnWidth(0, 100)
        table.setColumnWidth(1, 100)
        for row, chord in enumerate(chords[:2000]):
            table.setItem(row, 0, QTableWidgetItem(_fmt_time(chord.get("start"))))
            table.setItem(row, 1, QTableWidgetItem(_fmt_time(chord.get("end"))))
            table.setItem(row, 2, QTableWidgetItem(str(chord.get("chord", ""))))
        layout.addWidget(table, 1)

    def _populate_melody(self) -> None:
        old = self.melody_tab.layout()
        if old is not None:
            QWidget().setLayout(old)
        layout = QVBoxLayout(self.melody_tab)
        melody = self.result.get("melody") or {}
        form = QFormLayout()
        rows = [
            ("来源轨", melody.get("source", "—")),
            ("平均音高", f"{_fmt(melody.get('pitch_mean_hz'), 1)} Hz"),
            ("中位音高", f"{_fmt(melody.get('pitch_median_hz'), 1)} Hz"),
            ("最低音高", f"{_fmt(melody.get('pitch_min_hz'), 1)} Hz"),
            ("最高音高", f"{_fmt(melody.get('pitch_max_hz'), 1)} Hz"),
            ("音域", f"{_fmt(melody.get('range_semitones'), 1)} 半音"),
            ("有声比例", _fmt(melody.get('voiced_ratio'), 3)),
            ("平均置信度", _fmt(melody.get('confidence_mean'), 3)),
        ]
        for label, value in rows:
            form.addRow(label, QLabel(str(value)))
        layout.addLayout(form)
        layout.addStretch(1)

    def _populate_emotion(self) -> None:
        old = self.emotion_tab.layout()
        if old is not None:
            QWidget().setLayout(old)
        layout = QVBoxLayout(self.emotion_tab)
        emotion = self.result.get("emotion") or {}
        sources = emotion.get("sources") or {}
        fused = emotion.get("fused") or {}
        rows = []
        music = sources.get("music") or {}
        rows.append(
            (
                "音频启发式",
                music.get("valence"),
                music.get("arousal"),
                "、".join(music.get("tags") or []),
                music.get("confidence"),
                music.get("note", "基于速度/调式/响度"),
            )
        )
        lyrics = sources.get("lyrics") or {}
        overall = lyrics.get("overall") or {}
        rows.append(
            (
                "歌词 LLM",
                overall.get("valence"),
                overall.get("arousal"),
                "、".join(overall.get("tags") or []),
                overall.get("confidence"),
                overall.get("reason") or ("未启用：" + str(lyrics.get("reason", ""))),
            )
        )
        voice = sources.get("audio") or {}
        rows.append(
            (
                "人声模型",
                voice.get("valence"),
                voice.get("arousal"),
                "、".join(voice.get("tags") or []),
                voice.get("confidence"),
                voice.get("note") or ("未启用：" + str(voice.get("reason", ""))),
            )
        )
        rows.append(
            (
                "融合",
                fused.get("valence"),
                fused.get("arousal"),
                "、".join(fused.get("tags") or []),
                "",
                "",
            )
        )
        table = QTableWidget(len(rows), 6)
        table.setHorizontalHeaderLabels(["来源", "Valence", "Arousal", "标签", "置信度", "说明"])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        for row, values in enumerate(rows):
            for col, value in enumerate(values):
                item = QTableWidgetItem(_fmt(value) if col in (1, 2) else str(value or ""))
                item.setToolTip(item.text())
                if row == len(rows) - 1:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                table.setItem(row, col, item)
        layout.addWidget(table, 1)

    def _populate_story(self) -> None:
        story = self.result.get("story") or {}
        report_path = self.workdir / "story" / "report.md"
        if report_path.exists():
            self.story_view.setMarkdown(report_path.read_text(encoding="utf-8"))
            return
        if story.get("error"):
            self.story_view.setPlainText(f"故事分析失败：\n{story['error']}")
            return
        if story.get("skipped"):
            self.story_view.setPlainText(f"故事分析未运行：{story.get('reason', '')}")
            return
        self.story_view.setPlainText(json.dumps(story, ensure_ascii=False, indent=2))

    def _populate_raw(self, data: dict) -> None:
        old = self.raw_tab.layout()
        if old is not None:
            QWidget().setLayout(old)
        layout = QVBoxLayout(self.raw_tab)
        editor = QPlainTextEdit()
        editor.setReadOnly(True)
        editor.setPlainText(json.dumps(data, ensure_ascii=False, indent=2))
        layout.addWidget(editor)
        self.raw_editor = editor

    def open_output(self) -> None:
        _open_path(self.workdir)

    def open_json(self) -> None:
        _open_path(self.result_path)

    def open_report_external(self) -> None:
        report = self.workdir / "story" / "report.md"
        if report.exists():
            _open_path(report)
        else:
            QMessageBox.information(self, "没有报告", "本次运行没有生成 report.md。")

    def closeEvent(self, event) -> None:
        if self.player is not None:
            self.player.stop()
        super().closeEvent(event)


def _open_path(path: str | Path) -> None:
    path = str(path)
    try:
        if os.name == "nt":
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception:
        pass
