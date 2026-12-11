# 01: H-R diagram page drives the whole stack -> cross-match -> plot workflow

**Status:** fixed in bebc3c0 (merged to master)

**Type:** task

See `../spec.md`. Implement:

1. Pure layer (`hr_diagram/controller.py`): list ALL project frames
   (not just cross-matched stacks) for the page's stack picker, with
   each frame's cross-match status; keep `stacks` (cross-matched only)
   for selection/auto-select.
2. Qt (`qt/hr_diagram_view.py`): dropdown over all frames with status
   labels; inline prepare panel (radius / G limit / Cross-match button)
   wired to a `CrossmatchController`; after a successful run, refresh +
   auto-select + plot; guided empty states with a "Go to Projects"
   action (via `show_view`).
3. Wiring: pass `crossmatch_controller` + `show_view` through
   `build_view` / `app.py` to the H-R page.
4. Tests: controller all-frames listing + status; widget dropdown labels,
   prepare-panel run path, empty-state actions.
