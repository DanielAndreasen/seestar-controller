# Spec: lp-filter-toggle

Status: implemented in fd5e62a (merged to master)

## Problem Statement

The Seestar S50 has an internal electric filter wheel whose slot 2 is the dual-band light-pollution filter ("LP filter" in the app UI / protocol field `lp_filter`; ZWO manuals: "dual-band (anti-)light pollution filter, OIII 30nm/Ha 20nm"). The user wants to toggle it and see whether it is in use, from the main (Observe) tab.

## Solution

An "LP filter (dual-band)" toggle + status on the Observe tab. Toggling moves the wheel via `set_setting {"stack_lenhance": true|false}` (slot 2 / slot 1) or `set_wheel_position [2|1]`, only while the scope is idle (spec client rule R22f: set the slot after any goto/view/stack/calibration has finished), waiting for `WheelMove complete` / `get_wheel_position != -1`. Status is read from `View.lp_filter` in `iscope_get_app_state` and `get_wheel_position`. When starting a view/plan, pass `lp_filter` in `iscope_start_view` / `set_view_plan list[].lp_filter` so targets remember the setting.

## User Stories

1. As an observer, I want a toggle for the internal LP (dual-band) filter on the main tab, for nebula imaging.
2. As an observer, I want to see whether the filter is currently in the optical path.
3. As an observer, I want the filter move to be blocked while the scope is slewing/stacking, so frames are not ruined.

## Implementation Decisions

- Research backing: `.scratch/internal-filter-research/findings.md` (official naming, command shapes, gating, error codes).
- No `iscope_set_lp_filter` exists; use `set_setting {"stack_lenhance": bool}` (seestar_alp style) or `set_wheel_position [2|1]`.
- Handle firmware errors 203 (equipment moving), 318 (no wheel), 204 (out of range), 107 (malformed).
- UI label: "LP filter (dual-band)" — both names are official in different ZWO materials.
- Extend `link/device.py` + `link/mock_scope.py` (wheel position state, `WheelMove` events, `set_wheel_position`, `set_setting.stack_lenhance`).

## Testing Decisions

- Mock round-trip: toggle in -> wheel slot 2, `View.lp_filter` true; toggle out -> slot 1, false.
- Gating: toggle rejected/disabled while slewing/stacking; error codes surfaced.
- `lp_filter` propagated to start_view/plan params.
- Full suite green; ty/ruff clean.
