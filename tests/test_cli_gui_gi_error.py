"""CLI `gui-gtk` subcommand gi/PyGObject error path (dependency-upgrade issue
06; the legacy GTK shell, kept until the pyside6-migration follow-up tickets
port the remaining views).

Since the Python 3.14 bump the system PyGObject (cp312-only) cannot load in
the 3.14 venv, so `seestar-controller gui-gtk` must fail cleanly with a
message naming the chosen fix (docs/wiki/dependency-upgrade.md, issue-06
entry, 2026-11-21): system packages on a 3.14 system python + system-site-packages
venv (option A), else a PyGObject source build into the venv (option B — no
cp314 wheel exists on PyPI; the `gui` extra is now PySide6 and no longer
installs PyGObject).

Pure tests: no gi import, no network. The import of `seestar_controller.ui.app`
is forced to fail (or faked) via `sys.modules`, so these run identically on
headless machines and on desktops where gi IS installed.
"""

import sys
import tomllib
import types
from pathlib import Path

import pytest

from seestar_controller import cli

REPO_ROOT = Path(__file__).resolve().parent.parent


def _block_app_import(monkeypatch):
    """Make `from .ui.app import main` raise ImportError, as when gi is missing."""
    monkeypatch.setitem(sys.modules, "seestar_controller.ui.app", None)


def test_gui_gtk_without_3_14_gi_fails_cleanly_naming_both_fixes(monkeypatch, capsys):
    _block_app_import(monkeypatch)

    rc = cli.main(["gui-gtk"])

    assert rc == 1
    err = capsys.readouterr().err
    # no traceback, a clean error line first
    assert err.startswith("error:")
    assert "Traceback" not in err
    # names the underlying cause
    assert "gi" in err
    # option A: system packages on a 3.14 system python + system-site-packages venv
    assert "python3-gi" in err
    assert "gir1.2-gtk-4.0" in err
    assert "gir1.2-adw-1" in err
    assert "uv venv --system-site-packages --clear .venv && uv sync" in err
    # option B: source build into the venv (no cp314 wheel on PyPI)
    assert "libgirepository-2.0-dev" in err
    assert "libcairo2-dev" in err
    assert "uv pip install" in err
    assert "pygobject pycairo" in err
    # points at the dated wiki entry
    assert "docs/wiki/dependency-upgrade.md" in err


def test_gui_gtk_missing_gi_message_helper_directly():
    msg = cli._gui_missing_gi_message(ImportError("No module named 'gi'"))
    assert "No module named 'gi'" in msg
    assert "pygobject pycairo" in msg
    assert "python3-gi" in msg


def test_gui_gtk_launches_and_propagates_exit_code_when_gi_importable(monkeypatch, capsys):
    """When `ui.app` imports fine, `gui-gtk` runs its main() and returns its code."""
    fake_app = types.ModuleType("seestar_controller.ui.app")
    calls = []

    def fake_main() -> int:
        calls.append(1)
        return 42

    fake_app.__dict__["main"] = fake_main
    monkeypatch.setitem(sys.modules, "seestar_controller.ui.app", fake_app)

    rc = cli.main(["gui-gtk"])

    assert rc == 42
    assert calls == [1]
    assert capsys.readouterr().err == ""


def test_gui_gtk_help_mentions_the_3_14_gi_fixes(capsys):
    parser = cli.build_parser()
    with pytest.raises(SystemExit) as excinfo:
        parser.parse_args(["gui-gtk", "--help"])
    assert excinfo.value.code == 0
    # argparse wraps help to the terminal width (break_on_hyphens=True splits
    # tokens like "system-site-packages" into "system- site-packages"), so
    # normalize whitespace and assert only hyphen-free substrings — those can
    # never be split mid-token at any COLUMNS width.
    out = " ".join(capsys.readouterr().out.split())
    assert "PyGObject" in out
    # fix A: system packages + system-site-packages venv
    assert "uv venv" in out
    assert "clear .venv" in out
    # fix B: the PyGObject source build
    assert "pygobject" in out
    assert "pycairo" in out


def test_gui_toolkit_is_optional_extra_never_hard_dependency():
    """Headless installs must keep working: the GUI toolkit (PySide6 in the
    `gui` extra; PyGObject only via a manual source build) lives ONLY in the
    opt-in extras, never in the hard `dependencies` list."""
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    hard = pyproject["project"]["dependencies"]
    for toolkit in ("pyside6", "pygobject", "pycairo"):
        assert not any(toolkit in d.lower() for d in hard)
    extras = pyproject["project"]["optional-dependencies"]
    assert "gui" in extras
    gui = extras["gui"]
    # pyside6-migration: the gui extra is PySide6 now, pygobject/pycairo dropped
    assert any("pyside6" in d for d in gui)
    assert not any("pygobject" in d or "pycairo" in d for d in gui)


def test_lockfile_gates_gui_extra_behind_extra_marker():
    """uv.lock must record the PySide6 family only under `extra == 'gui'`, so
    a plain `uv sync` never installs it (headless path unchanged), and the
    PyGObject source-build packages are gone from the lock entirely."""
    lock = (REPO_ROOT / "uv.lock").read_text()
    assert 'name = "pyside6"' in lock
    assert 'name = "shiboken6"' in lock
    assert "extra == 'gui'" in lock
    assert 'name = "pygobject"' not in lock
    assert 'name = "pycairo"' not in lock
