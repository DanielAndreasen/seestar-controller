"""CLI `gui` subcommand PySide6 error path (pyside6-migration ticket 01).

The `gui` extra is pure pip (PySide6 ships official manylinux wheels covering
CPython 3.14), so `seestar-controller gui` without the extra must fail
cleanly with a message naming `uv sync --extra gui` — no traceback, no
system-package instructions (there is no legacy `gui-gtk` path anymore — GTK was removed in ticket 11).

Pure tests: no PySide6 import, no network. The import of
`seestar_controller.qt.app` is forced to fail (or faked) via `sys.modules`,
so these run identically on headless machines and on desktops where PySide6
IS installed.
"""

import sys
import types

import pytest

from seestar_controller import cli


def _block_qt_app_import(monkeypatch):
    """Make `from .qt.app import main` raise ImportError, as when PySide6 is
    not installed (no `gui` extra)."""
    monkeypatch.setitem(sys.modules, "seestar_controller.qt.app", None)


def test_gui_without_pyside6_fails_cleanly_naming_the_gui_extra(monkeypatch, capsys):
    _block_qt_app_import(monkeypatch)

    rc = cli.main(["gui"])

    assert rc == 1
    err = capsys.readouterr().err
    # no traceback, a clean error line first
    assert err.startswith("error:")
    assert "Traceback" not in err
    # names the underlying cause and the pure-pip fix
    assert "PySide6" in err
    assert "uv sync --extra gui" in err
    assert "uv pip install" in err
    assert "pyside6" in err
    # the fix is wheels-only: no system build deps in the message
    assert "libgirepository" not in err
    assert "pkg-config" not in err


def test_gui_missing_pyside6_message_helper_directly():
    msg = cli._gui_missing_pyside6_message(ImportError("No module named 'PySide6'"))
    assert "No module named 'PySide6'" in msg
    assert "uv sync --extra gui" in msg
    assert "PySide6" in msg


def test_gui_launches_and_propagates_exit_code_when_pyside6_importable(monkeypatch, capsys):
    """When `qt.app` imports fine, `gui` runs its main() and returns its code."""
    fake_app = types.ModuleType("seestar_controller.qt.app")
    calls = []

    def fake_main() -> int:
        calls.append(1)
        return 42

    fake_app.__dict__["main"] = fake_main
    monkeypatch.setitem(sys.modules, "seestar_controller.qt.app", fake_app)

    rc = cli.main(["gui"])

    assert rc == 42
    assert calls == [1]
    assert capsys.readouterr().err == ""


def test_gui_help_mentions_pyside6_and_the_gui_extra(capsys):
    parser = cli.build_parser()
    with pytest.raises(SystemExit) as excinfo:
        parser.parse_args(["gui", "--help"])
    assert excinfo.value.code == 0
    # argparse wraps help to the terminal width, so normalize whitespace and
    # assert only hyphen-free substrings.
    out = " ".join(capsys.readouterr().out.split())
    assert "PySide6" in out
    assert "Qt" in out
    assert "uv sync" in out
    assert "extra gui" in out


def test_cli_help_works_without_importing_any_gui_toolkit():
    """The headless path, in a fresh process: `--help` lists both gui entries
    and never imports a toolkit — even when the gui extra IS installed."""
    import subprocess

    code = (
        "import sys\n"
        "from seestar_controller import cli\n"
        "try:\n"
        "    cli.main(['--help'])\n"
        "except SystemExit as exc:\n"
        "    assert exc.code == 0, exc.code\n"
        "assert 'gi' not in sys.modules, 'cli imported gi'\n"
        "assert 'PySide6' not in sys.modules, 'cli imported PySide6'\n"
        "print('clean')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "clean" in result.stdout
