# 02: Port UI chrome to PySide6 — connection panel + notification log

**What to build:** port `ui/connection_panel.py` and `ui/notification_log.py` to the `qt/` package (Qt counterparts), wired into `qt/app.py` shell; driven by the unchanged pure `ui.connection` / `ui.notifications` modules. Same pattern as ticket 01: offscreen widget tests (`QT_QPA_PLATFORM=offscreen`, `importorskip("PySide6")`), no pure-module changes, boundary test updated.

**Blocked by:** 01 (merged in 9eb34a2).

**Status:** implemented in 775da35 (merged to master)

- [ ] `qt/connection_panel.py` + `qt/notification_log.py` (or equivalents), wired into the shell
- [ ] `qt/views.py` / navigation updated if these live behind a view or header area
- [ ] Widget tests offscreen; boundary test allowlist updated (remove GTK-only entries only when the GTK file is deleted in ticket 11)
- [ ] Full suite green; ty==1.0 + ruff==0.17.6 clean
