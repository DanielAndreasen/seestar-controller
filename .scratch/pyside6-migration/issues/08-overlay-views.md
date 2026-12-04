# 08: Port overlay views to PySide6 — Gaia, moving objects, variable scan

**What to build:** port `gaia/overlay_view.py`, `moving_objects/overlay_view.py`, `variable_scan/view.py` to `qt/` (image + overlay rendering), wired into `qt/views.py`; driven by the unchanged pure modules. Same pattern as ticket 01.

**Blocked by:** 01 (merged in 9eb34a2).

**Status:** ready-for-agent

- [ ] Qt overlay rendering for crossmatch / moving-object detections / variable-scan candidates
- [ ] Wired into `qt/views.py`
- [ ] Widget tests offscreen; full suite green; ty/ruff clean
