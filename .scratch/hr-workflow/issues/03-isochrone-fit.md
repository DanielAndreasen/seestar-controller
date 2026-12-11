# 03: fit the isochrone to the CMD points (age / [Fe/H] / distance modulus)

**Status:** fixed (merged to master)

**Type:** task

The H-R page has an isochrone panel (ticket 02) but the params are set by
hand. Add an automatic fit:

1. Pure `hr_diagram/fit.py`: `fit_isochrone(points, *, grid=None,
   min_matched=..., max_color_gap=...)` -> `IsochroneFit(age, feh, dist_mod,
   score, matched)`. Grid-search the bundled fallback grid
   (`load_fallback_grid`, 28 entries — offline, deterministic): for each
   (age, feh) entry, match every isochrone point to the nearest observed
   point in BP-RP within `max_color_gap`; the distance modulus is the
   median of `g_obs - abs_g_iso` over the matches; the score is the MAD of the
   residuals (x1.4826). Best (lowest score, >= min_matched matches) wins.
   Raises `IsochroneError` when nothing matches. Pure: stdlib + `.isochrone`
   only.
2. `HrDiagramController.fit_isochrone()`: fits the SELECTED stack's member
   CMD points (all points when no membership), persists the params (store
   upsert), rebuilds the overlay, sets a `fit_status` line on the snapshot,
   notifies. Raises `HrError` when no stack is selected / no points.
3. Qt: a "Fit isochrone" button in the isochrone row runs it on a worker
   thread; the spins follow the fitted params (existing params sync) and both
   pages re-render with the fitted overlay; the status line shows the fit.
4. Tests: pure fit recovers a known grid entry from synthetic points (+ field
   stars, + noise) and raises on no match; the boundary module-set test gains
   `fit`; controller end-to-end; widget button.
