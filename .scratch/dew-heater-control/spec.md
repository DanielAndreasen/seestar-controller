# Spec: dew-heater-control

Status: open (ticket 01: ready-for-agent)

## Problem Statement

The user wants to turn the Seestar's dew heater on/off and see its current state from the main (Observe) tab of the app.

## Solution

A dew-heater switch + status indicator on the Observe tab. The switch sends the firmware heater command over the existing link layer (`pi_output_set2 {"params":{"heater":{"state":bool}}}`); the status is read back from the scope (`pi_output_get2` with `params:"heater"` -> `result.{state,value,...}`, plus `get_setting.heater_enable`). The control is disabled while the scope is disconnected. Heater power level is deliberately out of scope here — it belongs to the scope-telemetry ticket (`.scratch/scope-telemetry/`).

## User Stories

1. As an observer, I want an on/off switch for the dew heater on the main tab, so I don't have to use the official app.
2. As an observer, I want to see the heater's current state (on/off), so I know whether it is active.
3. As an observer, I want the control to be disabled when the scope is not connected, so I don't send commands into the void.

## Implementation Decisions

- Command shape (research: `.scratch/telemetry-research/findings.md`): `pi_output_set2 {"params":{"heater":{"state":<bool>,"value":<int 0-100>}}}`; optionally mirror `set_setting {"heater_enable":bool}`. This ticket sends `state` only.
- Read-back: `pi_output_get2` with `params:"heater"` -> `{state,value,is_pwm,freq}`; on/off also visible via `get_setting.heater_enable`.
- Extend `link/device.py` facade (`Device.set_dew_heater(on: bool)`, heater state on `DeviceState`) and `link/mock_scope.py` to match; UI wiring in `observing/observe_view.py` / `ui/views.py` Observe tab.
- Disabled when disconnected (scope-gated like the existing scope buttons).

## Testing Decisions

- Mock-scope round-trip: set on -> app-state/read-back reports on; set off -> off.
- Gating: control insensitive while disconnected; command errors surface as toast/inline error.
- Full suite green (`uv run pytest -q -n auto`); `ty`/`ruff` clean.
