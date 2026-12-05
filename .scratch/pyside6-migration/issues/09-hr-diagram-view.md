# 09: Port H-R diagram view to PySide6

**What to build:** port `hr_diagram/view.py` to `qt/`, wired as the "H-R diagram" page; driven by the unchanged pure `hr_diagram/` modules. Same pattern as ticket 01.

**Blocked by:** 01 (merged in 9eb34a2).

**Status:** implemented in 46eacf9 on branch `wt/pyside6-09-hr` (local only, not merged)

- [x] Qt H-R scatter + isochrone overlay — `qt/hr_diagram_view.py` (`HrDiagramCanvas` FigureCanvasQTAgg pages CMD/H-R rendering the pure `render_diagram_png` PNGs with the isochrone overlay from the snapshot, `StackImageCanvas` for the pure `render_stack_png` markers; wheel zoom-at-cursor / drag pan / double-click reset via the pure `zoom_window_at`/`pan_window`/`point_at`, error-bar toggle, click-to-highlight in both directions via `point_at`/`nearest_point_by_pixel`; HiDPI: matplotlib physical-pixel mouse coords scaled by `1/devicePixelRatioF()` (ticket-06 nit applied here); `_marshal` applies the `QTimer.singleShot(0, QApplication.instance(), cb)` marshalling with the `try/except RuntimeError` destroyed-widget guard at every call site; busy flag committed when the worker starts; listener removed on `destroyed`)
- [x] Wired into `qt/views.py` (`build_view("hr-diagram", hr_diagram_controller=...)` → `QtHrDiagramPage`) and `qt/app.py` (shared `HrDiagramController` following the shared viewer controller, owned by `SeestarQtApplication`, passed down by `SeestarWindow`); lazy PEP 562 exports in `qt/__init__.py`; ty overrides in pyproject
- [x] Widget tests offscreen (`tests/test_qt_hr_diagram_widgets.py` — 14 tests incl. worker-thread + destroyed-widget + listener-teardown + HiDPI regressions, no network: raising isochrone fetcher -> bundled fallback grid, mkstemp export targets); full suite green (except the known no-gi `test_visibility_planner` failure); ty==1.0 / ruff==0.17.6 clean

## Comments

Review nit for future cleanup: dead `resized` signal in qt/hr_diagram_view.py:189/:252 never connected - drop it or connect to update().
