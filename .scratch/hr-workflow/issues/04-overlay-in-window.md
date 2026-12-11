# 04: the isochrone's giant / asymptotic branch is clipped out of the default view

**Status:** fixed (merged to master)

**Type:** task

User report: the isochrone overlay shows only the main branch, not the
asymptotic (giant) branch. The data is fine — the bundled grid entries DO
include the bright giant branch (e.g. abs_g down to ~2 at log age 9.5) and the
PARSEC fetch is not phase-filtered. The cause is the VIEW WINDOW:
`hr_diagram.plot.full_window(kind, points)` computes the reset/full view from
the observed DATA points only. Cluster data rarely reaches the giant-branch
luminosities, so the default window clips the overlay's bright end (the user
can zoom out manually, but the default view hides the asymptotic branch).

Implement:

1. `plot.py`: `full_window(kind, points, overlay=())` — include the overlay
   points in the range (same padding rules; `point_xy` works on
   IsochronePoint). Backward compatible (default empty).
2. `qt/hr_diagram_view.py`: pass the (visible) overlay to `full_window` in
   `_render`'s window reset and in `reset_zoom`.
3. Tests: full_window with an overlay extends the window; widget: after an
   isochrone is set, the CMD window's bright end covers the overlay's brightest
   point (and reset_zoom keeps it).
