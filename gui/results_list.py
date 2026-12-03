from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.result_index import ResultIndex
from gui.styles import APP_QSS


def _fmt_time(seconds) -> str:
    try:
        seconds = max(0, int(float(seconds)))
    except (TypeError, ValueError, OverflowError):
        return "--:--"
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def _fmt_date(value, fallback_ts: float | None = None) -> str:
    if value:
        return str(value).replace("T", " ")[:19]
    if fallback_ts:
        return datetime.fromtimestamp(fallback_ts).strftime("%Y-%m-%d %H:%M:%S")
    return "—"


def _fmt_num(value, digits=1) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return str(value)


class _IndexWorker(QObject):
    rowsReady = Signal(object, object)
    scanFinished = Signal(int, object)
    failed = Signal(object, str)

    @Slot(object)
    def process(self, job: dict) -> None:
        thread = QThread.currentThread()
        if thread.isInterruptionRequested():
            return
        token = job["token"]
        index = ResultIndex(job["root"])
        try:
            if job["operation"] == "query":
                self.rowsReady.emit(token, index.query(job["needle"]))
                return
            if job["operation"] == "scan":
                self.rowsReady.emit(token, index.query(job["needle"]))
                report = index.scan(thread.isInterruptionRequested)
            else:
                report = index.rebuild(thread.isInterruptionRequested)
            self.scanFinished.emit(token[0], report)
        except Exception as exc:
            self.failed.emit(token, str(exc))
            if job["operation"] != "query":
                self.scanFinished.emit(token[0], {"errors": [str(exc)], "complete": False})


class ResultsListWindow(QMainWindow):
    indexRequested = Signal(object)

    def __init__(self, output_root: str | Path, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("分析结果列表")
        self.resize(1240, 640)
        self.setStyleSheet(APP_QSS)
        self.output_root = Path(output_root).resolve()
        self.rows: list[dict] = []
        self.viewer = None
        self._generation = 0
        self._revision = 0
        self._build_ui()
        self._query_timer = QTimer(self)
        self._query_timer.setSingleShot(True)
        self._query_timer.setInterval(180)
        self._query_timer.timeout.connect(self._render)
        self.search.textChanged.connect(self._search_changed)
        self._thread = QThread(self)
        self._worker = _IndexWorker()
        self._worker.moveToThread(self._thread)
        self.indexRequested.connect(self._worker.process)
        self._worker.rowsReady.connect(self._show_rows)
        self._worker.scanFinished.connect(self._scan_finished)
        self._worker.failed.connect(self._index_failed)
        self._thread.finished.connect(self._worker.deleteLater)
        QApplication.instance().aboutToQuit.connect(self._shutdown)
        self._thread.start()
        self.refresh()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(14, 12, 14, 10)

        header = QHBoxLayout()
        title = QLabel("分析结果列表")
        title.setObjectName("Title")
        self.path_label = QLabel("")
        self.path_label.setObjectName("Hint")
        self.path_label.setWordWrap(True)
        header.addWidget(title)
        header.addSpacing(12)
        header.addWidget(self.path_label, 1)
        self.search = QLineEdit()
        self.search.setPlaceholderText("按歌曲名筛选")
        self.search.setFixedWidth(200)
        header.addWidget(self.search)
        self.btn_refresh = QPushButton("刷新")
        self.btn_refresh.clicked.connect(self.refresh)
        self.btn_rebuild = QPushButton("重建索引")
        self.btn_rebuild.clicked.connect(self.rebuild_index)
        btn_folder = QPushButton("打开输出目录")
        btn_folder.clicked.connect(self.open_output_root)
        header.addWidget(self.btn_refresh)
        header.addWidget(self.btn_rebuild)
        header.addWidget(btn_folder)
        layout.addLayout(header)

        self.table = QTableWidget(0, 11)
        self.table.setHorizontalHeaderLabels(
            ["歌曲", "完成时间", "时长", "调式", "BPM", "歌词", "故事", "结构", "参考轨", "状态", "诊断"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header_view = self.table.horizontalHeader()
        header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 150)
        for column, width in enumerate([150, 60, 85, 60, 50, 85, 65, 60, 80, 100], 1):
            header_view.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(column, width)
        self.table.cellDoubleClicked.connect(self._open_row)
        layout.addWidget(self.table, 1)

        self.index_status = QLabel("")
        self.index_status.setObjectName("Hint")
        layout.addWidget(self.index_status)
        actions = QHBoxLayout()
        btn_open = QPushButton("打开选中结果")
        btn_open.setObjectName("Primary")
        btn_open.clicked.connect(self.open_selected)
        btn_location = QPushButton("打开所在文件夹")
        btn_location.clicked.connect(self.open_selected_folder)
        actions.addWidget(btn_open)
        actions.addWidget(btn_location)
        actions.addStretch(1)
        self.count_label = QLabel("")
        self.count_label.setObjectName("Hint")
        actions.addWidget(self.count_label)
        layout.addLayout(actions)

    def _request(self, operation: str) -> None:
        self.indexRequested.emit({
            "operation": operation,
            "root": str(self.output_root),
            "needle": self.search.text(),
            "token": (self._generation, self._revision),
        })

    def set_output_root(self, output_root: str | Path) -> None:
        self._generation += 1
        self.output_root = Path(output_root).resolve()
        self.rows = []
        self.table.setRowCount(0)
        self.refresh()

    def refresh(self) -> None:
        self.path_label.setText(str(self.output_root))
        self.btn_refresh.setEnabled(False)
        self.btn_rebuild.setEnabled(False)
        self.index_status.setText("正在后台扫描新增或变化的结果…")
        self.index_status.setToolTip("")
        self._request("scan")

    def rebuild_index(self) -> None:
        answer = QMessageBox.question(
            self, "重建索引", "只重建 SQLite 摘要索引，不修改原始 JSON 和音频。损坏的数据库会保留备份。是否继续？",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.btn_refresh.setEnabled(False)
        self.btn_rebuild.setEnabled(False)
        self.index_status.setText("正在后台重建索引…")
        self._request("rebuild")

    def _search_changed(self) -> None:
        self._revision += 1
        self._query_timer.start()

    def _render(self) -> None:
        self._request("query")

    @Slot(object, object)
    def _show_rows(self, token, rows: list[dict]) -> None:
        if tuple(token) != (self._generation, self._revision):
            return
        selected = self._selected_row()
        selected_path = selected["result"] if selected else None
        self.rows = rows
        self.table.setRowCount(len(rows))
        status_labels = {"done": "完成", "partial": "部分完成", "failed": "失败", "cancelled": "已取消", "invalid": "读取失败"}
        selection = 0
        for index, row in enumerate(rows):
            values = [
                row["name"], _fmt_date(row["created"], row["mtime"]),
                _fmt_time(row["duration"]), row["key"], _fmt_num(row["bpm"]),
                str(row["lyrics"] if row["lyrics"] is not None else "—"),
                row["story"], row["structure"], str(row["references_count"]),
                status_labels.get(row["status"], row["status"]),
                "读取失败" if row["diagnostic"] else "—",
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(row["diagnostic"] or str(row["result"]))
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, str(row["result"]))
                self.table.setItem(index, column, item)
            if row["result"] == selected_path:
                selection = index
        self.count_label.setText(f"共 {len(rows)} 条结果")
        if rows:
            self.table.selectRow(selection)

    @Slot(int, object)
    def _scan_finished(self, generation: int, report: dict) -> None:
        if generation != self._generation:
            return
        self.btn_refresh.setEnabled(True)
        self.btn_rebuild.setEnabled(True)
        errors = report.get("errors") or []
        if errors:
            self.index_status.setText(f"索引扫描有 {len(errors)} 项诊断（悬停查看）；未完成的扫描不会清理旧记录。")
            self.index_status.setToolTip("\n".join(errors))
        else:
            self.index_status.setText(
                f"索引已更新：{report.get('updated', 0)} 项变化，"
                f"{report.get('unchanged', 0)} 项未变化，{report.get('deleted', 0)} 项移除。"
            )
            self.index_status.setToolTip("")
        self._render()

    @Slot(object, str)
    def _index_failed(self, token, message: str) -> None:
        if tuple(token) != (self._generation, self._revision):
            return
        self.index_status.setText("索引不可用，请查看诊断或使用“重建索引”。")
        self.index_status.setToolTip(message)

    def _selected_row(self) -> dict | None:
        index = self.table.currentRow()
        return self.rows[index] if 0 <= index < len(self.rows) else None

    def _open_row(self, row: int, column: int) -> None:
        self.table.selectRow(row)
        self.open_selected()

    def open_selected(self) -> None:
        row = self._selected_row()
        if not row:
            QMessageBox.information(self, "没有选择", "请先选择一条结果。")
            return
        if row["diagnostic"]:
            QMessageBox.warning(self, "结果无法读取", row["diagnostic"])
            return
        from gui.result_window import ResultWindow

        try:
            if self.viewer is None:
                self.viewer = ResultWindow(row["result"], self)
            else:
                self.viewer.load_result(row["result"])
        except Exception as exc:
            QMessageBox.warning(self, "结果无法打开", str(exc))
            return
        self.viewer.show()
        self.viewer.raise_()
        self.viewer.activateWindow()

    def open_selected_folder(self) -> None:
        row = self._selected_row()
        self._open_folder(row["workdir"] if row else self.output_root)

    def open_output_root(self) -> None:
        self._open_folder(self.output_root)

    def _open_folder(self, path: Path) -> None:
        if not path.is_dir():
            QMessageBox.information(self, "目录不存在", str(path))
            return
        try:
            import os
            import subprocess
            import sys

            if os.name == "nt":
                os.startfile(str(path))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception as exc:
            QMessageBox.warning(self, "无法打开", str(exc))

    def _shutdown(self) -> None:
        self._thread.requestInterruption()
        self._thread.quit()
        self._thread.wait()

    def closeEvent(self, event) -> None:
        if self.viewer is not None:
            self.viewer.close()
        super().closeEvent(event)
