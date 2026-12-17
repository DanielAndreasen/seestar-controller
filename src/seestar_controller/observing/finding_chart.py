"""Finding-chart core — the PURE layer of :mod:`seestar_controller.observing`
(ui-layout ticket 03).

A **finding chart** is a rendered field image around a resolved plan-queue
target, for pointing confirmation before/while running the night: the
target sits at the center (marked), the scope's field of view is drawn as a
rectangle, and the catalog stars of the surrounding field are plotted
(brightest labeled) — so the user can compare what the scope sees with the
chart.

This module is PURE: **no ``gi`` import, no PySide6 import, no link import** —
stdlib + :mod:`numpy` + :mod:`matplotlib` (Agg canvas only, no pyplot, no
display — the same pattern as :mod:`seestar_controller.visibility.render`) +
:mod:`seestar_controller.catalog` only, so it is fully unit-testable headless
(a subprocess test enforces the boundary). The catalog access reuses the
EXISTING resolve/catalog path — the cached, offline-graceful
:mod:`seestar_controller.catalog.facade` cone search
(:func:`~seestar_controller.catalog.facade.lookup_standards`, the same lookup
the photometry comparison-star suggestions use): **no new catalog source and
no network beyond what the catalog facade already does** (fresh/stale cache
entries are served from disk when offline).

What lives here:

- :class:`FindingChartError` — validation errors (a :class:`ValueError`);
- :class:`FieldStar` — one catalog star of the field (normalized from a
  :class:`~seestar_controller.catalog.standards.StandardStar` or any object /
  mapping with the same fields);
- :class:`FindingChartModel` — the chart model: the target label + coord,
  the field radius, the scope FOV and the field stars;
- :func:`resolved_targets` — the resolved (coord-carrying) queue entries, as
  ``(index, entry)`` pairs — the finding-chart target candidates;
- :func:`entry_label` — the short display label of a queue entry (its name,
  or its position for coord-only entries);
- :func:`build_finding_chart` — build the model for one resolved target
  through an injectable ``star_lookup`` (default:
  :func:`default_star_lookup`, the lazy catalog-facade cone search);
- :func:`render_finding_chart_png` — render the model to **PNG bytes** with
  matplotlib's Agg backend (tangent-plane projection, east left, gridlines,
  FOV rectangle, target marker, magnitude-sized star symbols with the
  brightest labeled).

The widget layer (:mod:`seestar_controller.qt.finding_chart_view`,
:class:`~seestar_controller.qt.finding_chart_view.FindingChartView`) renders the
model through :func:`render_finding_chart_png` on a worker thread and shows
the PNG on a Qt canvas — the same PNG path as the night-timeline view.
"""

from __future__ import annotations

import io
import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle

from seestar_controller.catalog.coords import J2000Coord

#: Default cone-search radius around the target, in degrees — a bit wider
#: than the scope FOV so the chart shows context around the frame.
DEFAULT_FIELD_RADIUS_DEG = 1.5

#: Maximum accepted field radius, in degrees (sanity cap; the catalog cone
#: search itself accepts up to 180).
MAX_FIELD_RADIUS_DEG = 10.0

#: The scope's square field of view, in degrees (approximate Seestar FOV) —
#: drawn as the FOV rectangle on the chart.
SCOPE_FOV_DEG = 1.34

#: Default FOV rectangle side, in degrees.
DEFAULT_FOV_DEG = SCOPE_FOV_DEG

#: Default render width, in pixels.
DEFAULT_WIDTH_PX = 640
#: Default render height, in pixels (the chart is square).
DEFAULT_HEIGHT_PX = 640
#: Default render DPI (the figure size is ``px / dpi`` inches).
DEFAULT_DPI = 100
#: Maximum render dimension, in pixels (sanity cap, as in visibility.render).
MAX_RENDER_PX = 8000

#: Gridline step of the chart, in degrees.
GRID_STEP_DEG = 0.5

#: How many of the brightest field stars get a name label.
LABEL_LIMIT = 8

#: Star symbol sizing: base size (points²), the reference magnitude and the
#: minimum size (used for stars without a magnitude).
_STAR_SIZE_BASE = 90.0
_STAR_SIZE_REF_MAG = 12.0
_STAR_SIZE_MIN = 12.0

#: Colors (matching the dark plot panels of the other pages).
_PANEL_BG = "#2b2b2b"
_GRID_COLOR = "#4a4a4a"
_FOV_COLOR = "#ffd65a"
_TARGET_COLOR = "#ff6b6b"
_STAR_COLOR = "#cfe3ff"
_TEXT_COLOR = "#e8e8e6"


class FindingChartError(ValueError):
    """A finding-chart validation/render error — a :class:`ValueError` with a
    clear message (bad coordinate, bad radius/FOV, bad render size, ...)."""


def _as_coord(value: Any) -> J2000Coord:
    """Normalize ``value`` to a :class:`J2000Coord` (accepts a
    :class:`J2000Coord`, a mapping with ``ra_deg`` / ``dec_deg``, or any
    object with ``ra_deg`` / ``dec_deg``); raises
    :class:`FindingChartError` otherwise."""
    if isinstance(value, J2000Coord):
        return value
    if isinstance(value, Mapping):
        ra = value.get("ra_deg")
        dec = value.get("dec_deg")
    else:
        ra = getattr(value, "ra_deg", None)
        dec = getattr(value, "dec_deg", None)
    if ra is not None and dec is not None:
        try:
            return J2000Coord(ra_deg=float(ra), dec_deg=float(dec))
        except Exception as exc:  # re-raised as FindingChartError below
            raise FindingChartError(
                f"invalid coordinate {value!r}: {type(exc).__name__}: {exc}"
            ) from exc
    raise FindingChartError(
        f"coord must be a J2000Coord or have ra_deg/dec_deg, got {value!r}"
    )


@dataclass(frozen=True)
class FieldStar:
    """One catalog star of the finding-chart field.

    - ``name`` — the catalog identifier;
    - ``coord`` — the J2000 position;
    - ``magnitude`` — the star's magnitude in the lookup band (``None`` when
      the catalog has none);
    - ``distance_deg`` — the great-circle distance from the chart target.
    """

    name: str
    coord: J2000Coord
    magnitude: float | None
    distance_deg: float


def _as_star(value: Any) -> FieldStar:
    """Normalize one star of a ``star_lookup`` result to a :class:`FieldStar`
    (accepts a :class:`~seestar_controller.catalog.standards.StandardStar`,
    any object with the same attributes, or a mapping with the same keys);
    raises :class:`FindingChartError` otherwise."""
    if isinstance(value, Mapping):
        name = value.get("name")
        coord = value.get("coord")
        if coord is None and "ra_deg" in value and "dec_deg" in value:
            coord = J2000Coord(ra_deg=value["ra_deg"], dec_deg=value["dec_deg"])
        magnitude = value.get("magnitude")
        distance = value.get("distance_deg")
    else:
        name = getattr(value, "name", None)
        coord = getattr(value, "coord", None)
        magnitude = getattr(value, "magnitude", None)
        distance = getattr(value, "distance_deg", None)
    if not isinstance(name, str) or not name.strip():
        raise FindingChartError(f"star name must be a non-empty string, got {name!r}")
    if coord is None:
        raise FindingChartError(f"star {name!r} has no coord")
    coord = _as_coord(coord)
    if magnitude is not None:
        if isinstance(magnitude, bool) or not isinstance(magnitude, (int, float)):
            raise FindingChartError(
                f"star {name!r} magnitude must be a number, got {magnitude!r}"
            )
        magnitude = float(magnitude)
        if not math.isfinite(magnitude):
            raise FindingChartError(
                f"star {name!r} magnitude must be finite, got {magnitude!r}"
            )
    if isinstance(distance, bool) or not isinstance(distance, (int, float)):
        raise FindingChartError(
            f"star {name!r} distance_deg must be a number, got {distance!r}"
        )
    distance = float(distance)
    if not math.isfinite(distance) or distance < 0.0:
        raise FindingChartError(
            f"star {name!r} distance_deg must be a finite number >= 0, got {distance!r}"
        )
    return FieldStar(
        name=name.strip(), coord=coord, magnitude=magnitude, distance_deg=distance
    )


@dataclass(frozen=True)
class FindingChartModel:
    """The finding-chart model for one resolved queue target.

    - ``label`` — the display label of the target (its queue name, or its
      position for coord-only entries — see :func:`entry_label`);
    - ``coord`` — the target's J2000 position (the chart center);
    - ``radius_deg`` — the field radius the stars were searched within;
    - ``fov_deg`` — the side of the square scope FOV rectangle drawn on the chart;
    - ``stars`` — the field stars, brightest first (ties by distance).
    """

    label: str
    coord: J2000Coord
    radius_deg: float
    fov_deg: float
    stars: tuple[FieldStar, ...]


def resolved_targets(entries: Iterable[Any]) -> tuple[tuple[int, Any], ...]:
    """The resolved (coord-carrying) entries of a queue snapshot, as
    ``(index, entry)`` pairs in queue order — the finding-chart target
    candidates. Unresolved name-only entries are skipped."""
    return tuple(
        (index, entry)
        for index, entry in enumerate(entries)
        if getattr(entry, "coord", None) is not None
    )


def entry_label(entry: Any) -> str:
    """The short display label of a queue entry: its ``name`` when it has one,
    else its position (``RA …h Dec …°``) for coord-only entries."""
    name = getattr(entry, "name", None)
    if name:
        return str(name)
    coord = getattr(entry, "coord", None)
    if coord is None:
        return "target"
    return f"RA {coord.ra_hours:.4f}h Dec {coord.dec_deg:+.4f}°"


#: A star lookup: ``(coord, radius_deg) -> iterable of stars`` (the injectable
#: seam — tests pass a fake; the default is the catalog facade's cone search).
StarLookup = Callable[[Any, float], Iterable[Any]]


def default_star_lookup(coord: Any, radius_deg: float) -> list[Any]:
    """The default star lookup: the lazy wrapper around the catalog facade's
    :func:`~seestar_controller.catalog.facade.lookup_standards` — the
    existing, cached, offline-graceful cone search around ``coord`` (the
    same path the photometry comparison-star suggestions use; no new catalog
    source, no network beyond the facade's own). Imported at call time so
    importing this module stays light. Raises whatever the catalog raises
    (:class:`~seestar_controller.catalog.CatalogError` subclasses) — the
    caller collects it into the panel's inline status."""
    from seestar_controller.catalog.facade import lookup_standards

    return lookup_standards(coord, radius_deg)


def _check_deg(value: Any, name: str, *, lower: float, upper: float) -> float:
    """Validate a degree quantity in ``[lower, upper]``; raises
    :class:`FindingChartError`."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FindingChartError(f"{name} must be a number of degrees, got {value!r}")
    deg = float(value)
    if not math.isfinite(deg) or not lower <= deg <= upper:
        raise FindingChartError(f"{name} must be in [{lower}, {upper}] deg, got {value!r}")
    return deg


def build_finding_chart(
    label: Any,
    coord: Any,
    *,
    radius_deg: float = DEFAULT_FIELD_RADIUS_DEG,
    fov_deg: float = DEFAULT_FOV_DEG,
    star_lookup: StarLookup | None = None,
) -> FindingChartModel:
    """Build the :class:`FindingChartModel` for one resolved target.

    - ``label`` — the display label (non-empty string);
    - ``coord`` — the target position (a :class:`J2000Coord` or anything with
      ``ra_deg`` / ``dec_deg``);
    - ``radius_deg`` — the cone-search field radius in degrees, in
      ``(0, MAX_FIELD_RADIUS_DEG]``;
    - ``fov_deg`` — the square FOV rectangle side in degrees, in
      ``(0, 2 * radius_deg]`` (the FOV must fit inside the chart);
    - ``star_lookup`` — the injectable ``(coord, radius_deg) -> stars``
      callable (default: :func:`default_star_lookup`, the catalog facade's
      cone search). Its result is normalized to :class:`FieldStar`\\ s,
      filtered to the field radius and sorted brightest first (stars without
      a magnitude last, ties by distance).

    Raises :class:`FindingChartError` on invalid arguments or a malformed
    star; a failing ``star_lookup`` propagates the catalog error (the widget
    shows it inline — never a crash).
    """
    if not isinstance(label, str) or not label.strip():
        raise FindingChartError(f"label must be a non-empty string, got {label!r}")
    target = _as_coord(coord)
    radius = _check_deg(radius_deg, "radius_deg", lower=0.0, upper=MAX_FIELD_RADIUS_DEG)
    if radius == 0.0:
        raise FindingChartError(f"radius_deg must be > 0, got {radius_deg!r}")
    fov = _check_deg(fov_deg, "fov_deg", lower=0.0, upper=2.0 * radius)
    if fov == 0.0:
        raise FindingChartError(f"fov_deg must be > 0, got {fov_deg!r}")
    lookup = star_lookup if star_lookup is not None else default_star_lookup
    raw_stars = lookup(target, radius)
    if isinstance(raw_stars, (str, bytes)) or not isinstance(raw_stars, Iterable):
        raise FindingChartError(
            f"star_lookup must return an iterable of stars, got {type(raw_stars).__name__}"
        )
    stars = [_as_star(star) for star in raw_stars]
    # keep only stars inside the field (defensive: the lookup already filters)
    stars = [star for star in stars if star.distance_deg <= radius]
    # brightest first; stars without a magnitude last; ties by distance
    stars.sort(
        key=lambda star: (
            star.magnitude is None,
            star.magnitude if star.magnitude is not None else 0.0,
            star.distance_deg,
            star.name,
        )
    )
    return FindingChartModel(
        label=label.strip(),
        coord=target,
        radius_deg=radius,
        fov_deg=fov,
        stars=tuple(stars),
    )


def _check_px(value: Any, name: str) -> int:
    """Validate a render dimension (pixels); raises :class:`FindingChartError`."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FindingChartError(f"{name} must be a number of pixels, got {value!r}")
    px = float(value)
    if not math.isfinite(px) or not 1 <= px <= MAX_RENDER_PX:
        raise FindingChartError(f"{name} must be in [1, {MAX_RENDER_PX}] pixels, got {value!r}")
    return int(px)


def _wrap_delta_ra(ra_deg: float, center_deg: float) -> float:
    """The RA difference ``ra_deg - center_deg`` wrapped to (-180, 180]."""
    return (float(ra_deg) - float(center_deg) + 180.0) % 360.0 - 180.0


def _star_size(magnitude: float | None) -> float:
    """The scatter size (points²) for a star of ``magnitude`` — brighter
    stars get bigger symbols; stars without a magnitude get the minimum."""
    if magnitude is None:
        return _STAR_SIZE_MIN
    return max(_STAR_SIZE_MIN, _STAR_SIZE_BASE - (magnitude - _STAR_SIZE_REF_MAG) * 18.0)


def render_finding_chart_png(
    model: FindingChartModel,
    *,
    width_px: int = DEFAULT_WIDTH_PX,
    height_px: int = DEFAULT_HEIGHT_PX,
    dpi: int = DEFAULT_DPI,
) -> bytes:
    """Render ``model`` to PNG bytes (matplotlib Agg, no display needed).

    The chart is a tangent-plane projection of the field around the target:
    screen x = ``-(ΔRA)·cos(dec)`` (so east is LEFT, as seen looking up at
    the sky with north up), screen y = ``ΔDec``; both axes run over
    ``[-radius, +radius]`` degrees with gridlines every
    :data:`GRID_STEP_DEG` deg. The scope FOV is drawn as a centered square
    rectangle (side ``model.fov_deg``, RA-corrected so it renders square),
    the target is marked at the center with a cross + circle + its label,
    and the field stars are plotted as magnitude-sized symbols with the
    brightest :data:`LABEL_LIMIT` named.

    - ``width_px`` / ``height_px`` / ``dpi`` — the render size (the figure is
      ``px / dpi`` inches at ``dpi``, so the PNG comes out exactly
      ``width_px`` × ``height_px`` pixels). Values outside
      ``[1, MAX_RENDER_PX]`` raise :class:`FindingChartError`.

    Returns the PNG file contents as ``bytes``.
    """
    if not isinstance(model, FindingChartModel):
        raise FindingChartError(f"model must be a FindingChartModel, got {model!r}")
    width_px = _check_px(width_px, "width_px")
    height_px = _check_px(height_px, "height_px")
    dpi = _check_px(dpi, "dpi")

    fig = Figure(figsize=(width_px / dpi, height_px / dpi), dpi=dpi)
    FigureCanvasAgg(fig)  # attach the Agg canvas (print_png works headless)
    ax = fig.add_subplot(1, 1, 1)
    fig.patch.set_facecolor(_PANEL_BG)
    ax.set_facecolor(_PANEL_BG)

    center = model.coord
    cos_dec = max(math.cos(math.radians(center.dec_deg)), 0.01)
    radius = model.radius_deg

    # field stars (tangent-plane projection; east left)
    xs = np.array(
        [-_wrap_delta_ra(star.coord.ra_deg, center.ra_deg) * cos_dec for star in model.stars],
        dtype=float,
    )
    ys = np.array([star.coord.dec_deg - center.dec_deg for star in model.stars], dtype=float)
    sizes = np.array([_star_size(star.magnitude) for star in model.stars], dtype=float)
    if xs.size:
        ax.scatter(xs, ys, s=sizes, c=_STAR_COLOR, edgecolors="none", zorder=3)
        # name the brightest LABEL_LIMIT stars (the model is sorted brightest first)
        labeled = 0
        for star, x, y in zip(model.stars, xs, ys):
            if star.magnitude is None:
                continue
            if labeled >= LABEL_LIMIT:
                break
            ax.annotate(
                star.name,
                xy=(float(x), float(y)),
                xytext=(4, 4),
                textcoords="offset points",
                color=_TEXT_COLOR,
                fontsize=6,
                zorder=4,
            )
            labeled += 1

    # the scope FOV rectangle (RA-corrected so it renders square)
    half_fov_y = model.fov_deg / 2.0
    half_fov_x = half_fov_y / cos_dec
    ax.add_patch(
        Rectangle(
            (-half_fov_x, -half_fov_y),
            2.0 * half_fov_x,
            2.0 * half_fov_y,
            fill=False,
            edgecolor=_FOV_COLOR,
            linewidth=1.4,
            linestyle="--",
            zorder=2,
        )
    )

    # the target at the center: cross + circle + label
    ax.scatter([0.0], [0.0], s=140, marker="+", c=_TARGET_COLOR, linewidths=2.0, zorder=5)
    ax.scatter(
        [0.0], [0.0], s=320, facecolors="none", edgecolors=_TARGET_COLOR, linewidths=1.2, zorder=5
    )
    ax.annotate(
        model.label,
        xy=(0.0, 0.0),
        xytext=(6, -10),
        textcoords="offset points",
        color=_TARGET_COLOR,
        fontsize=8,
        fontweight="bold",
        zorder=6,
    )

    # grid + axes over the field radius
    ticks = np.arange(-radius, radius + GRID_STEP_DEG / 2.0, GRID_STEP_DEG)
    ax.set_xticks(ticks)
    ax.set_yticks(ticks)
    ax.grid(True, color=_GRID_COLOR, linewidth=0.5, alpha=0.6, zorder=0)
    ax.set_xlim(radius, -radius)  # x grows westward on screen (east left)
    ax.set_ylim(-radius, radius)
    ax.set_aspect("equal")
    ax.tick_params(colors=_TEXT_COLOR, labelsize=7)
    for spine in ax.spines.values():
        spine.set_color(_GRID_COLOR)
    ax.set_xlabel("ΔRA·cos δ (deg) — east left", color=_TEXT_COLOR, fontsize=8)
    ax.set_ylabel("ΔDec (deg)", color=_TEXT_COLOR, fontsize=8)
    ax.set_title(
        f"Finding chart — {model.label}  "
        f"(RA {center.ra_hours:.4f}h Dec {center.dec_deg:+.4f}°, "
        f"field {radius:g}°, FOV {model.fov_deg:g}°)",
        color=_TEXT_COLOR,
        fontsize=9,
    )

    fig.tight_layout()
    buffer = io.BytesIO()
    fig.savefig(buffer, format="png", facecolor=fig.get_facecolor())
    return buffer.getvalue()


__all__ = [
    "DEFAULT_DPI",
    "DEFAULT_FIELD_RADIUS_DEG",
    "DEFAULT_FOV_DEG",
    "DEFAULT_HEIGHT_PX",
    "DEFAULT_WIDTH_PX",
    "GRID_STEP_DEG",
    "LABEL_LIMIT",
    "MAX_FIELD_RADIUS_DEG",
    "MAX_RENDER_PX",
    "SCOPE_FOV_DEG",
    "FieldStar",
    "FindingChartError",
    "FindingChartModel",
    "StarLookup",
    "build_finding_chart",
    "default_star_lookup",
    "entry_label",
    "render_finding_chart_png",
    "resolved_targets",
]
