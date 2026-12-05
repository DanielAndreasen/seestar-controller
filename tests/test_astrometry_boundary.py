"""Package boundary tests for seestar_controller.astrometry — the pure core
must never import GTK (``gi``) or PySide6, nor the
widget/link/ui/enhance/photometry layers, and must stay
astropy/photutils/matplotlib-free at import time (those are lazy inside
functions), enforced in a fresh subprocess plus a source scan. Since
pyside6-migration ticket 11 the GTK widget module (``view``) is deleted —
the package is pure only (the Qt ports live in ``seestar_controller.qt``)."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ASTROMETRY_PACKAGE_DIR = (
    Path(__file__).resolve().parent.parent / "src" / "seestar_controller" / "astrometry"
)

#: Pure modules must never import gi / PySide6 / link / ui / enhance /
#: photometry. Since ticket 11 there is no widget module left in this
#: package (the GTK ``view`` was deleted; the Qt ports live in
#: ``seestar_controller.qt``).
PURE_MODULES = {
    "__init__",
    "annotate",
    "controller",
    "drift",
    "errors",
    "export",
    "plot",
    "solve",
    "session",
    "wcs",
}


def test_astrometry_package_imports_no_gi_no_link_no_ui_no_astropy():
    code = (
        "import sys;"
        "import seestar_controller.astrometry;"
        "import seestar_controller.astrometry.errors;"
        "import seestar_controller.astrometry.wcs;"
        "import seestar_controller.astrometry.solve;"
        "import seestar_controller.astrometry.session;"
        "import seestar_controller.astrometry.drift;"
        "import seestar_controller.astrometry.annotate;"
        "import seestar_controller.astrometry.export;"
        "import seestar_controller.astrometry.plot;"
        "import seestar_controller.astrometry.controller;"
        "assert 'gi' not in sys.modules, 'GTK imported';"
        "assert 'PySide6' not in sys.modules, 'Qt imported';"
        "assert 'seestar_controller.link' not in sys.modules, 'link imported eagerly';"
        "assert 'seestar_controller.ui' not in sys.modules, 'ui imported eagerly';"
        "assert 'seestar_controller.enhance' not in sys.modules, 'enhance imported eagerly';"
        "assert 'seestar_controller.photometry' not in sys.modules, 'photometry imported';"
        "assert 'astropy' not in sys.modules, 'astropy imported at module level';"
        "assert 'photutils' not in sys.modules, 'photutils imported at module level';"
        "assert 'matplotlib' not in sys.modules, 'matplotlib imported at module level';"
        "print('clean')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "clean" in result.stdout


def test_astrometry_modules_source_scan_no_gi_no_pyside6_import():
    for path in sorted(ASTROMETRY_PACKAGE_DIR.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        assert path.stem in PURE_MODULES, f"unexpected module {path.name}"
        assert not re.search(r"^\s*(import gi|from gi)\b", source, re.MULTILINE), (
            f"{path.name} imports gi"
        )
        assert not re.search(r"^\s*(import PySide6|from PySide6)\b", source, re.MULTILINE), (
            f"{path.name} imports PySide6"
        )
        assert not re.search(
            r"^\s*(import|from)\s+seestar_controller\.(link|ui|enhance|photometry)\b",
            source,
            re.MULTILINE,
        ), f"{path.name} imports link/ui/enhance/photometry"
        # astropy/photutils/matplotlib must be lazy: no module-level
        # (column-0) import
        assert not re.search(
            r"^(import|from)\s+(astropy|photutils|matplotlib)\b", source, re.MULTILINE
        ), f"{path.name} imports astropy/photutils/matplotlib at module level"


def test_astrometry_package_module_set():
    # ticket 11: the GTK widget module (view) is deleted — pure modules only
    modules = {path.stem for path in ASTROMETRY_PACKAGE_DIR.glob("*.py")}
    assert modules == PURE_MODULES


def test_astrometry_has_no_widget_exports_since_ticket_11():
    from seestar_controller import astrometry

    # the GTK widget module was deleted in ticket 11: no lazy widget exports
    # remain (the Qt ports live in seestar_controller.qt)
    assert not hasattr(astrometry, "_WIDGET_EXPORTS")
    assert "SolvePanel" not in astrometry.__all__
    assert "DriftPlotView" not in astrometry.__all__


def test_astrometry_public_api_is_exported_from_package():
    from seestar_controller import astrometry

    for name in astrometry.__all__:
        assert hasattr(astrometry, name), name
    for name in (
        "AstrometryError",
        "SolveError",
        "ExportError",
        "SolveResult",
        "StarMatch",
        "solve_frame",
        "solve_fits_file",
        "solve_project_frame",
        "solve_session_frame",
        "read_fits_bytes",
        "has_celestial_wcs",
        "header_center",
        "header_pixel_scale_arcsec",
        "provisional_wcs_cards",
        "wcs_to_cards",
        "cards_to_wcs",
        "write_wcs_to_fits",
        "SOLVERS",
        "SOLVER_AUTO",
        "SOLVER_SOLVE_FIELD",
        "SOLVER_GAIA",
        "DriftError",
        "DriftPoint",
        "DriftSeries",
        "PointingError",
        "drift_series",
        "pointing_error",
        "separation_arcsec",
        # astrometry ticket 03: annotated export + solve/drift controllers
        "render_annotated_stack",
        "annotated_png_bytes",
        "fov_corner_sky",
        "scale_bar_arcsec",
        "format_scale_bar",
        "FOV_COLOR",
        "SCALE_BAR_COLOR",
        "NICE_SCALE_BAR_ARCSEC",
        "annotated_stack_png",
        "export_annotated_png",
        "default_export_name",
        "DEFAULT_EXPORT_MAX_SIZE",
        "render_drift_png",
        "DEFAULT_WIDTH_PX",
        "DEFAULT_HEIGHT_PX",
        "DEFAULT_DPI",
        "MAX_RENDER_PX",
        "SolveController",
        "SolveSnapshot",
        "DriftController",
        "DriftSnapshot",
        "DB_CALL_TIMEOUT_S",
        # (the GTK widget names DriftPlotView / SolvePanel were removed from
        # __all__ in ticket 11 — the Qt ports live in seestar_controller.qt)
        # issue 10: batch plate-solve of a session's unsolved subs
        "SessionSolveReport",
        "SessionWcsCoverage",
        "SolvedFrame",
        "SkippedSolve",
        "SolveProgressCallback",
        "StoreCall",
        "solve_session_unsolved",
        "session_wcs_coverage",
        # issue 16: low-confidence solve quality
        "is_low_confidence_solve",
        "LOW_CONFIDENCE_MIN_STARS",
        "LOW_CONFIDENCE_MAX_RMS_ARCSEC",
    ):
        assert name in astrometry.__all__, name
    assert issubclass(astrometry.SolveError, ValueError)
    assert issubclass(astrometry.SolveError, astrometry.AstrometryError)
    assert issubclass(astrometry.ExportError, ValueError)
    assert issubclass(astrometry.ExportError, astrometry.AstrometryError)
    assert issubclass(astrometry.DriftError, ValueError)
    assert issubclass(astrometry.DriftError, astrometry.AstrometryError)
