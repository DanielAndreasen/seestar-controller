# 12: Port the Projects view + project/offline/recent chrome to PySide6

**What to build:** the qt shell currently renders the Projects sidebar entry as a `PlaceholderView` (review finding on ticket 11, HIGH). Port the GTK Projects view and app-level project chrome to `qt/` before GTK removal lands:

- `qt/projects_view.py`: create/open/list/delete projects wired to the pure `ui/project_controller.py` + `store/` (the deleted GTK original is recoverable via `git show d2776cc:src/seestar_controller/ui/views.py` — `ProjectsView` around line 1162+, incl. current-project banner, root-error hints, stored-data browser with Stitch mosaic / Stack subs / Session report buttons, frame rows opening in the viewer, live re-render on frame-stored events).
- Wire `ProjectController` into `SeestarQtApplication` (`qt/app.py`): instantiate it, restore `last_project`, `attach_controllers` so ViewerController.project is set (Enhance/Photometry/Lightcurve/H-R/Observe pages depend on it), recent-projects menu (`ui/recent.py`), offline mode + banner (`ui/mode.py`), "Open project (offline)…" action.
- `build_view("projects")` returns the real page; sidebar entry stays.
- Qt widget tests (offscreen, qapp fixture, importorskip) covering create/open/list/delete, last_project restore, controller wiring, recent menu, offline banner — replacing the deleted GTK-only suites (test_ui_projects_stack_subs.py, test_offline_analysis_widgets.py, test_offline_mode_widgets.py, test_recent_widgets.py, test_sub_frames_widgets.py, test_sub_frames_analysis_widgets.py).

**Blocked by:** 02-10 (merged). Land together with or before 11.

**Status:** implemented in 77c90f5 (local only, not merged)

- [x] `qt/projects_view.py` + wiring in `qt/views.py`/`qt/app.py` (ProjectController, last_project restore, attach_controllers)
- [x] Recent-projects menu + offline banner/mode + open-offline action in the qt shell
- [x] Qt widget tests replacing the deleted GTK suites
- [x] Doc nits from the 11 review: reword "still on GTK" placeholder text (qt/views.py), fix stale :mod: cross-refs to deleted GTK modules
- [x] Full suite green in no-extra AND --extra gui venvs; ty==1.0 + ruff==0.17.6 clean
