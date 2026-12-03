from unittest.mock import patch

import main


def test_shortcut_icon_repair_updates_existing_links_only(monkeypatch):
    monkeypatch.setattr(main.os, "name", "nt")
    with patch.object(main.subprocess, "run") as run:
        main._repair_shortcut_icons()

    command = run.call_args.args[0]
    script = command[-1]
    assert "MusicAnalyzer.ico,0" in script
    assert "Test-Path -LiteralPath" in script
    assert "CreateShortcut($p)" in script
    assert "Save()" in script
    assert "New-Item" not in script


def test_shortcut_icon_repair_skips_non_windows():
    with patch.object(main.os, "name", "posix"), patch.object(main.subprocess, "run") as run:
        main._repair_shortcut_icons()
    run.assert_not_called()
