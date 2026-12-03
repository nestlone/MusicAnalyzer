from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import QApplication

from gui.main_window import MainWindow


def _repair_shortcut_icons() -> None:
    if os.name != "nt":
        return
    icon_path = Path(__file__).resolve().parent / "assets" / "MusicAnalyzer.ico"
    if not icon_path.is_file():
        return
    icon = str(icon_path).replace("'", "''") + ",0"
    script = (
        "$icon='" + icon + "'; $w=New-Object -ComObject WScript.Shell; "
        "$paths=@((Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) 'Music Analyzer.lnk'), "
        "(Join-Path ([Environment]::GetFolderPath('Programs')) 'Music Analyzer.lnk')); "
        "foreach($p in $paths){ if(Test-Path -LiteralPath $p){ "
        "$s=$w.CreateShortcut($p); if($s.IconLocation -ne $icon){ "
        "$s.IconLocation=$icon; $s.Save() } } }"
    )
    try:
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True,
            timeout=15,
            creationflags=0x08000000,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Music Analyzer")
    app.setOrganizationName("MusicAnalyzer")
    app.setFont(QFont("Microsoft YaHei UI", 10))
    icon_path = Path(__file__).resolve().parent / "assets" / "MusicAnalyzer.ico"
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))
    _repair_shortcut_icons()
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
