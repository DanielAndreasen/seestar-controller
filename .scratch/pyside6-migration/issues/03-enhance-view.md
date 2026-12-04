# 03: Port Enhance view + FITS viewer to PySide6

**What to build:** port `enhance/viewer.py` and `enhance/enhance_view.py` to `qt/`, wired into `qt/views.py` as the "Enhance" page; driven by the unchanged pure enhance controllers (`enhance/` pure modules). Same pattern as ticket 01: offscreen widget tests with importorskip, no pure-module changes.

**Blocked by:** 01 (merged in 9eb34a2).

**Status:** implemented in 0b40edd (merged to master)

- [ ] Qt viewer (image display, zoom/pan) + enhance editor sliders/undo/presets/export
- [ ] Wired into `qt/views.py` build_view("enhance")
- [ ] Widget tests offscreen; full suite green; ty/ruff clean
