# 09: Port H-R diagram view to PySide6

**What to build:** port `hr_diagram/view.py` to `qt/`, wired as the "H-R diagram" page; driven by the unchanged pure `hr_diagram/` modules. Same pattern as ticket 01.

**Blocked by:** 01 (merged in 9eb34a2).

**Status:** ready-for-agent

- [ ] Qt H-R scatter + isochrone overlay
- [ ] Wired into `qt/views.py`
- [ ] Widget tests offscreen; full suite green; ty/ruff clean
