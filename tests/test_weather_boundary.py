"""Package boundary tests for seestar_controller.weather — the pure weather
core (weather-logging ticket 01) must never import GTK (``gi``) or PySide6,
nor the widget/link/ui layers, enforced in a fresh subprocess (like
photometry's/gaia's/variable-scan's boundary tests) plus a source scan and
the module-set / public-API checks. ``seestar_controller.store`` IS allowed
(the logger writes the ``weather_log`` table through it); the package stays
stdlib-only otherwise — no astropy, so the default-location resolution stays
in the Qt layer (``Site.from_settings``).
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

WEATHER_PACKAGE_DIR = (
    Path(__file__).resolve().parent.parent / "src" / "seestar_controller" / "weather"
)


def test_weather_package_imports_no_gi_no_pyside6_no_link_no_ui_no_astropy():
    code = (
        "import sys;"
        "import seestar_controller.weather;"
        "import seestar_controller.weather.errors;"
        "import seestar_controller.weather.openmeteo;"
        "import seestar_controller.weather.logger;"
        "assert 'gi' not in sys.modules, 'GTK imported';"
        "assert 'PySide6' not in sys.modules, 'Qt imported';"
        "assert 'astropy' not in sys.modules, 'astropy imported';"
        "assert 'seestar_controller.link' not in sys.modules, 'link imported eagerly';"
        "assert 'seestar_controller.ui' not in sys.modules, 'ui imported eagerly';"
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
    "errors",
    "openmeteo",
    "logger",
}


def test_weather_modules_source_scan_no_toolkit_or_widget_layer_import():
    for path in sorted(WEATHER_PACKAGE_DIR.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        assert path.stem in PURE_MODULES, f"unexpected module {path.name}"
        assert not re.search(r"^\s*(import gi|from gi)\b", source, re.MULTILINE), (
            f"{path.name} imports gi"
        )
        assert not re.search(r"^\s*(import PySide6|from PySide6)\b", source, re.MULTILINE), (
            f"{path.name} imports PySide6"
        )
        assert not re.search(
            r"^\s*(import|from)\s+(astropy|seestar_controller\.(link|ui|qt|enhance))\b",
            source,
            re.MULTILINE,
        ), f"{path.name} imports astropy/link/ui/qt/enhance"
        assert not re.search(
            r"^\s*(import|from)\s+seestar_controller\.weather\b",
            source,
            re.MULTILINE,
        ), f"{path.name} uses an absolute self-import (use relative imports)"


def test_weather_package_module_set():
    modules = {path.stem for path in WEATHER_PACKAGE_DIR.glob("*.py")}
    assert modules == PURE_MODULES


def test_weather_public_api_is_exported_from_package():
    from seestar_controller import weather

    for name in weather.__all__:
        assert hasattr(weather, name), name
    for name in (
        "WeatherError",
        "CurrentWeather",
        "Fetcher",
        "WeatherLogger",
        "API_BASE_URL",
        "CURRENT_VARIABLES",
        "DEFAULT_TIMEOUT_S",
        "WEATHER_POLL_INTERVAL_S",
        "build_current_url",
        "default_fetcher",
        "fetch_current_json",
        "fetch_current_weather",
        "parse_current",
        "validate_coordinates",
        "weather_code_description",
    ):
        assert name in weather.__all__, name


def test_weather_package_is_covered_by_the_global_pyside6_boundary_scan():
    """The global boundary test imports every pure module — the weather
    package must be among them (no PySide6/gi may leak in)."""
    from test_pyside6_boundary import _pure_modules

    modules = _pure_modules()
    assert "seestar_controller.weather" in modules
    assert "seestar_controller.weather.openmeteo" in modules
    assert "seestar_controller.weather.logger" in modules
