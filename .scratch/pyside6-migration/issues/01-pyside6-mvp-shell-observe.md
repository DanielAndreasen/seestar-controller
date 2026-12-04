# 01: PySide6 MVP — app shell + launch path + Observe view

**What to build:** port the GUI shell and the Observe view from GTK4/libadwaita (PyGObject) to **PySide6**, as the phased MVP. `gui` extra in `pyproject.toml` becomes `pyside6` (pure pip wheels — `uv sync --extra gui` needs no system packages/source build). Scope: window/navigation/toasts/settings-dialog hook points (`ui/app.py`, `ui/views.py` equivalents), Observe view + queue editor (`observing/observe_view.py`, `queue_editor.py`). Pure modules (link, store, observing pure layer, visibility, …) untouched and must never import the GUI toolkit (extend the boundary test to PySide6). GTK modules stay until follow-up tickets port the remaining views. README install section updated.

**Blocked by:** None.

**Status:** implemented in 9eb34a2 (merged to master)

- [ ] `pyproject.toml`: `gui` extra = `pyside6`; drop pygobject/pycairo
- [ ] New PySide6 shell: window, navigation between views, toast/notification plumbing, settings dialog hook points, `gui` CLI entry
- [ ] Observe view + queue editor ported to PySide6 (incl. the device controls from `.scratch/dew-heater-control/`, `.scratch/lp-filter-toggle/`, `.scratch/scope-telemetry/`, `.scratch/weather-logging/` if landed)
- [ ] Widget tests for shell + Observe with `QT_QPA_PLATFORM=offscreen`; skip-guard when PySide6 absent; no-toolkit-import boundary test for pure modules; CLI works without gui extra
- [ ] README: new install instructions
- [ ] Full suite green; `uv tool run ty==1.0 check` + `uv tool run ruff==0.17.6 check` clean

## Comments

Follow-up tickets (not this one): port remaining `*_view.py` widgets (enhance, photometry, astrometry, analysis, frame_quality, gaia, hr_diagram, moving_objects, variable_scan, visibility timeline, projects view), then remove GTK code and the ty import-not-found override list.
