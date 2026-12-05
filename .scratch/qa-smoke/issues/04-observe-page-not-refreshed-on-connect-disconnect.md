# 04: Observe page does not refresh on Connect/Disconnect — ObserveController never listens to the connection

**Severity:** major. After toolbar Connect to the mock scope ("Connected … mode idle"), the Observe page kept pre-connect state: dew-heater/LP switches disabled, telemetry timer stopped, status rows "—", Start/Run-plan disabled, 0 observe snapshots in 12 s — until an unrelated event re-rendered. Same on Disconnect (controls stay enabled).

**Root cause:** `observing/observe_controller.py:564` registers only the queue listener; no `connection.add_listener(...)`.

**Evidence:** `.scratch/qa-smoke/report.md` §4.

**Status:** fixed in f2d0cc3 (branch wt/qa-04-connect-refresh; pending merge to master)
