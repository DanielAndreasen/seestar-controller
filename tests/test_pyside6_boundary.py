"""Toolkit-boundary test for the pyside6-migration: every PURE module of
seestar_controller must import neither ``gi`` (the removed GTK toolkit) nor
``PySide6`` (the Qt toolkit). Only the widget modules under
``seestar_controller/qt/`` may import ``PySide6`` — and after ticket 11 NO
module anywhere in ``src/`` may import ``gi`` at all (the GTK widget layer was
deleted).

Enforced two ways, like the per-package boundary tests
(test_report_boundary.py, test_astrometry_boundary.py, …):

1. a fresh subprocess imports EVERY pure module (all of
   ``src/seestar_controller`` except the widget allowlist) and asserts
   neither ``gi`` nor ``PySide6`` ever lands in ``sys.modules``;
2. a source scan: any ``import gi`` / ``from gi`` in a src file fails the
   suite outright (GTK is gone), and any ``import PySide6`` /
   ``from PySide6`` must be in the widget allowlist (the pyproject
   ty-override src entries — the whole ``qt/`` package).
"""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src" / "seestar_controller"

#: Toolkit import patterns — a pure module must never match these.
TOOLKIT_IMPORT = re.compile(
    r"^\s*(import|from)\s+(gi\b|PySide6\b)", re.MULTILINE
)

#: GTK import pattern — after ticket 11 NO src file may match this at all.
GI_IMPORT = re.compile(r"^\s*(import|from)\s+gi\b", re.MULTILINE)


def _widget_allowlist() -> set[str]:
    """The widget modules allowed to import PySide6: the src entries of
    pyproject's ``[[tool.ty.overrides]]`` include list — read from pyproject
    so the two never drift. Since ticket 11 these are exactly the modules
    under ``qt/`` (the GTK widget entries were removed together with the GTK
    widget modules).
    """
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    allowed = set()
    for override in pyproject["tool"]["ty"]["overrides"]:
        for include in override["include"]:
            if include.startswith("src/seestar_controller/"):
                # normalize to the path relative to the package dir, matching
                # _src_rel() below
                allowed.add(
                    Path(include).relative_to("src/seestar_controller").as_posix()
                )
    # the whole qt package is the PySide6 widget layer
    for path in (SRC_DIR / "qt").rglob("*.py"):
        allowed.add(path.relative_to(SRC_DIR).as_posix())
    return allowed


def _src_rel(path: Path) -> str:
    """The package-relative posix path (relative to ``src/seestar_controller``)."""
    return path.relative_to(SRC_DIR).as_posix()


def _pure_modules() -> list[str]:
    """Dotted module names of every pure (non-widget) module under src."""
    allowed = _widget_allowlist()
    modules = []
    for path in sorted(SRC_DIR.rglob("*.py")):
        if _src_rel(path) in allowed:
            continue
        parts = list(path.relative_to(SRC_DIR).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if parts:
            modules.append("seestar_controller." + ".".join(parts))
    return modules


def test_every_pure_module_imports_neither_gi_nor_pyside6():
    modules = _pure_modules()
    assert modules, "no pure modules found — the scan broke"
    code = (
        "import sys;\n"
        + "".join(f"import {m};\n" for m in modules)
        + "assert 'gi' not in sys.modules, 'GTK (gi) imported by a pure module';\n"
        + "assert 'PySide6' not in sys.modules, 'PySide6 imported by a pure module';\n"
        + "assert not any(m == 'gi' or m.startswith(('gi.', 'PySide6')) for m in sys.modules);\n"
        + "print('clean', len(" + repr(modules) + "));\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "clean" in result.stdout


def test_no_gi_import_remains_anywhere_in_src():
    """Ticket 11: the GTK widget layer is deleted — no ``import gi`` /
    ``from gi`` may remain in ANY src file (widget allowlist included)."""
    offenders = []
    for path in sorted(SRC_DIR.rglob("*.py")):
        if GI_IMPORT.search(path.read_text(encoding="utf-8")):
            offenders.append(_src_rel(path))
    assert not offenders, f"gi imports remain in src (GTK was removed in ticket 11): {offenders}"


def test_source_scan_toolkit_imports_only_in_widget_modules():
    allowed = _widget_allowlist()
    offenders = []
    for path in sorted(SRC_DIR.rglob("*.py")):
        rel = _src_rel(path)
        source = path.read_text(encoding="utf-8")
        if TOOLKIT_IMPORT.search(source) and rel not in allowed:
            offenders.append(rel)
    assert not offenders, f"pure modules importing a GUI toolkit: {offenders}"


def test_widget_allowlist_is_exactly_the_qt_package():
    """Sanity: since ticket 11 the only widget layer is ``qt/`` — the
    allowlist is non-empty, covers exactly the qt package, and contains no
    GTK widget files."""
    allowed = _widget_allowlist()
    qt_files = {p.relative_to(SRC_DIR).as_posix() for p in (SRC_DIR / "qt").rglob("*.py")}
    assert allowed == qt_files
    # pure modules are NOT in the allowlist
    assert "observing/queue.py" not in allowed
    assert "ui/state.py" not in allowed
    assert "link/device.py" not in allowed


def test_qt_package_init_imports_no_toolkit():
    """`import seestar_controller.qt` itself must stay toolkit-free (lazy PEP
    562 exports), so the CLI/boundary paths never pull in Qt."""
    code = (
        "import sys;"
        "import seestar_controller.qt;"
        "assert 'PySide6' not in sys.modules, 'qt package init imports PySide6';"
        "assert 'gi' not in sys.modules;"
        "print('clean')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "clean" in result.stdout
