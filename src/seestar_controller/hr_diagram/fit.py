"""hr-workflow ticket 03: fit the isochrone overlay to the CMD points.

Pure module (stdlib + the sibling pure :mod:`.isochrone` / :mod:`.core` only —
no ``gi``, no store, no network, no subprocess), so it is fully unit-testable
headless.

:func:`fit_isochrone` grid-searches the bundled fallback isochrone grid
(:func:`~.isochrone.load_fallback_grid` — 28 ``(age, feh, points)`` entries,
so the fit is offline and deterministic) against the observed CMD points:

- every observed point is matched to the nearest isochrone point in COLOR
  (BP-RP) within ``max_color_gap`` — each observed star contributes exactly
  once;
- apparent CMD mode: the distance modulus of a match is ``g_obs -
  abs_g_iso``; the entry's ``dist_mod`` is the MEDIAN of those, and the score
  is the MAD of the residuals (x :data:`~.core.MAD_TO_SIGMA`) — robust against
  field stars. NOTE: with a near-parallel grid the age is degenerate with the
  distance modulus in this mode;
- absolute H-R mode (``absolute=True``, ``abs_g`` points): the distance
  modulus is fixed to 0, so the score is ``1.4826 * median(|residual|)`` and
  the grid's age-dependent vertical offset identifies the age;
- the best entry is the one with the lowest score among entries with at least
  ``min_matched`` matches; :class:`IsochroneError` when nothing matches.

The result (:class:`IsochroneFit`) is exactly the ``(age, feh, dist_mod)``
triple the isochrone panel persists — the H-R page's "Fit isochrone" button
drives :meth:`~.controller.HrDiagramController.fit_isochrone`, which fits the
selected stack's member CMD points and stores the fitted params.
"""

from __future__ import annotations

import bisect
import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from .core import MAD_TO_SIGMA
from .isochrone import IsochroneError, load_fallback_grid

#: Default minimum number of matched observed points for a grid entry to be
#: a valid fit.
DEFAULT_MIN_MATCHED = 8

#: Default maximum color (BP-RP) gap for an observed point to match an
#: isochrone point, in mag.
DEFAULT_MAX_COLOR_GAP = 0.5


@dataclass(frozen=True)
class IsochroneFit:
    """The result of :func:`fit_isochrone`.

    - ``age`` — ``log10(age / yr)`` of the best grid entry;
    - ``feh`` — [Fe/H] of the best grid entry;
    - ``dist_mod`` — the fitted distance modulus (median ``g - abs_g``), mag;
    - ``score`` — the robust residual spread (MAD x 1.4826), mag;
    - ``matched`` — how many observed points matched the entry.
    """

    age: float
    feh: float
    dist_mod: float
    score: float
    matched: int


def _pairs(points: Any, *, absolute: bool) -> tuple[tuple[float, float], ...]:
    """Normalize ``points`` (HrPoint-like attribute rows or ``(bp_rp, mag)``
    pairs, one-shot iterables included) to a tuple of finite
    ``(bp_rp, mag)`` float pairs — ``mag`` is ``g`` (apparent) or ``abs_g``
    (absolute, ``absolute=True``). Raises :class:`IsochroneError` on anything
    else."""
    materialized = tuple(points)
    pairs: list[tuple[float, float]] = []
    for point in materialized:
        if isinstance(point, (tuple, list)) and len(point) == 2:
            bp_rp, mag = point
        elif absolute:
            bp_rp, mag = getattr(point, "bp_rp", None), getattr(point, "abs_g", None)
        else:
            bp_rp, mag = getattr(point, "bp_rp", None), getattr(point, "g", None)
        if (
            isinstance(bp_rp, bool)
            or isinstance(mag, bool)
            or not isinstance(bp_rp, (int, float))
            or not isinstance(mag, (int, float))
            or not math.isfinite(float(bp_rp))
            or not math.isfinite(float(mag))
        ):
            raise IsochroneError(
                f"bad point {point!r} — need finite (bp_rp, {'abs_g' if absolute else 'g'})"
            )
        pairs.append((float(bp_rp), float(mag)))
    return tuple(pairs)


def _check_fit_args(min_matched: Any, max_color_gap: Any) -> tuple[int, float]:
    if isinstance(min_matched, bool) or not isinstance(min_matched, int) or min_matched < 1:
        raise IsochroneError(f"min_matched must be a positive int, got {min_matched!r}")
    if (
        isinstance(max_color_gap, bool)
        or not isinstance(max_color_gap, (int, float))
        or not math.isfinite(float(max_color_gap))
        or float(max_color_gap) <= 0.0
    ):
        raise IsochroneError(
            f"max_color_gap must be a finite positive number, got {max_color_gap!r}"
        )
    return min_matched, float(max_color_gap)


def fit_isochrone(
    points: Any,
    *,
    grid: Sequence[Any] | None = None,
    min_matched: int = DEFAULT_MIN_MATCHED,
    max_color_gap: float = DEFAULT_MAX_COLOR_GAP,
    absolute: bool = False,
) -> IsochroneFit:
    """Fit ``(age, feh)`` — and, in apparent mode, ``dist_mod`` — of the
    isochrone grid to the observed ``points`` (HrPoint-like rows or
    ``(bp_rp, mag)`` pairs) and return the :class:`IsochroneFit` of the best
    grid entry.

    - **apparent mode** (``absolute=False``, CMD points with ``g``): the
      distance modulus is free — per match ``dm_i = g_obs - abs_g_iso``, the
      entry's ``dist_mod`` is the median of those, and the score is the MAD
      of the residuals around it (x :data:`~.core.MAD_TO_SIGMA`). NOTE: with a
      grid whose entries are near-parallel sequences (the bundled one), the
      age is degenerate with the distance modulus in this mode — use
      absolute mode (H-R points) to pin the age;
    - **absolute mode** (``absolute=True``, H-R points with ``abs_g``): the
      distance modulus is fixed to 0 (parallax-based ``abs_g`` carries no
      distance), so the score is ``1.4826 * median(|abs_g_obs - abs_g_iso|)``
      — the grid's age-dependent vertical offset is NOT absorbed and the age
      is identifiable; the returned ``dist_mod`` is 0.0 (the caller derives
      the distance modulus separately from ``g - abs_g``).

    ``grid`` defaults to the bundled fallback grid
    (:func:`~.isochrone.load_fallback_grid`); tests inject a synthetic grid.
    Raises :class:`IsochroneError` for bad arguments, no points, an empty
    grid, or when no entry matches at least ``min_matched`` points within
    ``max_color_gap`` mag in color.
    """
    min_matched, max_color_gap = _check_fit_args(min_matched, max_color_gap)
    observed = _pairs(points, absolute=absolute)
    if not observed:
        raise IsochroneError("no points to fit")
    entries = tuple(load_fallback_grid() if grid is None else grid)
    if not entries:
        raise IsochroneError("the isochrone grid is empty")

    best: IsochroneFit | None = None
    for entry in entries:
        try:
            age = float(entry[0])
            feh = float(entry[1])
            iso_sorted = sorted((float(p[0]), float(p[1])) for p in entry[2])
        except (TypeError, ValueError, IndexError) as exc:
            raise IsochroneError(f"malformed grid entry {entry!r}: {exc}") from exc
        if not iso_sorted:
            continue
        iso_colors = [c for c, _m in iso_sorted]
        residuals: list[float] = []
        for bp_rp, mag in observed:
            # nearest isochrone point in color (bisect on the sorted colors)
            i = bisect.bisect_left(iso_colors, bp_rp)
            candidates = [j for j in (i - 1, i) if 0 <= j < len(iso_colors)]
            if not candidates:
                continue
            j = min(candidates, key=lambda k: abs(iso_colors[k] - bp_rp))
            if abs(iso_colors[j] - bp_rp) > max_color_gap:
                continue
            residuals.append(mag - iso_sorted[j][1])
        if len(residuals) < min_matched:
            continue
        if absolute:
            dist_mod = 0.0
            score = MAD_TO_SIGMA * statistics.median(abs(r) for r in residuals)
        else:
            dist_mod = statistics.median(residuals)
            centered = [r - dist_mod for r in residuals]
            mad = statistics.median(abs(r - statistics.median(centered)) for r in centered)
            score = MAD_TO_SIGMA * mad
        if best is None or score < best.score:
            best = IsochroneFit(
                age=age, feh=feh, dist_mod=dist_mod, score=score, matched=len(residuals)
            )
    if best is None:
        raise IsochroneError(
            f"no isochrone grid entry matched at least {min_matched} points within "
            f"{max_color_gap:g} mag in color"
        )
    return best


__all__ = [
    "DEFAULT_MAX_COLOR_GAP",
    "DEFAULT_MIN_MATCHED",
    "IsochroneFit",
    "fit_isochrone",
]
