# 01: LP (dual-band) filter toggle + status on the Observe tab

**What to build:** a control labeled "LP filter (dual-band)" on the Observe tab showing whether the internal filter wheel's LP slot is in use, plus a toggle. Toggle sends `set_setting {"stack_lenhance": true|false}` (or `set_wheel_position [2|1]`), allowed only while idle (R22f), waiting for `WheelMove complete` / `get_wheel_position != -1`; firmware errors 203/318/204/107 handled. Status from `View.lp_filter` (already parsed) + `get_wheel_position`. Pass `lp_filter` in `iscope_start_view` / `set_view_plan` when starting a target. UI shows only in-use status + toggle.

**Blocked by:** None (ui-shell, seestar-link done).

**Status:** implemented in fd5e62a (merged to master)

- [x] `link/device.py`: `Device.set_lp_filter(on: bool)`, wheel position / lp_filter state on `DeviceState`; gating while mode != idle
- [x] `link/mock_scope.py`: wheel slots, `set_wheel_position`, `set_setting.stack_lenhance`, `WheelMove`/`get_wheel_position`, `View.lp_filter` read-back
- [x] Observe tab UI: toggle + status, gated when busy/disconnected, error toasts
- [x] `lp_filter` param on view/plan start paths
- [x] Tests: mock round-trip, busy-gating, error codes, view/plan param; full suite green; ty/ruff clean
- [x] Research reference: `.scratch/internal-filter-research/findings.md`
