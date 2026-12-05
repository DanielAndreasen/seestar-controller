# Planning mode: pushing a timed schedule (A 1.5h → B 15min → C 4h → park → power off) to the Seestar S50

Scope: what the port-4700 JSON-RPC protocol actually supports for (1) `set_view_plan` /
`ViewPlan` per-item duration, (2) powering the device off over :4700, (3) the park command,
(4) plan progress / remaining-time reporting — so the app can decide whether a
PlanQueue-with-durations can be pushed to the scope as a ViewPlan or must be orchestrated
by the app itself.

Primary sources used (no blogs):

- `zmerlynn/seestar-spec` — clean-room protocol spec from static analysis of firmware 9.31
  plus version-tagged firmware 9.75 behaviour, with wire captures OBSERVED 2026-10-12/17/21/27.
  https://github.com/zmerlynn/seestar-spec
- `astronomyk/seestarpy` — Python client for the same protocol, incl. a decompiled ZWO app
  (APK v3.0.2) command dump. https://github.com/astronomyk/seestarpy
- `smart-underworld/seestar_alp` — full controller using the live protocol, incl. its own
  client-side scheduler with park/shutdown actions.
  https://github.com/smart-underworld/seestar_alp
- ZWO publishes **no public port-4700 method reference**; its official pages only distribute
  app / firmware / ASCOM-driver downloads: https://www.zwoastro.com/software/seestar/ and
  https://www.zwoastro.com/software/ . Firmware 9.75 ships an on-device ASCOM Alpaca bridge
  that is a thin wrapper over the same 127.0.0.1:4700 JSON-RPC server —
  https://github.com/astronomyk/seestarpy/issues/4

## Summary table

| Question | Answer | Method / field (port 4700) | Source |
|---|---|---|---|
| Q1: per-item **duration** in ViewPlan? | **YES** — `list[].duration_min` (minutes) + `list[].start_min` (minutes after device-local midnight). Not a relative "observe 1.5h" — an absolute schedule the worker converts to deadlines | `set_view_plan` `params.list[]` | [seestar-spec set_view_plan](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/set_view_plan.md); [plan-scheduling time model R14–R16](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/plan-scheduling.md#the-time-model) |
| Q1: per-item **exposure / gain** in ViewPlan? | **NO** — the modern ViewPlan parser consumes no `exp_ms`/gain per item (fw 9.75 READ); tele targets read the *current global* manual exposure at stack admission; gain override not consumed at all. Only the **legacy** `set_plan` API carries per-sequence `exp`/`gain` | `set_view_plan` list has `lp_filter`, `camera_mode`, `mosaic`, but no exposure/gain | [plan-scheduling R-rows on exposure/gain](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/plan-scheduling.md) (fw 9.75 READ, lines ~103–113); [set_plan legacy seqs exp/gain](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/set_plan.md) |
| Q2: power off over :4700? | **YES** — `{"id":N,"method":"pi_shutdown"}` (no params). Reply `result:0,code:0` = accepted, **not completed**; connection then closes; second call → 268. `pi_reboot` is the reboot twin. **It does NOT park the arm first**: fw 9.75 cleanup stops an active ViewPlan, closes the camera, backs up logs, moves the focuser to zero — no mount home | `pi_shutdown` / `pi_reboot`; APK `ShutdownCmd` → `pi_shutdown`; seestarpy `raw.pi_shutdown(force=True)` | [seestar-spec pi_shutdown](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/pi_shutdown.md) + [catalog yaml](https://github.com/zmerlynn/seestar-spec/blob/main/catalog/control/methods/pi_shutdown.yaml); [power-and-storage R16–R17](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/power-and-storage.md#shutdown-reboot-and-sleep); [seestarpy raw.py pi_shutdown](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/raw.py) (~line 1148); [decompiled_api_commands.txt ShutdownCmd:2827, SHUT_DOWN:51](https://github.com/astronomyk/seestarpy/blob/main/decompiled_api_commands.txt); [seestarpy README](https://github.com/astronomyk/seestarpy/blob/main/README.md) |
| Q2b: is there an "auto power off" setting? | Yes — `set_setting {"auto_power_off": bool}` (default false): device halts after ~15 min idle; **but an open control connection and a running ViewPlan count as activity**, so an app holding the socket keeps the scope awake | `set_setting.auto_power_off` | [power-and-storage R18](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/power-and-storage.md#shutdown-reboot-and-sleep); [SetSettingParams.yaml](https://github.com/zmerlynn/seestar-spec/blob/main/catalog/control/schemas/SetSettingParams.yaml); [seestarpy seestar_alp_methods.md](https://github.com/astronomyk/seestarpy/blob/main/seestar_alp_methods.md) |
| Q3: park command? | **`scope_park`**, params optional `{"equ_mode": bool}` (or positional `[equ_mode]`). Reachable on **:4700** via the main-table relay to the guider (:4400 direct also possible). Reply = acceptance, arrival not awaited; `ScopeHome` event reports working/terminal. Errors: 315 no mount, 210 no homing, 536 only if `equ_mode` parses and a ViewPlan is running, 203 moving | `{"id":N,"method":"scope_park","params":{"equ_mode":true}}` | [seestar-spec scope_park](https://github.com/zmerlynn/seestar-spec/blob/main/docs/guider/methods/scope_park.md); [relay 4700→4400](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/session-handshake.md); [seestarpy raw.py scope_park](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/raw.py) (~line 2092, sends to DEFAULT_PORT 4700); [seestar_alp app.py:2065](https://github.com/smart-underworld/seestar_alp/blob/main/front/app.py) |
| Q4: plan progress / remaining time? | `ViewPlan` event (working at start, terminal once at end, **no periodic events**) carries `state`, `lapse_ms`, and `plan.list[]` with per-item `state`/`stage`/`lapse_ms`/`code` (204 skip, 513 expired, 253 cancel, 537 shutdown) + echoed `start_min`/`duration_min`. `Target` events fire per runnable target (`target_id`, `camera_mode`, `wide_state`, `output_file`, `stack_total_sec`). Poll `iscope_get_app_state` → `result.ViewPlan.state` / `.Target` / `.plan.list[]`. `get_view_state` is View-only, NOT plan state. `get_view_plan_stack_result` = last target's saved output + `stack_total_sec`. **No explicit "remaining time" field exists** — compute `duration_min*60000 − lapse_ms` | events `ViewPlan`, `Target`; methods `iscope_get_app_state`, `get_view_plan_stack_result` | [ViewPlan event](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/events/ViewPlan.md); [Target event](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/events/Target.md); [plan-scheduling R26b/R27/R30](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/plan-scheduling.md); [get_view_plan_stack_result](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/get_view_plan_stack_result.md); [iscope_get_app_state](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/iscope_get_app_state.md) |
| Park + power off at end of plan? | ViewPlan can **park** at completion (`viewplan_gohome`, but the final decision reads the *device setting*, set via `set_setting` — the request flag alone doesn't guarantee it). ViewPlan has **no power-off-at-end**. The **legacy** `set_plan` API has per-plan `mount_go_home` + `shutdown_pi` (park AND power off at end) — different store/schema from ViewPlan | `set_view_plan.params.viewplan_gohome`, `set_setting.viewplan_gohome`; legacy `set_plan.params[].mount_go_home/shutdown_pi` | [plan-scheduling R29](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/plan-scheduling.md); [set_setting](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/set_setting.md); [set_plan](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/set_plan.md) + [LegacyPlanInput.yaml](https://github.com/zmerlynn/seestar-spec/blob/main/catalog/control/schemas/LegacyPlanInput.yaml) |

## Details

### Q1 — `set_view_plan` exact JSON shape, and per-item duration

Two forms, chosen by presence of `params.plan_name` (READ):

1. **Full plan** — `plan_name` present ⇒ `list` required; device replaces its held plan and
   starts the worker. 2. **Restart** — `plan_name` absent (bare `{"id":7,"method":"set_view_plan"}`,
   OBSERVED from the iOS app 2026-10-12): re-runs the held plan; a supplied `list` is ignored.
   On fw 9.75 `clear_view_plan` deletes the held plan, so after clearing a full plan MUST be
   re-sent ([plan-scheduling R32a/R11](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/plan-scheduling.md)).

Full-plan request (shape OBSERVED on the wire; example from the spec card):

```json
{"id":8,"method":"set_view_plan","params":{
  "plan_name":"Example plan",
  "update_time_seestar":"2026.01.31",
  "plan_target_af":false,
  "viewplan_gohome":true,
  "list":[{
    "target_id":1790000000,
    "target_name":"Example target",
    "alias_name":"Example",
    "target_ra_dec":[12,30],
    "start_min":1200,
    "duration_min":90,
    "camera_mode":"tele",
    "lp_filter":false,
    "skip":false
  }]
}}
```

Per-item fields ([set_view_plan card](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/set_view_plan.md)):

- **required**: `start_min` (int, minutes after device-local midnight; ≥1440 accepted and runs
  past midnight), `duration_min` (int, **minutes** — "proved by the multiplication by 60 in the
  worker"), `target_id` (opaque int), `camera_mode` (`"tele"` | `"wide"` | `"dual"`;
  wide/dual require `second_camera.stack{capt_type, wide_size_index}` and `mount{tracking}`).
- optional: `skip` (bool), `alias_name`, `target_name`, `target_ra_dec` ([RA hours, Dec degrees],
  sentinel [-999,-999]), `lp_filter` (bool; true moves the filter wheel to slot 2 after goto),
  `star_type`, `mosaic{star_map_angle, scale, angle}` (mosaic enabled when |scale|>1.01 or
  |angle|>0.1; `scale` without numeric `angle` → error 102).
- **NO exposure and NO gain member exists** in the modern ViewPlan target parser. fw 9.75, 64-bit
  (READ): the parser "does not consume `camera`, `camera.exp_ms` or `second_camera.exp_ms` as
  exposure overrides. Tele and dual targets read the current global tele manual exposure during
  stack admission" and "consume no gain override" ([plan-scheduling](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/plan-scheduling.md),
  fw 9.75 paragraphs ~R-rows 103–113). Changing exposure mid-plan is not reliable: an integer
  manual-exposure request returns 259 whenever a matching Stack activity is working, and
  `set_setting.selected_cam` returns 536 while a ViewPlan runs. Per-item exposure/gain exists only
  in the **legacy** plan API: `set_plan` `params[].targets[].seqs[]` carries `exp` (seconds),
  `gain`, `bin`, `repeat` (frame count), `filter` ([set_plan card](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/set_plan.md);
  [LegacyPlanInput.yaml](https://github.com/zmerlynn/seestar-spec/blob/main/catalog/control/schemas/LegacyPlanInput.yaml)) —
  but that is the legacy autosave-plan store, distinct from ViewPlan (R1).

Reply: success `{"jsonrpc":"2.0","Timestamp":"...","method":"set_view_plan","result":0,"code":0,"id":8}`
means **worker launched, not completed** (R4). Errors: 268 View working, 536 plan already
running, 106 bad bool flag, 102 mosaic, 207 any other parse failure, 212 thread failure
(no rollback — partial plan may be held, R10: re-send the whole plan after any failure).

**Time model gotchas that matter for the ticket** ([plan-scheduling R14–R25](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/plan-scheduling.md#the-time-model)):

- `start_min` is **minutes after device-local midnight**; the device zone is the one set by
  `pi_set_time.time_zone`, sampled when the worker starts (R14a). The app should read device time
  with `pi_get_time` ([card](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/pi_get_time.md))
  and compute `start_min = (now + cumulative durations) in device-local minutes-since-midnight`.
- **Overlap hazard**: in list order, a target whose `start_min` is before the previous target's
  end gets `+1440` (pushed to the *next day*), once — "a plan authored with overlaps can thus be
  silently moved to the next day" (R15/R16). So the app MUST emit strictly increasing,
  non-overlapping `start_min` values (end of item i ≤ start of item i+1).
- Whole-plan shift: if now ≥ last end, the whole plan shifts +1440 ("do it tomorrow"); if
  now+86400 < last_end, −1440 (R15). A target whose end is within 60 s of now fails at once with
  513 (R22). Targets run strictly serially; an overrun makes the next start late or 513 (R25).
- The worker sleeps once (no polling) until a future target's start (R19); no pre-start arm
  opening — a client wanting the arm raised early should send `scope_move_to_horizon` first (R21).

### Q2 — power off over :4700: `pi_shutdown`

- Method on the **control table (:4700)**: `{"id":41,"method":"pi_shutdown"}` — params not read,
  omit them ([pi_shutdown yaml](https://github.com/zmerlynn/seestar-spec/blob/main/catalog/control/methods/pi_shutdown.yaml)).
  Handler calls the shutdown starter with flag 0 (0=shutdown, 1=reboot → `pi_reboot`).
  Success reply `{"result":0,"code":0,...}` is sent when the worker thread is **launched**, before
  the device goes down; a second call while it runs → 268; connection closes afterwards
  ([power-and-storage R16–R17](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/power-and-storage.md#shutdown-reboot-and-sleep)).
- APK evidence: `ShutdownCmd` sends `{"method":"pi_shutdown"}`, `CmdMethod SHUT_DOWN = "pi_shutdown"`
  ([decompiled_api_commands.txt lines 2827, 51](https://github.com/astronomyk/seestarpy/blob/main/decompiled_api_commands.txt)).
  seestarpy wraps it as `raw.pi_shutdown(force=True)` — "Shutdown the Seestar. It will NOT REBOOT
  after shutdown!" ([raw.py ~1148](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/raw.py);
  [README](https://github.com/astronomyk/seestarpy/blob/main/README.md)).
- **Safety / does it park first? NO.** fw 9.75, 64-bit (READ): before the final shutdown script,
  cleanup "stops an active ViewPlan (recorded as a stopped plan with a shutdown error), closes the
  camera, backs up logs and **moves the focuser to zero**" — no mount park/home anywhere in the
  shutdown path ([power-and-storage R16](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/power-and-storage.md)).
  Also: "Never send `format_emmc`, `pi_shutdown` or `pi_reboot` on a device that holds unsaved data"
  (same file, storage warnings). Charger caveat: with charger status `Charging` the no-arg script
  requests a *charging-mode reboot* rather than a halt (INFERRED, not observed). So the safe
  sequence is: `scope_park` → wait for `ScopeHome` terminal event → `pi_shutdown`.
- Related but different: guider-table `shutdown` (:4400 / relayed) only **stops the guider event
  server**, "does not power off the host" ([guider shutdown](https://github.com/zmerlynn/seestar-spec/blob/main/docs/guider/methods/shutdown.md)).
  `start_view_star_sleep` starts a Sleep *stage* (stops current view; `Sleep` event) — not a power
  off ([power-and-storage R19–R20](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/power-and-storage.md)).
  `set_setting {"auto_power_off": true}` makes the device halt after ~15 min idle, but an open
  control connection and a running ViewPlan both count as activity (R18) — an app holding the
  socket will keep the scope awake. `BattHiTempShutdown` event = charger-temperature shutdown
  ([event](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/events/BattHiTempShutdown.md)).
- Precedent in seestar_alp: its scheduler ends with `scope_park` as a schedule item and, when
  `issue_shutdown` is set, sends `{"method":"pi_shutdown"}` after the schedule completes
  ([seestar_device.py:3422–3604](https://github.com/smart-underworld/seestar_alp/blob/main/device/seestar_device.py);
  [app.py:2406–2409, 3155–3204](https://github.com/smart-underworld/seestar_alp/blob/main/front/app.py)).

### Q3 — park: `scope_park`

- `{"id":51,"method":"scope_park"}` or `{"id":52,"method":"scope_park","params":{"equ_mode":true}}`
  (params also accepted as positional `[equ_mode]`; bare scalar treated as absent)
  ([scope_park card](https://github.com/zmerlynn/seestar-spec/blob/main/docs/guider/methods/scope_park.md)).
- Lives on the **guider table (:4400)** but is reachable from **:4700** through the main-table
  relay of unknown methods to the guider ([session-handshake](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/session-handshake.md);
  relay errors → 103, [errors.md](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/errors.md)).
  seestarpy sends everything to DEFAULT_PORT 4700, including
  `{"method":"scope_park","params":{"equ_mode":...}}` ([raw.py ~2092](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/raw.py);
  [connection.py](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/connection.py);
  seestar_alp [app.py:2065](https://github.com/smart-underworld/seestar_alp/blob/main/front/app.py)).
- Semantics: sends the mount home command, records requested equ/alt-az mode, starts a movement
  watcher; **reply = acceptance, arrival not awaited**; `ScopeHome` event reports working and
  terminal states. Mount serial `:hC`, watcher polls `:GU` every 500 ms, sends `:Q` on exit.
  Errors: 210 homing not supported, 315 no mount, **536 only when `equ_mode` parses and a
  ViewPlan is running**, 203 watcher busy. seestarpy docstring: "This essentially turns the
  Seestar off" — practically, park is the arm-fold, `pi_shutdown` is the power cut.
- ViewPlan interplay: `scope_park` refuses with 536 only when `equ_mode` parses during a running
  plan; `scope_move_to_horizon` has no plan check ([plan-scheduling R21](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/plan-scheduling.md)).

### Q4 — plan progress / remaining time

- `ViewPlan` event: `{"Event":"ViewPlan","Timestamp":"...","state":"working|complete|fail|cancel|idle","lapse_ms":N,"plan":{"plan_name":...,"plan_target_af":...,"viewplan_gohome":...,"list":[{...,"state":...,"lapse_ms":...,"code":...,"start_min":...,"duration_min":..., "target_id",...}]}}`
  — sent at worker start and once at the end, **no periodic updates** (R27); per-item `code`:
  204 skipped, 513 end already passed, 253 cancelled, 537 shutdown
  ([ViewPlan event card](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/events/ViewPlan.md);
  [plan-scheduling R26–R30](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/plan-scheduling.md#events)).
- `Target` events: one per runnable target, working at entry + end state at exit, with
  `target_id`, `camera_mode`, `wide_state`/`wide_code`/`wide_error`, `output_file`,
  `stack_total_sec` ([Target event](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/events/Target.md)).
- Polling: `iscope_get_app_state` → `result.ViewPlan.state` (working covers waits between
  targets; complete/fail/cancel terminal), `result.ViewPlan.Target.{state,target_id}`, and
  `result.ViewPlan.plan.list[]` cached per-target results (R26b).
  `get_view_state` prints only the **View** subtree — MUST NOT be treated as plan state (R26b);
  `get_device_state` has no plan member. `get_view_plan_stack_result` returns the **last** target's
  saved output (`has_output`, `saved_fullname`, `stack_total_sec`, `error_code`)
  ([card](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/get_view_plan_stack_result.md)).
- **No "remaining time"/countdown field exists anywhere** in the ViewPlan/Target events or
  function-state catalog (grep for `remaining` across
  [catalog](https://github.com/zmerlynn/seestar-spec/tree/main/catalog) → only an unrelated
  `remaining_sec` in another function's stage). Remaining per item must be computed client-side:
  `duration_min*60000 − lapse_ms`, and estimated starts from `start_min` vs device-local now
  (`pi_get_time` + `pi_set_time.time_zone`). Note `lapse_ms` and event `Timestamp` are
  **monotonic**, not wall-clock.
- Stop/clear: `stop_func {"params":{"name":"ViewPlan"}}` clears the run flag (worker sends
  terminal `cancel`); `clear_view_plan` (no params) also stops the worker and on fw 9.75 deletes
  the stored `view_plan.json` (R31/R32a). A successful `set_view_plan` reply means started, never
  completed (R4); `complete` means the loop ended, not that targets succeeded — check
  `plan.list[].state`/`code` (R26).

## Implications for the ticket

1. **The schedule CAN be pushed to the scope as one ViewPlan** — per-item *duration* is natively
   supported via `list[].start_min` + `list[].duration_min` (minutes; start = minutes after
   device-local midnight). "A 1.5h → B 15min → C 4h" becomes `start_min[i] = deviceNowMin +
   cumulative durations`, `duration_min[i] = 90/15/240`. The app can show estimated start times
   computed exactly this way (device local time via `pi_get_time`; zone via `pi_set_time`).
2. **But per-item exposure/gain from PlanQueue CANNOT go into a ViewPlan** — the modern parser
   has no exposure/gain member; tele targets use the *global* manual exposure/gain at stack
   admission, and mid-plan exposure changes are rejected (259 while Stack works, 536 for
   `selected_cam`). So either (a) push the plan with one global exposure/gain set before
   `set_view_plan`, accepting that PlanQueue's per-entry exposure/gain are ignored, or
   (b) **orchestrate per item in the app** (goto + `start_stack` per target, sleep for the
   duration, next) — which is exactly what the reference controller seestar_alp does with its
   client-side `scheduler_thread_fn` walking a schedule list of actions
   ([seestar_device.py:3422+](https://github.com/smart-underworld/seestar_alp/blob/main/device/seestar_device.py)).
   seestar_alp does not use `set_view_plan` at all.
3. **Overlap trap**: `start_min` values must be strictly increasing and non-overlapping — an
   overlap silently shifts that item and all later ones +1440 min to *tomorrow* (R15/R16), and a
   plan whose last end is already past shifts wholesale to tomorrow. Compute starts from
   device-local now, never from wall-clock assumptions; send the full plan again after any parse
   error (no rollback, R10).
4. **Progress/estimated-start cross-check**: listen for `ViewPlan` (working/terminal) and
   `Target` events and poll `iscope_get_app_state` → `result.ViewPlan.plan.list[]` (per-item
   `state`, `lapse_ms`, echoed `start_min`/`duration_min`) — remaining per item =
   `duration_min*60000 − lapse_ms`; there is no remaining-time field on the wire. Don't use
   `get_view_state` for plan state (View subtree only).
5. **Final park + power off**: ViewPlan can park at completion via `viewplan_gohome`, but the
   final go-home decision reads the *device setting* — set it with
   `set_setting {"viewplan_gohome": true}`, not only the request flag (R29). ViewPlan has **no**
   power-off-at-end (that exists only in the legacy `set_plan` as `shutdown_pi` +
   `mount_go_home`). Therefore the reliable end-of-night sequence is app-driven:
   on `ViewPlan` terminal event (or after the app's own last item) send
   `{"method":"scope_park","params":{"equ_mode":<mode>}}` on :4700, wait for the `ScopeHome`
   terminal event (reply is acceptance-only; 536 if sent with `equ_mode` while a plan still
   runs), then send `{"method":"pi_shutdown"}` and expect the connection to close
   (`result:0,code:0` = accepted). `pi_shutdown` alone does **not** park the arm (cleanup stops
   the ViewPlan, closes the camera, backs up logs, focuser to zero — no mount home), so always
   park first. Never send `pi_shutdown` with unsaved data pending. Alternative: enable
   `auto_power_off` for idle shutdown, but note an open app connection and a running plan count
   as activity and will keep the device awake.
