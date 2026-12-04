# 06: Port analysis views to PySide6 — lightcurve + period views

**What to build:** port `analysis/lightcurve_view.py` and `analysis/period_view.py` to `qt/` (matplotlib FigureCanvasQTAgg embedded in Qt, or Qt-native rendering — decide by matching the GTK behavior), wired as the Lightcurve page; driven by the unchanged pure `analysis/` modules. Same pattern as ticket 01.

**Blocked by:** 01 (merged in 9eb34a2).

**Status:** ready-for-agent

- [ ] Qt lightcurve plot (mag vs JD, outlier flagging UI) + periodogram/fold view
- [ ] Wired into `qt/views.py`
- [ ] Widget tests offscreen; full suite green; ty/ruff clean
