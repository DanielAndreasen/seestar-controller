# 08: Port overlay views to PySide6 — Gaia, moving objects, variable scan

**What to build:** port `gaia/overlay_view.py`, `moving_objects/overlay_view.py`, `variable_scan/view.py` to `qt/` (image + overlay rendering), wired into `qt/views.py`; driven by the unchanged pure modules. Same pattern as ticket 01.

**Blocked by:** 01 (merged in 9eb34a2).

**Status:** implemented in dc175c7 on branch `wt/pyside6-08-overlays` (local only, not merged)

- [x] Qt overlay rendering for crossmatch / moving-object detections / variable-scan candidates — `qt/gaia_overlay_view.py` (`CrossmatchOverlayView`), `qt/mover_overlay_view.py` (`MoverOverlayView`), `qt/variable_scan_view.py` (`VariableScanView`): annotated PIL overlays from the unchanged pure modules rendered on `qt/viewer.py` `ImageCanvas` (zoom/pan) over a `QStackedWidget` placeholder; `_marshal` applies the `QTimer.singleShot(0, QApplication.instance(), cb)` marshalling with the `try/except RuntimeError` destroyed-widget guard at every call site; busy flag committed when the worker starts; blink via widget-parented `QTimer` stopped on `destroyed`; listener removed on `destroyed`
- [x] Wired into `qt/views.py` / `qt/app.py` — the Enhance page carries the cross-match overlay panel below the solve panel (the panel deferred from ticket 03), the Photometry page's Variables/Movers tabs are the real widgets; `build_view` forwards `mover_controller`/`scan_controller`; `SeestarQtApplication` owns the shared `MoverController`/`ScanController` following the shared viewer controller and `SeestarWindow` passes them down; lazy PEP 562 exports in `qt/__init__.py`; ty overrides in pyproject
- [x] Widget tests offscreen (`tests/test_qt_gaia_overlay_widgets.py`, `tests/test_qt_moving_objects_widgets.py`, `tests/test_qt_variable_scan_widgets.py` — 18 tests incl. worker-thread + destroyed-widget + listener-teardown regressions per view, no network: mocked Gaia TAP / MPC boundaries); full suite green (except the known no-gi `test_visibility_planner` failure); ty==1.0 / ruff==0.17.6 clean

## Comments

Review nit for future cleanup: `qt/variable_scan_view.py:551,563` export handlers marshal via `invoke_on_main` without the `try/except RuntimeError` destroyed-widget guard - route through the guarded `_marshal`.
