# 01: Dew heater on/off switch + status on the Observe tab

**What to build:** a dew-heater switch and status indicator on the main (Observe) tab. Sending the switch issues `pi_output_set2 {"params":{"heater":{"state":<bool>}}}` (optionally mirroring `set_setting {"heater_enable":bool}`); status is polled/read from `pi_output_get2` (`params:"heater"` -> `result.{state,value,is_pwm,freq}`) and/or `get_setting.heater_enable`. Control disabled while the scope is disconnected. Heater power level is NOT part of this ticket (it lives in `.scratch/scope-telemetry/issues/01-*.md`).

**Blocked by:** None (ui-shell, seestar-link done).

**Status:** implemented (merged to master)

- [ ] `link/device.py`: `Device.set_dew_heater(on: bool)` + heater state on `DeviceState` (source: `.scratch/telemetry-research/findings.md` §2)
- [ ] `link/mock_scope.py`: mock handles `pi_output_set2`/`pi_output_get2`/`get_setting.heater_enable`
- [ ] Observe tab UI: switch + status label, scope-gated (disabled when disconnected), errors as toast
- [ ] Tests: mock round-trip on/off; gating when disconnected; error path
- [ ] Full suite green; `uv tool run ty==1.0 check` + `uv tool run ruff==0.17.6 check` clean
