"""Pure finding-chart tests (ui-layout ticket 03) — the
:mod:`seestar_controller.observing.finding_chart` core: the model build through
an injected star lookup (the catalog path is faked — no network), the
resolved-target/label helpers, the validation errors, and the Agg PNG
render (PIL-verified size). No gi, no PySide6, no network.

Covers:

- :func:`~seestar_controller.observing.finding_chart.resolved_targets` /
  :func:`~...entry_label` — the resolved queue entries (coord-carrying only)
  as ``(index, entry)`` pairs, and the entry labels (name / position);
- :func:`~...build_finding_chart` — the model contents (label, coord, radius,
  FOV, stars normalized from ``StandardStar`` objects AND mappings, filtered
  to the field radius, sorted brightest-first with magnitude-less stars last),
  the argument validation (:class:`~...FindingChartError`), and a failing
  star lookup propagating;
- :func:`~...default_star_lookup` — delegates to the catalog facade's
  ``lookup_standards`` (monkeypatched — no network), i.e. the existing
  resolve/catalog path, no new catalog source;
- :func:`~...render_finding_chart_png` — PNG bytes of the requested size
  (PIL-verified), the default size, the validation errors, the empty-field
  edge case;
- the lazy :mod:`seestar_controller.observing` exports of the finding-chart
  names (importing the package alone stays matplotlib-free).
"""

import io

import pytest
from PIL import Image

from seestar_controller.catalog.coords import J2000Coord
from seestar_controller.catalog.standards import StandardStar
from seestar_controller.observing import (
    FindingChartError,
    PlanQueueController,
    QueueEntry,
)
from seestar_controller.observing.finding_chart import (
    DEFAULT_FIELD_RADIUS_DEG,
    DEFAULT_FOV_DEG,
    DEFAULT_HEIGHT_PX,
    DEFAULT_WIDTH_PX,
    MAX_FIELD_RADIUS_DEG,
    SCOPE_FOV_DEG,
    build_finding_chart,
    default_star_lookup,
    entry_label,
    render_finding_chart_png,
    resolved_targets,
)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

COORD_M42 = J2000Coord(ra_deg=83.8215, dec_deg=-5.39114)  # ~ M 42
COORD_M31 = J2000Coord(ra_deg=10.68, dec_deg=41.27)  # ~ M 31


def _star(name, ra_deg, dec_deg, magnitude, distance_deg):
    return StandardStar(
        name=name,
        coord=J2000Coord(ra_deg=ra_deg, dec_deg=dec_deg),
        magnitude=magnitude,
        band="V",
        distance_deg=distance_deg,
    )


def fake_field(coord, radius_deg):
    """A fake star lookup around ``coord`` — a couple of stars inside the
    field, one outside (filtered), one without a magnitude."""
    assert coord == COORD_M42
    return [
        _star("HD faint", 83.80, -5.38, 11.5, 0.05),
        _star("HD bright", 83.83, -5.40, 8.1, 0.02),
        _star("HD nomag", 83.85, -5.41, None, 0.06),
        _star("HD outside", 85.0, -5.4, 7.0, radius_deg + 0.5),
        {"name": "HD mapping", "ra_deg": 83.84, "dec_deg": -5.395, "magnitude": 9.9,
         "distance_deg": 0.03},
    ]


# --- resolved_targets / entry_label --------------------------------------------


def test_resolved_targets_skips_unresolved_entries():
    qc = PlanQueueController()
    qc.add_resolved("M 42", COORD_M42)
    qc.add_entry(QueueEntry(name="Unresolved target"))
    qc.add_by_coords("10.68", "41.27")  # RA given in HOURS -> 160.2 deg
    targets = resolved_targets(qc.entries)
    assert [index for index, _entry in targets] == [0, 2]
    assert targets[0][1].name == "M 42"
    assert targets[1][1].coord == J2000Coord(ra_deg=10.68 * 15.0, dec_deg=41.27)


def test_entry_label_name_or_position():
    qc = PlanQueueController()
    qc.add_resolved("M 42", COORD_M42)
    qc.add_by_coords("10.68", "41.27")
    assert entry_label(qc.entries[0]) == "M 42"
    assert entry_label(qc.entries[1]) == "RA 10.6800h Dec +41.2700°"
    assert entry_label(object()) == "target"


# --- build_finding_chart ---------------------------------------------------------


def test_build_finding_chart_model_contents_and_sorting():
    calls = []

    def lookup(coord, radius_deg):
        calls.append((coord, radius_deg))
        return fake_field(coord, radius_deg)

    model = build_finding_chart("M 42", COORD_M42, star_lookup=lookup)
    assert calls == [(COORD_M42, DEFAULT_FIELD_RADIUS_DEG)]
    assert model.label == "M 42"
    assert model.coord == COORD_M42
    assert model.radius_deg == DEFAULT_FIELD_RADIUS_DEG
    assert model.fov_deg == DEFAULT_FOV_DEG == SCOPE_FOV_DEG
    # normalized (objects AND mappings), filtered to the field, brightest
    # first, magnitude-less last
    assert [s.name for s in model.stars] == [
        "HD bright",
        "HD mapping",
        "HD faint",
        "HD nomag",
    ]
    assert all(isinstance(s.coord, J2000Coord) for s in model.stars)
    assert model.stars[0].magnitude == 8.1
    assert model.stars[-1].magnitude is None


def test_build_finding_chart_accepts_duck_typed_coord_and_custom_radius_fov():
    model = build_finding_chart(
        "  M 31  ",
        {"ra_deg": 10.68, "dec_deg": 41.27},
        radius_deg=0.5,
        fov_deg=0.25,
        star_lookup=lambda coord, radius: [],
    )
    assert model.label == "M 31"
    assert model.coord == COORD_M31
    assert model.radius_deg == 0.5
    assert model.fov_deg == 0.25
    assert model.stars == ()


def test_build_finding_chart_validation_errors():
    with pytest.raises(FindingChartError, match="label"):
        build_finding_chart("  ", COORD_M42, star_lookup=lambda c, r: [])
    with pytest.raises(FindingChartError, match="coord"):
        build_finding_chart("x", None, star_lookup=lambda c, r: [])
    with pytest.raises(FindingChartError, match="radius_deg"):
        build_finding_chart("x", COORD_M42, radius_deg=0.0, star_lookup=lambda c, r: [])
    with pytest.raises(FindingChartError, match="radius_deg"):
        build_finding_chart(
            "x", COORD_M42, radius_deg=MAX_FIELD_RADIUS_DEG + 1, star_lookup=lambda c, r: []
        )
    with pytest.raises(FindingChartError, match="fov_deg"):
        build_finding_chart("x", COORD_M42, fov_deg=2.0 * DEFAULT_FIELD_RADIUS_DEG + 1,
                            star_lookup=lambda c, r: [])
    with pytest.raises(FindingChartError, match="star_lookup"):
        build_finding_chart("x", COORD_M42, star_lookup=lambda c, r: "not-a-list")
    with pytest.raises(FindingChartError, match="star"):
        build_finding_chart("x", COORD_M42, star_lookup=lambda c, r: [object()])


def test_build_finding_chart_propagates_a_failing_star_lookup():
    def boom(coord, radius_deg):
        raise RuntimeError("catalog down")

    with pytest.raises(RuntimeError, match="catalog down"):
        build_finding_chart("M 42", COORD_M42, star_lookup=boom)


def test_default_star_lookup_delegates_to_the_catalog_facade(monkeypatch):
    """The default star lookup reuses the EXISTING resolve/catalog path —
    the catalog facade's ``lookup_standards`` cone search (monkeypatched
    here, so no test ever touches the network)."""
    from seestar_controller.catalog import facade

    calls = []
    sentinel = [_star("HD x", 83.83, -5.4, 9.0, 0.02)]

    def fake_lookup_standards(coord, radius_deg, *args, **kwargs):
        calls.append((coord, radius_deg))
        return sentinel

    monkeypatch.setattr(facade, "lookup_standards", fake_lookup_standards)
    result = default_star_lookup(COORD_M42, 1.5)
    assert result is sentinel
    assert calls == [(COORD_M42, 1.5)]


# --- render_finding_chart_png -------------------------------------------------------


def test_render_finding_chart_png_is_a_png_of_the_requested_size():
    model = build_finding_chart("M 42", COORD_M42, star_lookup=fake_field)
    png = render_finding_chart_png(model)
    assert png.startswith(PNG_MAGIC)
    with Image.open(io.BytesIO(png)) as image:
        assert image.format == "PNG"
        assert (image.width, image.height) == (DEFAULT_WIDTH_PX, DEFAULT_HEIGHT_PX)
    png2 = render_finding_chart_png(model, width_px=320, height_px=240, dpi=100)
    with Image.open(io.BytesIO(png2)) as image2:
        assert (image2.width, image2.height) == (320, 240)


def test_render_finding_chart_png_empty_field_and_validation():
    model = build_finding_chart("M 42", COORD_M42, star_lookup=lambda c, r: [])
    png = render_finding_chart_png(model, width_px=200, height_px=200)
    assert png.startswith(PNG_MAGIC)
    with pytest.raises(FindingChartError, match="model"):
        render_finding_chart_png(object())  # ty: ignore[invalid-argument-type]
    with pytest.raises(FindingChartError, match="width_px"):
        render_finding_chart_png(model, width_px=0)
    with pytest.raises(FindingChartError, match="height_px"):
        render_finding_chart_png(model, height_px=10**9)


# --- lazy package exports -------------------------------------------------------------


def test_observing_package_exports_the_finding_chart_names_lazily():
    """The finding-chart names are re-exported by
    :mod:`seestar_controller.observing` lazily (PEP 562): importing the package
    alone must not pull matplotlib into ``sys.modules`` (checked in a fresh
    subprocess, like the boundary tests)."""
    import subprocess
    import sys

    code = (
        "import sys; import seestar_controller.observing as o; "
        "assert 'matplotlib' not in sys.modules; "
        "assert callable(o.build_finding_chart) and callable(o.resolved_targets); "
        "assert 'build_finding_chart' in o.__all__"
    )
    subprocess.run([sys.executable, "-c", code], check=True)

    from seestar_controller import observing

    assert observing.build_finding_chart is build_finding_chart
    assert observing.resolved_targets is resolved_targets
    assert observing.FindingChartModel is not None
