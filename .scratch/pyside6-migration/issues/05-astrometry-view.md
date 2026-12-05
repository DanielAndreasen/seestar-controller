# 05: Port Astrometry (solve) view to PySide6

**What to build:** port `astrometry/view.py` (solve panel + annotated image) to `qt/`, wired as the astrometry page; driven by the unchanged pure `astrometry/` solve/crossmatch controllers. Same pattern as ticket 01.

**Blocked by:** 01 (merged in 9eb34a2).

**Status:** implemented in 6127a20 (local branch wt/pyside6-05-astrometry, not merged)

- [x] Qt solve panel + annotated overlay rendering
- [x] Wired into `qt/views.py`
- [x] Widget tests offscreen; full suite green; ty/ruff clean
