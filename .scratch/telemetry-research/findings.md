# Seestar S50 (fw ~9.75) port-4700 telemetry & dew-heater research

Scope: what physical/telemetry values a ZWO Seestar S50 exposes over the port-4700 JSON-RPC
command socket, via which method/event, and the exact dew-heater command shape.

Primary sources used (no blogs):

- `zmerlynn/seestar-spec` — clean-room protocol spec from static analysis of firmware 9.31
  plus version-tagged firmware 9.75 behaviour, with wire captures OBSERVED 2026-10-12/17.
  https://github.com/zmerlynn/seestar-spec
- `astronomyk/seestarpy` — Python client for the same protocol, incl. a decompiled ZWO app
  (APK v3.0.2) command dump. https://github.com/astronomyk/seestarpy
- `smart-underworld/seestar_alp` — full controller using the live protocol.
  https://github.com/smart-underworld/seestar_alp
- ZWO itself publishes **no public port-4700 method reference**; its official Seestar page
  only distributes app/firmware/Alpaca-server downloads: https://www.zwoastro.com/software/seestar/
  (fw 9.75 ships an on-device ASCOM Alpaca bridge that is a thin wrapper over the same
  127.0.0.1:4700 JSON-RPC server — https://github.com/astronomyk/seestarpy/issues/4).

## Summary table

| Parameter | Method / event (port 4700) | Key(s) in reply | Source |
|---|---|---|---|
| SoC / internal CPU temp (°C) | `get_device_state` `{"params":{"keys":["pi_status"]}}` | `result.pi_status.temp` (also `is_overtemp`) | [seestarpy raw.py](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/raw.py) (docstring capture); [seestar-spec power-and-storage](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/power-and-storage.md) R1–R3 |
| SoC temp / battery, as push deltas | event `PiStatus` | `{"Event":"PiStatus","temp":…,"battery_capacity":…,"battery_temp":…,"charger_status":…,"charge_online":…,"is_typec_connected":…,"is_overtemp":…,"battery_overtemp":…,"battery_temp_type":…}` (only changed members) | [seestar-spec PiStatus event](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/events/PiStatus.md); [seestar_alp seestar_device.py](https://github.com/smart-underworld/seestar_alp/blob/main/device/seestar_device.py) (`case "PiStatus"`) |
| Camera (imager) sensor temp | event `Temperature` (forwarded from guider :4400 to :4700) | `{"Event":"Temperature","value":<float °C>}` | [seestar-spec Temperature event](https://github.com/zmerlynn/seestar-spec/blob/main/docs/guider/events/Temperature.md); APK constant [seestarpy decompiled_api_commands.txt:391](https://github.com/astronomyk/seestarpy/blob/main/decompiled_api_commands.txt) |
| Camera sensor temp, polled | `get_control_value` `{"params":{"name":"temperature"}}` (or positional `["temperature"]`) | `result:{name,type:"number",value}` (camera-library unit: tenths of °C) | [seestar-spec get_control_value](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/get_control_value.md); APK `GetCameraTempCmd` [decompiled_api_commands.txt:2247-2256](https://github.com/astronomyk/seestarpy/blob/main/decompiled_api_commands.txt); [seestar_alp CLI info.py](https://github.com/smart-underworld/seestar_alp/blob/main/cli/ssalp_api_client/commands/info.py) |
| IMU / balance-sensor temp | `get_sensor_temperature` | `result:{"temperature":<float>}` (error 108 if no IMU) | [seestar-spec get_sensor_temperature](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/get_sensor_temperature.md) |
| Battery % / charging / Type-C | `get_device_state` `keys:["pi_status"]` (and `pi_get_info` snapshot) | `pi_status.battery_capacity` (%), `charge_online`, `charger_status` (`Charging/Discharging/Full/Cool/Warm/Cold/Hot/Unknown`), `is_typec_connected`; `get_power_supply` always fails 210 "not supported" | [seestar-spec power-and-storage](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/power-and-storage.md) R1–R9; [seestarpy raw.py](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/raw.py) capture |
| Battery temp (°C, int) | same `pi_status` block / `PiStatus` event | `battery_temp`, `battery_overtemp`, `battery_temp_type` (`normal/high/low`) | same as above; fw 9.75 charger enum note R3b |
| Ambient temp / humidity / dew point | **none exist** — no `humidity`/`ambient`/`dew point` keys anywhere in fw 9.31/9.75 spec, APK dump, or seestar_alp | — | grep over [seestar-spec docs+spec+catalog](https://github.com/zmerlynn/seestar-spec) and [seestarpy decompiled_api_commands.txt](https://github.com/astronomyk/seestarpy/blob/main/decompiled_api_commands.txt): zero hits |
| Dew heater on/off + power | `pi_output_set2` `{"params":{"heater":{"state":<bool>,"value":<int 0-100>}}}` (optional `freq`, `is_pwm` forced true) | bare `result` int, `code:0` | [seestar-spec pi_output_set2](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/pi_output_set2.md); [power-and-storage R12](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/power-and-storage.md) (OBSERVED on fw 9.75); [seestar_alp seestar_device.py `action_set_dew_heater`](https://github.com/smart-underworld/seestar_alp/blob/main/device/seestar_device.py); [seestarpy raw.py `pi_output_set2`](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/raw.py); APK `SetHeaterCmd` [decompiled_api_commands.txt:1480-1491](https://github.com/astronomyk/seestarpy/blob/main/decompiled_api_commands.txt) (app sends `value:90`) |
| Dew heater persistent setting | `set_setting` `{"params":{"heater_enable":<bool>}}`; also `expt_set_heater_enable` accepted | `code:0` | [seestarpy ui.py `dew_heater()`](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/ui.py) (writes both); [seestar-spec set_setting](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/set_setting.md); [seestar-spec nested-schemas](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/events/nested-schemas.md) (`heater_enable` emitted only if heater GPIO read succeeds) |
| Heater state/level read-back | `pi_output_get2` with `params:"heater"` → `result:{type,state,value,is_pwm,freq}`; no params → all ports. `get_setting` → `heater_enable` (on/off **only**, never the power level) | `result.state` (bool), `result.value` (duty %) | [seestar-spec pi_output_get2](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/pi_output_get2.md); [seestarpy ui.py docstring](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/ui.py) ("Only the on/off state can be read back … never the power level"); [seestarpy raw.py get_setting capture](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/raw.py) (`heater_enable`, `expt_heater_enable`) |
| Wide-camera heater (S50 Pro) | `pi_output_set2`/`pi_output_get2` member `wide_heater`; on process type 2 `heater` is redirected to `wide_heater` | same shape | [seestar-spec pi_output_set2 / pi_output_get2](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/pi_output_set2.md); [power-and-storage R12](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/power-and-storage.md) |
| Balance/IMU angle | `get_device_state` `keys:["balance_sensor","compass_sensor"]`; event `BalanceSensor` | `balance_sensor.data.{x,y,z,direction,angle}` | [seestarpy raw.py capture](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/raw.py); [seestar-spec BalanceSensor event](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/events/BalanceSensor.md) |
| Storage free/total | `get_device_state` `keys:["storage"]` | `storage` free/total MB | [seestarpy dashboard monitor.py](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/dashboard/monitor.py); [seestar-spec get_device_state](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/get_device_state.md) |
| Mount state | `get_device_state` `keys:["mount"]` | `mount.{move_type,close,tracking,equ_mode}` | [seestarpy raw.py capture](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/raw.py); [seestar-spec get_device_state](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/get_device_state.md) |
| Focuser position | `get_focuser_position`; app-state `FocuserMove.position` | int ~1200–2600 | [seestarpy seestar_alp_methods.md](https://github.com/astronomyk/seestarpy/blob/main/seestar_alp_methods.md); [seestarpy status.py](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/status.py) |
| Fan speed | **none on S50** — `FanHalfSpeed`/`FanOn`/`FanAdjust` camera controls exist only on cooled cameras; no `fan` key in the APK dump | — | [seestar-spec viewing-and-exposure R17](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/viewing-and-exposure.md); [seestarpy decompiled_api_commands.txt](https://github.com/astronomyk/seestarpy/blob/main/decompiled_api_commands.txt) |
| `iscope_get_app_state` contents | bare request | function tree only: `View`, `Stack`, `ViewPlan`, `DarkLibrary`, `selected_cam`, … — **no temperature, no heater** | [seestar-spec iscope_get_app_state](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/iscope_get_app_state.md); [seestarpy raw.py `get_view_state`](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/raw.py) |

## Details

### 1. Temperature

- **SoC (main CPU) temperature** is in the `pi_status` section of `get_device_state`
  (`{"method":"get_device_state","params":{"keys":["pi_status"]}}`):
  `result.pi_status = {is_overtemp, temp (°C, thermal-zone milli-degrees / 1000), charger_status,
  battery_capacity (%), charge_online, is_typec_connected, battery_overtemp, battery_temp (int °C),
  battery_temp_type}`. Captured example: `'temp': 49.599998, 'battery_capacity': 48,
  'charger_status': 'Discharging', 'battery_temp': 23` in
  [seestarpy raw.py](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/raw.py);
  units/fields per [seestar-spec power-and-storage.md R1–R3](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/power-and-storage.md)
  (fw 9.75 charger-enum note R3b). The same fields stream as sparse-delta `PiStatus` events on
  port 4700 — `temp` emitted when it moves >1.0 °C or `is_overtemp` flips
  ([seestar-spec PiStatus.md](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/events/PiStatus.md);
  consumed by [seestar_alp seestar_device.py](https://github.com/smart-underworld/seestar_alp/blob/main/device/seestar_device.py)
  `case "PiStatus":` and `event_callbacks.py` `SensorTempWatch`/`BatteryWatch`).
- **Camera sensor temperature**: two routes. (a) Poll `get_control_value` with
  `{"name":"temperature"}` → `result:{name,type:"number",value:31.5}` — this is what the official
  app's `GetCameraTempCmd` sends ([seestarpy decompiled_api_commands.txt:2247-2256](https://github.com/astronomyk/seestarpy/blob/main/decompiled_api_commands.txt);
  [seestar-spec get_control_value.md](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/get_control_value.md);
  camera-library unit is tenths of °C per [viewing-and-exposure R17b](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/viewing-and-exposure.md)).
  (b) Push event `{"Event":"Temperature","Timestamp":"…","value":<float>}` — emitted by the guider
  process on :4400 and re-broadcast byte-identical to all :4700 clients by the main imager
  ([seestar-spec docs/guider/events/Temperature.md](https://github.com/zmerlynn/seestar-spec/blob/main/docs/guider/events/Temperature.md);
  APK defines `EVENT_TEMPERATURE = "Temperature"` at [decompiled_api_commands.txt:391](https://github.com/astronomyk/seestarpy/blob/main/decompiled_api_commands.txt)).
- **IMU/balance-sensor temperature**: `get_sensor_temperature` (no params) →
  `result:{"temperature":31.5}`; error 108 "expected float param" when no IMU is available. This is
  *not* the camera temperature ([seestar-spec get_sensor_temperature.md](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/get_sensor_temperature.md)).
- **Ambient / dew point / humidity / focuser temp: not reported.** Zero occurrences of
  `humidity`, `ambient`, `dew point` across the fw 9.31/9.75 spec, the catalog of 404 methods, and
  the decompiled APK command list. The only "temps" are SoC `temp`, `battery_temp`, camera
  `Temperature`, and IMU `get_sensor_temperature`.
- **`iscope_get_app_state` does not carry temperature or heater state.** Its result is the
  function tree (`View`, `Stack`, `ViewPlan`, `DarkLibrary`, `CreateHPC`, `selected_cam`, …) with
  per-node `state`/`stage`/`lapse_ms` etc. ([seestar-spec iscope_get_app_state.md](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/iscope_get_app_state.md);
  example tree in [seestarpy raw.py `get_view_state`](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/raw.py)).

### 2. Dew heater

- **Command (fw 9.75, observed):** `{"id":N,"method":"pi_output_set2","params":{"heater":{"state":<bool>,"value":<int>}}}`.
  The official app sent exactly `pi_output_set2 {"heater":{"state":false,"value":<int>}}` then
  `{"state":true}` 2.6 s later on fw 9.75, both `code:0`, no event produced
  ([seestar-spec power-and-storage.md R12](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/power-and-storage.md)).
  `value` is duty percent (0–100; no parser range check, but out-of-range computed duty with
  `state:true` fails 204); `is_pwm` is forced true for `heater`; optional `freq` (PWM Hz, INFERRED)
  ([seestar-spec pi_output_set2.md](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/pi_output_set2.md)).
  The decompiled app hardcodes `value: 90` (`SetHeaterCmd`, [decompiled_api_commands.txt:1480-1491](https://github.com/astronomyk/seestarpy/blob/main/decompiled_api_commands.txt)).
  seestar_alp sends the same shape from config `dew_heater_power` (0–100, 0 = off) both at startup
  and via `action_set_dew_heater`, deriving `state = value > 0`
  ([seestar_alp seestar_device.py](https://github.com/smart-underworld/seestar_alp/blob/main/device/seestar_device.py),
  `config.toml.example`: "dew_heater_power = 0  # 0 - 100; 0 is off, 100 is max";
  [seestarpy raw.py `pi_output_set2`](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/raw.py);
  [seestarpy seestar_alp_methods.md `pi_output_set2`](https://github.com/astronomyk/seestarpy/blob/main/seestar_alp_methods.md);
  [seestar_alp bruno action-heater.bru](https://github.com/smart-underworld/seestar_alp/blob/main/bruno/Seestar%20Alpaca%20API/Actions/action-heater.bru)).
  The app labels this output "Anti-Dew" ([seestar-spec power-and-storage.md:11](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/power-and-storage.md)).
- **Companion persistent setting:** `set_setting` with `{"heater_enable":<bool>}` (what the phone
  app's toggle shows) and `expt_set_heater_enable` also accepted
  ([seestarpy ui.py](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/ui.py) — `dew_heater()`
  writes **both** `set_setting(heater_enable=…)` and `pi_output_set2` because which one the firmware
  treats as canonical is undocumented; [seestar-spec set_setting.md](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/set_setting.md);
  [decompiled_api_commands.txt:100,1162](https://github.com/astronomyk/seestarpy/blob/main/decompiled_api_commands.txt)).
- **Read-back:** `pi_output_get2` with `params:"heater"` (string selector) →
  `result:{"type":"other","state":true,"value":50.0,"is_pwm":true,"freq":1000}`; no params returns all
  ports as an array ([seestar-spec pi_output_get2.md](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/pi_output_get2.md)).
  `get_setting` returns `heater_enable` (bool, only if the heater GPIO read succeeds) but **never the
  power level** ([seestar-spec nested-schemas.md:170](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/events/nested-schemas.md);
  [seestarpy ui.py docstring](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/ui.py)).
  So: on/off from `get_setting.heater_enable`, level from `pi_output_get2 "heater" → result.value`.
- **Not the cooled-camera route:** camera control `AntiDewHeater` (id 8, `set_control_value`/`get_control_value`)
  exists only on cooled cameras; the S50 is uncooled, so use `pi_output_set2`, not `set_control_value`
  ([seestar-spec viewing-and-exposure.md R17](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/viewing-and-exposure.md)).
  S50 Pro wide camera has a separate `wide_heater` output; on process type 2 the `heater` name is
  redirected to `wide_heater` ([seestar-spec pi_output_set2.md](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/methods/pi_output_set2.md)).

### 3. Other physical parameters

- **Battery/power:** `pi_status` (above): `battery_capacity` %, `charge_online`, `charger_status`,
  `is_typec_connected`, `battery_temp`, `battery_overtemp`, `battery_temp_type`, `is_overtemp`.
  `get_power_supply` always returns error 210 "not supported"
  ([seestar-spec power-and-storage.md R9](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/power-and-storage.md)).
  High battery temp triggers a `BattHiTempShutdown` event then shutdown
  ([seestar-spec BattHiTempShutdown.md](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/events/BattHiTempShutdown.md)).
- **Balance/IMU:** `get_device_state keys:["balance_sensor","compass_sensor"]` →
  `balance_sensor.data.{x,y,z,direction,angle}`; `BalanceSensor` event carries the same `data` block
  ([seestarpy raw.py](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/raw.py);
  [seestar-spec BalanceSensor.md](https://github.com/zmerlynn/seestar-spec/blob/main/docs/control/events/BalanceSensor.md)).
- **Storage:** `get_device_state keys:["storage"]` → free/total (MB) — used by
  [seestarpy dashboard monitor.py](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/dashboard/monitor.py).
- **Mount / focuser:** `mount.{tracking,close,equ_mode,move_type}`; `get_focuser_position` int
  (~1200–2600); app-state `FocuserMove.position`
  ([seestarpy raw.py / seestar_alp_methods.md / status.py](https://github.com/astronomyk/seestarpy/blob/main/src/seestarpy/raw.py)).
- **Fan: none on S50.** `FanHalfSpeed` (id 22), `FanOn`, `FanAdjust` are cooled-camera-only controls;
  no `fan` method/key exists in the APK command dump
  ([seestar-spec viewing-and-exposure.md R17](https://github.com/zmerlynn/seestar-spec/blob/main/spec/control/viewing-and-exposure.md)).
- **fw 9.75 context:** seestar-spec tags fw 9.75 (64-bit imager) behaviour throughout (e.g. charger
  enum R3b, `get_device_state` ap-password error codes 571–573, `expert_mode` still emitted); ZWO
  ships an on-device ASCOM Alpaca bridge with fw 9.75 / app 3.4.1 that wraps the same 127.0.0.1:4700
  JSON-RPC server (64 port-4700 methods) — https://github.com/astronomyk/seestarpy/issues/4 ;
  seestar_alp v3.3.0 release notes "support for the newest firmware (including 9.75 / app 3.4.0)"
  (https://github.com/smart-underworld/seestar_alp/releases). ZWO publishes no official port-4700
  reference; official downloads only: https://www.zwoastro.com/software/seestar/ .

## Implications for tickets

Context: this repo's link layer is `src/seestar_controller/link/` (`protocol.py` request/reply/event
framing on port 4700, `device.py` `Device` with `_parse_app_state`, `on_event` handlers), and the
Observe-tab work lives under `.scratch/observing/`.

- **Observe-tab monitor can show, all over the existing port-4700 connection:**
  - SoC temp °C + overtemp flag: poll `get_device_state {"params":{"keys":["pi_status"]}}`
    (`result.pi_status.temp`) or subscribe to the `PiStatus` event and merge deltas (the repo's
    `on_event("PiStatus", …)` path already classifies events; seestar_alp shows the pattern).
  - Battery % / charging / Type-C / charger_status / battery_temp: same `pi_status` block or event.
  - Camera sensor temp: poll `get_control_value {"params":{"name":"temperature"}}` and/or subscribe
    to the `Temperature` event (`event.value`); note the polled control is in tenths of °C per the
    camera library, the event value is a plain float °C — pick one source and label it.
  - IMU temp via `get_sensor_temperature` (error 108 when no IMU — handle it).
  - Balance angle via `balance_sensor.data.angle` / `BalanceSensor` event.
  - Storage free/total, mount tracking/parked, focuser position — already partially surfaced via
    `_parse_app_state`/`DeviceState`.
  - **Do not expect** ambient temp, humidity, dew point, focuser temp, or fan speed — the protocol
    has none of them (grep-verified against the fw 9.31/9.75 spec and APK dump). `iscope_get_app_state`
    will not give temperature or heater state either.
- **Heater on/off + power command shape (fw 9.75-verified):**
  ```json
  {"id": N, "method": "pi_output_set2",
   "params": {"heater": {"state": true, "value": 60}}}
  ```
  `value` = duty 0–100 (app default 90; ALP `dew_heater_power` 0–100, 0 = off, and ALP derives
  `state = value > 0`). Off = `{"heater":{"state":false,"value":0}}`. Optional `freq` (PWM Hz).
  Mirror `set_setting {"params":{"heater_enable":bool}}` if UI parity with the phone app is wanted
  (seestarpy writes both because firmware canonicity is undocumented).
- **Heater read-back for the UI:** on/off from `get_setting` → `result.heater_enable` (present only
  when the GPIO read succeeds); actual duty level only from
  `{"method":"pi_output_get2","params":"heater"}` → `result.{state,value,is_pwm,freq}`.
  There is no heater field in `iscope_get_app_state` and no heater event.
- **Model caveat:** S50 Pro redirects `heater` → `wide_heater` on the wide-camera process; the plain
  S50 uses `heater` as above. Cooled-camera `AntiDewHeater` control does not apply to the S50.
