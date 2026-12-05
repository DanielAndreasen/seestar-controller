# Spec: multi-location

Status: implemented in dc83454 (merged to master)

## Problem Statement

Settings currently hold a single observing site (lat/lon/elevation/timezone) used by the visibility planner and friends. The user travels with the telescope and wants multiple saved locations with a changeable default.

## Solution

A managed list of named locations in the Settings dialog: add/edit/delete (name, latitude, longitude, elevation, timezone — same validators as the current `site_*` settings), one marked default, changeable at any time (e.g. when travelling). The existing single site is migrated in as the first location on upgrade. All site consumers (visibility planner etc., via `Site.from_settings()`) read the default location.

## User Stories

1. As a travelling observer, I want to save several observing locations, so I don't re-enter coordinates each trip.
2. As a travelling observer, I want to pick which location is the default, and change it when I move.
3. As an observer, I want my existing site settings to carry over automatically, so nothing is lost on upgrade.

## Implementation Decisions

- Settings storage: new `locations` list + `default_location` key in `ui/state.py` settings.json; migration maps the current `site_latitude`/`site_longitude`/`site_elevation_m`/`site_timezone` into the first list entry.
- `Site.from_settings()` (visibility package) resolves the default location; keep the old `site_*` keys working during migration.
- Settings dialog UI (the dialog exists — see settings_dialog.py) gets a locations section with a default picker.

## Testing Decisions

- Migration test: old settings.json -> locations list with old site as default.
- Round-trip add/edit/delete/default-change; validators reused.
- Visibility planner consumes default location. Full suite green; ty/ruff clean.
