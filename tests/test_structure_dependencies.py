import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import structure_dependencies as installer


def test_natten_compatibility_patch_is_valid_git_diff():
    patch = Path(__file__).resolve().parents[1] / "model_compat" / "natten-0.14.6-msvc.patch"
    result = subprocess.run(
        ["git", "apply", "--numstat", str(patch)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert len(result.stdout.splitlines()) == 5


def test_ready_structure_dependencies_are_not_reinstalled():
    with patch.object(installer, "_verify", return_value=True), \
         patch.object(installer, "_pip") as pip_install, \
         patch.object(installer, "_clone") as clone:
        installer.ensure()

    pip_install.assert_not_called()
    clone.assert_not_called()


def test_version_mismatch_is_detected_before_importing_native_modules():
    with patch.object(installer, "version", side_effect=["1.1.0", "0.14.5"]), \
         patch.object(installer.importlib, "import_module") as import_module:
        assert installer._verify() is False

    import_module.assert_not_called()


def test_missing_structure_stack_installs_pinned_sources_without_torch(monkeypatch):
    monkeypatch.setattr(installer.importlib, "import_module", lambda name: SimpleNamespace(__version__="2.15.0") if name == "torch" else None)
    monkeypatch.setattr(installer.shutil, "which", lambda name: "git.exe" if name == "git" else None)
    with patch.object(installer.os, "name", "nt"), \
         patch.object(installer, "_verify", side_effect=[False, True]), \
         patch.object(installer, "_ensure_build_tools") as ensure_tools, \
         patch.object(installer, "_clone") as clone, \
         patch.object(installer, "_run"), \
         patch.object(installer, "_pip") as pip_install:
        installer.ensure()

    ensure_tools.assert_called_once_with()
    assert clone.call_count == 3
    cloned = {call.args[0]: call.args[1:] for call in clone.call_args_list}
    assert cloned["mir-aidj/all-in-one"][0] == installer.ALLIN1_SOURCE_REVISION
    assert cloned["CPJKU/madmom"][0] == installer.MADMOM_SOURCE_REVISION
    assert clone.call_args_list[1].kwargs == {"submodules": True}
    assert cloned["SHI-Labs/NATTEN"][0] == installer.NATTEN_TAG
    assert pip_install.call_count == 5
    assert all("torch" not in " ".join(call.args).lower() for call in pip_install.call_args_list)


def test_local_natten_version_suffix_is_accepted(monkeypatch):
    import sys
    import types

    functional = types.ModuleType("natten.functional")
    for name in ("natten1dav", "natten1dqkrpb", "natten2dav", "natten2dqkrpb"):
        setattr(functional, name, object())
    monkeypatch.setitem(sys.modules, "natten", types.ModuleType("natten"))
    monkeypatch.setitem(sys.modules, "natten.functional", functional)
    with patch.object(installer, "version", side_effect=["1.1.0", "0.14.6+musiccompat3"]), \
         patch.object(installer.importlib, "import_module", side_effect=lambda name: object()):
        assert installer._verify() is True


def test_msvc_detection_uses_vswhere(monkeypatch, tmp_path):
    monkeypatch.setattr(installer.os, "name", "nt")
    monkeypatch.setattr(installer.shutil, "which", lambda name: None)
    vswhere = tmp_path / "vswhere.exe"
    vswhere.write_bytes(b"")
    monkeypatch.setattr(installer, "_find_vswhere", lambda: vswhere)
    with patch.object(installer.subprocess, "run",
                      return_value=SimpleNamespace(stdout="C:\BuildTools\n")) as run:
        assert installer._msvc_installed() is True
    assert run.call_args.args[0][1:] == [
        "-latest", "-products", "*", "-requires", installer.VC_TOOLS_COMPONENT,
        "-property", "installationPath",
    ]
    with patch.object(installer.subprocess, "run", return_value=SimpleNamespace(stdout="\n")):
        assert installer._msvc_installed() is False


def test_ensure_build_tools_skips_when_installed():
    with patch.object(installer, "_msvc_installed", return_value=True), \
         patch.object(installer.urllib.request, "urlopen") as urlopen, \
         patch.object(installer.subprocess, "run") as run:
        installer._ensure_build_tools()
    urlopen.assert_not_called()
    run.assert_not_called()


def test_ensure_build_tools_installs_when_missing():
    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, n=-1):
            return b""

    with patch.object(installer, "_msvc_installed", side_effect=[False, True]), \
         patch.object(installer.urllib.request, "urlopen", lambda *a, **k: FakeResponse()), \
         patch.object(installer.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
        installer._ensure_build_tools()
    command = " ".join(run.call_args.args[0])
    assert "Start-Process" in command
    assert "-Verb RunAs" in command
    assert "--add Microsoft.VisualStudio.Workload.VCTools" in command
    assert "--includeRecommended" in command


def test_ensure_build_tools_reports_cancelled_install():
    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, n=-1):
            return b""

    import pytest
    with patch.object(installer, "_msvc_installed", return_value=False), \
         patch.object(installer.urllib.request, "urlopen", lambda *a, **k: FakeResponse()), \
         patch.object(installer.subprocess, "run", return_value=SimpleNamespace(returncode=1)):
        with pytest.raises(RuntimeError, match="手动安装"):
            installer._ensure_build_tools()
