# 05: Scope-telemetry 5 s re-poll timer never fires while the preview streams

**Severity:** major (the ticket nit turned out real). `qt/observe_view.py:1554` calls `self._telemetry_timer.start()` on EVERY `_on_state`; `QTimer.start()` on an active timer restarts the 5000 ms countdown. Preview frames re-emit view state at up to 10 Hz (`DEFAULT_PREVIEW_MAX_FPS`, `observing/observe_controller.py:162`). Measured: idle 12 s -> 2 ticks; 10 Hz emits 12 s -> 0 ticks. Also Qt warnings `Timers cannot be started from another thread` when `_on_state` ran off the GUI thread.

**Fix direction (known, not applied):** `if not self._telemetry_timer.isActive(): self._telemetry_timer.start()`.

**Evidence:** `.scratch/qa-smoke/report.md` §5; also noted in scope-telemetry ticket comments.

**Status:** fixed in af284c4 (merged to master)
