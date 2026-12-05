"""Package boundary tests for seestar_controller.native_import — the pure
importer of native scope runs (native-run-import ticket 01) must never import
GTK (``gi``) or PySide6, nor the widget (``qt``) / link layers; the store
IS allowed (the import writes through it). The astropy import must stay
LAZY (inside ``read_fits_header``), so importing the package never pulls
astropy in. Enforced in a fresh subprocess (like weather's/stacking's
boundary tests) plus a source scan and the module-set / public-API checks.
``tests/test_pyside6_boundary.py`` covers the package too (it rglobs all of
src/)."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

PACKAGE_DIR = (
    Path(__file__).resolve().parent.parent / "src" / "seestar_controller" / "native_import"
)


def test_native_import_package_imports_no_toolkit_no_link_lazy_astropy():
    code = (
        "import sys;"
        "import seestar_controller.native_import;"
        "import seestar_controller.native_import.core;"
        "import seestar_controller.native_import.errors;"
        "assert 'gi' not in sys.modules, 'GTK imported';"
        "assert 'PySide6' not in sys.modules, 'Qt imported';"
        "assert 'astropy' not in sys.modules, 'astropy imported eagerly';"
        "assert 'seestar_controller.link' not in sys.modules, 'link imported eagerly';"
        "assert 'seestar_controller.qt' not in sys.modules, 'qt imported eagerly';"
        "import seestar_controller.store;"
        "assert 'seestar_controller.store' in sys.modules, 'store not imported';"
        "print('clean')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "clean" in result.stdout


#: The pure modules of the package — a new module must be added here.
PURE_MODULES = {
    "__init__",
    "core",
    "errors",
}

#: Forbidden import patterns in the package sources (toolkits + link/qt).
FORBIDDEN_IMPORT = re.compile(
    r"^\s*(import|from)\s+(gi\b|PySide6\b|seestar_controller\.link\b|seestar_controller\.qt\b|\.\.\.?link\b)",
    re.MULTILINE,
)

#: astropy may only be imported inside a function body (lazy) — a module-top
#: ``import astropy`` / ``from astropy`` is a boundary violation.
TOP_LEVEL_ASTROPY = re.compile(r"^(?:import astropy|from astropy)", re.MULTILINE)


def test_native_import_modules_source_scan():
    for path in sorted(PACKAGE_DIR.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        assert path.stem in PURE_MODULES, f"unexpected module {path.name}"
        assert not FORBIDDEN_IMPORT.search(source), f"forbidden import in {path.name}"
        assert not TOP_LEVEL_ASTROPY.search(source), f"eager astropy import in {path.name}"


def test_public_api_is_exported_from_the_package():
    import seestar_controller.native_import as pkg

    for name in (
        "scan_runs",
        "plan_run",
        "import_run",
        "parse_native_filename",
        "classify_file",
        "read_fits_header",
        "NativeRun",
        "NativeFile",
        "NativeHeader",
        "FilenameMeta",
        "PlannedSession",
        "PlannedFile",
        "ImportResult",
        "ImportedSession",
        "NativeImportError",
        "MYWORKS_DIR",
        "SUB_FOLDER_SUFFIXES",
        "DEFAULT_SESSION_GAP_SECONDS",
    ):
        assert name in pkg.__all__, name
        assert hasattr(pkg, name), name
