from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QProcess, QProcessEnvironment, QRectF, QSize, Qt, QSettings, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QDragEnterEvent, QDropEvent, QFontMetrics, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app import ffmpeg_tools, link_audio
from app.config import CONFIG_PATH, load_config
from gui.help_dialogs import ContactDialog, VersionInfoDialog
from gui.settings_dialog import SettingsDialog
from gui.styles import APP_QSS

ROOT = Path(__file__).resolve().parent.parent
LINK_DOWNLOAD_DIR = ROOT / "downloads"
SUPPORTED = {
    ".wav",
    ".mp3",
    ".flac",
    ".m4a",
    ".aac",
    ".ogg",
    ".opus",
    ".wma",
    ".aiff",
    ".mp4",
    ".mkv",
    ".webm",
}

STAGES = [
    ("prepare", "预处理"),
    ("separate", "分轨"),
    ("asr", "歌词转写"),
    ("structure", "曲式结构"),
    ("rhythm", "节奏/节拍"),
    ("harmony", "调式/和弦"),
    ("melody", "旋律"),
    ("emotion", "情感"),
    ("story", "故事分析"),
]

STATUS_STYLE = {
    "partial": ("部分完成", "#b26a00"),
    "blocked": ("受阻", "#b26a00"),
    "failed": ("失败", "#b00020"),
    "pending": ("等待中", "#8a91a3"),
    "extracting": ("提取中", "#2f5fd0"),
    "running": ("运行中", "#2f5fd0"),
    "done": ("完成", "#1f8a4c"),
    "skipped": ("跳过", "#8a91a3"),
    "warning": ("警告", "#b26a00"),
    "error": ("失败", "#b00020"),
    "cancel": ("取消", "#8a91a3"),
}

class CircularProgressBar(QWidget):
    COLORS = {
        "pending": "#d6a500",
        "running": "#e0a000",
        "partial": "#e0a000",
        "blocked": "#e0a000",
        "warning": "#e0a000",
        "done": "#208a4c",
        "skipped": "#208a4c",
        "error": "#c62828",
        "failed": "#c62828",
        "cancel": "#c62828",
    }

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.value = 0
        self.status = "pending"
        self.setFixedSize(42, 42)
        self.setToolTip("等待中")

    def set_progress(self, value: int, status: str) -> None:
        self.value = max(0, min(100, int(value)))
        self.status = status
        self.setToolTip(f"{STATUS_STYLE.get(status, STATUS_STYLE['pending'])[0]} · {self.value}%")
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor(self.COLORS.get(self.status, self.COLORS["pending"]))
        pen = QPen(color, 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        rect = QRectF(5, 5, self.width() - 10, self.height() - 10)
        pen.setColor(QColor(color.red(), color.green(), color.blue(), 55))
        painter.setPen(pen)
        painter.drawArc(rect, 0, 360 * 16)
        pen.setColor(color)
        painter.setPen(pen)
        painter.drawArc(rect, 90 * 16, -int(360 * 16 * self.value / 100))
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, f"{self.value}%")


class ElidedLabel(QLabel):
    def __init__(self, text: str, parent=None) -> None:
        super().__init__(parent)
        self.full_text = text
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setToolTip(text)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self._update_elided_text()

    def set_full_text(self, text: str) -> None:
        self.full_text = text
        self.setToolTip(text)
        self._update_elided_text()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_elided_text()

    def _update_elided_text(self) -> None:
        self.setText(QFontMetrics(self.font()).elidedText(
            self.full_text, Qt.TextElideMode.ElideRight, max(0, self.width())
        ))


def queue_entry_title(entry: dict) -> str:
    path = entry.get("path")
    if isinstance(path, Path):
        return str(entry.get("title") or path.stem)
    return str(entry.get("title") or entry.get("url") or "链接")


class QueueSongCard(QFrame):
    clicked = Signal()
    doubleClicked = Signal()

    def __init__(self, entry: dict, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("SongQueueCard")
        self.setProperty("selected", False)
        self.setMouseTracking(True)
        self.setMinimumHeight(66)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 7, 9, 7)
        layout.setSpacing(9)

        details = QVBoxLayout()
        details.setContentsMargins(0, 0, 0, 0)
        details.setSpacing(3)
        self.title_label = ElidedLabel(queue_entry_title(entry))
        self.title_label.setObjectName("QueueSongTitle")
        self.status_label = ElidedLabel("")
        self.status_label.setObjectName("QueueSongStatus")
        details.addWidget(self.title_label)
        details.addWidget(self.status_label)
        layout.addLayout(details, 1)

        self.progress = CircularProgressBar()
        self.progress.setFixedSize(36, 36)
        layout.addWidget(self.progress)

        self.open_button = QPushButton("查看")
        self.open_button.setObjectName("QueueResultButton")
        self.open_button.setFixedWidth(54)
        self.open_button.clicked.connect(self._open_result)
        layout.addWidget(self.open_button)

        self.title_label.installEventFilter(self)
        self.status_label.installEventFilter(self)
        self.progress.installEventFilter(self)
        self.update_entry(entry)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.MouseButtonPress:
            self.clicked.emit()
        elif event.type() == QEvent.Type.MouseButtonDblClick:
            self.clicked.emit()
            self.doubleClicked.emit()
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            self.doubleClicked.emit()
        super().mouseDoubleClickEvent(event)

    def _open_result(self) -> None:
        self.clicked.emit()
        self.openRequested.emit(self.open_button.property("resultPath"))

    openRequested = Signal(str)

    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", selected)
        self.style().unpolish(self)
        self.style().polish(self)

    def update_entry(self, entry: dict) -> None:
        path = entry.get("path")
        self.title_label.set_full_text(queue_entry_title(entry))
        self.title_label.setToolTip(
            str(path) if isinstance(path, Path) else str(entry.get("url") or "")
        )
        status = entry.get("status", "pending")
        label, color = STATUS_STYLE.get(status, STATUS_STYLE["pending"])
        detail = str(entry.get("detail") or "").strip()
        self.status_label.set_full_text(f"{label} · {detail}" if detail else label)
        self.status_label.setStyleSheet(f"color: {color};")
        self.progress.set_progress(entry.get("progress", 0), status)
        result = entry.get("result") or ""
        self.open_button.setProperty("resultPath", result)
        self.open_button.setToolTip(result or "分析完成后可查看结果")
        self.open_button.setEnabled(bool(result and Path(result).is_file()))


class DropZone(QFrame):
    filesDropped = Signal(list)
    clicked = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("DropZone")
        self.setAcceptDrops(True)
        self.setMinimumHeight(110)
        layout = QVBoxLayout(self)
        label = QLabel(
            "<div style='font-size:20px;font-weight:600;'>拖拽音乐文件、文件夹或链接 TXT 到这里</div>"
            "<div style='margin-top:8px;color:#7a8194;'>可一次拖入多首，或点击选择文件</div>"
            "<div style='margin-top:6px;color:#9aa2b5;font-size:12px;'>"
            "wav / mp3 / flac / m4a / aac / ogg / opus / mp4 · 链接 TXT（一行一个链接）</div>"
        )
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(label)

    def _has_supported(self, event) -> bool:
        if not event.mimeData().hasUrls():
            return False
        for url in event.mimeData().urls():
            path = Path(url.toLocalFile())
            if path.is_dir():
                return True
            if path.is_file() and path.suffix.lower() in SUPPORTED | {".txt"}:
                return True
        return False

    def _supported_paths(self, event) -> list[str]:
        if not event.mimeData().hasUrls():
            return []
        found: list[str] = []
        for url in event.mimeData().urls():
            path = Path(url.toLocalFile())
            if path.is_file() and (path.suffix.lower() in SUPPORTED or path.suffix.lower() == ".txt"):
                found.append(str(path))
            elif path.is_dir():
                for child in path.rglob("*"):
                    if child.is_file() and child.suffix.lower() in SUPPORTED:
                        found.append(str(child))
        return found

    def _set_active(self, active: bool) -> None:
        self.setProperty("dragActive", "true" if active else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._has_supported(event):
            event.acceptProposedAction()
            self._set_active(True)
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        if self._has_supported(event):
            event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:
        self._set_active(False)

    def dropEvent(self, event: QDropEvent) -> None:
        paths = self._supported_paths(event)
        self._set_active(False)
        if paths:
            event.acceptProposedAction()
            self.filesDropped.emit(paths)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class FfmpegInstallThread(QThread):
    progress = Signal(int)
    log = Signal(str)
    done = Signal(bool, str)

    def run(self) -> None:
        try:
            ok = ffmpeg_tools.install(
                progress=self.progress.emit, log=self.log.emit
            )
            self.done.emit(ok, "" if ok else "未完成")
        except Exception as exc:  # noqa: BLE001
            self.done.emit(False, str(exc))


class LinkExtractThread(QThread):
    log = Signal(str)
    progress = Signal(int, int)
    task_added = Signal(int, str, str)
    task_done = Signal(int, bool, str, str)
    batch_done = Signal(int, int)

    def __init__(self, inputs: list[str], dest_dir: Path, *, api_base: str = "", api_key: str = "") -> None:
        super().__init__()
        self.inputs = list(inputs)
        self.dest_dir = dest_dir
        self.api_base = api_base
        self.api_key = api_key

    def run(self) -> None:
        succeeded = 0
        failed = 0
        try:
            tasks = link_audio.resolve_inputs(
                self.inputs, self.api_base, self.api_key, log=self.log.emit
            )
        except Exception as exc:  # noqa: BLE001
            message = str(exc).strip() or type(exc).__name__
            self.task_added.emit(0, self.inputs[0] if self.inputs else "链接", "")
            self.task_done.emit(0, False, "", message[:400])
            self.batch_done.emit(0, 1)
            return
        for index, task in enumerate(tasks):
            title = str(task.get("title") or task.get("url") or "链接")
            tooltip = str(task.get("tooltip") or title)
            self.task_added.emit(index, title, tooltip)
        for index, task in enumerate(tasks):
            self.progress.emit(index, 0)
            try:
                path = link_audio.download_task(
                    task, self.dest_dir,
                    progress=lambda percent, i=index: self.progress.emit(i, percent),
                    log=self.log.emit, api_base=self.api_base, api_key=self.api_key,
                )
            except Exception as exc:  # noqa: BLE001
                message = str(exc).strip() or type(exc).__name__
                failed += 1
                self.task_done.emit(index, False, "", message[:400])
            else:
                succeeded += 1
                self.task_done.emit(index, True, str(path), "")
        self.batch_done.emit(succeeded, failed)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.cfg = load_config()
        self.selected_file: Path | None = None
        self.result_path: Path | None = None
        self.report_path: Path | None = None
        self.workdir: Path | None = None
        self.log_path: Path | None = None
        self.running = False
        self._hf_endpoint: str | None = None
        self.result_window = None
        self._stdout_buf = ""
        self._stderr_buf = ""
        self._started_at = 0.0
        self.log_entries: list[dict] = []
        self.stage_progress = {stage_id: 0.0 for stage_id, _ in STAGES}
        self.batch_queue: list[dict] = []
        self.batch_files: list[Path] = []
        self.batch_index = 0
        self.batch_active = False
        self.batch_cancelled = False
        self._current_file: Path | None = None
        self._output_root: Path | None = None
        self._finished_handled = False
        self.ffmpeg_thread: FfmpegInstallThread | None = None
        self.ffmpeg_ready = False
        self.link_jobs: dict[LinkExtractThread, dict] = {}
        self._auto_analyze = False
        self.results_window = None
        self.version_dialog = None
        self.contact_dialog = None
        self._ui_settings = QSettings()
        self._splitter_save_timer = QTimer(self)
        self._splitter_save_timer.setSingleShot(True)
        self._splitter_save_timer.setInterval(250)
        self._splitter_save_timer.timeout.connect(self._save_splitter_state)

        self.setWindowTitle("Music Analyzer · 音乐分析流水线")
        self.resize(1240, 880)
        self.setStyleSheet(APP_QSS)
        self._build_ui()
        self._build_menu()

        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self._tick)

        self.process = QProcess(self)
        self.process.readyReadStandardOutput.connect(self._on_stdout)
        self.process.readyReadStandardError.connect(self._on_stderr)
        self.process.finished.connect(self._on_finished)
        self.process.errorOccurred.connect(self._on_process_error)

        self._log("INFO", "程序已启动")
        self._check_dependencies()
        self._detect_device()
        self._ensure_ffmpeg()

    def _schedule_splitter_save(self, *_args) -> None:
        self._splitter_save_timer.start()

    def _save_splitter_state(self) -> None:
        if hasattr(self, "main_splitter"):
            self._ui_settings.setValue("ui/main_splitter_state", self.main_splitter.saveState())

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        outer = QHBoxLayout(central)
        outer.setContentsMargins(14, 12, 14, 8)

        self.main_splitter = QSplitter(Qt.Orientation.Horizontal)
        outer.addWidget(self.main_splitter)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setSpacing(10)

        title = QLabel("音乐分析流水线")
        title.setObjectName("Title")
        hint = QLabel("分轨 · 歌词转写 · 每轨节奏 · 情感 · 故事分析")
        hint.setObjectName("Hint")
        left_layout.addWidget(title)
        left_layout.addWidget(hint)

        self.drop_zone = DropZone()
        self.drop_zone.filesDropped.connect(self._on_files_dropped)
        self.drop_zone.clicked.connect(self.choose_files)
        left_layout.addWidget(self.drop_zone)

        link_row = QHBoxLayout()
        link_row.setSpacing(8)
        self.link_input = QLineEdit()
        self.link_input.setObjectName("LinkInput")
        self.link_input.setPlaceholderText("粘贴抖音等视频链接或分享文本，自动提取音频")
        palette = self.link_input.palette()
        palette.setColor(QPalette.ColorRole.PlaceholderText, QColor("#9aa2b5"))
        self.link_input.setPalette(palette)
        self.link_input.setClearButtonEnabled(True)
        self.link_input.returnPressed.connect(self.extract_link)
        self.btn_extract_link = QPushButton("提取音频")
        self.btn_extract_link.setObjectName("LinkButton")
        self.btn_extract_link.setToolTip("识别分享文本中的链接，下载并提取音频到队列")
        self.btn_extract_link.clicked.connect(self.extract_link)
        link_row.addWidget(self.link_input, 1)
        link_row.addWidget(self.btn_extract_link)
        left_layout.addLayout(link_row)

        self.file_label = QLabel("未选择文件")
        self.file_label.setObjectName("Hint")
        left_layout.addWidget(self.file_label)

        pick_row = QHBoxLayout()
        self.btn_pick_files = QPushButton("选择文件（可多选）")
        self.btn_pick_files.clicked.connect(self.choose_files)
        self.btn_pick_folder = QPushButton("选择文件夹")
        self.btn_pick_folder.clicked.connect(self.choose_folder)
        pick_row.addWidget(self.btn_pick_files)
        pick_row.addWidget(self.btn_pick_folder)
        pick_row.addStretch(1)
        left_layout.addLayout(pick_row)

        controls = QHBoxLayout()
        self.btn_start = QPushButton("开始分析")
        self.btn_start.setObjectName("Primary")
        self.btn_start.setEnabled(False)
        self.btn_start.clicked.connect(self.start_analysis)
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setObjectName("Danger")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self.cancel_analysis)
        self.force_check = QCheckBox("强制重新分析")
        self.btn_settings = QPushButton("设置")
        self.btn_settings.clicked.connect(self.open_settings)
        controls.addWidget(self.btn_start)
        controls.addWidget(self.btn_cancel)
        controls.addWidget(self.force_check)
        controls.addStretch(1)
        controls.addWidget(self.btn_settings)
        left_layout.addLayout(controls)

        overall_row = QHBoxLayout()
        overall_row.addWidget(QLabel("总进度"))
        self.overall = QProgressBar()
        self.overall.setRange(0, 100)
        self.overall.setValue(0)
        self.overall.setFixedHeight(10)
        overall_row.addWidget(self.overall, 1)
        left_layout.addLayout(overall_row)

        self.table = QTableWidget(len(STAGES), 4)
        self.table.setHorizontalHeaderLabels(["阶段", "状态", "进度", "说明"])
        self.table.verticalHeader().setVisible(False)
        self.table.setWordWrap(False)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setDefaultSectionSize(38)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 110)
        self.table.setColumnWidth(1, 90)
        self.table.setColumnWidth(2, 190)
        for row, (stage_id, label) in enumerate(STAGES):
            self.table.setItem(row, 0, QTableWidgetItem(label))
            status = QTableWidgetItem("等待中")
            status.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, 1, status)
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(0)
            bar.setFixedHeight(10)
            container = QWidget()
            box = QHBoxLayout(container)
            box.setContentsMargins(8, 0, 8, 0)
            box.addWidget(bar)
            self.table.setCellWidget(row, 2, container)
            self.table.setItem(row, 3, QTableWidgetItem(""))
        left_layout.addWidget(self.table, 1)

        bottom = QHBoxLayout()
        self.btn_open_out = QPushButton("打开输出目录")
        self.btn_open_out.setEnabled(False)
        self.btn_open_out.clicked.connect(self.open_output)
        self.btn_open_report = QPushButton("查看分析结果")
        self.btn_open_report.setEnabled(False)
        self.btn_open_report.clicked.connect(lambda: self.open_result_viewer())
        bottom.addWidget(self.btn_open_out)
        bottom.addWidget(self.btn_open_report)
        self.btn_results = QPushButton("结果列表")
        self.btn_results.clicked.connect(self.open_results_list)
        bottom.addWidget(self.btn_results)
        bottom.addStretch(1)
        left_layout.addLayout(bottom)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setSpacing(8)
        queue_header = QHBoxLayout()
        queue_title = QLabel("歌曲列表")
        queue_title.setObjectName("Title")
        self.queue_count = QLabel("共 0 首")
        self.queue_count.setObjectName("Hint")
        queue_header.addWidget(queue_title)
        queue_header.addStretch(1)
        queue_header.addWidget(self.queue_count)
        right_layout.addLayout(queue_header)

        self.batch_group = QWidget()
        queue_layout = QVBoxLayout(self.batch_group)
        queue_layout.setContentsMargins(0, 0, 0, 0)
        self.batch_list = QListWidget()
        self.batch_list.setObjectName("SongQueueList")
        self.batch_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.batch_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.batch_list.setSpacing(5)
        self.batch_list.currentRowChanged.connect(self._queue_selection_changed)
        queue_layout.addWidget(self.batch_list, 1)

        queue_controls = QHBoxLayout()
        self.btn_remove_batch = QPushButton("移除选中")
        self.btn_remove_batch.setEnabled(False)
        self.btn_remove_batch.clicked.connect(self.remove_selected_batch)
        self.btn_clear_batch = QPushButton("清空队列")
        self.btn_clear_batch.setEnabled(False)
        self.btn_clear_batch.clicked.connect(self.clear_batch)
        queue_controls.addWidget(self.btn_remove_batch)
        queue_controls.addWidget(self.btn_clear_batch)
        queue_controls.addStretch(1)
        queue_layout.addLayout(queue_controls)
        right_layout.addWidget(self.batch_group, 1)

        self.btn_copy_log = QPushButton("复制日志路径")
        self.btn_copy_log.setEnabled(False)
        self.btn_copy_log.clicked.connect(self.copy_log_path)
        right_layout.addWidget(self.btn_copy_log, 0, Qt.AlignmentFlag.AlignRight)

        self.main_splitter.addWidget(left)
        self.main_splitter.addWidget(right)
        self.main_splitter.setStretchFactor(0, 3)
        self.main_splitter.setStretchFactor(1, 2)
        self.main_splitter.splitterMoved.connect(self._schedule_splitter_save)
        saved_splitter_state = self._ui_settings.value("ui/main_splitter_state")
        if not saved_splitter_state or not self.main_splitter.restoreState(saved_splitter_state):
            self.main_splitter.setSizes([710, 500])

        self.status_label = QLabel("就绪")
        self.elapsed_label = QLabel("耗时 00:00")
        self.out_label = QLabel("输出：—")
        self.device_label = QLabel("设备：检测中")
        self.statusBar().addWidget(self.status_label, 1)
        self.statusBar().addPermanentWidget(self.device_label)
        self.statusBar().addPermanentWidget(QLabel("  |  "))
        self.statusBar().addPermanentWidget(self.out_label)
        self.statusBar().addPermanentWidget(QLabel("  |  "))
        self.statusBar().addPermanentWidget(self.elapsed_label)

    def _build_menu(self) -> None:
        file_menu = self.menuBar().addMenu("文件")
        open_action = QAction("选择文件…", self)
        open_action.setShortcut("Ctrl+O")
        open_action.triggered.connect(self.choose_files)
        quit_action = QAction("退出", self)
        quit_action.triggered.connect(self.close)
        file_menu.addAction(open_action)
        file_menu.addSeparator()
        file_menu.addAction(quit_action)

        result_menu = self.menuBar().addMenu("结果")
        result_list = QAction("结果列表…", self)
        result_list.setShortcut("Ctrl+L")
        result_list.triggered.connect(self.open_results_list)
        view_result = QAction("打开当前结果…", self)
        view_result.setShortcut("Ctrl+R")
        view_result.triggered.connect(lambda: self.open_result_viewer())
        open_output = QAction("打开输出目录", self)
        open_output.triggered.connect(self.open_output)
        result_menu.addAction(result_list)
        result_menu.addAction(view_result)
        result_menu.addAction(open_output)

        settings_menu = self.menuBar().addMenu("设置")
        settings_action = QAction("打开设置…", self)
        settings_action.setShortcut("Ctrl+,")
        settings_action.triggered.connect(self.open_settings)
        settings_menu.addAction(settings_action)

        help_menu = self.menuBar().addMenu("帮助")
        about_action = QAction("关于", self)
        about_action.triggered.connect(self.show_about)
        version_action = QAction("版本信息…", self)
        version_action.triggered.connect(self.show_version_info)
        contact_action = QAction("联系我们…", self)
        contact_action.triggered.connect(self.show_contact)
        help_menu.addAction(about_action)
        help_menu.addAction(version_action)
        help_menu.addAction(contact_action)

    def _check_dependencies(self) -> None:
        ffmpeg_tools.ensure_path()
        checks = [
            ("ffmpeg", ffmpeg_tools.find_ffmpeg() is not None, "自动安装或把 ffmpeg 加入 PATH"),
            ("ffprobe", ffmpeg_tools.find_ffprobe() is not None, "自动安装或把 ffmpeg 加入 PATH"),
            ("demucs", importlib.util.find_spec("demucs") is not None, "pip install demucs"),
            ("librosa", importlib.util.find_spec("librosa") is not None, "pip install librosa"),
            ("soundfile", importlib.util.find_spec("soundfile") is not None, "pip install soundfile"),
            ("torch", importlib.util.find_spec("torch") is not None, "pip install torch"),
            ("transformers", importlib.util.find_spec("transformers") is not None, "可选：音频情感模型"),
            ("BeatNet", importlib.util.find_spec("BeatNet") is not None, "启用鼓轨节拍检测时会自动安装"),
        ]
        for name, ok, hint in checks:
            if ok:
                self._log("INFO", f"依赖检查：{name} 已安装")
            else:
                level = "WARN" if name in ("ffmpeg", "ffprobe", "demucs", "librosa", "soundfile") else "INFO"
                self._log(level, f"依赖检查：{name} 未安装（{hint}）")

    def _resolve_hf_endpoint(self) -> str:
        if self._hf_endpoint:
            return self._hf_endpoint
        env_value = os.environ.get("HF_ENDPOINT", "").strip()
        if env_value:
            self._hf_endpoint = env_value
            return env_value
        downloads = self.cfg.get("downloads", {})
        custom = (downloads.get("hf_endpoint") or "").strip()
        if custom:
            self._hf_endpoint = custom
            return custom
        mode = downloads.get("mirror_mode", "auto")
        if mode == "official":
            endpoint = "https://huggingface.co"
        else:
            try:
                from app import net_sources

                endpoint = net_sources.pick_hf(mode=mode, timeout=2.5)
            except Exception:
                endpoint = "https://hf-mirror.com" if mode == "china" else "https://huggingface.co"
        self._hf_endpoint = endpoint
        self._log("INFO", f"HF 下载源：{endpoint}")
        return endpoint

    def _detect_device(self) -> None:
        if importlib.util.find_spec("torch") is None:
            self.device_label.setText("设备：CPU（未装 torch）")
            return
        try:
            import torch

            if torch.cuda.is_available():
                name = torch.cuda.get_device_name(0)
                props = torch.cuda.get_device_properties(0)
                memory_gb = props.total_memory / (1024 ** 3)
                self.device_label.setText(f"设备：CUDA · {name}")
                self._log(
                    "INFO",
                    f"CUDA 可用：{name}，{memory_gb:.1f} GB 显存，"
                    f"torch={torch.__version__}，CUDA={torch.version.cuda}",
                )
            else:
                self.device_label.setText("设备：CPU")
                self._log(
                    "INFO",
                    f"CUDA 不可用，分轨将使用 CPU（torch={torch.__version__}，"
                    f"CUDA={torch.version.cuda}）",
                )
                if shutil.which("nvidia-smi"):
                    self._log(
                        "WARN",
                        "检测到 NVIDIA 驱动，但当前 PyTorch 是 CPU 版；"
                        "运行 setup.bat 安装 CUDA 12.8 版即可启用 GPU。",
                    )
        except Exception as exc:  # noqa: BLE001
            self.device_label.setText("设备：未知")
            self._log("WARN", f"设备检测失败：{exc}")

    def _ensure_ffmpeg(self) -> None:
        ffmpeg_tools.ensure_path()
        if ffmpeg_tools.is_available():
            self.ffmpeg_ready = True
            return
        self.ffmpeg_ready = False
        self._log(
            "WARN",
            "未找到 ffmpeg/ffprobe，开始自动下载到 tools/ffmpeg ...",
        )
        self.status_label.setText("下载 ffmpeg…")
        self.ffmpeg_thread = FfmpegInstallThread(self)
        self.ffmpeg_thread.progress.connect(self._on_ffmpeg_progress)
        self.ffmpeg_thread.log.connect(lambda message: self._log("INFO", message))
        self.ffmpeg_thread.done.connect(self._on_ffmpeg_done)
        self.ffmpeg_thread.start()

    def _on_ffmpeg_progress(self, percent: int) -> None:
        self.status_label.setText(f"下载 ffmpeg… {percent}%")
        self.overall.setValue(percent)

    def _on_ffmpeg_done(self, ok: bool, error: str) -> None:
        if self.ffmpeg_thread is not None:
            self.ffmpeg_thread.wait()
        self.ffmpeg_thread = None
        if ok:
            ffmpeg_tools.ensure_path()
            self.ffmpeg_ready = True
            self.overall.setValue(0)
            self.status_label.setText("ffmpeg 已就绪")
            self._log("INFO", "ffmpeg/ffprobe 自动安装完成")
        else:
            self.ffmpeg_ready = False
            self.overall.setValue(0)
            self.status_label.setText("ffmpeg 安装失败")
            self._log("ERROR", f"ffmpeg 自动安装失败：{error}")
            QMessageBox.warning(
                self,
                "ffmpeg 安装失败",
                "自动下载 ffmpeg 失败。\n\n"
                "可以手动把 ffmpeg.exe 和 ffprobe.exe 放到：\n"
                + str(ffmpeg_tools.BIN_DIR),
            )

    def choose_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "选择音乐文件（可多选）",
            str(Path.home()),
            "音频文件 (*.wav *.mp3 *.flac *.m4a *.aac *.ogg *.opus *.wma *.aiff *.mp4 *.mkv *.webm)",
        )
        if paths:
            self.add_files(paths)

    def choose_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择音乐文件夹", str(Path.home()))
        if folder:
            self.add_files([folder])

    def extract_link(self) -> None:
        if self.running:
            self.status_label.setText("分析进行中，暂不提取链接")
            return
        text = self.link_input.text().strip()
        inputs = link_audio.extract_inputs(text)
        if not inputs:
            self.status_label.setText("请粘贴视频链接、主页链接、抖音号或分享文本")
            self.link_input.setFocus()
            return
        self.link_input.clear()
        self._start_link_extraction(inputs)

    def _on_files_dropped(self, paths) -> None:
        txt_files = [Path(p) for p in paths if Path(p).suffix.lower() == ".txt"]
        audio_paths = [p for p in paths if Path(p).suffix.lower() != ".txt"]
        if audio_paths:
            self.add_files(audio_paths)
        if txt_files:
            self.extract_links_from_files(txt_files)

    def extract_links_from_files(self, files) -> None:
        if self.running:
            self._log("WARN", "分析进行中，暂不提取链接")
            return
        inputs: list[str] = []
        for file in files:
            try:
                found = link_audio.read_link_file(file)
            except OSError as exc:
                self._log("ERROR", f"读取链接 TXT 失败：{file.name}: {exc}")
                continue
            self._log("INFO", f"{file.name}：识别到 {len(found)} 个链接/抖音号")
            for value in found:
                if value not in inputs:
                    inputs.append(value)
        if not inputs:
            self.status_label.setText("TXT 中未识别到链接或抖音号")
            return
        self._start_link_extraction(inputs)

    def _start_link_extraction(self, inputs: list[str]) -> None:
        if self.running or not inputs:
            return
        total = len(inputs)
        if total > 1:
            self.status_label.setText(f"正在解析输入（共 {total} 条）…")
        else:
            self.status_label.setText("正在解析链接…")
        self._log("INFO", f"开始从 {total} 个输入项提取音频")
        link_cfg = load_config().get("link_parse", {})
        thread = LinkExtractThread(
            inputs, LINK_DOWNLOAD_DIR,
            api_base=str(link_cfg.get("api_base") or ""),
            api_key=str(link_cfg.get("api_key") or ""),
        )
        thread.log.connect(self._on_link_log)
        thread.task_added.connect(self._on_link_task_added)
        thread.progress.connect(self._on_link_progress)
        thread.task_done.connect(self._on_link_task_done)
        thread.batch_done.connect(self._on_link_batch_done)
        self.link_jobs[thread] = {"entries": {}, "errors": [], "last_name": ""}
        self._update_queue_ui()
        thread.start()

    def _link_job(self) -> dict | None:
        sender = self.sender()
        if not isinstance(sender, LinkExtractThread):
            return None
        return self.link_jobs.get(sender)

    def _on_link_log(self, message: str) -> None:
        self._log("INFO", message)

    def _on_link_task_added(self, index: int, title: str, tooltip: str) -> None:
        job = self._link_job()
        if job is None:
            return
        entry = {
            "path": None,
            "url": tooltip,
            "title": title,
            "status": "extracting",
            "result": "",
            "progress": 0,
            "detail": "",
        }
        job["entries"][index] = entry
        self.batch_queue.append(entry)
        self._update_queue_ui()

    def _on_link_progress(self, index: int, percent: int) -> None:
        job = self._link_job()
        if job is None:
            return
        entry = job["entries"].get(index)
        if entry is None:
            return
        entry["progress"] = max(0, min(100, int(percent)))
        self._refresh_batch_table()
        total = len(job["entries"])
        if total > 1:
            self.status_label.setText(
                f"正在提取音频（{index + 1}/{total}）… {entry['progress']}%"
            )
        else:
            self.status_label.setText(f"正在提取音频… {entry['progress']}%")

    def _on_link_task_done(self, index: int, ok: bool, path: str, error: str) -> None:
        job = self._link_job()
        if job is None:
            return
        entry = job["entries"].get(index)
        if ok:
            audio_path = Path(path).resolve()
            already = any(
                other is not entry and isinstance(other.get("path"), Path)
                and os.path.normcase(str(other["path"])) == os.path.normcase(str(audio_path))
                for other in self.batch_queue
            )
            if already:
                if entry in self.batch_queue:
                    self.batch_queue.remove(entry)
                self._log("INFO", f"音频已在队列中：{audio_path.name}")
            elif entry is not None:
                entry["path"] = audio_path
                entry["title"] = audio_path.stem
                entry["status"] = "pending"
                entry["progress"] = 0
                entry["detail"] = ""
                entry["result"] = ""
                job["last_name"] = audio_path.name
                self._log("INFO", f"链接音频已提取：{audio_path}")
                if self.running and not any(
                    os.path.normcase(str(existing)) == os.path.normcase(str(audio_path))
                    for existing in self.batch_files
                ):
                    self.batch_files.append(audio_path)
        else:
            if entry is not None:
                entry["status"] = "error"
                entry["detail"] = error
                entry["progress"] = 0
            job["errors"].append(error)
            self._log("ERROR", f"链接提取失败：{error}")
        if self.selected_file is None:
            for item in self.batch_queue:
                if isinstance(item.get("path"), Path):
                    self.selected_file = item["path"]
                    break
        self._update_queue_ui()

    def _on_link_batch_done(self, ok_count: int, fail_count: int) -> None:
        sender = self.sender()
        if not isinstance(sender, LinkExtractThread):
            return
        sender.wait()
        job = self.link_jobs.pop(sender, None)
        if job is None:
            self._update_queue_ui()
            self._maybe_auto_start_analysis()
            return
        if fail_count:
            self.status_label.setText(
                f"链接提取完成：成功 {ok_count}，失败 {fail_count}（失败项已跳过）"
            )
        elif ok_count == 1 and job["last_name"]:
            self.status_label.setText(f"已提取音频并加入队列：{job['last_name']}")
        elif ok_count:
            self.status_label.setText(f"已提取音频并加入队列：{ok_count} 首")
        self._update_queue_ui()
        self._maybe_auto_start_analysis()

    def _maybe_auto_start_analysis(self) -> None:
        if not self._auto_analyze or self.running or self.link_jobs:
            return
        self._auto_analyze = False
        if any(isinstance(entry.get("path"), Path) and entry.get("status") == "pending"
               for entry in self.batch_queue):
            self.start_analysis()

    def _collect_audio(self, paths) -> list[Path]:
        found: list[Path] = []
        seen: set[str] = set()
        for item in paths:
            candidate = Path(item)
            if candidate.is_dir():
                iterator = candidate.rglob("*")
            else:
                iterator = iter([candidate])
            for child in iterator:
                try:
                    if child.is_file() and child.suffix.lower() in SUPPORTED:
                        key = os.path.normcase(str(child.resolve()))
                        if key not in seen:
                            seen.add(key)
                            found.append(child.resolve())
                except OSError:
                    continue
        return found

    def add_files(self, paths) -> None:
        if self.running or self.link_jobs:
            message = "分析进行中，暂不添加新文件" if self.running else "正在提取链接，请稍候"
            self._log("WARN", message)
            return
        new_files = self._collect_audio(paths)
        existing = {
            os.path.normcase(str(entry["path"])) for entry in self.batch_queue
            if isinstance(entry.get("path"), Path)
        }
        added = []
        for path in new_files:
            key = os.path.normcase(str(path))
            if key in existing:
                continue
            existing.add(key)
            self.batch_queue.append(
                {"path": path, "title": path.stem, "status": "pending",
                 "result": "", "progress": 0, "detail": ""}
            )
            added.append(path)
        if not added:
            if new_files:
                self._log("INFO", "这些文件已经在队列中")
            return
        if self.selected_file is None:
            self.selected_file = added[0]
        self._log("INFO", f"已加入队列：{len(added)} 首")
        self._update_queue_ui()
        self.status_label.setText("文件已加入队列")

    def set_file(self, path: str) -> None:
        self.add_files([path])

    def _update_queue_ui(self) -> None:
        count = len(self.batch_queue)
        ready = [entry for entry in self.batch_queue if isinstance(entry.get("path"), Path)]
        ready_count = len(ready)
        self.queue_count.setText(f"共 {count} 首")
        self._refresh_batch_table()
        if count == 0:
            self.file_label.setText("未选择文件")
            self.selected_file = None
        elif count == 1:
            entry = self.batch_queue[0]
            path = entry.get("path")
            if isinstance(path, Path):
                self.selected_file = path
                try:
                    size_mb = path.stat().st_size / (1024 * 1024)
                    self.file_label.setText(f"{path.name}  ·  {size_mb:.1f} MB")
                except OSError:
                    self.file_label.setText(path.name)
            else:
                self.selected_file = None
                self.file_label.setText(queue_entry_title(entry))
        else:
            self.selected_file = ready[0]["path"] if ready else None
            self.file_label.setText(
                f"{ready_count} 首歌曲排队" if ready_count else f"{count} 个链接处理中"
            )
        self.btn_start.setText(
            f"开始批量分析（{ready_count}）" if ready_count > 1 else "开始分析"
        )
        busy_link = bool(self.link_jobs)
        self.btn_start.setEnabled(not self.running and (ready_count > 0 or busy_link))
        self.link_input.setEnabled(True)
        self.btn_extract_link.setEnabled(not self.running)
        self.btn_pick_files.setEnabled(not self.running and not busy_link)
        self.btn_pick_folder.setEnabled(not self.running and not busy_link)
        self.btn_clear_batch.setEnabled(not self.running and not busy_link and count > 0)
        self.btn_remove_batch.setEnabled(
            not self.running and not busy_link and self.batch_list.currentRow() >= 0
        )

    def _queue_selection_changed(self, row: int) -> None:
        for index in range(self.batch_list.count()):
            card = self.batch_list.itemWidget(self.batch_list.item(index))
            if isinstance(card, QueueSongCard):
                card.set_selected(index == row)
        self.btn_remove_batch.setEnabled(
            not self.running and not self.link_jobs and row >= 0
        )

    def _refresh_batch_table(self) -> None:
        selected = self.batch_list.currentRow()
        while self.batch_list.count() > len(self.batch_queue):
            self.batch_list.takeItem(self.batch_list.count() - 1)
        for row, entry in enumerate(self.batch_queue):
            item = self.batch_list.item(row)
            if item is None:
                item = QListWidgetItem()
                self.batch_list.addItem(item)
                card = QueueSongCard(entry)
                card.clicked.connect(lambda card=card: self._select_queue_card(card))
                card.doubleClicked.connect(lambda card=card: self._open_queue_card(card))
                card.openRequested.connect(self.open_result_viewer)
                self.batch_list.setItemWidget(item, card)
            else:
                card = self.batch_list.itemWidget(item)
                if not isinstance(card, QueueSongCard):
                    card = QueueSongCard(entry)
                    self.batch_list.setItemWidget(item, card)
            card.update_entry(entry)
            card.set_selected(row == selected)
            item.setSizeHint(card.sizeHint().expandedTo(QSize(0, 66)))
        if self.batch_queue and selected < 0:
            self.batch_list.setCurrentRow(0)
        self._queue_selection_changed(self.batch_list.currentRow())

    def _queue_card_row(self, card: QueueSongCard) -> int:
        for row in range(self.batch_list.count()):
            if self.batch_list.itemWidget(self.batch_list.item(row)) is card:
                return row
        return -1

    def _select_queue_card(self, card: QueueSongCard) -> None:
        row = self._queue_card_row(card)
        if row >= 0:
            self.batch_list.setCurrentRow(row)

    def _open_queue_card(self, card: QueueSongCard) -> None:
        self._open_batch_row(self._queue_card_row(card))

    def _open_batch_row(self, row: int, column: int = 0) -> None:
        if 0 <= row < len(self.batch_queue):
            result = self.batch_queue[row].get("result")
            if result and Path(result).exists():
                self.open_result_viewer(result)
            else:
                self._log("WARN", "这首歌曲还没有可查看的结果")

    def remove_selected_batch(self) -> None:
        if self.running:
            return
        if self.link_jobs:
            self._log("WARN", "正在提取链接，请稍候")
            return
        row = self.batch_list.currentRow()
        if row < 0 or row >= len(self.batch_queue):
            return
        removed = self.batch_queue.pop(row)
        card = self.batch_list.itemWidget(self.batch_list.item(row))
        self.batch_list.takeItem(row)
        if card is not None:
            card.deleteLater()
        self._log("INFO", f"已从队列移除：{queue_entry_title(removed)}")
        self._update_queue_ui()

    def clear_batch(self) -> None:
        if self.running:
            return
        if self.link_jobs:
            self._log("WARN", "正在提取链接，请稍候")
            return
        self.batch_queue.clear()
        self.selected_file = None
        self._update_queue_ui()
        self._log("INFO", "批量队列已清空")

    def start_analysis(self) -> None:
        if self.running:
            return
        files = [entry["path"] for entry in self.batch_queue if isinstance(entry.get("path"), Path)]
        if not files and self.selected_file:
            files = [self.selected_file]
        if not files:
            if self.link_jobs:
                self._auto_analyze = True
                self.status_label.setText("等待音频提取完成后自动开始分析")
                self._log("INFO", "已排队：音频提取完成后自动开始分析")
            return
        self.cfg = load_config()
        pipeline_cfg = self.cfg.get("pipeline", {})
        separator = pipeline_cfg.get("separator", "demucs")
        has_demucs = importlib.util.find_spec("demucs") is not None
        if separator in ("demucs", "hybrid") and not has_demucs and not pipeline_cfg.get("allow_no_separation"):
            QMessageBox.warning(
                self,
                "缺少 demucs",
                "当前分轨方式需要 demucs。\n\n"
                "请在当前 Python 环境执行：\n"
                "pip install demucs\n\n"
                "或在设置中勾选“分轨失败时使用原曲继续”。",
            )
            return
        if not ffmpeg_tools.is_available():
            if self.ffmpeg_thread is not None and self.ffmpeg_thread.isRunning():
                QMessageBox.information(
                    self, "正在安装 ffmpeg", "ffmpeg 正在自动下载，请稍候再开始分析。"
                )
            else:
                QMessageBox.critical(
                    self,
                    "缺少 ffmpeg",
                    "ffmpeg 自动安装未完成。\n请重试，或把 ffmpeg.exe/ffprobe.exe 放到：\n"
                    + str(ffmpeg_tools.BIN_DIR),
                )
            return
        ffmpeg_tools.ensure_path()

        output_root = Path(pipeline_cfg.get("output_dir") or (ROOT / "outputs"))
        try:
            output_root.mkdir(parents=True, exist_ok=True)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "输出目录不可用", str(exc))
            return

        self._output_root = output_root
        self._auto_analyze = bool(self.link_jobs)
        self.batch_files = [Path(path) for path in files]
        self.batch_active = len(files) > 1
        self.batch_index = 0
        self.batch_cancelled = False
        self._current_file = None
        for entry in self.batch_queue:
            if not isinstance(entry.get("path"), Path):
                continue
            entry["status"] = "pending"
            entry["result"] = ""
            entry["progress"] = 0
            entry["detail"] = ""
        self.result_path = None
        self.report_path = None
        self.workdir = None
        self.log_path = None
        self._update_log_path_button()
        self._clear_log_entries()
        self._log("INFO", "=" * 48)
        self._log(
            "INFO",
            f"开始{'批量' if self.batch_active else ''}分析：{len(self.batch_files)} 首",
        )
        self._log("INFO", f"输出目录：{output_root}")
        self.out_label.setText(f"输出：{output_root}")
        self.btn_open_out.setEnabled(False)
        self.btn_open_report.setEnabled(False)
        self._update_queue_ui()
        self._start_current_file()

    def _entry_for(self, file: Path | None) -> dict | None:
        if file is None:
            return None
        key = os.path.normcase(str(Path(file).resolve()))
        for entry in self.batch_queue:
            path = entry.get("path")
            if isinstance(path, Path) and os.path.normcase(str(path)) == key:
                return entry
        return None

    def _start_current_file(self) -> None:
        if self.batch_cancelled:
            self._finish_batch()
            return
        if self.batch_index >= len(self.batch_files):
            self._finish_batch()
            return
        file = self.batch_files[self.batch_index]
        self._current_file = file
        self.selected_file = file
        self._finished_handled = False
        entry = self._entry_for(file)
        if entry:
            entry["status"] = "running"
            entry["result"] = ""
            entry["progress"] = 0
            entry["detail"] = ""
        self.result_path = None
        self.report_path = None
        self.workdir = None
        self.log_path = None
        self._update_log_path_button()
        self._result_partial = False
        self._target_progress = {}
        self._reset_stages()
        prefix = (
            f"[{self.batch_index + 1}/{len(self.batch_files)}] "
            if self.batch_active
            else ""
        )
        self._log("INFO", "-" * 40)
        self._log("INFO", f"{prefix}开始：{file.name}")
        self.status_label.setText(f"{prefix}分析中")
        self.btn_open_out.setEnabled(False)
        self.btn_open_report.setEnabled(False)

        output_root = self._output_root or Path(
            self.cfg["pipeline"].get("output_dir") or (ROOT / "outputs")
        )
        cmd = [
            sys.executable,
            "-u",
            "-m",
            "app.runner",
            "--input",
            str(file),
            "--outdir",
            str(output_root),
            "--config",
            str(CONFIG_PATH),
        ]
        if self.force_check.isChecked():
            cmd.append("--force")

        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONUTF8", "1")
        env.insert("PYTHONIOENCODING", "utf-8")
        env.insert("PYTHONUNBUFFERED", "1")
        env.insert("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        env.insert("HF_ENDPOINT", self._resolve_hf_endpoint())
        env.insert("PATH", os.environ.get("PATH", ""))
        self.process.setProcessEnvironment(env)
        self.process.setWorkingDirectory(str(ROOT))
        self._stdout_buf = ""
        self._stderr_buf = ""
        self.process.start(sys.executable, cmd[1:])

        self.running = True
        self.btn_start.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self.btn_settings.setEnabled(False)
        self._started_at = time.time()
        self.elapsed_label.setText("耗时 00:00")
        self.timer.start()
        self._update_queue_ui()

    def _finish_batch(self, exit_code: int = 0, success: bool = False) -> None:
        self.timer.stop()
        self.running = False
        self.batch_active = False
        self.btn_cancel.setEnabled(False)
        self.btn_settings.setEnabled(True)
        total = len(self.batch_files)
        analyzed = [entry for entry in self.batch_queue if isinstance(entry.get("path"), Path)]
        if self.batch_cancelled:
            for entry in analyzed:
                if entry.get("status") in ("pending", "running"):
                    entry["status"] = "cancel"
            self.status_label.setText("批量已取消" if total > 1 else "已取消")
            self._log("WARN", "分析已取消")
        else:
            done = sum(1 for entry in analyzed if entry.get("status") == "done")
            failed = sum(1 for entry in analyzed if entry.get("status") == "error")
            partial_count = sum(1 for entry in analyzed if entry.get("status") == "partial")
            if total > 1:
                self.status_label.setText(f"批量结束：成功 {done}/{total}，部分完成 {partial_count}，失败 {failed}")
                self._log(
                    "INFO",
                    f"批量分析结束：完成 {done}，部分完成 {partial_count}，失败 {failed}，共 {total}",
                )
            elif success and getattr(self, "_result_partial", False):
                self.status_label.setText("部分完成（存在失败或受阻阶段）")
                self._log("WARN", "分析部分完成，可查看已有结果")
            elif success:
                self.status_label.setText("完成")
                self._log("INFO", "分析完成")
            else:
                self.status_label.setText(f"失败（退出码 {exit_code}）")
                self._log("ERROR", f"分析进程退出码 {exit_code}")
        self._current_file = None
        self._update_queue_ui()
        if self.result_path and self.result_path.exists():
            self.btn_open_out.setEnabled(True)
            self.btn_open_report.setEnabled(True)

    def cancel_analysis(self) -> None:
        if not self.running:
            return
        self._auto_analyze = False
        self.batch_cancelled = True
        self._log("WARN", "用户取消分析")
        self.status_label.setText("取消中")
        entry = self._entry_for(self._current_file)
        if entry:
            entry["status"] = "cancel"
            self._refresh_batch_table()
        self.process.kill()
        for row, (stage_id, _) in enumerate(STAGES):
            item = self.table.item(row, 1)
            if item and item.text() == "运行中":
                self._set_stage_row(stage_id, "cancel", 0.0, "用户取消")

    def _reset_stages(self) -> None:
        for row, (stage_id, _) in enumerate(STAGES):
            self.stage_progress[stage_id] = 0.0
            item = self.table.item(row, 1)
            if item:
                item.setText("等待中")
                item.setForeground(QColor(STATUS_STYLE["pending"][1]))
            bar = self._bar(row)
            if bar:
                bar.setValue(0)
            detail = self.table.item(row, 3)
            if detail:
                detail.setText("")
        self.overall.setValue(0)

    def _bar(self, row: int) -> QProgressBar | None:
        widget = self.table.cellWidget(row, 2)
        if not widget:
            return None
        layout = widget.layout()
        if not layout or layout.count() == 0:
            return None
        item = layout.itemAt(0).widget()
        return item if isinstance(item, QProgressBar) else None

    def _set_stage_row(self, stage_id: str, status: str, progress: float, detail: str) -> None:
        try:
            row = [sid for sid, _ in STAGES].index(stage_id)
        except ValueError:
            return
        text, color = STATUS_STYLE.get(status, STATUS_STYLE["pending"])
        item = self.table.item(row, 1)
        if item:
            item.setText(text)
            item.setForeground(QColor(color))
        bar = self._bar(row)
        if bar:
            if status == "running":
                bar.setValue(int(max(0.0, min(1.0, progress)) * 100))
            elif status in ("done", "skipped", "error", "warning", "partial", "blocked", "failed"):
                bar.setValue(100 if status in ("done", "warning") else bar.value())
        detail_item = self.table.item(row, 3)
        if detail_item:
            detail_item.setText(detail or "")
            detail_item.setToolTip(detail or "")
        weight = 1.0 if status in ("done", "skipped", "error", "warning", "cancel", "partial", "blocked", "failed") else progress
        self.stage_progress[stage_id] = max(0.0, min(1.0, weight))
        total = sum(self.stage_progress.values()) / len(self.stage_progress)
        self.overall.setValue(int(total * 100))
        entry = self._entry_for(self._current_file)
        if entry:
            entry["progress"] = int(total * 100)
            self._refresh_batch_table()

    def _on_stdout(self) -> None:
        data = bytes(self.process.readAllStandardOutput()).decode("utf-8", "replace")
        self._stdout_buf += data
        while "\n" in self._stdout_buf:
            line, self._stdout_buf = self._stdout_buf.split("\n", 1)
            line = line.strip()
            if line:
                self._handle_event(line)

    def _on_stderr(self) -> None:
        data = bytes(self.process.readAllStandardError()).decode("utf-8", "replace")
        self._stderr_buf += data
        while "\n" in self._stderr_buf:
            line, self._stderr_buf = self._stderr_buf.split("\n", 1)
            line = line.strip()
            if line:
                self._log("RAW", line)

    def _handle_event(self, line: str) -> None:
        try:
            event = json.loads(line)
        except Exception:
            self._log("RAW", line)
            return
        kind = event.get("type")
        if kind == "stage":
            stage_id = event.get("id")
            status = event.get("status", "running")
            progress = event.get("progress")
            if progress is None:
                progress = self.stage_progress.get(stage_id, 0.0)
            if status in ("partial", "blocked", "failed", "error"):
                self._result_partial = True
            detail = event.get("detail", "")
            target = event.get("target_id") or event.get("target")
            if target:
                targets = getattr(self, "_target_progress", {})
                targets[str(target)] = f"{status} {float(progress):.0%}"
                self._target_progress = targets
                detail = " | ".join(f"{key}: {value}" for key, value in targets.items()) + (f" · {detail}" if detail else "")
            self._set_stage_row(stage_id, status, float(progress), detail)
            if status == "running" and event.get("detail"):
                self.status_label.setText(event["detail"])
        elif kind == "log":
            self._log(event.get("level", "INFO"), event.get("message", ""))
        elif kind == "start":
            self.workdir = Path(event.get("workdir", ""))
            self.log_path = Path(event["log_path"]) if event.get("log_path") else None
            self.out_label.setText(f"输出：{self.workdir}")
            self.btn_open_out.setEnabled(True)
            self._update_log_path_button()
        elif kind == "result":
            self.result_path = Path(event.get("path", ""))
            summary = event.get("summary") or {}
            if event.get("status") in ("partial", "blocked", "failed") or summary.get("status") in ("partial", "blocked", "failed"):
                self._result_partial = True
            report = summary.get("report")
            self.report_path = Path(report) if report else None
            self.btn_open_out.setEnabled(True)
            self.btn_open_report.setEnabled(
                bool(self.result_path and self.result_path.exists())
            )
        elif kind == "error":
            self._log("ERROR", event.get("message", ""))
        elif kind == "done":
            self._log("INFO", "流水线结束")

    def _on_finished(self, exit_code: int, exit_status) -> None:
        if self._finished_handled:
            return
        self._finished_handled = True
        self._on_stdout()
        self._on_stderr()
        if self._stdout_buf.strip():
            self._handle_event(self._stdout_buf.strip())
            self._stdout_buf = ""
        if self._stderr_buf.strip():
            self._log("RAW", self._stderr_buf.strip())
            self._stderr_buf = ""
        self.timer.stop()

        success = (
            exit_code == 0
            and self.result_path is not None
            and self.result_path.exists()
        )
        partial = getattr(self, "_result_partial", False)
        if self.result_path and self.result_path.is_file():
            try:
                result = json.loads(self.result_path.read_text(encoding="utf-8"))
                payloads = list((result.get("stages") or {}).values()) + [result.get(key) for key, _ in STAGES]
                partial = partial or result.get("status") in ("partial", "blocked", "failed", "error") or any(
                    isinstance(payload, dict) and (payload.get("error") or payload.get("status") in ("partial", "blocked", "failed", "error"))
                    for payload in payloads
                )
            except (OSError, ValueError):
                success = False
        self._result_partial = bool(partial)
        entry = self._entry_for(self._current_file)
        if entry:
            if self.batch_cancelled:
                entry["status"] = "cancel"
            else:
                entry["status"] = ("partial" if partial else "done") if success else "error"
            entry["result"] = str(self.result_path) if success else ""
            if success:
                entry["progress"] = 100
        self._refresh_batch_table()
        if self.results_window is not None and self.results_window.isVisible():
            self.results_window.refresh()

        total = len(self.batch_files)
        index = self.batch_index + 1
        if self.batch_active:
            if success:
                self._log("INFO", f"[{index}/{total}] 完成")
            else:
                self._log("ERROR", f"[{index}/{total}] 失败（退出码 {exit_code}）")

        if self.batch_cancelled:
            self._finish_batch(exit_code, success)
            return
        if self.batch_active and self.batch_index + 1 < total:
            self.batch_index += 1
            self._log(
                "INFO",
                f"准备下一首：{self.batch_files[self.batch_index].name}",
            )
            QTimer.singleShot(250, self._start_current_file)
            return
        self._finish_batch(exit_code, success)

    def _on_process_error(self, error) -> None:
        self._log("ERROR", f"进程错误：{error}")
        if error == QProcess.ProcessError.FailedToStart:
            self._on_finished(1, None)

    def _tick(self) -> None:
        elapsed = int(time.time() - self._started_at)
        self.elapsed_label.setText(f"耗时 {elapsed // 60:02d}:{elapsed % 60:02d}")

    def _log(self, level: str, message: str, timestamp: str | None = None) -> None:
        stamp = timestamp or time.strftime("%H:%M:%S")
        self.log_entries.append(
            {"time": stamp, "level": (level or "INFO").upper(), "message": message}
        )

    def _clear_log_entries(self) -> None:
        self.log_entries = []

    def _update_log_path_button(self) -> None:
        path = self.log_path
        self.btn_copy_log.setEnabled(bool(path and path.is_file()))

    def copy_log_path(self) -> None:
        path = self.log_path
        if path and path.is_file():
            QApplication.clipboard().setText(str(path))

    def open_output(self) -> None:
        path = self.workdir or Path(self.cfg["pipeline"].get("output_dir", ""))
        if path.exists():
            self._open_path(path)
        else:
            self._log("WARN", "输出目录不存在")

    def _results_root(self) -> Path:
        value = Path(self.cfg["pipeline"].get("output_dir") or (ROOT / "outputs"))
        if not value.is_absolute():
            value = ROOT / value
        return value

    def open_results_list(self, *args) -> None:
        root = self._results_root()
        from gui.results_list import ResultsListWindow

        if self.results_window is None:
            self.results_window = ResultsListWindow(root, self)
        else:
            self.results_window.set_output_root(root)
        self.results_window.show()
        self.results_window.raise_()
        self.results_window.activateWindow()

    def open_result_viewer(self, path: str | Path | None = None) -> None:
        candidate = Path(path) if path else self.result_path
        if candidate and candidate.is_dir():
            candidate = candidate / "result.json"
        if not candidate or not candidate.exists():
            self.open_results_list()
            return
        from gui.result_window import ResultWindow

        try:
            if self.result_window is None:
                self.result_window = ResultWindow(candidate, self)
            else:
                self.result_window.load_result(candidate)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "无法打开结果", str(exc))
            return
        self.result_window.show()
        self.result_window.raise_()
        self.result_window.activateWindow()

    def _open_path(self, path: Path) -> None:
        try:
            if os.name == "nt":
                os.startfile(str(path))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception as exc:  # noqa: BLE001
            self._log("ERROR", f"无法打开 {path}: {exc}")

    def open_settings(self) -> None:
        if self.running:
            QMessageBox.information(self, "分析中", "请等待当前分析结束后再修改设置。")
            return
        dialog = SettingsDialog(self.cfg, self)
        if dialog.exec():
            self.cfg = load_config()
            self._hf_endpoint = None
            self._log("INFO", "设置已保存")
            self.out_label.setText(f"输出：{self.cfg['pipeline'].get('output_dir', '')}")

    def _show_help_dialog(self, attribute: str, dialog_type) -> None:
        dialog = getattr(self, attribute)
        if dialog is not None:
            dialog.raise_()
            dialog.activateWindow()
            return
        dialog = dialog_type(ROOT, self) if attribute == "version_dialog" else dialog_type(self)
        setattr(self, attribute, dialog)
        dialog.finished.connect(lambda _result, key=attribute: setattr(self, key, None))
        dialog.finished.connect(dialog.deleteLater)
        dialog.open()

    def show_version_info(self) -> None:
        self._show_help_dialog("version_dialog", VersionInfoDialog)

    def show_contact(self) -> None:
        self._show_help_dialog("contact_dialog", ContactDialog)

    def show_about(self) -> None:
        QMessageBox.about(
            self,
            "关于",
            "Music Analyzer\n\n"
            "本地音乐分析流水线：Demucs 分轨、Soniox 歌词转写、"
            "节奏/和声/旋律分析、情感识别与 LLM 故事分析。\n\n"
            "音频会按需上传到 Soniox 云端；歌词与特征摘要会发送给所配置的 LLM。",
        )

    def closeEvent(self, event) -> None:
        if self.running:
            reply = QMessageBox.question(
                self,
                "退出",
                "分析仍在进行，确定退出吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.process.kill()
        for thread in list(self.link_jobs):
            thread.terminate()
            thread.wait(1000)
        self.link_jobs.clear()
        for dialog in (self.version_dialog, self.contact_dialog):
            if dialog is not None:
                if isinstance(dialog, VersionInfoDialog):
                    dialog._cancel_check()
                dialog.close()
        self._save_splitter_state()
        event.accept()
