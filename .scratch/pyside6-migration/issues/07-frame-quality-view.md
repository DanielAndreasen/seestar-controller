# 07: Port frame-quality view to PySide6

**What to build:** port `frame_quality/quality_view.py` (per-frame table + trends) to `qt/`, wired into the navigation; driven by the unchanged pure `frame_quality/` modules. Same pattern as ticket 01.

**Blocked by:** 01 (merged in 9eb34a2).

**Status:** ready-for-agent

- [ ] Qt quality table + trends plot
- [ ] Wired into `qt/views.py`
- [ ] Widget tests offscreen; full suite green; ty/ruff clean
