# 01: Meteorological measurements on the Observe tab, logged per session

**What to build:** weather readout on the Observe tab + logging. Source: Open-Meteo current-weather API (free, no key, 10k calls/day; 5-min polling = 288/day) using the default location's coordinates (`.scratch/multi-location/`). While a session is open, poll every 5 min and log wind, temperature, humidity (+ other offered fields) into a new `weather_log` table (session_id, utc, fields) via `store/`; manual "log now" + manual-entry fallback when offline. Live values shown on the Observe tab.

**Blocked by:** None (project-store sessions done; default location from `.scratch/multi-location/` — if that lands later, fall back to current `site_*` settings).

**Status:** implemented in 401f340 (merged to master)

- [x] Pure weather module: Open-Meteo fetch (stdlib, injectable fetcher — no network in tests) + response parsing
- [x] `store/schema.py` + `store/`: `weather_log` table, log/list functions
- [x] 5-min poll while a session is open; manual log-now + manual entry fallback
- [x] Observe tab UI: latest weather readout
- [x] Tests: mocked fetch, parsing, cadence trigger, DB round-trip, offline path; full suite green; ty/ruff clean
