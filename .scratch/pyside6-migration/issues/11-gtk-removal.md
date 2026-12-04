# 11: Remove the GTK widget layer and gui-gtk

**What to build:** after tickets 02-10 are merged, delete the GTK widget modules (`ui/app.py`, `ui/views.py`, `ui/toast.py`, `ui/settings_dialog.py`, `ui/connection_panel.py`, `ui/notification_log.py`, the old `observing/observe_view.py`, `queue_editor.py`, `stale_session_dialog.py`, and all remaining `*_view.py` listed in the pyproject ty overrides), the `gui-gtk` CLI command, the `pygobject`/`pycairo` remnants, and the gi entries in the ty overrides + boundary-test allowlists. Keep the pure `ui/` modules (state, settings, connection, notifications, recent, project_controller, mode) — they are toolkit-free and stay.

**Blocked by:** 02, 03, 04, 05, 06, 07, 08, 09, 10.

**Status:** ready-for-agent

- [ ] Delete GTK widget modules + `gui-gtk` + gi allowlist entries; update tests (retarget widget tests to qt equivalents, drop gi importorskip suites)
- [ ] Boundary test asserts no gi AND no PySide6 imports in pure modules; `import seestar_controller.ui` stays toolkit-free
- [ ] README: remove gui-gtk / PyGObject install instructions
- [ ] Full suite green (no gi needed anywhere); ty/ruff clean
