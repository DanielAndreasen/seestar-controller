# Spec: scope-telemetry

Status: implemented in 2b88786 (merged to master)

## Problem Statement

The user wants to monitor the scope's physical parameters (temperature etc.) from the main (Observe) tab, and also set the dew-heater power level.

## Solution

A "Scope status" area on the Observe tab, live-updating over the existing link connection, showing what the firmware actually reports (research: `.scratch/telemetry-research/findings.md`): SoC temp + battery % + battery temp + charging state (`get_device_state {"params":{"keys":["pi_status"]}}` -> `pi_status`, plus the push `PiStatus` delta event), camera sensor temp (`get_control_value {"params":{"name":"temperature"}}` and/or the `Temperature` event), and balance/tilt angle (`balance_sensor.data.angle` / `BalanceSensor` event). Alongside the ticket-1 on/off switch, a dew-heater power slider (0-100%) sent as `pi_output_set2 {"params":{"heater":{"state":true,"value":<0-100>}}}`, read back via `pi_output_get2` `params:"heater"` -> `{state,value,...}`. The firmware exposes NO ambient temp, humidity, dew point, or fan speed — those belong to weather-logging (`.scratch/weather-logging/`).

## User Stories

1. As an observer, I want to see the scope's temperatures and battery on the main tab, so I can watch conditions during a session.
2. As an observer, I want to set the dew-heater power level (not just on/off), so I can tune it to conditions.

## Implementation Decisions

- Poll `pi_status` / `get_control_value` on the existing state-poll cadence and merge push events (`PiStatus`, `Temperature`, `BalanceSensor`) via `Device.on_event`.
- Heater power slider 0-100 (duty %), app default 90 per firmware observation.
- Extend `link/device.py` facade + `link/mock_scope.py`.
- UI: compact status area on Observe tab + slider next to the heater switch.

## Testing Decisions

- Mock round-trips for each telemetry source and the heater power set/read-back.
- UI renders values; disabled when disconnected.
- Full suite green; ty/ruff clean.
