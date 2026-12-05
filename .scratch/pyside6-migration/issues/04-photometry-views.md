# 04: Port Photometry views to PySide6 — results, star picker, comp suggestions

**What to build:** port `photometry/results_view.py`, `photometry/star_picker.py`, `photometry/suggestions_panel.py` to `qt/`, wired as the "Photometry" page; driven by the unchanged pure photometry modules. Same pattern as ticket 01.

**Blocked by:** 01 (merged in 9eb34a2).

**Status:** implemented in a171dbc (merged to master)

- [ ] Qt results view (table + scatter), star picker (click-to-pick on image), suggestions panel
- [ ] Wired into `qt/views.py` build_view("photometry")
- [ ] Widget tests offscreen; full suite green; ty/ruff clean
