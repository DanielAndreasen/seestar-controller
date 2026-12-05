# 03: Photometry Run-tab defects near the reported "plot not fully visible" (Run plot itself renders fully offscreen)

**Severity:** minor/major layout. User report: "in photometry -> run photometry I am not able to see the entire plot". Offscreen the MagPlotCanvas (`qt/results_view.py:120`) is fully visible at all tested sizes; adjacent real defects:

1. Window minimumSizeHint 1244x1662 (see issue 02) clamps real windows and squeezes page bottoms.
2. Measurements table in the Run tab (`qt/results_view.py:335-355`): `setMaximumHeight(220)` leaves a dead gap above the table; at the default 320-px pane the "excluded" checkbox column is cut off (h-scrollbar in rendered PNG).
3. Lightcurve page (`qt/lightcurve_view.py:820-838`) is a plain QVBoxLayout with no scroll area: at 1280x800 the PeriodogramCanvas/FoldedCanvas show only 134 of 260 px and the SessionQualityView TrendPlots only ~22 of 150 px visible.
4. Stale status text "no project — … (the Projects view is a later ticket)" in `enhance/viewer_controller.py:261,315,366` even when a project is open.

**Evidence:** `.scratch/qa-smoke/report.md` §3.

**Status:** fixed in 8f52477 (branch wt/qa-03-clipping, local only — not merged)
