# Internal motorized filter on Seestar S50 / S30 / S30 Pro — research findings

Date: 2026-12-04. Scope: what ZWO officially calls the built-in motorized filter, which
JSON-RPC methods on TCP :4700 control it, and when the filter may be moved.
Primary sources used: ZWO's own site/manuals, and the community protocol references
built from firmware/app static analysis (`zmerlynn/seestar-spec`) plus the seestarpy /
seestar_alp / ha-seestar / seestar-proxy codebases (cloned and grepped locally).

## Summary

- The S50/S30/S30 Pro have a **3-slot internal electric filter wheel**: slot 0 = dark,
  slot 1 = UV/IR-cut ("IRCUT", broadband), slot 2 = the dual-band light-pollution filter
  (OIII 30 nm / Hα 20 nm). ZWO's **product pages and manuals call slot 2 the "dual-band
  (anti-)light pollution filter" / "Duo-Band Filter" — not "LP filter"**; ZWO's **Seestar
  blog and the Seestar app UI string do call it "LP (Light Pollution) filter"**, and the
  firmware/app protocol field is `lp_filter` (wheel slot name default: `"LP"`).
- There is **no `iscope_set_lp_filter` method** (zero hits across indexed GitHub code).
  Community code SETS the filter three ways on :4700:
  1. `set_setting` with `{"stack_lenhance": true|false}` → wheel to slot 2 (LP) / slot 1
     (IRCUT) — this is what seestar_alp uses per target;
  2. `set_wheel_position` with params `[2]` / `[1]` (or bare int; 0 = dark) — exposed by
     seestar_alp as its wheel API;
  3. `lp_filter: bool` as a param of `iscope_start_view` (goto/live view) and per-target
     in `set_view_plan` `params.list[].lp_filter`.
  Read-back: `View.lp_filter` in `iscope_get_app_state` (what this repo parses on fw 9.75),
  `get_wheel_position` (-1 while moving), `get_wheel_state`, `WheelMove` events,
  `WheelSlotNum` slot names, and the FITS `FILTER` keyword.
- Gating: no ZWO doc explicitly says "idle only". The S50 manual says to tap the light
  filter icon **"before starting to enhance the image"** (i.e. in live view, before
  stacking). Firmware analysis shows the wheel handlers only reject a *concurrent* move
  (code 203 "equipment is moving", 318 no wheel, 204 out of range, 107 malformed) — but
  the firmware itself moves the wheel on every goto (→ slot 1) and at view/stack start
  (→ last saved slot, completing **before the first frame**), and the spec's client rule
  (R22f) is to set the slot with `set_wheel_position` **after any goto, view start, stack
  start or calibration has finished**. Practical gating: only move it while idle; wait for
  `WheelMove complete` / `get_wheel_position != -1`.

---

## Q1 — Official name of the internal motorized filter

**ZWO product pages / manuals (no "LP" there):**

- ZWO S50 product page, embedded FAQ: *"Seestar S50 is equipped with three built-in
  filters: UV/IR Cut filter, dark filter, and dual-band anti-light pollution filter
  (OIII 30nm/Hα 20nm). The switching of the dark filter is automatically controlled by
  Seestar. As for the UV/IR Cut filter and light pollution filter, users can switch
  between them in the app."* The same page describes the body as integrating an
  *"electric filter wheel"*.
  https://www.zwoastro.com/product/seestar-s50/
- ZWO S50 Pro product page specs: *"Built-in Filters: UV/IR-Cut Filter (Telephoto +
  Wide-Angle), Dual-Band Light Pollution Filter: OIII 30 nm / Hα 20 nm (Telephoto Only),
  Dark Frame Filter"*; marketing section "Triple Filter System — Astronomical light
  pollution filter…".
  https://www.zwoastro.com/product/seestar-s50-pro/
- Seestar S50 user manual (official PDF): key feature 8 — *"Dual narrow-band filter:
  …dual narrow-band light filter (bandwidth OIII 30nm/Ha 20nm) on the hardware, and users
  can manually switch to the light pollution filter in the App"*; app walkthrough —
  *"Light damage filter can be turned on before enhancement"* and *"Before starting to
  enhance the image, tap the light filter icon to turn on the light filter."*
  https://i.zwoastro.com/wp-content/uploads/2025/06/4a9ec16c2b004b518b414facc5eab5e5.pdf
- Seestar S30 manual: *"Dual-Band Anti-Light Pollution Filters … (OIII 30nm/Ha 20nm).
  Users can manually switch to anti-light pollution filters from the APP"*; spec table
  *"Builtin Filter: UV/IR-Cut Filter, Duo-Band Filter (OIII 30nm / Hα20nm), Dark Filter"*.
  https://i.cmoscool.com/qrcode.zwoastro.com/static/pdfs/seestar-s30/SeestarS30Manual_EN.pdf
- Seestar S30 Pro manual: *"12. Dual-Band Anti-Light Pollution Filter … Users can manually
  enable the anti-light pollution filter from the App"*; specs *"UV/IR-Cut Filter,
  Duo-Band Filter (OIII 30nm/Hα 20nm bandwidth), Dark Filter"*.
  https://i.zwoastro.com/wp-content/uploads/2026/01/779193e9ce7a1f0f1b7db9da8a752e49.pdf
- Seestar S50 Pro manual: *"10. Dual-Band Anti-Light Pollution Filter … dual-band filters
  (OIII 30nm/Ha 20nm). Users can manually enable the anti-light pollution filter from the
  App"*; *"Builtin Filter: UV/IR-Cut Filter, Duo-Band Filter (OIII 30nm/Hα20nm), Dark
  Filter"*; body integrates a *"filter switching mechanism"*.
  https://i.zwoastro.com/wp-content/uploads/2026/08/9cdcf7965665984d64c1d1c4c61eef11.pdf

**ZWO blog and app (do say "LP filter"):**

- ZWO's official Seestar blog: *"Seestar LP Filter: Dual-Band Imaging Guide for City
  Astrophotography — The built-in **LP (Light Pollution) filter** on your Seestar
  telescope … Hα (~656 nm, 20 nm bandwidth), OIII (~500 nm, 30 nm bandwidth) … The Seestar
  App automatically activates the right filter based on the deep-sky object (DSO) you
  select"*; app icons: red = *"LP Filter On"*, gray = *"LP Filter Off — the telescope
  works in IRCUT (broadband mode)"*.
  https://www.seestar.com/blogs/tutorial/seestar-light-pollution-filter-guide
- Seestar app UI strings (via seestar-spec, static analysis of Android app 3.3.2 / iOS app
  3.4.0): *"'**LP Filter**' is `lp_filter` and 'Auto LP Filter' is `stack.auto_lenhance`"*.
  https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/focus-and-filter.md
  (basis: https://github.com/zmerlynn/seestar-spec/blob/main/README.md)
- ZWO support on the official forum: *"when you don't use the double narrow band filter,
  it automatically switches to the UV/IRcut filter."*
  https://bbs.zwoastro.com/d/18975-select-filters

**Firmware internals (via seestar-spec, static analysis of fw 9.31/9.75):**

- Default wheel slot names: *"slot 0 = `dark`, slot 1 = `IRCUT`, slot 2 = `LP` (R22a)"*;
  `WheelSlotNum` event example `{"slots":["Dark","IR cut","LP"]}`; FITS `FILTER` keyword
  carries the slot name.
  https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/focus-and-filter.md
  https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/events/WheelSlotNum.md
- The `View` event/app-state carries `lp_filter` (boolean) — *"Target light-pollution
  filter flag"*.
  https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/events/View.md

**Conclusion Q1:** the user's belief is half right: ZWO's *product pages and manuals* never
say "LP filter" — they say "dual-band (anti-)light pollution filter" / "Duo-Band Filter"
(bandwidth OIII 30 nm / Hα 20 nm), on a 3-slot electric filter wheel (dark / UV-IR-cut /
duo-band). But ZWO's *own Seestar blog* and the *Seestar app label* ("LP Filter") do use
"LP filter", and the protocol field is `lp_filter`. So "LP filter" is a legitimate
ZWO term (app + blog), while "dual-band light-pollution filter" is the marketing/manual
term. The solar filter is separate (hand-mounted, magnetic).

---

## Q2 — JSON-RPC methods on :4700 that SET the filter

There is **no `iscope_set_lp_filter`** (grep.app index of GitHub: 0 hits). Community code
sets the filter via these methods (all on the :4700 control socket):

1. **`set_setting` with `{"stack_lenhance": true|false}`** — the one seestar_alp uses.
   Firmware behavior (seestar-spec, READ of fw 9.31/9.75): *"True moves the filter wheel
   to slot 2 (LP), false to slot 1 (IRCUT); the move is asynchronous, is not restored, and
   nothing else is stored"*; `get_setting` derives `stack_lenhance` from the wheel
   position. Errors: 203 wheel worker already running, 318 wheel unavailable.
   - https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/set_setting.md
   - seestar_alp sends exactly this per mosaic panel / schedule item:
     `{"method": "set_setting", "params": {"stack_lenhance": is_use_LP_filter}}`
     https://github.com/smart-underworld/seestar_alp/blob/main/device/seestar_device.py
     (lines 2453, 2533, 3004)
   - seestar_alp comment: *"lenhace should be by itself as it moves the wheel and thus
     need to wait a bit"* + `time.sleep(2)  # to wait for filter change`
     (same file, ~lines 1509, 1555).
2. **`set_wheel_position` with params `[n]`** (bare int also accepted; n ∈ 0..2; 0 = dark,
   1 = IRCUT, 2 = LP). Reply `result: 0` means the move *started*, not completed; the move
   is asynchronous and reported via `WheelMove` events. Errors: 107 malformed, 204 outside
   0..2, 318 no wheel selected, 203 already moving.
   - https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/set_wheel_position.md
   - seestar_alp UI commands map: `set_wheel_position_LP` → `params=[2]`,
     `set_wheel_position_IR_Cut` → `[1]`, `set_wheel_position_Dark` → `[0]`
     https://github.com/smart-underworld/seestar_alp/blob/main/front/app.py (lines 1965–1972)
   - seestar_alp MCP tool: *"set_wheel_position(position): Move the filter wheel to a slot:
     0 dark, 1 IR cut, 2 light-pollution filter"* and *"set_lp_filter(enabled): Engage or
     disengage the light-pollution / duo-band filter"*
     https://github.com/smart-underworld/seestar_alp/blob/main/mcp/seestar_mcp/tools/filter_wheel.py
   - On fw ≥ 2706 seestar_alp appends `"verify"` to list params (its
     `transform_message_for_verify`: `set_wheel_position` `[1]` → `[1, "verify"]`; fw
     rejects double-nested lists with 107/108):
     https://github.com/smart-underworld/seestar_alp/blob/main/tests/test_seestar_device.py
3. **`iscope_start_view` param `"lp_filter": bool`** (with `mode`, `target_ra_dec`,
   `target_name`) — sets the filter as part of goto/live-view start.
   - seestarpy: `iscope_start_view(..., lp_filter=False)` sends
     `{"method": "iscope_start_view", "params": {"mode": mode, "target_ra_dec": [ra, dec], "target_name": ..., "lp_filter": lp_filter}}`
     https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/raw.py (lines ~851–922)
   - seestar-spec: `params.lp_filter` boolean|integer, default false.
     https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/iscope_start_view.md
   - Note: seestar_alp's `goto_target` hardcodes `"lp_filter": False` in
     `iscope_start_view` and sets the wheel separately afterwards via `set_setting`
     (https://github.com/smart-underworld/seestar_alp/blob/main/device/seestar_device.py ~line 1676).
4. **`set_view_plan` per-target `params.list[].lp_filter`** — plan targets carry `lp_filter`;
   firmware: *"After the target's goto succeeds, true moves the filter wheel to slot 2 (LP)
   and false leaves it at slot 1 (IRCUT); not restored afterwards. A failed goto returns
   the wheel to its previous slot."*
   - https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/set_view_plan.md
   - seestarpy builds plan targets with `"lp_filter": lp_filter` and sends
     `{"method": "set_view_plan", "params": plan}`
     https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/plan.py (lines 59, 140, 351, 792, 1126, 1357)

**Not settable via `iscope_start_stack`** — its params are only `restart` and (wide-cam,
64-bit) `main_stack_exp_us`; no `lp_filter`.
https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/iscope_start_stack.md

**Read-back of state** (what this repo already parses plus extras):

- `iscope_get_app_state` → `View.lp_filter` (bool) — fw 9.75 live shape documented in
  `src/seestar_controller/link/device.py::_parse_app_state`; ha-seestar maps the same field
  to `telephoto_lp`/`wide_lp`
  https://github.com/jaxzin/ha-seestar/blob/main/seestar/bridge/seestar_bridge/scope.py (lines 616–617)
- `get_wheel_position` → current slot, **-1 while moving**; 318 when wheel closed.
  https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/get_wheel_position.md
- `get_wheel_state` → `{state: close|idle|moving, id, unidirection, …}`;
  `get_wheel_slot_name` → `["dark","IRCUT","LP"]`; `get_wheel_setting` → `{names, exp_sec}`.
  https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/focus-and-filter.md (R18–R21)
- Events: `WheelMove` `{Event:"WheelMove", state: start|complete|fail, position?}` and
  `WheelSlotNum` `{slots:[...]}`; ha-seestar reads `WheelMove.position` as `filter_position`.
  https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/events/WheelMove.md
  https://github.com/jaxzin/ha-seestar/blob/main/seestar/bridge/seestar_bridge/scope.py (line 713)
- A real capture of an S50/S30 session on fw 7.06 shows `lp_filter:false` inside the app
  state (seestar-proxy fixture `tests/data/session_s50_fw670/control.jsonl`).
  https://github.com/astrophotograph/seestar-proxy/blob/main/tests/data/session_s50_fw670/control.jsonl

---

## Q3 — When may the filter be moved (idle only vs during stacking)

- **Official ZWO doc:** the S50 manual instructs to switch it **before imaging starts**:
  *"Before starting to enhance the image, tap the light filter icon to turn on the light
  filter"* (i.e. from the live view, not mid-stack).
  https://i.zwoastro.com/wp-content/uploads/2025/06/4a9ec16c2b004b518b414facc5eab5e5.pdf
  The S30/S30 Pro/S50 Pro manuals say users can *"manually enable/switch … from the App"*
  (no explicit timing). ZWO's blog says the app *"automatically activates the right filter
  based on the DSO you select"* (i.e. at goto time).
  https://www.seestar.com/blogs/tutorial/seestar-light-pollution-filter-guide
  No ZWO document was found that explicitly states "idle only" or "forbidden during
  stacking".
- **Firmware behavior (seestar-spec, static analysis of fw 9.31 + 9.75, READ labels):**
  - The wheel handlers themselves have **no stack-state check**: `set_wheel_position` and
    `set_setting {stack_lenhance}` only fail with **203 "equipment is moving"** if the
    wheel worker is already running, **318** if no wheel, **204** out of range, **107**
    malformed (set_wheel_position.md / set_setting.md error tables).
  - But the firmware **moves the wheel by itself** at well-defined moments (R22d table):
    every goto with plate solve (incl. `iscope_start_view` with a target and each ViewPlan
    target) → slot 1, then slot 2 if the target's `lp_filter` is true (ViewPlan running or
    `stack.auto_lenhance` on); star-mode view start / `iscope_start_stack` View-worker
    relaunch → restores the last saved slot, and *"the move finishes before the view's
    first frame"* (R22g); `set_setting {stack_lenhance}` → 2/1; dark-frame creation → 0
    (restored). https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/focus-and-filter.md
  - Client rule **R22f**: *"A client that needs a particular slot for a capture SHOULD set
    it with `set_wheel_position` **after any goto, view start, stack start or calibration
    has finished**, and SHOULD read `get_wheel_position` (or `FILTER`) rather than assuming
    the slot it last requested."* (same doc)
  - Parking/closing the arm does not move the wheel; `iscope_start_stack` takes no wheel
    action over park state (R22e).
- **Community practice:** seestar_alp sets `stack_lenhance` **after the goto completes and
  before `iscope_start_stack`** (`mosaic_goto_inner_worker`: goto → `wait_end_op` →
  `sleep(3)` → `set_setting stack_lenhance` → autofocus → stack), and sleeps 2 s after
  `set_setting` *"to wait for filter change"*
  (https://github.com/smart-underworld/seestar_alp/blob/main/device/seestar_device.py).
  seestarpy instead passes `lp_filter` at `iscope_start_view` time and never mid-stack.

**Conclusion Q3:** officially the filter is switched from the app in the live view before
stacking ("before enhancement"); the firmware will only reject a move with 203 while the
wheel is already moving (and 318 with no wheel), but it auto-moves the wheel on every
goto and at stack start (finishing before the first frame), so a client-side move during a
goto/stack start is racy and gets overridden. The safe, spec-backed gating is: **move the
filter only when the scope is idle (no AutoGoto/Stack stage), and wait for the asynchronous
move to finish** (`WheelMove complete` or `get_wheel_position != -1`) before starting a
stack.

---

## Implications for the ticket

- **UI naming:** "LP filter" is defensible — it is the Seestar app's own English label
  ("LP Filter", mapped to `lp_filter`) and ZWO's blog title; but ZWO's manuals/product
  pages call the same optic the "dual-band (anti-)light pollution filter, OIII 30 nm /
  Hα 20 nm". Suggest UI label **"LP filter (dual-band)"** with a tooltip "built-in
  dual-band light-pollution filter — OIII 30 nm / Hα 20 nm, wheel slot 2 ('LP'); off =
  UV/IR-cut broadband, slot 1 ('IRCUT')". Add a GLOSSARY entry: *Filter (LP)* = the
  internal motorized 3-slot wheel filter, distinct from the hand-mounted solar filter.
- **Command to send** (port 4700, after the existing `verify_client` handshake):
  - Toggle while idle: `{"id": N, "method": "set_setting", "params": {"stack_lenhance": true|false}}`
    (true → LP/slot 2, false → IRCUT/slot 1; what seestar_alp uses), **or** the more
    explicit `{"id": N, "method": "set_wheel_position", "params": [2|1]}` (0 = dark; do not
    offer dark in the UI). Both are asynchronous — the reply only means "move started".
  - When starting a target: pass `"lp_filter": bool` in `iscope_start_view` params, or
    per-target `lp_filter` in `set_view_plan` `list[]` — do **not** look for
    `iscope_set_lp_filter`; it does not exist.
  - `iscope_start_stack` has no filter param — never try to set it there.
- **Read state:** keep parsing `View.lp_filter` from `iscope_get_app_state` (fw 9.75 shape
  already handled in `device.py`); optionally also poll `get_wheel_position` (-1 = moving)
  and consume `WheelMove` events (`start`/`complete`/`fail`, `position`) to know when the
  physical move finished. `get_setting` reports `stack_lenhance` derived from the wheel
  position.
- **Gating:** enable the toggle only when mode is idle (View stage not `AutoGoto`/
  `ScopeGoto`/`Stack`); the firmware auto-moves the wheel to slot 1 on goto and to the
  saved slot before a stack's first frame, so a mid-stack/mid-goto move would be
  overridden. After sending, wait for `WheelMove complete` / `get_wheel_position != -1`
  before starting a stack, and handle errors **203** (wheel already moving — retry later),
  **318** (no wheel / wheel closed — S30 non-Pro? show unavailable), **204** (bad slot),
  **107** (malformed params). On fw ≥ 2706 some clients append `"verify"` to list params
  (seestar_alp behavior); our link does not do verify-injection today — if we adopt
  `set_wheel_position`, test whether fw 9.75 expects `params: [2, "verify"]`.
- **Mock scope:** extend `mock_scope.py` to accept `set_setting {stack_lenhance}` /
  `set_wheel_position [n]`, flip `View.lp_filter`, emit a `WheelMove` event, and report
  the position via `get_wheel_position` (-1 briefly while "moving").
