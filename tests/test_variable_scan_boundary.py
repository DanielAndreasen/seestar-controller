"""Package boundary tests for seestar_controller.variable_scan — the pure
core must never import GTK (``gi``) or PySide6, nor the widget/link layers,
enforced in a fresh subprocess like photometry's/gaia's/moving-objects'
boundary test, plus a source scan and the module-set / public-API checks.
Since pyside6-migration ticket 11 the GTK widget module (``view``) is
deleted — the package is pure only (the Qt port lives in
``seestar_controller.qt``)."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

VARIABLE_SCAN_PACKAGE_DIR = (
    Path(__file__).resolve().parent.parent / "src" / "seestar_controller" / "variable_scan"
)


def test_variable_scan_package_imports_no_gi_no_link_no_ui_no_enhance():
    code = (
        "import sys;"
        "import seestar_controller.variable_scan;"
        "import seestar_controller.variable_scan.errors;"
        "import seestar_controller.variable_scan.stats;"
        "import seestar_controller.variable_scan.settings;"
        "import seestar_controller.variable_scan.scan;"
        "import seestar_controller.variable_scan.persist;"
        "import seestar_controller.variable_scan.render;"
        "import seestar_controller.variable_scan.export;"
        "import seestar_controller.variable_scan.controller;"
        "assert 'gi' not in sys.modules, 'GTK imported';"
        "assert 'PySide6' not in sys.modules, 'Qt imported';"
        "assert 'seestar_controller.link' not in sys.modules, 'link imported eagerly';"
        "assert 'seestar_controller.ui' not in sys.modules, 'ui imported eagerly';"
        "assert 'seestar_controller.enhance' not in sys.modules, 'enhance imported eagerly';"
        "print('clean')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "clean" in result.stdout


#: Pure modules must never import gi / PySide6 / link / ui / enhance. Since
#: ticket 11 there is no widget module left in this package (the GTK ``view``
#: was deleted; the Qt port lives in ``seestar_controller.qt``).
PURE_MODULES = {
    "__init__",
    "errors",
    "stats",
    "settings",
    "scan",
    "persist",
    "render",
    "export",
    "controller",
}


def test_variable_scan_modules_source_scan_no_gi_no_pyside6_import():
    for path in sorted(VARIABLE_SCAN_PACKAGE_DIR.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        assert path.stem in PURE_MODULES, f"unexpected module {path.name}"
        assert not re.search(r"^\s*(import gi|from gi)\b", source, re.MULTILINE), (
            f"{path.name} imports gi"
        )
        assert not re.search(r"^\s*(import PySide6|from PySide6)\b", source, re.MULTILINE), (
            f"{path.name} imports PySide6"
        )
        assert not re.search(
            r"^\s*(import|from)\s+seestar_controller\.(link|ui|enhance)\b",
            source,
            re.MULTILINE,
        ), f"{path.name} imports link/ui/enhance"


def test_variable_scan_package_module_set():
    # ticket 11: the GTK widget module (view) is deleted — pure modules only
    modules = {path.stem for path in VARIABLE_SCAN_PACKAGE_DIR.glob("*.py")}
    assert modules == PURE_MODULES


def test_variable_scan_has_no_widget_exports_since_ticket_11():
    from seestar_controller import variable_scan

    # the GTK widget module was deleted in ticket 11: no lazy widget exports
    # remain (the Qt port lives in seestar_controller.qt)
    assert not hasattr(variable_scan, "_WIDGET_EXPORTS")
    assert "VariableScanView" not in variable_scan.__all__


def test_variable_scan_public_api_is_exported_from_package():
    from seestar_controller import variable_scan

    for name in variable_scan.__all__:
        assert hasattr(variable_scan, name), name
    for name in (
        "ScanError",
        "FieldStar",
        "LightcurvePoint",
        "StarScanResult",
        "SkippedScanFrame",
        "ScanReport",
        "ScanResultRecord",
        "ScanController",
        "ScanSnapshot",
        "scan_project",
        "save_scan_results",
        "scan_results",
        "latest_scan_results",
        "load_scan_threshold",
        "set_scan_threshold",
        "validate_threshold",
        "median",
        "mad",
        "variability_index",
        "DEFAULT_THRESHOLD",
        "DEFAULT_MIN_FRAMES",
        "DEFAULT_EXCLUDE_RADIUS_PX",
        "ENSEMBLE_COMPS",
        "ENSEMBLE_FIELD_MEDIAN",
        "SCAN_RESULTS_TABLE",
        "THRESHOLD_CONFIG_KEY",
        "render_blink_frames",
        "render_blink_gif",
        "render_cutout_image",
        "extract_cutout",
        "tonemap_gray",
        "export_candidates_csv",
        "save_scan_points",
        "load_scan_points",
        "points_path",
    ):
        assert name in variable_scan.__all__, name
