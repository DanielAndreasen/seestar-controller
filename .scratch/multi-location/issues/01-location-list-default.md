# 01: Multiple named locations + changeable default in Settings

**What to build:** a locations list in the Settings dialog — add/edit/delete named locations (name, lat, lon, elevation, timezone; reuse the existing `validate_site_*` validators), one marked as default, changeable at any time. Migration: the current single `site_*` settings become the first location and the default on upgrade. All site consumers (`Site.from_settings()` in `visibility/`, planner, etc.) read the default location.

**Blocked by:** None (ui-shell, visibility-planner site settings done).

**Status:** ready-for-agent

- [ ] `ui/state.py`: `locations` list + `default_location` key in settings.json, migration from `site_*` keys, validators
- [ ] Settings dialog: locations section (list, add/edit/delete, default picker)
- [ ] `visibility/site.py` `Site.from_settings()` resolves default location (old keys still accepted during migration)
- [ ] Tests: migration, round-trip, default switching, planner consumes default; full suite green; ty/ruff clean
