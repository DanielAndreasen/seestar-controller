# Spec: weather-logging

Status: implemented in 401f340 (merged to master)

## Problem Statement

The scope reports no ambient weather (no wind/humidity/ambient-temp on the firmware — verified in `.scratch/telemetry-research/findings.md`). The user wants meteorological measurements (wind, temperature, humidity, ...) shown on the main tab and logged with the observing session.

## Solution

Weather from Open-Meteo (free non-commercial tier: 10,000 calls/day, no API key — 5-min polling = 288 calls/day, well within quota), queried with the default location's coordinates (`.scratch/multi-location/`). While a session is open, the app polls every 5 minutes and logs wind, temperature, humidity and the other offered fields into the session's DB record (new table), with a manual "log now" button and a manual-entry fallback when offline. Live readout on the Observe tab.

## User Stories

1. As an observer, I want current wind/temperature/humidity on the main tab during a session.
2. As an observer, I want weather logged into the session every 5 minutes automatically, so conditions are recorded alongside the data.
3. As an observer, I want a manual entry fallback when there is no internet.

## Implementation Decisions

- HTTP fetch isolated in a pure-Python module (stdlib urllib, injectable fetcher for tests; no network in tests).
- New `weather_log` table in `store/schema.py` (session_id, utc, temp, humidity, wind speed/dir, ...), writer in `store/`.
- Polling driven by session-open state; 5-min cadence; logged rows queryable per session.
- Observe-tab readout shows latest reading; manual entry dialog when offline.

## Testing Decisions

- Mocked fetcher: parsing, logging cadence trigger, DB rows, offline fallback path. No real network in tests.
- Full suite green; ty/ruff clean.
