"""Tests for seestar_controller.hr_diagram.fit — the pure isochrone fit
(hr-workflow ticket 03). Synthetic grids + synthetic CMD points; no network, no
gi (the package boundary is subprocess-enforced in test_hr_diagram.py)."""

from __future__ import annotations

import pytest

from seestar_controller.hr_diagram import (
    DEFAULT_MAX_COLOR_GAP,
    DEFAULT_MIN_MATCHED,
    IsochroneError,
    IsochroneFit,
    fit_isochrone,
)
from seestar_controller.hr_diagram.isochrone import load_fallback_grid


def _grid_entry(age: float, feh: float, n: int = 40) -> tuple[float, float, list[list[float]]]:
    """A synthetic isochrone: a main sequence, ``abs_g`` rising with color."""
    points = [
        [0.2 + 0.05 * i, 14.0 - 4.0 * (0.2 + 0.05 * i) + 0.1 * i + (age - 9.0) * 0.2 * i]
        for i in range(n)
    ]
    return (age, feh, points)


def _grid() -> list[tuple[float, float, list[list[float]]]]:
    return [
        _grid_entry(8.0, -1.0),
        _grid_entry(9.0, -0.5),  # the "true" one the synthetic data follows
        _grid_entry(10.0, 0.0),
    ]


def _observed_from(entry, dist_mod: float, noise: float = 0.0) -> list[tuple[float, float]]:
    """Apparent CMD points lying on the entry's sequence at ``dist_mod``."""
    age, feh, points = entry
    assert (age, feh) == (9.0, -0.5)
    return [(bp_rp, abs_g + dist_mod + noise) for bp_rp, abs_g in points]


def test_fit_recovers_the_true_grid_entry_and_distance_modulus():
    grid = _grid()
    observed = _observed_from(grid[1], dist_mod=12.3)
    # plus field stars far off the sequence (robustness: they must not win)
    observed += [(3.5, 20.0), (4.0, 21.5), (-1.0, 9.0)]
    fit = fit_isochrone(observed, grid=grid)
    assert isinstance(fit, IsochroneFit)
    assert (fit.age, fit.feh) == (9.0, -0.5)
    assert fit.dist_mod == pytest.approx(12.3, abs=1e-9)
    assert fit.matched >= DEFAULT_MIN_MATCHED
    assert fit.score == pytest.approx(0.0, abs=1e-9)


def test_fit_is_robust_to_moderate_noise_and_picks_lowest_mad():
    grid = _grid()
    noisy = _observed_from(grid[1], 11.0, noise=0.0)
    # add per-point noise deterministically
    noisy = [(c, g + (0.05 if i % 2 else -0.05)) for i, (c, g) in enumerate(noisy)]
    fit = fit_isochrone(noisy, grid=grid)
    assert (fit.age, fit.feh) == (9.0, -0.5)
    assert fit.dist_mod == pytest.approx(11.0, abs=0.06)
    assert fit.score < 0.2


def test_fit_accepts_attribute_rows_and_generators():
    grid = _grid()
    observed = _observed_from(grid[1], 12.0)

    class P:
        def __init__(self, bp_rp, g):
            self.bp_rp = bp_rp
            self.g = g

    from_pairs = fit_isochrone(observed, grid=grid)
    from_attrs = fit_isochrone((P(c, g) for c, g in observed), grid=grid)
    assert from_attrs == from_pairs


def test_fit_errors():
    grid = _grid()
    with pytest.raises(IsochroneError):
        fit_isochrone([], grid=grid)  # no points
    with pytest.raises(IsochroneError):
        fit_isochrone([(1.0, 15.0)], grid=[])  # empty grid
    # nothing within the color gap / below min_matched
    with pytest.raises(IsochroneError):
        fit_isochrone([(c, g) for c, g in _observed_from(grid[1], 12.0)][:4], grid=grid)
    with pytest.raises(IsochroneError):
        # points far off every sequence in color -> no match within the gap
        fit_isochrone([(5.0, 20.0)] * 20, grid=grid, max_color_gap=0.001)
    # bad arguments
    with pytest.raises(IsochroneError):
        fit_isochrone(_observed_from(grid[1], 12.0), grid=grid, min_matched=0)
    with pytest.raises(IsochroneError):
        fit_isochrone(_observed_from(grid[1], 12.0), grid=grid, max_color_gap=-1.0)
    with pytest.raises(IsochroneError):
        fit_isochrone([("x", 1.0)], grid=grid)  # non-numeric point


def test_fit_absolute_mode_recovers_age_on_the_bundled_grid():
    # the real bundled grid in ABSOLUTE mode (H-R points): the grid's
    # age-dependent vertical offset is not absorbable (dist_mod fixed 0), so
    # the age is identifiable — synthesized from one entry, recovered exactly
    grid = load_fallback_grid()
    entry = next(e for e in grid if e[0] == 9.5 and e[1] == -0.5)
    observed = [(bp_rp, abs_g) for bp_rp, abs_g in entry[2]]  # abs_g, not g
    fit = fit_isochrone(observed, absolute=True)  # grid=None -> bundled grid
    assert (fit.age, fit.feh) == (entry[0], entry[1])
    assert fit.dist_mod == 0.0  # fixed in absolute mode
    assert fit.score == pytest.approx(0.0, abs=1e-9)
    assert fit.matched == len(entry[2])
    # a neighboring entry must score WORSE (its vertical offset shows up)
    other = next(e for e in grid if e[0] == 9.0 and e[1] == 0.0)
    observed_other = [(bp_rp, abs_g) for bp_rp, abs_g in other[2]]
    fit_other = fit_isochrone(observed_other, absolute=True)
    assert (fit_other.age, fit_other.feh) == (other[0], other[1])
    assert fit_other.score == pytest.approx(0.0, abs=1e-9)


def test_fit_absolute_mode_synthetic():
    grid = _grid()
    # absolute magnitudes of the "true" entry (9.0, -0.5), no distance shift
    entry = grid[1]
    observed = [(bp_rp, abs_g) for bp_rp, abs_g in entry[2]]
    fit = fit_isochrone(observed, grid=grid, absolute=True)
    assert (fit.age, fit.feh) == (9.0, -0.5)
    assert fit.dist_mod == 0.0
    assert fit.score == pytest.approx(0.0, abs=1e-9)
    assert DEFAULT_MIN_MATCHED >= 1 and DEFAULT_MAX_COLOR_GAP > 0
