# 01: Planning mode — timed job schedule with estimated start times, sunrise limit, park+power-off

**What to build:** extend `PlanQueue`/`QueueEntry` with a per-entry **duration**; planning UI shows each job's estimated start → end clock time from an editable start time (default now; fixed per-job slew overhead included). Execution is app-orchestrated (NOT firmware ViewPlan — it lacks per-item exposure/gain): per job goto → apply entry exposure/gain → stack for duration → next. Sunrise (default location, astropy via `visibility/`) clamps the plan at planning time (shorten/drop jobs past sunrise + warn) and hard-stops execution at sunrise. End of plan: `scope_park` → wait `ScopeHome` event → `pi_shutdown` (powers off the scope; it does not park itself).

**Blocked by:** None (observing queue, seestar-link, visibility planner done). Weather/location tickets feed the default location.

**Status:** implemented in 8c76938 (merged to master)

- [x] Pure core (`observing/`): duration on QueueEntry; estimated start/end computation; sunrise clamping + warnings (research: `.scratch/plan-mode-research/findings.md`) — `observing/planning.py` (`plan_schedule`, `SchedulePlan`, `sunrise_for`), `QueueEntry.duration_s`, `visibility.planner.sun_rise_set`
- [x] `link/device.py` + mock: plan-runner support (goto, per-entry exp/gain, stack for duration, stop; `scope_park`/`ScopeHome`; `pi_shutdown`) — `Device.park_and_wait_home` / `wait_scope_home` / `pi_shutdown`, mock `ScopeHome` events + `pi_shutdown` (268 on second call, powers off), `observing/plan_runner.py` (`PlanRunner`)
- [x] UI: job list with duration + estimated start/end, editable start time, clamp warnings, run/stop — `qt/queue_editor.py` (duration spin + plan rows), `qt/observe_view.py` (Plan group: start time, sunrise label, warnings, Run/Stop plan)
- [x] Tests: time computation, sunrise clamp, mock-scope full run (time-scaled) incl. park→shutdown order and sunrise stop; full suite green; ty/ruff clean

## Comments

Review nit for follow-up: sunrise_for defaults night to date-of-now, so planning between local midnight and noon targets tomorrow sunrise (observing/planning.py:289-290) - use date-1 when local time < 12:00.
