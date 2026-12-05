# QA smoke test — seestar-controller PySide6 GUI (master @ 712f062)

**Method.** Read-only QA agent. Drove the real app offscreen
(`QT_QPA_PLATFORM=offscreen`, `SEESTAR_PROTOCOL_LOG=0`, `.venv` with PySide6 6.12.1,
Python 3.14.7): instantiated `SeestarQtApplication`/`SeestarWindow` with a tmp settings
file, clicked every sidebar row, opened every dialog, connected to
`link/mock_scope.py` (MockScope on 127.0.0.1:4700/4800/4804, signed handshake) and drove
the Observe controls, a full night run, a plan run, photometry run, weather logging.
`faulthandler.enable()` + a Qt message handler + `sys.excepthook` recorder were installed in
every run; each phase ran as a subprocess so SIGSEGVs are caught as non-zero return codes.
Widget clipping was measured with `visibleRegion()` vs geometry per widget at several window
sizes, and pages were rendered to PNG (`grab()`) and inspected. 296 Qt/widget tests pass
(`pytest -k "qt or gui or pyside6"`) — note the suite never calls `show()` on the pages, which
is why the crash below ships green.

---

## User-reported bugs

### 1. Clicking "Lightcurve" crashes the application — REPRODUCED (crash, consistent)

- **Repro:** boot the app offscreen, click the sidebar row `lightcurve`
  (`window.sidebar` row 3 → `_on_sidebar_changed`). Process dies with **SIGSEGV (RC=139)**.
  Reproduced **7/7 runs** (phase1, phase2 page, phase2 quality_view, phase3 quality_full,
  phase18 ×3). Every other view (observe, enhance, photometry, hr-diagram, projects,
  astrometry) shows fine.
- **Evidence (faulthandler):**
  ```
  Fatal Python error: Segmentation fault
  Current thread [python] (most recent call first):
    File "src/seestar_controller/qt/app.py", line 1151 in _on_sidebar_changed
      -> self._view_stack.setCurrentIndex(row)
  C stack: ... QStackedLayout::setCurrentIndex -> QWidgetPrivate::showChildren ->
    setVisible -> QWidget::event -> shiboken BindingManager::getOverride ->
    PySide::getHiddenDataFromQObject -> PyObject_GenericGetAttr -> SIGSEGV
  ```
  Bisected: `LightcurveView` alone shows fine, `PeriodView` alone shows fine,
  **`SessionQualityView` alone crashes** (bare `TrendPlot` shown standalone raises
  `TypeError: Error calling Python override of QWidget::showEvent(): 'TrendWindow' object is not callable`
  from `matplotlib/backends/backend_qt.py:273` `window = self.window().windowHandle()`).
- **Root cause:** `src/seestar_controller/qt/quality_view.py:185` — `TrendPlot(FigureCanvasQTAgg)`
  defines `@property def window(self) -> TrendWindow`, **shadowing `QWidget.window()`**.
  matplotlib's `FigureCanvasQT.showEvent` calls `self.window().windowHandle()`; the property
  returns a `TrendWindow`, the call raises `TypeError` inside C++ event delivery, and shiboken
  6.12.1 segfaults while unwinding the failed override lookup during
  `QStackedLayout::setCurrentIndex` (first show of the Lightcurve page). Depending on delivery
  context the same defect surfaces as a printed `TypeError` (excepthook) instead of a segfault —
  hence "sometimes crashes".
- **Causality proven driver-side:** `delattr(TrendPlot, "window")` at runtime (no source change)
  → the full `SessionQualityView`/`LightcurvePage` shows and survives (phase3b, RC=0).
- **Suspected file:line:** `qt/quality_view.py:185` (the `window` property); crash frame
  `qt/app.py:1151`. **Consistent:** 7/7 in this environment.

### 2. Weather information not visible anywhere in the UI — REPRODUCED (major layout/visibility bug)

- **What exists:** a "Weather" `QGroupBox` with 9 rows (temperature … conditions) + "Log now" +
  "Manual entry…" is built at `qt/observe_view.py:863–901` and added to the **left pane of the
  Observe view** (`left_layout.addWidget(weather_group)`, line 883). There is **no visibility
  toggle** — the group is always in the layout; only the buttons/values are gated on an open
  session (lines 1568–1580).
- **Why it's invisible at normal window sizes:** the left pane is a plain widget in a
  `QSplitter` (`observe_view.py:650–655`, `_build_left_pane` 695+) with **no scroll area**
  (contrast: the sections *below* the splitter do get a `QScrollArea`, lines 673–681). The
  main window's `minimumSizeHint` is **1244×1662** (the `QStackedWidget` takes the max over all
  pages; the Observe page alone needs 938×1529), which exceeds common screen heights, so on a
  real display the window is clamped and the bottom of the left pane is squeezed. Measured at
  the default 1280×800 (`DEFAULT_WINDOW_HEIGHT=800`, `ui/state.py:164`):
  - left pane 668×**539**; Weather group squeezed to `geo=(12, 392, 644, 69)` (needs 245 px);
  - **all 9 weather row labels have `height()==0` and `visibleRegion()==(0,0,0,0)`** — completely
    invisible; Scope-status group also squeezed to 70 px; QueueEditor squeezed to 70 px;
  - Log-now/Manual buttons sit below the fold of the pane.
  At the forced-minimum 1662-px window the group renders fully but shows only "—".
- **Data gating:** rows stay "—" and both buttons stay disabled until a session is open
  (`state.session is not None and project is not None`, `observe_view.py:1568`); values populate
  only from an Open-Meteo poll (needs a default location in Settings) or manual entry. Verified
  working once a session is open: **Manual entry…** dialog (10 fields) → logged to the store
  (`WeatherRecord(source='manual', temperature_2m=21.5, relative_humidity_2m=63)` in
  `weather_log`) and the readout updated ("21.5 °C", "63 %", status "logged … (manual)");
  **Log now** without a location shows the clean status "set a location in Settings to log
  weather" (no network attempted).
- **Suspected file:line:** `qt/observe_view.py:883` (weather group in a non-scrollable pane),
  650–701 (pane construction); window min-size driven by the Observe page layout.
  **Consistent:** yes — at any window height < ~1662 px the weather rows render 0-height.

### 3. Photometry → Run photometry: "the plot is not fully visible (clipped)" — NOT REPRODUCED as stated; adjacent clipping defects found

- **What I measured:** the Run-photometry tab's `MagPlotCanvas` (`qt/results_view.py:120`)
  is **fully visible** (`visibleRegion == geometry`) at every window size tested
  (1024/1280/1600 × 500/600/700/768/800/900/1080/1662), before and after a real Run
  ("6 measured, 0 skipped, 0 excluded" / 8 points), with the target−check toggle on.
  Rendered PNGs (`grab()`) show the figure filling the canvas, axes bbox inside [0,1],
  legend/tick labels not cut. The layout *shrinks* the plot gracefully to its 260×160 minimum
  rather than clipping it. So the literal "run-tab plot clipped" does not reproduce offscreen.
- **Adjacent defects found in the same area (likely what the user saw):**
  1. **Window `minimumSizeHint` = 1244×1662 on every view** (the `QStackedWidget` max includes
     the hidden Observe page) — taller than most laptop screens, so on real displays the window
     is clamped to the screen and page bottoms get squeezed/clipped (this is what clips the
     Observe weather group, bug 2).
  2. **Measurements table in the Run tab** (`results_view.py:335–355`): `setMaximumHeight(220)`
     leaves a large dead gap above the table, and at the default 320-px table pane the
     "excluded" checkbox column is cut off (horizontal scrollbar visible in the rendered PNG).
  3. **Genuinely clipped plots are on the Lightcurve page** (which also crashes, bug 1):
     `LightcurvePage` (`lightcurve_view.py:820–838`) is a plain `QVBoxLayout` with **no scroll
     area**; at 1280×800 the `PeriodogramCanvas`/`FoldedCanvas` are 522×260 but only **522×134
     visible**, and the three `SessionQualityView` `TrendPlot`s are 1062×150 with only
     **~22 px visible** (per-widget `visibleRegion` sweep, phase7); even at 1662 px the trend
     plots are clipped to 121/150.
  4. Stale status text in the Run tab before the first run: "no project — set one with
     set_project() first (the Projects view is a later ticket)"
     (`enhance/viewer_controller.py:261,315,366`) — shown even when a project is open.
- **Verdict:** not reproducible as a clipped Run-tab plot in this environment; the real clipping
  lives in the window-minimum/left-pane (bug 2) and the Lightcurve page layout. Suspected
  file:line: `qt/app.py` (stack min-size propagation), `qt/results_view.py:347`,
  `qt/lightcurve_view.py:820–838`.

---

## Other bugs found in the sweep

### 4. Observe page does not refresh on Connect/Disconnect (major)

- `ObserveController` registers **only** the queue listener
  (`observing/observe_controller.py:564`); it never calls `connection.add_listener(...)`.
  So a toolbar Connect does not re-emit observe state. Measured against the mock scope:
  after "Connected to 127.0.0.1 — mode idle, no target", the Observe page still showed the
  pre-connect state — dew-heater and LP switches **disabled**, telemetry timer **stopped**, all
  six scope-status rows "—", Start/Run-plan disabled, 0 observe snapshots emitted in 12 s —
  until an unrelated event (queue add / project open) happened to re-render. A manual
  `_on_state(...)` immediately enabled everything and telemetry flowed
  (SoC 42.5 °C, battery 88 %). Same root cause on Disconnect: the view keeps the connected
  controls enabled. **Suspected file:line:** `observing/observe_controller.py:564` (missing
  connection listener). **Consistent:** yes (phase10, phase10b).

### 5. Scope-telemetry poll timer starvation while the preview streams (major; the ticket nit is real)

- `observe_view.py:1554` calls `self._telemetry_timer.start()` on **every** `_on_state`;
  `QTimer.start()` on an active timer restarts the 5000 ms countdown. Preview frames re-emit
  the view state at up to `DEFAULT_PREVIEW_MAX_FPS = 10` Hz
  (`observing/observe_controller.py:162`, `_handle_stream_frame` → `_emit`), so the poll timer
  never fires during a session. Measured with main-thread 10 Hz emits: **idle 12 s → 2 ticks;
  10 Hz emits 12 s → 0 ticks; idle again → 2 ticks** (phase11b). Also observed Qt warnings
  `QObject::startTimer/killTimer: Timers cannot be started from another thread` when `_on_state`
  ran off the GUI thread. **Suspected file:line:** `qt/observe_view.py:1554` (restart instead of
  `if not isActive(): start()`). **Consistent:** yes.

### 6. `LightcurveView._marshal` / `PeriodView._marshal` lack the RuntimeError guard (ticket-06 nit — confirmed latent crash)

- `qt/lightcurve_view.py:659` and `qt/period_view.py:644` `_marshal` have no `try/except
  RuntimeError` (contrast `qt/observe_view.py:1613–1631`, which guards every call site).
  Proven: after destroying a `LightcurvePage`, firing its captured listener from a worker
  thread queues a zero-timer callback that raised
  `RuntimeError: libshiboken: Internal C++ object (PySide6.QtWidgets.QStackedWidget) already deleted`
  at `lightcurve_view.py:692` inside the timer callback (routed to excepthook), and
  `RuntimeError: ... PeriodogramCanvas already deleted` at `period_view.py:522/696` on the main
  thread. In this PySide6 6.12.1 build the timer-callback exception is printed, not fatal — but
  the same unguarded-exception-in-slot pattern is what segfaults in bug 1, so on window close
  with a queued worker callback (or any page rebuild) this is a crash risk.
  **Suspected file:line:** `qt/lightcurve_view.py:659`, `qt/period_view.py:644`. **Consistent:**
  yes (phase15).

### 7. Minor / cosmetic

- Stale dev-era status text "(the Projects view is a later ticket)" —
  `enhance/viewer_controller.py:261,315,366` (shown in the Photometry Run tab status).
- Run-tab measurements table: `setMaximumHeight(220)` (`qt/results_view.py:347`) + 320-px pane
  → dead gap above the table, "excluded" column clipped with h-scrollbar.
- Lightcurve page lower sections clipped (see bug 3 item 3) — `qt/lightcurve_view.py:820–838`.
- Offscreen-only Qt warning `This plugin does not support propagateSizeHints()` on every launch
  (platform artifact, harmless).
- With the mock in raw-frame mode the preview label shows "preview frame could not be rendered"
  (handled gracefully by design; with jpeg frames the preview renders fine:
  "tele frame #N — 1920×1080").

---

## All clear — verified working

- App boots offscreen; all 7 sidebar pages (observe, enhance, photometry, lightcurve,
  hr-diagram, projects, astrometry) construct and render; sidebar switching updates `AppState`.
- Toolbar Connect → real `Device.connect` + signed handshake to MockScope at 127.0.0.1:4700;
  status label "Connected to 127.0.0.1 — mode idle, no target"; Disconnect works; link-loss
  notifications ("Link lost — reconnecting…" / "Reconnected") appear on the bus.
- Dew-heater switch sends the RPC to the mock (mock heater state True/False, label on/off);
  LP-filter toggle moves the mock wheel slot 1↔2 ("in use (slot 2)" / "not in use (slot 1)").
- Queue editor: add by RA/Dec (5.5 h → 82.5°), per-row ↑/↓/⧉/✕ buttons work; plan Run/Stop
  executes against the mock (status "plan stacking — job 0 …" → "plan done"); **Start night**
  ran a full capture (67 frames, executor `done`, status "night done"), preview streamed.
- Weather: with a session open, "Manual entry…" dialog logs to `weather_log`
  (source='manual') and updates the readout; "Log now" guards cleanly when no location is set.
- Session log dialog opens ("Session log — <session id>").
- Settings dialog: invalid `scope_ip` disables Save, valid enables; Locations section
  (Add…/Edit…/Remove + default picker) works via `LocationEditorDialog`; Save persists to
  `settings.json` and a fresh `load_state()` reads back scope_ip/locations/default_location;
  `project_root` must be an existing directory (`SettingsFieldError` otherwise).
- Notifications log dialog opens/refreshes; bus push produces a toast in the ToastArea.
- Offline mode: `open_project_offline` shows the banner, gates the Connect button, records the
  recent entry with `offline=True`; opening a different project normally switches back to
  connected (same-path re-open intentionally does not — by design in `ui/mode.py`).
- Projects page: Create project via UI ("created and opened QA project"), list/labels, root
  change re-lists; import panel (Browse/Scan/Import run + run/dest combos) present; stored
  sessions/frames listed.
- Enhance page: frame list, 6 op sliders, entry selection, slider edits re-render, Undo/Redo/
  Reset/Save/Export PNG/JPEG enabled, Gaia cross-match overlay panel + Solve panel present;
  Astrometry solve on a synthetic stack fails **cleanly inline** (SolveError in the status
  label, no crash); Astrometry page renders with solve/export buttons.
- H-R diagram page renders (empty state text + Refresh/Error bars/Reset zoom/Export buttons).
- Photometry: Pick stars tab (stacks list, role combo Target/Comp/Check, go-to, comp-search
  panel), Run photometry tab (session dropdown with "(empty)" marking, Run → measurements +
  progress + WCS coverage label, target−check toggle, plot + table render fully), Variables and
  Movers tabs render with all their buttons.
- Lightcurve page content (with the driver-side `TrendPlot.window` workaround): placeholder,
  Refresh, status line, session dropdown, Export CSV/folded buttons, period + quality sections
  all render.
- Photometry run on a synthetic project: 6–8 measurements stored, plot points, progress bar
  100 %, status "session …: N measured, 0 skipped, 0 excluded — N point(s) in the lightcurve".
- Test suite: **296 passed** for `-k "qt or gui or pyside6"` (the crash above is invisible to it
  because the tests never `show()` the pages).

---

*Report generated by the read-only QA sweep; no source files were modified. Driver scripts and
raw captures live outside the repo under `/tmp/qa/`.*
