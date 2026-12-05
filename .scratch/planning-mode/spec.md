# Spec: planning-mode

Status: implemented in 8c76938 (merged to master)

## Problem Statement

The user wants a planning mode: a schedule of timed jobs — e.g. target A for 1.5h, target B for 15min, target C for 4h, then park and power off — with the estimated start time of each job visible while planning.

## Solution

Extend the existing `PlanQueue`/`QueueEntry` (observing/queue.py) with a per-entry **duration**. The planning UI lists jobs (target + duration) and shows each job's **estimated start → end clock time**, computed from an editable start time (default: now) plus cumulative durations and a fixed per-job slew overhead. Execution is **app-orchestrated** (research: `.scratch/plan-mode-research/findings.md`): for each job, goto → apply that entry's exposure/gain → stack for its duration → next. Per-target exposure/gain is preserved (the firmware ViewPlan cannot do per-item exp/gain). **Sunrise limit**: sunrise for the default location/date comes from the existing astropy visibility code; at planning time the schedule is clamped — jobs ending after sunrise are shortened, jobs starting after sunrise dropped, with a warning — and execution hard-stops at sunrise. Final step: `scope_park` → wait for the `ScopeHome` event → `pi_shutdown` (park + power off the scope; `pi_shutdown` does not park by itself).

## User Stories

1. As an observer, I want to add targets with a duration each (1.5h, 15min, 4h, …), so I can plan a whole night.
2. As an observer, I want to see the estimated start/end clock time of each job while planning, so I know when each target runs.
3. As an observer, I want the plan to never observe past sunrise, so the scope is protected from the sun.
4. As an observer, I want the night to end with park + power off automatically.

## Implementation Decisions

- Pure planning core in `observing/` (no gi): duration on QueueEntry, estimated start/end computation (start time + cumulative durations + fixed slew overhead), sunrise clamping via `visibility` (astropy) for the default location.
- Execution controller drives `link/device.py`: goto → per-entry exposure/gain → start stack → stop after duration → next; hard stop at sunrise; end: `scope_park`, wait `ScopeHome`, `pi_shutdown`.
- ViewPlan is NOT used for execution (no per-item exp/gain; park/poweroff must be app-driven anyway) — research-backed decision.
- UI in the Observe tab / queue editor area: job list with duration + estimated start/end, editable start time, warnings for clamped/dropped jobs, run/stop controls.

## Testing Decisions

- Pure-core tests: estimated times from fixed start (incl. slew overhead), sunrise clamping (shortened/dropped jobs, park at sunrise), default-location wiring.
- Mock-scope execution test: job sequence with durations (time-scaled), per-entry exp/gain applied, sunrise hard stop, park → ScopeHome → pi_shutdown order.
- Full suite green; ty/ruff clean.
