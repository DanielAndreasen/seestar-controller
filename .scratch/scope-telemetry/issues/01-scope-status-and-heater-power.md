# 01: Scope status telemetry + dew-heater power on the Observe tab

**What to build:** a live "Scope status" area on the Observe tab showing what the firmware reports — SoC temp, battery %, battery temp, charging state (`pi_status` + `PiStatus` event), camera sensor temp (`get_control_value {"name":"temperature"}` + `Temperature` event), balance/tilt angle (`balance_sensor.data.angle` + `BalanceSensor` event) — plus a dew-heater power slider 0-100% next to the ticket-1 on/off switch: `pi_output_set2 {"params":{"heater":{"state":true,"value":<0-100>}}}`, read back via `pi_output_get2` (`params:"heater"` -> `{state,value,is_pwm,freq}`). No ambient/humidity/dew-point exists on the firmware (see `.scratch/telemetry-research/findings.md`) — that is ticket `.scratch/weather-logging/`.

**Blocked by:** None (ui-shell, seestar-link done; complements `.scratch/dew-heater-control/`).

**Status:** implemented in 2b88786 (merged to master)

- [x] `link/device.py`: telemetry accessors on `Device`/`DeviceState` (pi_status poll + `PiStatus`/`Temperature`/`BalanceSensor` events via `on_event`); `set_dew_heater_power(0-100)`
- [x] `link/mock_scope.py`: mock `pi_status`, `get_control_value`, events, heater value round-trip
- [x] Observe tab UI: status area (SoC temp, sensor temp, battery %, battery temp, tilt) + heater power slider
- [x] Tests: mock round-trips, event merge, disconnected gating; full suite green; ty/ruff clean

## Comments

Review nits for a follow-up: 5s re-poll timer restarted by every _on_state (starved during preview streaming) - guard with isActive(); sensor-temp unit (poll tenths vs event float) should pick one source and label it; assert timer stopped on destroy in the teardown test.
