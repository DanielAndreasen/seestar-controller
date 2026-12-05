# 07: Port frame-quality view to PySide6

**What to build:** port `frame_quality/quality_view.py` (per-frame table + trends) to `qt/`, wired into the navigation; driven by the unchanged pure `frame_quality/` modules. Same pattern as ticket 01.

**Blocked by:** 01 (merged in 9eb34a2).

**Status:** implemented on branch `wt/pyside6-07-frame-quality` (local only, not merged)

- [x] Qt quality table + trends plot — `qt/quality_view.py` (`TrendPlot` matplotlib `FigureCanvasQTAgg` x=JD with flagged points red, `SessionQualityView`: session `QComboBox` + Refresh + summary card + per-frame `QTableWidget` + FWHM/background/airmass trend plots), carried at the bottom of the Lightcurve page like the GTK composition; driven by the unchanged pure `frame_quality.trends.QualityController`; `_marshal` applies the `QTimer.singleShot(0, QApplication.instance(), cb)` marshalling with the `try/except RuntimeError` destroyed-widget guard at every call site; listener removed on `destroyed`
- [x] Wired into `qt/views.py` (`build_view("lightcurve", quality_controller=...)`) and `qt/app.py` (shared `QualityController` following the shared viewer controller, owned by `SeestarQtApplication`, passed down by `SeestarWindow`); lazy PEP 562 exports in `qt/__init__.py`; ty overrides in pyproject
- [x] Widget tests offscreen (`tests/test_qt_quality_widgets.py`, 13 tests incl. worker-thread + destroyed-widget regressions); full suite green (except the known no-gi `test_visibility_planner` failure); ty/ruff clean
