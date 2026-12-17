# 02: Status page content

**What to build:** the Status page becomes the passive scope/environment view: connection panel (connect/disconnect + status), live preview stream, scope telemetry (temperature, battery level/charging), latest weather-log values, scope toggles (dew heater, LP filter wheel), and a read-only preview of the plan/queue. The connection panel leaves the toolbar (the strip from 01 stays). Preview lives on Status only, also during a running night.

**Blocked by:** 01 nav skeleton + toolbar strip

**Status:** fixed (merged to master)

- [ ] Status shows connect/disconnect + live preview + scope stats + weather + toggles + queue preview
- [ ] Toolbar no longer holds the connection panel
- [ ] Widget tests for the Status page; full suite green
