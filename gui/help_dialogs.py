from __future__ import annotations

import json
import os
import re
from pathlib import Path

from PySide6.QtCore import QTimer, Qt, QUrl, QVersionNumber
from PySide6.QtGui import QDesktopServices
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QApplication,
)

EMAIL = "nestlone@nestlone.com"
_VERSION_RE = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)\Z")


def _parse_version(value: str, *, allow_prefix: bool = False) -> QVersionNumber | None:
    text = value.strip()
    if allow_prefix and text.startswith("v"):
        text = text[1:]
    match = _VERSION_RE.fullmatch(text)
    if not match:
        return None
    parts = [int(part) for part in match.groups()]
    if any(part > 2_147_483_647 for part in parts):
        return None
    return QVersionNumber(*parts)


def _read_local_version(root: Path) -> tuple[str, QVersionNumber | None]:
    try:
        text = (root / "VERSION").read_text(encoding="utf-8-sig").strip()
    except OSError:
        return "未知版本", None
    version = _parse_version(text)
    return (text, version) if version is not None else ("未知版本", None)


class VersionInfoDialog(QDialog):
    def __init__(self, root: Path, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("版本信息")
        self.setModal(False)
        self._current_text, self._current_version = _read_local_version(root)
        self._repo = os.environ.get("MUSICANALYZER_REPO", "nestlone/MusicAnalyzer").strip()
        self._api = os.environ.get("MUSICANALYZER_API", "https://api.github.com").rstrip("/")
        self._repo_valid = bool(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", self._repo))
        self._api_valid = QUrl(self._api).scheme() == "https" and bool(QUrl(self._api).host())
        self._release_url = f"https://github.com/{self._repo}/releases/latest" if self._repo_valid else ""
        self._generation = 0
        self._reply = None
        self._sources: list[tuple[str, bool]] = []
        self._source_index = 0

        layout = QVBoxLayout(self)
        self.current_label = QLabel(f"当前版本：{self._current_text}")
        self.status_label = QLabel("可手动检查是否有新版本。")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.current_label)
        layout.addWidget(self.status_label)
        buttons = QHBoxLayout()
        self.check_button = QPushButton("检查更新")
        self.release_button = QPushButton("打开发布页面")
        self.release_button.setEnabled(False)
        self.close_button = QPushButton("关闭")
        buttons.addWidget(self.check_button)
        buttons.addWidget(self.release_button)
        buttons.addStretch(1)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)

        self._manager = QNetworkAccessManager(self)
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.setInterval(20000)
        self._timeout.timeout.connect(self._on_timeout)
        self.check_button.clicked.connect(self.check_updates)
        self.release_button.clicked.connect(self.open_release_page)
        self.close_button.clicked.connect(self.reject)

    def check_updates(self) -> None:
        if self._reply is not None:
            return
        if not self._repo_valid or not self._api_valid:
            self.status_label.setText("更新检查配置无效，请检查 MUSICANALYZER_REPO 和 MUSICANALYZER_API。")
            return
        self._generation += 1
        generation = self._generation
        self._sources = [
            (f"https://github.com/{self._repo}/releases/latest/download/version.txt", False),
            (f"https://github.com/{self._repo}/releases/latest/download/VERSION", False),
            (f"{self._api}/repos/{self._repo}/releases/latest", True),
        ]
        self._source_index = 0
        self.release_button.setEnabled(False)
        self.check_button.setEnabled(False)
        self.check_button.setText("正在检查…")
        self.status_label.setText("正在检查最新版本…")
        self._timeout.start()
        self._request_next(generation)

    def _request_next(self, generation: int) -> None:
        if generation != self._generation or self._source_index >= len(self._sources):
            if generation == self._generation:
                self._finish("检查更新失败，请检查网络连接后重试。")
            return
        url, is_api = self._sources[self._source_index]
        self._source_index += 1
        request = QNetworkRequest(QUrl(url))
        request.setRawHeader(b"User-Agent", b"MusicAnalyzer")
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy,
        )
        if is_api:
            request.setRawHeader(b"Accept", b"application/vnd.github+json")
        reply = self._manager.get(request)
        reply.setReadBufferSize(65537)
        reply.readyRead.connect(lambda r=reply: r.abort() if r.bytesAvailable() > 65536 else None)
        self._reply = reply
        reply.finished.connect(lambda r=reply, g=generation, a=is_api: self._on_reply(r, g, a))

    def _on_reply(self, reply, generation: int, is_api: bool) -> None:
        if generation != self._generation or reply is not self._reply:
            reply.deleteLater()
            return
        self._reply = None
        if reply.error():
            reply.deleteLater()
            self._request_next(generation)
            return
        payload = bytes(reply.readAll())
        reply.deleteLater()
        if len(payload) > 65536:
            self._request_next(generation)
            return
        version_text = ""
        try:
            if is_api:
                version_text = str(json.loads(payload.decode("utf-8")).get("tag_name", ""))
            else:
                version_text = payload.decode("utf-8-sig").strip()
        except (UnicodeDecodeError, ValueError, AttributeError):
            self._request_next(generation)
            return
        latest = _parse_version(version_text, allow_prefix=is_api)
        if latest is None:
            self._request_next(generation)
            return
        if self._current_version is None:
            message = f"最新版本：{latest.toString()}。当前版本未知，无法比较。"
        else:
            comparison = QVersionNumber.compare(latest, self._current_version)
            if comparison > 0:
                message = f"发现新版本：{latest.toString()}。"
                self.release_button.setEnabled(True)
            elif comparison == 0:
                message = "当前已是最新版本。"
            else:
                message = f"当前版本高于最新发布版本（{latest.toString()}）。"
        self._finish(message)

    def _on_timeout(self) -> None:
        self._generation += 1
        reply, self._reply = self._reply, None
        if reply is not None:
            reply.abort()
            reply.deleteLater()
        self._finish("检查更新超时，请稍后重试。")

    def _finish(self, message: str) -> None:
        self._timeout.stop()
        self.status_label.setText(message)
        self.check_button.setEnabled(True)
        self.check_button.setText("重新检查" if message.startswith("检查更新") else "检查更新")

    def open_release_page(self) -> None:
        if not self._release_url:
            return
        if not QDesktopServices.openUrl(QUrl(self._release_url)):
            QMessageBox.warning(self, "无法打开发布页面", f"请手动访问：\n{self._release_url}")

    def _cancel_check(self) -> None:
        self._generation += 1
        self._timeout.stop()
        reply, self._reply = self._reply, None
        if reply is not None:
            reply.abort()
            reply.deleteLater()
        self.check_button.setEnabled(True)
        self.check_button.setText("检查更新")

    def reject(self) -> None:
        self._cancel_check()
        super().reject()

    def closeEvent(self, event) -> None:
        self._cancel_check()
        super().closeEvent(event)


class ContactDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("联系我们")
        self.setModal(False)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("联系邮箱："))
        self.email_label = QLabel(EMAIL)
        self.email_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.email_label)
        buttons = QHBoxLayout()
        self.email_button = QPushButton("发送邮件")
        self.copy_button = QPushButton("复制邮箱")
        self.close_button = QPushButton("关闭")
        buttons.addWidget(self.email_button)
        buttons.addWidget(self.copy_button)
        buttons.addStretch(1)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)
        self.email_button.clicked.connect(self.open_email)
        self.copy_button.clicked.connect(self.copy_email)
        self.close_button.clicked.connect(self.close)

    def open_email(self) -> None:
        if not QDesktopServices.openUrl(QUrl(f"mailto:{EMAIL}")):
            QMessageBox.warning(self, "无法打开邮件应用", f"请复制邮箱地址联系：\n{EMAIL}")

    def copy_email(self) -> None:
        QApplication.clipboard().setText(EMAIL)
        self.copy_button.setText("已复制")
