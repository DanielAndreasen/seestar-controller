# 06: Port analysis views to PySide6 — lightcurve + period views

**What to build:** port `analysis/lightcurve_view.py` and `analysis/period_view.py` to `qt/` (matplotlib FigureCanvasQTAgg embedded in Qt, or Qt-native rendering — decide by matching the GTK behavior), wired as the Lightcurve page; driven by the unchanged pure `analysis/` modules. Same pattern as ticket 01.

**Blocked by:** 01 (merged in 9eb34a2).

**Status:** implemented on branch `wt/pyside6-06-analysis` (local only, not merged)

- [x] Qt lightcurve plot (mag vs JD, outlier flagging UI) + periodogram/fold view — `qt/lightcurve_view.py` (`AnalysisPlotCanvas`/`LightcurveCanvas`/`LightcurveView`/`LightcurvePage`) + `qt/period_view.py` (`PeriodogramCanvas`/`FoldedCanvas`/`PeriodView`); matplotlib FigureCanvasQTAgg with the axes pinned to the pure `PlotGeometry` so the pure zoom/pan/hit-test math drives the canvas; per-frame table with outlier flagging; peak click + manual period entry; CSV export toolbar
- [x] Wired into `qt/views.py` (`build_view("lightcurve")` → `QtLightcurvePage`; shared `LightcurveController`/`PeriodController` owned by `qt/app.py`'s `SeestarQtApplication` and passed down by `SeestarWindow`)
- [x] Widget tests offscreen (`tests/test_qt_analysis_widgets.py`, 17 tests incl. worker-thread regressions + listener teardown); full suite green (except the known no-gi `test_visibility_planner` failure); ty/ruff clean
