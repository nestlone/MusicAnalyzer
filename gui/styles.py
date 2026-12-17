APP_QSS = """
QWidget {
    background: #f6f7fb;
    color: #1f2430;
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 13px;
}
QMainWindow, QDialog {
    background: #f6f7fb;
}
QLabel#Title {
    font-size: 18px;
    font-weight: 600;
}
QLabel#Hint {
    color: #7a8194;
}
QFrame#DropZone {
    background: #ffffff;
    border: 2px dashed #b9c2d8;
    border-radius: 12px;
}
QFrame#DropZone[dragActive="true"] {
    border: 2px dashed #4b7bec;
    background: #eef3ff;
}
QFrame#DropZone QLabel {
    background: transparent;
    color: #5c6580;
}
QPushButton {
    background: #ffffff;
    border: 1px solid #d4d9e6;
    border-radius: 7px;
    padding: 6px 14px;
}
QPushButton:hover {
    border-color: #4b7bec;
    color: #2f5fd0;
}
QPushButton:disabled {
    color: #a8afbf;
    border-color: #e3e6ee;
    background: #f0f1f5;
}
QPushButton#Primary {
    background: #4b7bec;
    border: 1px solid #4b7bec;
    color: white;
    font-weight: 600;
}
QPushButton#Primary:hover {
    background: #3c6ad6;
}
QPushButton#Danger {
    color: #b00020;
    border-color: #e7b7bf;
}
QPushButton#LinkButton {
    color: #2f5fd0;
    border-color: #9bb3f4;
    font-weight: 600;
}
QPushButton#LinkButton:hover {
    background: #eef3ff;
    border-color: #4b7bec;
}
QPushButton#LinkButton:disabled {
    color: #a8afbf;
    border-color: #e3e6ee;
    background: #f0f1f5;
}
QListWidget#SongQueueList {
    background: transparent;
    border: none;
    outline: none;
}
QListWidget#SongQueueList::item {
    border: none;
    padding: 0;
}
QFrame#SongQueueCard {
    background: #ffffff;
    border: 1px solid #e7eaf1;
    border-radius: 9px;
}
QFrame#SongQueueCard[selected="true"] {
    background: #f1f5ff;
    border: 1px solid #9bb3f4;
}
QLabel#QueueSongTitle {
    background: transparent;
    font-weight: 600;
}
QLabel#QueueSongStatus {
    background: transparent;
    color: #7a8194;
    font-size: 11px;
}
QPushButton#QueueResultButton {
    padding: 4px 5px;
}
QTableWidget {
    background: #ffffff;
    border: 1px solid #e1e5ef;
    border-radius: 10px;
    gridline-color: #eef0f6;
    selection-background-color: #eef3ff;
    selection-color: #1f2430;
}
QHeaderView::section {
    background: #f3f5fa;
    border: none;
    border-bottom: 1px solid #e1e5ef;
    padding: 8px;
    font-weight: 600;
    color: #4a5268;
}
QProgressBar {
    background: #edf0f7;
    border: none;
    border-radius: 4px;
    height: 10px;
    text-align: center;
    color: transparent;
}
QProgressBar::chunk {
    background: #4b7bec;
    border-radius: 4px;
}
QTextEdit {
    background: #11151c;
    color: #d7dce5;
    border: 1px solid #1e2633;
    border-radius: 10px;
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 12px;
    padding: 8px;
}
QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox {
    background: #ffffff;
    border: 1px solid #d4d9e6;
    border-radius: 6px;
    padding: 5px 8px;
    min-height: 22px;
}
QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border-color: #4b7bec;
}
QTabWidget::pane {
    border: 1px solid #e1e5ef;
    border-radius: 8px;
    background: #ffffff;
}
QTabBar::tab {
    background: #eef0f6;
    padding: 7px 16px;
    border-top-left-radius: 7px;
    border-top-right-radius: 7px;
    margin-right: 2px;
}
QTabBar::tab:selected {
    background: #ffffff;
    color: #2f5fd0;
}
QCheckBox {
    spacing: 7px;
}
QSplitter::handle {
    background: #e6e9f1;
}
QStatusBar {
    background: #eef0f6;
    color: #5c6580;
}
QMenuBar {
    background: #f6f7fb;
}
"""
