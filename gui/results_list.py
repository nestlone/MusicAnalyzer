from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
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

from gui.styles import APP_QSS


def _fmt_time(seconds) -> str:
    try:
        seconds = max(0, int(float(seconds)))
    except (TypeError, ValueError):
        return "--:--"
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def _fmt_date(value, fallback_ts: float | None = None) -> str:
    if value:
        try:
            return str(value).replace("T", " ")[:19]
        except Exception:
            pass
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


class ResultsListWindow(QMainWindow):
    def __init__(self, output_root: str | Path, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("分析结果列表")
        self.resize(1080, 640)
        self.setStyleSheet(APP_QSS)
        self.output_root = Path(output_root).resolve()
        self.rows: list[dict] = []
        self.viewer = None
        self._build_ui()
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
        header.addWidget(title)
        header.addSpacing(12)
        header.addWidget(self.path_label, 1)
        self.search = QLineEdit()
        self.search.setPlaceholderText("按歌曲名筛选")
        self.search.setFixedWidth(220)
        self.search.textChanged.connect(self._render)
        header.addWidget(self.search)
        btn_refresh = QPushButton("刷新")
        btn_refresh.clicked.connect(self.refresh)
        btn_folder = QPushButton("打开输出目录")
        btn_folder.clicked.connect(self.open_output_root)
        header.addWidget(btn_refresh)
        header.addWidget(btn_folder)
        layout.addLayout(header)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["歌曲", "完成时间", "时长", "调式", "BPM", "歌词", "故事"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        header_view = self.table.horizontalHeader()
        header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header_view.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header_view.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        header_view.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        header_view.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        header_view.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(1, 150)
        self.table.setColumnWidth(2, 70)
        self.table.setColumnWidth(3, 90)
        self.table.setColumnWidth(4, 70)
        self.table.setColumnWidth(5, 60)
        self.table.setColumnWidth(6, 90)
        self.table.cellDoubleClicked.connect(self._open_row)
        layout.addWidget(self.table, 1)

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

    def set_output_root(self, output_root: str | Path) -> None:
        self.output_root = Path(output_root).resolve()
        self.refresh()

    def refresh(self) -> None:
        rows: list[dict] = []
        root = self.output_root
        self.path_label.setText(str(root))
        if root.is_dir():
            for result_path in root.glob("*/result.json"):
                try:
                    data = json.loads(result_path.read_text(encoding="utf-8"))
                    if not isinstance(data, dict):
                        continue
                    story = data.get("story") or {}
                    harmony = data.get("harmony") or {}
                    rhythm = data.get("rhythm") or {}
                    lyrics = data.get("lyrics") or {}
                    key = harmony.get("key") or {}
                    if story.get("error"):
                        story_status = "故事失败"
                    elif story.get("skipped"):
                        story_status = "无故事"
                    elif story.get("confidence"):
                        story_status = "完成"
                    else:
                        story_status = "部分完成"
                    rows.append(
                        {
                            "result": result_path,
                            "workdir": Path(data.get("workdir") or result_path.parent),
                            "name": str(
                                data.get("filename")
                                or data.get("input")
                                or result_path.parent.name
                            ),
                            "created": data.get("created_at"),
                            "mtime": result_path.stat().st_mtime,
                            "duration": data.get("duration"),
                            "key": f"{key.get('key', '—')} {key.get('scale', '')}".strip(),
                            "bpm": (rhythm.get("global") or {}).get("tempo_bpm"),
                            "lyrics": lyrics.get("line_count"),
                            "story": story_status,
                        }
                    )
                except Exception:
                    continue
        rows.sort(
            key=lambda row: (row["created"] or "", row["mtime"]),
            reverse=True,
        )
        self.rows = rows
        self._render()

    def _render(self) -> None:
        needle = self.search.text().strip().lower()
        visible = [
            row
            for row in self.rows
            if not needle or needle in row["name"].lower()
        ]
        self.table.setRowCount(len(visible))
        for index, row in enumerate(visible):
            values = [
                row["name"],
                _fmt_date(row["created"], row["mtime"]),
                _fmt_time(row["duration"]),
                row["key"],
                _fmt_num(row["bpm"]),
                str(row["lyrics"] if row["lyrics"] is not None else "—"),
                row["story"],
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(str(row["result"]))
                if col == 0:
                    item.setData(Qt.ItemDataRole.UserRole, str(row["result"]))
                self.table.setItem(index, col, item)
        self.count_label.setText(f"共 {len(visible)} 条结果")
        if visible:
            self.table.selectRow(0)

    def _selected_row(self) -> dict | None:
        index = self.table.currentRow()
        if index < 0:
            return None
        needle = self.search.text().strip().lower()
        visible = [
            row
            for row in self.rows
            if not needle or needle in row["name"].lower()
        ]
        if index >= len(visible):
            return None
        return visible[index]

    def _open_row(self, row: int, column: int) -> None:
        self.table.selectRow(row)
        self.open_selected()

    def open_selected(self) -> None:
        row = self._selected_row()
        if not row:
            QMessageBox.information(self, "没有选择", "请先选择一条结果。")
            return
        from gui.result_window import ResultWindow

        if self.viewer is None:
            self.viewer = ResultWindow(row["result"], self)
        else:
            self.viewer.load_result(row["result"])
        self.viewer.show()
        self.viewer.raise_()
        self.viewer.activateWindow()

    def open_selected_folder(self) -> None:
        row = self._selected_row()
        path = row["workdir"] if row else self.output_root
        if path and Path(path).exists():
            try:
                import os
                import subprocess
                import sys

                if os.name == "nt":
                    os.startfile(str(path))  # type: ignore[attr-defined]
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", str(path)])
                else:
                    subprocess.Popen(["xdg-open", str(path)])
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "无法打开", str(exc))
        else:
            QMessageBox.information(self, "目录不存在", str(path))

    def open_output_root(self) -> None:
        if self.output_root.is_dir():
            try:
                import os

                os.startfile(str(self.output_root))  # type: ignore[attr-defined]
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "无法打开", str(exc))
        else:
            QMessageBox.information(self, "目录不存在", str(self.output_root))

    def closeEvent(self, event) -> None:
        if self.viewer is not None:
            self.viewer.close()
        super().closeEvent(event)
