from __future__ import annotations

import html
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.config import CONFIG_PATH, load_config
from gui.settings_dialog import SettingsDialog
from gui.styles import APP_QSS

ROOT = Path(__file__).resolve().parent.parent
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
    ("rhythm", "节奏/节拍"),
    ("harmony", "调式/和弦"),
    ("melody", "旋律"),
    ("emotion", "情感"),
    ("story", "故事分析"),
]

STATUS_STYLE = {
    "pending": ("等待中", "#8a91a3"),
    "running": ("运行中", "#2f5fd0"),
    "done": ("完成", "#1f8a4c"),
    "skipped": ("跳过", "#8a91a3"),
    "warning": ("警告", "#b26a00"),
    "error": ("失败", "#b00020"),
    "cancel": ("取消", "#8a91a3"),
}

LOG_COLORS = {
    "INFO": "#c9d6e8",
    "WARN": "#f1c27d",
    "ERROR": "#ff7b8a",
    "DEBUG": "#8b98ab",
    "RAW": "#9aa7bb",
}


class DropZone(QFrame):
    fileDropped = Signal(str)
    clicked = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("DropZone")
        self.setAcceptDrops(True)
        self.setMinimumHeight(150)
        layout = QVBoxLayout(self)
        label = QLabel(
            "<div style='font-size:20px;font-weight:600;'>拖拽音乐文件到这里</div>"
            "<div style='margin-top:8px;color:#7a8194;'>或点击选择文件</div>"
            "<div style='margin-top:6px;color:#9aa2b5;font-size:12px;'>"
            "wav / mp3 / flac / m4a / aac / ogg / opus / mp4</div>"
        )
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(label)

    def _first_supported(self, event) -> str | None:
        if not event.mimeData().hasUrls():
            return None
        for url in event.mimeData().urls():
            path = Path(url.toLocalFile())
            if path.is_file() and path.suffix.lower() in SUPPORTED:
                return str(path)
        return None

    def _set_active(self, active: bool) -> None:
        self.setProperty("dragActive", "true" if active else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._first_supported(event):
            event.acceptProposedAction()
            self._set_active(True)
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        if self._first_supported(event):
            event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:
        self._set_active(False)

    def dropEvent(self, event: QDropEvent) -> None:
        path = self._first_supported(event)
        self._set_active(False)
        if path:
            event.acceptProposedAction()
            self.fileDropped.emit(path)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.cfg = load_config()
        self.selected_file: Path | None = None
        self.result_path: Path | None = None
        self.report_path: Path | None = None
        self.workdir: Path | None = None
        self.running = False
        self._hf_endpoint: str | None = None
        self.result_window = None
        self._stdout_buf = ""
        self._stderr_buf = ""
        self._started_at = 0.0
        self.log_entries: list[dict] = []
        self.stage_progress = {stage_id: 0.0 for stage_id, _ in STAGES}

        self.setWindowTitle("Music Analyzer · 音乐分析流水线")
        self.resize(1240, 820)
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

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        outer = QHBoxLayout(central)
        outer.setContentsMargins(14, 12, 14, 8)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        outer.addWidget(splitter)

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
        self.drop_zone.fileDropped.connect(self.set_file)
        self.drop_zone.clicked.connect(self.choose_file)
        left_layout.addWidget(self.drop_zone)

        self.file_label = QLabel("未选择文件")
        self.file_label.setObjectName("Hint")
        left_layout.addWidget(self.file_label)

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
        bottom.addStretch(1)
        left_layout.addLayout(bottom)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setSpacing(8)
        log_header = QHBoxLayout()
        log_title = QLabel("运行日志")
        log_title.setObjectName("Title")
        self.log_filter = QComboBox()
        self.log_filter.addItem("全部", "all")
        self.log_filter.addItem("警告", "warn")
        self.log_filter.addItem("错误", "error")
        self.log_filter.currentIndexChanged.connect(self._rerender_logs)
        btn_clear = QPushButton("清空")
        btn_clear.clicked.connect(self.clear_logs)
        btn_open_log = QPushButton("打开日志文件")
        btn_open_log.clicked.connect(self.open_log_file)
        log_header.addWidget(log_title)
        log_header.addStretch(1)
        log_header.addWidget(self.log_filter)
        log_header.addWidget(btn_clear)
        log_header.addWidget(btn_open_log)
        right_layout.addLayout(log_header)
        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        right_layout.addWidget(self.log_view, 1)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([840, 380])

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
        open_action.triggered.connect(self.choose_file)
        quit_action = QAction("退出", self)
        quit_action.triggered.connect(self.close)
        file_menu.addAction(open_action)
        file_menu.addSeparator()
        file_menu.addAction(quit_action)

        result_menu = self.menuBar().addMenu("结果")
        view_result = QAction("打开分析结果…", self)
        view_result.setShortcut("Ctrl+R")
        view_result.triggered.connect(lambda: self.open_result_viewer())
        open_output = QAction("打开输出目录", self)
        open_output.triggered.connect(self.open_output)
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
        help_menu.addAction(about_action)

    def _check_dependencies(self) -> None:
        checks = [
            ("ffmpeg", shutil.which("ffmpeg") is not None, "安装 ffmpeg 并加入 PATH"),
            ("ffprobe", shutil.which("ffprobe") is not None, "安装 ffmpeg 并加入 PATH"),
            ("demucs", importlib.util.find_spec("demucs") is not None, "pip install demucs"),
            ("librosa", importlib.util.find_spec("librosa") is not None, "pip install librosa"),
            ("soundfile", importlib.util.find_spec("soundfile") is not None, "pip install soundfile"),
            ("torch", importlib.util.find_spec("torch") is not None, "pip install torch"),
            ("transformers", importlib.util.find_spec("transformers") is not None, "可选：音频情感模型"),
            ("BeatNet", importlib.util.find_spec("BeatNet") is not None, "可选：更准的鼓轨节拍"),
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

    def choose_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择音乐文件",
            str(Path.home()),
            "音频文件 (*.wav *.mp3 *.flac *.m4a *.aac *.ogg *.opus *.wma *.aiff *.mp4 *.mkv *.webm)",
        )
        if path:
            self.set_file(path)

    def set_file(self, path: str) -> None:
        candidate = Path(path)
        if not candidate.exists() or candidate.suffix.lower() not in SUPPORTED:
            self._log("WARN", f"不支持的文件：{candidate.name}")
            return
        self.selected_file = candidate
        size_mb = candidate.stat().st_size / (1024 * 1024)
        self.file_label.setText(f"{candidate.name}  ·  {size_mb:.1f} MB")
        self.btn_start.setEnabled(not self.running)
        self.status_label.setText("文件已选择")
        self._log("INFO", f"选择文件：{candidate}")

    def start_analysis(self) -> None:
        if self.running or not self.selected_file:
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
        if not shutil.which("ffmpeg"):
            QMessageBox.critical(self, "缺少 ffmpeg", "未找到 ffmpeg，请安装并加入 PATH。")
            return

        output_root = Path(pipeline_cfg.get("output_dir") or (ROOT / "outputs"))
        try:
            output_root.mkdir(parents=True, exist_ok=True)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "输出目录不可用", str(exc))
            return

        self.result_path = None
        self.report_path = None
        self.workdir = None
        self._reset_stages()
        self._clear_log_entries()
        self._log("INFO", "=" * 48)
        self._log("INFO", f"开始分析：{self.selected_file.name}")
        self._log("INFO", f"输出目录：{output_root}")
        self.workdir = None
        self.btn_open_out.setEnabled(False)
        self.btn_open_report.setEnabled(False)
        self.out_label.setText(f"输出：{output_root}")

        cmd = [
            sys.executable,
            "-u",
            "-m",
            "app.runner",
            "--input",
            str(self.selected_file),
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
        self.process.setProcessEnvironment(env)
        self.process.setWorkingDirectory(str(ROOT))
        self._stdout_buf = ""
        self._stderr_buf = ""
        self.process.start(sys.executable, cmd[1:])

        self.running = True
        self.btn_start.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self.btn_settings.setEnabled(False)
        self.status_label.setText("分析中")
        self._started_at = time.time()
        self.elapsed_label.setText("耗时 00:00")
        self.timer.start()

    def cancel_analysis(self) -> None:
        if not self.running:
            return
        self._log("WARN", "用户取消分析")
        self.status_label.setText("取消中")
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
            elif status in ("done", "skipped", "error", "warning"):
                bar.setValue(100 if status in ("done", "warning") else bar.value())
        detail_item = self.table.item(row, 3)
        if detail_item:
            detail_item.setText(detail or "")
            detail_item.setToolTip(detail or "")
        weight = 1.0 if status in ("done", "skipped", "error", "warning", "cancel") else progress
        self.stage_progress[stage_id] = max(0.0, min(1.0, weight))
        total = sum(self.stage_progress.values()) / len(self.stage_progress)
        self.overall.setValue(int(total * 100))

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
            self._set_stage_row(stage_id, status, float(progress), event.get("detail", ""))
            if status == "running" and event.get("detail"):
                self.status_label.setText(event["detail"])
        elif kind == "log":
            self._log(event.get("level", "INFO"), event.get("message", ""))
        elif kind == "start":
            self.workdir = Path(event.get("workdir", ""))
            self.out_label.setText(f"输出：{self.workdir}")
            self.btn_open_out.setEnabled(True)
        elif kind == "result":
            self.result_path = Path(event.get("path", ""))
            summary = event.get("summary") or {}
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
        self._on_stdout()
        self._on_stderr()
        if self._stdout_buf.strip():
            self._handle_event(self._stdout_buf.strip())
            self._stdout_buf = ""
        if self._stderr_buf.strip():
            self._log("RAW", self._stderr_buf.strip())
            self._stderr_buf = ""
        self.timer.stop()
        self.running = False
        self.btn_start.setEnabled(self.selected_file is not None)
        self.btn_cancel.setEnabled(False)
        self.btn_settings.setEnabled(True)
        if exit_code == 0:
            self.status_label.setText("完成")
            self._log("INFO", "分析完成")
        else:
            self.status_label.setText(f"失败（退出码 {exit_code}）")
            self._log("ERROR", f"分析进程退出码 {exit_code}")
        if self.result_path and self.result_path.exists():
            self.btn_open_out.setEnabled(True)
            self.btn_open_report.setEnabled(True)

    def _on_process_error(self, error) -> None:
        self._log("ERROR", f"进程错误：{error}")
        if error == QProcess.ProcessError.FailedToStart:
            self.running = False
            self.timer.stop()
            self.btn_start.setEnabled(self.selected_file is not None)
            self.btn_cancel.setEnabled(False)
            self.btn_settings.setEnabled(True)
            self.status_label.setText("启动失败")

    def _tick(self) -> None:
        elapsed = int(time.time() - self._started_at)
        self.elapsed_label.setText(f"耗时 {elapsed // 60:02d}:{elapsed % 60:02d}")

    def _log(self, level: str, message: str, timestamp: str | None = None) -> None:
        level = (level or "INFO").upper()
        stamp = timestamp or time.strftime("%H:%M:%S")
        entry = {"time": stamp, "level": level, "message": message}
        self.log_entries.append(entry)
        if self._level_allowed(level):
            self._append_log_html(entry)

    def _level_allowed(self, level: str) -> bool:
        mode = self.log_filter.currentData() if hasattr(self, "log_filter") else "all"
        if mode == "warn":
            return level in ("WARN", "ERROR")
        if mode == "error":
            return level == "ERROR"
        return True

    def _append_log_html(self, entry: dict) -> None:
        bar = self.log_view.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum() - 4
        color = LOG_COLORS.get(entry["level"], LOG_COLORS["INFO"])
        message = html.escape(entry["message"]).replace("\n", "<br>")
        self.log_view.append(
            f"<span style='color:#6f7b8f;'>{entry['time']}</span> "
            f"<span style='color:{color};font-weight:600;'>{entry['level']}</span> "
            f"<span style='color:{color};'>{message}</span>"
        )
        if at_bottom:
            bar.setValue(bar.maximum())

    def _rerender_logs(self, *args) -> None:
        self.log_view.clear()
        for entry in self.log_entries:
            if self._level_allowed(entry["level"]):
                self._append_log_html(entry)

    def clear_logs(self) -> None:
        self.log_entries = []
        self.log_view.clear()

    def _clear_log_entries(self) -> None:
        self.log_entries = []
        self.log_view.clear()

    def open_log_file(self) -> None:
        path = self.workdir / "run.log" if self.workdir else None
        if path and path.exists():
            self._open_path(path)
        else:
            self._log("WARN", "日志文件尚未生成")

    def open_output(self) -> None:
        path = self.workdir or Path(self.cfg["pipeline"].get("output_dir", ""))
        if path.exists():
            self._open_path(path)
        else:
            self._log("WARN", "输出目录不存在")

    def open_result_viewer(self, path: str | Path | None = None) -> None:
        candidate = Path(path) if path else self.result_path
        if candidate and candidate.is_dir():
            candidate = candidate / "result.json"
        if not candidate or not candidate.exists():
            selected, _ = QFileDialog.getOpenFileName(
                self,
                "选择分析结果",
                str(ROOT / "outputs"),
                "分析结果 (result.json);;JSON 文件 (*.json)",
            )
            if not selected:
                return
            candidate = Path(selected)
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
        event.accept()
