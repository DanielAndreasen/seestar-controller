# 10: Port visibility timeline + observing report/session-log panels to PySide6

**What to build:** port `visibility/timeline_view.py`, `observing/report_panel.py`, `observing/session_log_dialog.py` to `qt/`, wired into navigation/dialogs; driven by the unchanged pure modules. Same pattern as ticket 01.

**Blocked by:** 01 (merged in 9eb34a2).

**Status:** ready-for-agent

- [ ] Qt night-timeline plot; session report panel; session log dialog
- [ ] Wired into `qt/views.py` / qt shell
- [ ] Widget tests offscreen; full suite green; ty/ruff clean
