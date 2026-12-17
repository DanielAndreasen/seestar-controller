"""Pure-Python ui layer: app state, navigation, settings — no gi, tmp_path only.

Every test runs against a ``tmp_path`` settings file (or an injected env
mapping), so nothing touches the real ``~/.config``. The module-boundary
test runs a subprocess asserting that importing ``seestar_controller.ui``
/ ``seestar_controller.ui.state`` does NOT import ``gi`` (the widget layer
is lazy).
"""

import json
import os
import subprocess
import sys
from zoneinfo import ZoneInfo

import pytest

from seestar_controller import ui
from seestar_controller.ui.state import (
    ACCEPTED_SCHEMA_VERSIONS,
    DEFAULT_CONFIG_DIR,
    DEFAULT_DARK_THEME,
    DEFAULT_KEY_PATH,
    DEFAULT_LOCATION_KEY,
    DEFAULT_SETTINGS,
    DEFAULT_VIEW_ID,
    DEFAULT_WINDOW_HEIGHT,
    DEFAULT_WINDOW_WIDTH,
    LOCATION_FIELDS,
    LOCATIONS_KEY,
    MAX_WINDOW_COORD,
    MAX_WINDOW_SIZE,
    MIGRATED_LOCATION_NAME,
    MIN_WINDOW_SIZE,
    SETTINGS_FILE_NAME,
    SETTINGS_KEYS,
    SETTINGS_PATH_ENV_VAR,
    SETTINGS_SCHEMA_VERSION,
    SITE_SETTINGS_KEYS,
    VIEW_IDS,
    VIEWS,
    AppState,
    SettingsValidationError,
    UIStateError,
    UnknownViewError,
    View,
    default_settings_path,
    load_state,
    migrate_legacy_site_settings,
    resolve_settings_path,
    validate_default_location,
    validate_location,
    validate_location_field,
    validate_location_name,
    validate_locations,
    validate_site_elevation_m,
    validate_site_latitude,
    validate_site_longitude,
    validate_site_timezone,
    view_by_id,
)


@pytest.fixture()
def settings_file(tmp_path):
    """A settings file path inside tmp_path."""
    return tmp_path / "config" / "settings.json"


def _tzdata_available() -> bool:
    """Whether the system tzdata is present (IANA names resolve)."""
    try:
        ZoneInfo("Europe/Berlin")
    except Exception:  # noqa: BLE001
        return False
    return True


#: Whether IANA timezone names resolve on this machine (the sandbox and the
#: desktop target have tzdata; a bare venv without it only gets "UTC").
HAS_TZDATA = _tzdata_available()


@pytest.fixture()
def state(settings_file):
    """An AppState rooted at the tmp settings file (defaults, not loaded)."""
    return AppState(settings_file)


# --- views + navigation ----------------------------------------------------------


def test_views_are_the_nine_in_stable_order():
    # ui-layout ticket 01: the six ORIGINAL ids stay stable (the Qt shell
    # relabels/re-homes them in its grouped registry — observe -> "Plan" etc.);
    # new ids only for the genuinely new pages (status, stacking, movers)
    assert VIEW_IDS[:6] == (
        "observe", "enhance", "photometry", "lightcurve", "hr-diagram", "projects",
    )
    assert VIEW_IDS[6:] == ("status", "stacking", "movers")
    assert [v.id for v in VIEWS] == list(VIEW_IDS)
    assert [v.title for v in VIEWS] == [
        "Observe",
        "Enhance",
        "Photometry",
        "Lightcurve",
        "H-R diagram",
        "Projects",
        "Status",
        "Stacking",
        "Astrometry",
    ]
    assert all(isinstance(v, View) for v in VIEWS)
    assert len({v.id for v in VIEWS}) == 9


def test_default_view_is_observe(state):
    assert DEFAULT_VIEW_ID == "observe"
    assert state.current_view_id == "observe"
    assert state.current_view == View("observe", "Observe")
    assert state.views == VIEWS


@pytest.mark.parametrize("view_id", VIEW_IDS)
def test_select_view_valid_returns_view_and_sets_current(state, view_id):
    selected = state.select_view(view_id)
    assert selected == view_by_id(view_id)
    assert state.current_view_id == view_id
    assert state.current_view.id == view_id


@pytest.mark.parametrize("bad", ["nope", "", "OBSERVE", "observe ", None, 42, ["observe"]])
def test_select_view_invalid_raises_and_keeps_current(state, bad):
    state.select_view("enhance")
    with pytest.raises(UnknownViewError) as excinfo:
        state.select_view(bad)
    assert isinstance(excinfo.value, ValueError)
    assert isinstance(excinfo.value, UIStateError)
    for view_id in VIEW_IDS:
        assert view_id in str(excinfo.value)
    assert state.current_view_id == "enhance"  # unchanged


def test_view_by_id_unknown_raises():
    with pytest.raises(UnknownViewError):
        view_by_id("settings")


# --- defaults --------------------------------------------------------------------


def test_defaults(state):
    assert state.dark_theme is True
    assert DEFAULT_DARK_THEME is True
    assert state.window_geometry() == {
        "width": DEFAULT_WINDOW_WIDTH,
        "height": DEFAULT_WINDOW_HEIGHT,
        "x": None,
        "y": None,
    }
    assert state.window_width == DEFAULT_WINDOW_WIDTH == 1280
    assert state.window_height == DEFAULT_WINDOW_HEIGHT == 800
    assert state.window_x is None and state.window_y is None
    assert state.settings == DEFAULT_SETTINGS
    assert state.get_setting("scope_ip") == ""
    assert state.get_setting("key_path") == str(DEFAULT_KEY_PATH)
    # unset on a fresh state — the project controller falls back to the
    # store default root (projects-view ticket 02)
    assert state.get_setting("project_root") == ""
    assert state.get_setting("photometry_comp_search_radius_deg") == "0.5"
    assert state.get_setting("last_project") == ""
    # locations (multi-location 01): empty list + unset default on a fresh state
    assert state.get_setting("locations") == []
    assert state.get_setting("default_location") == ""
    assert set(state.settings) == set(SETTINGS_KEYS) == {
        "scope_ip",
        "key_path",
        "project_root",
        "photometry_comp_search_radius_deg",
        "last_project",
        "locations",
        "default_location",
    }


def test_settings_dict_property_returns_a_copy(state):
    state.settings["scope_ip"] = "mutated"
    assert state.get_setting("scope_ip") == ""


def test_to_dict_shape(state):
    state.select_view("lightcurve")
    state.set_window_geometry(1024, 700, 5, 6)
    state.set_dark_theme(False)
    state.set_setting("scope_ip", "192.168.1.50")
    data = state.to_dict()
    assert set(data) == {"schema_version", "current_view", "dark_theme", "window", "settings"}
    assert data["schema_version"] == SETTINGS_SCHEMA_VERSION == 2
    assert ACCEPTED_SCHEMA_VERSIONS == (1, 2)
    assert data["current_view"] == "lightcurve"
    assert data["dark_theme"] is False
    assert data["window"] == {"width": 1024, "height": 700, "x": 5, "y": 6}
    assert set(data["settings"]) == set(SETTINGS_KEYS)
    assert data["settings"]["scope_ip"] == "192.168.1.50"


# --- save / load round-trip -------------------------------------------------------


def test_save_load_round_trip(settings_file, state):
    state.select_view("projects")
    state.set_window_geometry(1024, 768, 12, -34)
    state.set_dark_theme(False)
    state.set_setting("scope_ip", "seestar.local")
    state.set_setting("key_path", "/tmp/keys/key.pem")
    state.set_setting("project_root", "/tmp/projects")
    written = state.save()

    assert written == settings_file
    assert settings_file.is_file()
    on_disk = json.loads(settings_file.read_text(encoding="utf-8"))
    assert on_disk == state.to_dict()

    loaded = AppState(settings_file).load()
    assert loaded.to_dict() == state.to_dict()
    assert loaded.current_view_id == "projects"
    assert loaded.window_geometry() == {"width": 1024, "height": 768, "x": 12, "y": -34}
    assert loaded.dark_theme is False
    assert loaded.get_setting("scope_ip") == "seestar.local"
    assert loaded.get_setting("key_path") == "/tmp/keys/key.pem"
    assert loaded.get_setting("project_root") == "/tmp/projects"


def test_save_creates_parent_dirs_and_load_state_helper(tmp_path):
    path = tmp_path / "deep" / "nested" / "settings.json"
    state = load_state(path)
    assert state.settings_path == path
    assert state.current_view_id == DEFAULT_VIEW_ID  # missing file -> defaults
    state.select_view("photometry")
    state.save()
    assert path.is_file()
    assert load_state(path).current_view_id == "photometry"


def test_load_and_save_accept_a_path_override(settings_file, tmp_path):
    state = AppState(settings_file)
    other = tmp_path / "other.json"
    state.select_view("enhance")
    state.save(other)
    assert other.is_file() and not settings_file.exists()
    assert state.settings_path == other
    fresh = AppState(settings_file)
    fresh.load(other)
    assert fresh.current_view_id == "enhance"
    assert fresh.settings_path == other


def test_new_ui_layout_view_ids_round_trip_through_save_load(settings_file):
    """ui-layout ticket 01: the genuinely new page ids (status, stacking,
    movers) are valid pure-layer view ids — selectable and persisted."""
    state = AppState(settings_file)
    for view_id in ("status", "stacking", "movers"):
        state.select_view(view_id)
        assert state.current_view_id == view_id
        state.save()
        assert AppState(settings_file).load().current_view_id == view_id


# --- atomic write ------------------------------------------------------------------


def test_save_leaves_no_tmp_leftovers(settings_file, state):
    state.save()
    state.select_view("enhance")
    state.save()
    files = sorted(p.name for p in settings_file.parent.iterdir())
    assert files == [SETTINGS_FILE_NAME]


def test_failed_atomic_write_keeps_original_and_leaves_no_tmp(
    settings_file, state, monkeypatch
):
    state.save()
    original = settings_file.read_bytes()

    def boom(*args, **kwargs):
        raise OSError("simulated crash at rename")

    monkeypatch.setattr(os, "replace", boom)
    state.select_view("projects")
    with pytest.raises(OSError):
        state.save()
    monkeypatch.undo()

    assert settings_file.read_bytes() == original  # destination untouched
    files = sorted(p.name for p in settings_file.parent.iterdir())
    assert files == [SETTINGS_FILE_NAME]  # no *.tmp leftover
    # and the state is still loadable from the intact file
    assert AppState(settings_file).load().current_view_id == "observe"


# --- corrupt / missing settings file ------------------------------------------------


def test_load_missing_file_keeps_defaults_and_writes_nothing(settings_file):
    state = AppState(settings_file).load()
    assert state.to_dict() == AppState(settings_file).to_dict()
    assert not settings_file.exists()  # load never writes


@pytest.mark.parametrize(
    "payload",
    [
        b"not json {{{",
        b"",
        b"\xff\xfe binary garbage",
        json.dumps(["a", "list"]).encode(),
        json.dumps("a string").encode(),
        json.dumps({"schema_version": 999, "current_view": "enhance"}).encode(),
        json.dumps({"schema_version": "1"}).encode(),
    ],
)
def test_load_corrupt_file_returns_defaults_no_crash(settings_file, payload):
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings_file.write_bytes(payload)
    state = AppState(settings_file).load()
    assert state.current_view_id == DEFAULT_VIEW_ID
    assert state.dark_theme is True
    assert state.window_geometry()["width"] == DEFAULT_WINDOW_WIDTH
    assert state.settings == DEFAULT_SETTINGS


def test_load_partial_fields_fall_back_per_field(settings_file):
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "current_view": "lightcurve",  # valid -> kept
                "dark_theme": "yes",  # not a bool -> default
                "window": {"width": "big", "height": 700, "x": 3, "y": None},
                "settings": {
                    "scope_ip": "not an ip!",  # invalid -> default
                    "key_path": "/tmp/k.pem",  # valid -> kept
                    "unknown_key": "ignored",
                },
            }
        ),
        encoding="utf-8",
    )
    state = AppState(settings_file).load()
    assert state.current_view_id == "lightcurve"
    assert state.dark_theme is True
    assert state.window_geometry() == {
        "width": DEFAULT_WINDOW_WIDTH,  # invalid -> default
        "height": 700,
        "x": 3,
        "y": None,
    }
    assert state.get_setting("scope_ip") == ""
    assert state.get_setting("key_path") == "/tmp/k.pem"
    # unset on a fresh state — the project controller falls back to the
    # store default root (projects-view ticket 02)
    assert state.get_setting("project_root") == ""
    assert set(state.settings) == set(SETTINGS_KEYS)  # unknown key not stored


# --- window geometry -----------------------------------------------------------------


def test_window_geometry_round_trip(settings_file, state):
    state.set_window_geometry(1440, 900, -100, 2048)
    state.save()
    loaded = AppState(settings_file).load()
    assert loaded.window_geometry() == {"width": 1440, "height": 900, "x": -100, "y": 2048}
    assert (loaded.window_width, loaded.window_height, loaded.window_x, loaded.window_y) == (
        1440,
        900,
        -100,
        2048,
    )


def test_window_geometry_unset_position_round_trip(settings_file, state):
    state.set_window_geometry(800, 600)
    state.save()
    loaded = AppState(settings_file).load()
    assert loaded.window_geometry() == {"width": 800, "height": 600, "x": None, "y": None}


@pytest.mark.parametrize(
    "width,height,x,y",
    [
        (0, 800, None, None),
        (MIN_WINDOW_SIZE - 1, 800, None, None),
        (MAX_WINDOW_SIZE + 1, 800, None, None),
        (True, 800, None, None),
        ("800", 800, None, None),
        (800, -5, None, None),
        (800, 800.5, None, None),
        (800, 800, 1.5, None),
        (800, 800, None, "10"),
        (800, 800, MAX_WINDOW_COORD + 1, None),
        (800, 800, None, -MAX_WINDOW_COORD - 1),
    ],
)
def test_set_window_geometry_validation(state, width, height, x, y):
    with pytest.raises(SettingsValidationError) as excinfo:
        state.set_window_geometry(width, height, x, y)
    assert isinstance(excinfo.value, ValueError)
    assert isinstance(excinfo.value, UIStateError)
    # unchanged
    assert state.window_geometry() == {
        "width": DEFAULT_WINDOW_WIDTH,
        "height": DEFAULT_WINDOW_HEIGHT,
        "x": None,
        "y": None,
    }


def test_set_window_geometry_bounds_ok(state):
    geo = state.set_window_geometry(
        MIN_WINDOW_SIZE, MAX_WINDOW_SIZE, -MAX_WINDOW_COORD, MAX_WINDOW_COORD
    )
    assert geo == {
        "width": MIN_WINDOW_SIZE,
        "height": MAX_WINDOW_SIZE,
        "x": -MAX_WINDOW_COORD,
        "y": MAX_WINDOW_COORD,
    }


# --- dark theme ------------------------------------------------------------------------


def test_dark_theme_default_true_and_round_trip(settings_file, state):
    assert state.dark_theme is True
    state.set_dark_theme(False)
    assert state.dark_theme is False
    state.save()
    assert AppState(settings_file).load().dark_theme is False


@pytest.mark.parametrize("bad", ["yes", 1, 0, None, [True]])
def test_set_dark_theme_rejects_non_bool(state, bad):
    with pytest.raises(SettingsValidationError):
        state.set_dark_theme(bad)
    assert state.dark_theme is True


# --- settings dict validation -------------------------------------------------------------


@pytest.mark.parametrize("good", ["", "192.168.1.50", "seestar.local", "scope-1", "10.0.0.2"])
def test_set_scope_ip_valid(state, good):
    assert state.set_setting("scope_ip", good) == good.strip()
    assert state.get_setting("scope_ip") == good.strip()


@pytest.mark.parametrize(
    "bad", ["not an ip!", "192.168.1.256", "999.1.1.1", "-bad-.", "a" * 254, 42, None, True]
)
def test_set_scope_ip_invalid(state, bad):
    with pytest.raises(SettingsValidationError):
        state.set_setting("scope_ip", bad)
    assert state.get_setting("scope_ip") == ""


@pytest.mark.parametrize("key", ["key_path", "project_root"])
@pytest.mark.parametrize("bad", [42, None, True, ["/tmp"]])
def test_path_settings_reject_non_str(state, key, bad):
    with pytest.raises(SettingsValidationError):
        state.set_setting(key, bad)


@pytest.mark.parametrize("key", ["key_path", "project_root"])
@pytest.mark.parametrize("empty", ["", "   "])
def test_path_settings_allow_empty_unset(settings_file, state, key, empty):
    # empty (unset) is allowed since ticket 02 and normalized to ""
    assert state.set_setting(key, empty) == ""
    assert state.get_setting(key) == ""
    state.save()
    assert AppState(settings_file).load().get_setting(key) == ""  # round-trips


def test_path_settings_accept_paths_and_round_trip(settings_file, state):
    state.set_setting("key_path", "/tmp/keys/key.pem")
    state.set_setting("project_root", "/mnt/data/SeestarProjects")
    state.save()
    loaded = AppState(settings_file).load()
    assert loaded.get_setting("key_path") == "/tmp/keys/key.pem"
    assert loaded.get_setting("project_root") == "/mnt/data/SeestarProjects"


# --- photometry comp-search radius setting (photometry ticket 02) ----------------------


def test_comp_search_radius_default_and_normalization(state):
    assert state.get_setting("photometry_comp_search_radius_deg") == "0.5"
    assert state.set_setting("photometry_comp_search_radius_deg", "2") == "2"
    assert state.set_setting("photometry_comp_search_radius_deg", 0.25) == "0.25"
    assert state.set_setting("photometry_comp_search_radius_deg", " 1.50 ") == "1.5"
    assert state.get_setting("photometry_comp_search_radius_deg") == "1.5"


@pytest.mark.parametrize(
    "bad", ["0", "-1", "0.0", "181", "180.5", "abc", "", "  ", float("nan"), float("inf"), 0, -2, 200, True, None, ["1"]]
)
def test_comp_search_radius_invalid(state, bad):
    with pytest.raises(SettingsValidationError):
        state.set_setting("photometry_comp_search_radius_deg", bad)
    assert state.get_setting("photometry_comp_search_radius_deg") == "0.5"  # unchanged


def test_comp_search_radius_round_trip(settings_file, state):
    state.set_setting("photometry_comp_search_radius_deg", "2.5")
    state.save()
    loaded = AppState(settings_file).load()
    assert loaded.get_setting("photometry_comp_search_radius_deg") == "2.5"
    # an old settings file without the key keeps the default
    settings_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "settings": {"scope_ip": "seestar.local", "unknown": "ignored"},
            }
        ),
        encoding="utf-8",
    )
    loaded = AppState(settings_file).load()
    assert loaded.get_setting("photometry_comp_search_radius_deg") == "0.5"
    assert loaded.get_setting("scope_ip") == "seestar.local"


# --- locations: named locations + default (multi-location ticket 01) ---------------------
#
# The settings hold a ``locations`` list (each entry: name, latitude, longitude,
# elevation_m, timezone — the site validators reused field-named) plus the
# ``default_location`` name. The legacy flat ``site_*`` keys (schema v1) are
# migration-only: NOT settings keys anymore, but still accepted by
# AppState.load (migrated into the first location) and by
# Site.from_settings on a plain mapping.

HOME = {
    "name": "Home",
    "latitude": "48.1373",
    "longitude": "11.5755",
    "elevation_m": "520",
    "timezone": "Europe/Berlin",
}
TRAVEL = {
    "name": "Travel",
    "latitude": "-33.8688",
    "longitude": "151.209",
    "elevation_m": "58",
    "timezone": "Australia/Sydney",
}


def test_locations_defaults(state):
    assert state.get_setting(LOCATIONS_KEY) == []
    assert state.get_setting(DEFAULT_LOCATION_KEY) == ""
    assert DEFAULT_SETTINGS[LOCATIONS_KEY] == []
    assert DEFAULT_SETTINGS[DEFAULT_LOCATION_KEY] == ""
    assert LOCATION_FIELDS == ("name", "latitude", "longitude", "elevation_m", "timezone")
    # the legacy flat site keys are NOT settings keys anymore (migration-only)
    for key in SITE_SETTINGS_KEYS:
        assert key not in SETTINGS_KEYS
        with pytest.raises(SettingsValidationError):
            state.get_setting(key)
        with pytest.raises(SettingsValidationError):
            state.set_setting(key, "48.0")


def test_location_name_validator():
    assert validate_location_name("Home") == "Home"
    assert validate_location_name("  Dark Sky Park  ") == "Dark Sky Park"
    for bad in ("", "   ", None, 42, True, ["x"], "x" * 65, "line\nbreak", "tab\there"):
        with pytest.raises(SettingsValidationError):
            validate_location_name(bad)
    assert validate_location_name("x" * 64) == "x" * 64


@pytest.mark.parametrize(
    "field,value,expected",
    [
        ("latitude", "48.1373", "48.1373"),
        ("latitude", 48.1373, "48.1373"),
        ("latitude", "-90", "-90"),
        ("latitude", "90", "90"),
        ("latitude", " 48.5 ", "48.5"),
        ("latitude", "", ""),
        ("latitude", "   ", ""),
        ("longitude", "11.5755", "11.5755"),
        ("longitude", -74.006, "-74.006"),
        ("longitude", "180", "180"),
        ("longitude", "-180", "-180"),
        ("longitude", "", ""),
        ("elevation_m", "520", "520"),
        ("elevation_m", -430.5, "-430.5"),
        ("elevation_m", 8848.86, "8848.86"),
        ("elevation_m", "", ""),
        ("timezone", "UTC", "UTC"),
        ("timezone", "", ""),
        ("name", "Home", "Home"),
    ],
)
def test_location_field_valid(field, value, expected):
    assert validate_location_field(field, value) == expected


@pytest.mark.parametrize(
    "field,bad",
    [
        ("latitude", "90.0001"),
        ("latitude", "-91"),
        ("latitude", "abc"),
        ("latitude", float("nan")),
        ("latitude", float("inf")),
        ("latitude", True),
        ("latitude", None),
        ("latitude", ["48"]),
        ("longitude", "180.5"),
        ("longitude", "-181"),
        ("longitude", "east"),
        ("elevation_m", "9001"),
        ("elevation_m", "-501"),
        ("elevation_m", "high"),
        ("elevation_m", False),
        ("timezone", "Not/AZone"),
        ("timezone", 42),
        ("timezone", None),
        ("name", ""),
        ("name", 42),
    ],
)
def test_location_field_invalid(field, bad):
    with pytest.raises(SettingsValidationError) as excinfo:
        validate_location_field(field, bad)
    assert field in str(excinfo.value)  # field-named message, not the legacy key
    with pytest.raises(SettingsValidationError):
        validate_location_field("bogus_field", "x")


def test_validate_location_normalizes_and_rejects():
    entry = validate_location(dict(HOME))
    assert entry == HOME
    assert entry is not HOME  # a fresh dict
    # numbers accepted + normalized to %g strings
    assert validate_location({**HOME, "latitude": 48.1373000, "elevation_m": 520.0}) == {
        **HOME,
        "latitude": "48.1373",
        "elevation_m": "520",
    }
    for bad in (
        "not a mapping",
        None,
        [],
        {**HOME, "extra": "field"},  # unknown field
        {k: v for k, v in HOME.items() if k != "name"},  # missing field
        {**HOME, "latitude": "999"},
        {**HOME, "timezone": "Not/AZone"},
        {**HOME, "name": ""},
    ):
        with pytest.raises(SettingsValidationError):
            validate_location(bad)


def test_validate_locations_unique_names_and_normalization():
    assert validate_locations([]) == []
    assert validate_locations(()) == []
    locations = validate_locations([dict(HOME), dict(TRAVEL)])
    assert locations == [HOME, TRAVEL]
    for bad in (
        "not a list",
        None,
        42,
        {"name": "Home"},  # a mapping is not a list
        [dict(HOME), dict(HOME)],  # duplicate names
        [dict(HOME), "junk"],
        [dict(HOME), {**TRAVEL, "latitude": "999"}],
    ):
        with pytest.raises(SettingsValidationError):
            validate_locations(bad)


def test_validate_default_location():
    assert validate_default_location("Home", [HOME, TRAVEL]) == "Home"
    assert validate_default_location("", []) == ""
    assert validate_default_location("  Travel ", [HOME, TRAVEL]) == "Travel"
    for bad in ("Nope", 42, None, True):
        with pytest.raises(SettingsValidationError):
            validate_default_location(bad, [HOME, TRAVEL])
    with pytest.raises(SettingsValidationError):
        validate_default_location("Home", [])  # named default but no locations


def test_set_locations_sets_default_to_first_and_tracks_it(state):
    assert state.set_setting(LOCATIONS_KEY, [dict(HOME)]) == [HOME]
    assert state.get_setting(DEFAULT_LOCATION_KEY) == "Home"  # auto-default
    assert state.set_setting(LOCATIONS_KEY, [dict(HOME), dict(TRAVEL)]) == [HOME, TRAVEL]
    assert state.get_setting(DEFAULT_LOCATION_KEY) == "Home"  # kept (still listed)
    assert state.set_setting(DEFAULT_LOCATION_KEY, "Travel") == "Travel"
    assert state.get_setting(DEFAULT_LOCATION_KEY) == "Travel"
    # replacing the list with one that lacks the current default resets it
    state.set_setting(LOCATIONS_KEY, [dict(TRAVEL)])
    assert state.get_setting(DEFAULT_LOCATION_KEY) == "Travel"
    # emptying the list unsets the default
    state.set_setting(LOCATIONS_KEY, [])
    assert state.get_setting(DEFAULT_LOCATION_KEY) == ""
    with pytest.raises(SettingsValidationError):
        state.set_setting(DEFAULT_LOCATION_KEY, "Home")  # no locations -> only ""
    with pytest.raises(SettingsValidationError):
        state.set_setting(LOCATIONS_KEY, [dict(HOME), dict(HOME)])  # duplicate names
    with pytest.raises(SettingsValidationError):
        state.set_setting(LOCATIONS_KEY, "junk")
    # unchanged after the failures
    assert state.get_setting(LOCATIONS_KEY) == []
    assert state.get_setting(DEFAULT_LOCATION_KEY) == ""


def test_settings_property_copies_the_locations_list(state):
    state.set_setting(LOCATIONS_KEY, [dict(HOME)])
    settings = state.settings
    settings[LOCATIONS_KEY][0]["name"] = "mutated"
    settings[LOCATIONS_KEY].append({"name": "x"})
    assert state.get_setting(LOCATIONS_KEY) == [HOME]  # stored list untouched
    copied = state.get_setting(LOCATIONS_KEY)
    copied[0]["name"] = "mutated-again"
    assert state.get_setting(LOCATIONS_KEY) == [HOME]


def test_site_validators_are_public_and_consistent():
    # the legacy flat-site validators stay public and are reused (field-named)
    # by the location validators
    assert validate_site_latitude("48.1373") == "48.1373"
    assert validate_site_longitude("11.5755") == "11.5755"
    assert validate_site_elevation_m("520") == "520"
    assert validate_site_timezone("UTC") == "UTC"
    assert validate_site_latitude("48.1", name="latitude") == "48.1"
    if HAS_TZDATA:
        assert validate_site_timezone("Europe/Berlin") == "Europe/Berlin"
    for func, bad in (
        (validate_site_latitude, "91"),
        (validate_site_longitude, "-181"),
        (validate_site_elevation_m, "9001"),
        (validate_site_timezone, "Not/AZone"),
    ):
        with pytest.raises(SettingsValidationError):
            func(bad)


@pytest.mark.skipif(not HAS_TZDATA, reason="no system tzdata")
def test_locations_round_trip(settings_file, state):
    state.set_setting(LOCATIONS_KEY, [dict(HOME), dict(TRAVEL)])
    state.set_setting(DEFAULT_LOCATION_KEY, "Travel")
    assert set(state.to_dict()["settings"]) == set(SETTINGS_KEYS)
    state.save()
    on_disk = json.loads(settings_file.read_text(encoding="utf-8"))
    assert on_disk["schema_version"] == SETTINGS_SCHEMA_VERSION == 2
    assert on_disk["settings"][LOCATIONS_KEY] == [HOME, TRAVEL]
    assert on_disk["settings"][DEFAULT_LOCATION_KEY] == "Travel"
    loaded = AppState(settings_file).load()
    assert loaded.get_setting(LOCATIONS_KEY) == [HOME, TRAVEL]
    assert loaded.get_setting(DEFAULT_LOCATION_KEY) == "Travel"
    # a v2 file without the locations keys keeps the defaults
    settings_file.write_text(
        json.dumps({"schema_version": 2, "settings": {"scope_ip": "seestar.local"}}),
        encoding="utf-8",
    )
    loaded = AppState(settings_file).load()
    assert loaded.get_setting(LOCATIONS_KEY) == []
    assert loaded.get_setting(DEFAULT_LOCATION_KEY) == ""
    assert loaded.get_setting("scope_ip") == "seestar.local"


def test_locations_invalid_values_dropped_on_load(settings_file):
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings_file.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "settings": {
                    "locations": [
                        {**HOME, "latitude": "91"},  # out of range -> whole list dropped
                    ],
                    "default_location": "Home",
                },
            }
        ),
        encoding="utf-8",
    )
    loaded = AppState(settings_file).load()
    assert loaded.get_setting(LOCATIONS_KEY) == []  # default kept
    assert loaded.get_setting(DEFAULT_LOCATION_KEY) == ""


def test_load_migrates_legacy_v1_site_keys_into_first_location(settings_file):
    # schema version 1 with the flat single-site keys (visibility planner 01)
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "current_view": "enhance",
                "settings": {
                    "scope_ip": "seestar.local",
                    "site_latitude": "48.1373",
                    "site_longitude": "11.5755",
                    "site_elevation_m": "520",
                    "site_timezone": "Europe/Berlin",
                },
            }
        ),
        encoding="utf-8",
    )
    loaded = AppState(settings_file).load()
    assert loaded.current_view_id == "enhance"
    assert loaded.get_setting("scope_ip") == "seestar.local"
    # the single site became the first location, named and default
    assert loaded.get_setting(LOCATIONS_KEY) == [
        {
            "name": MIGRATED_LOCATION_NAME,
            "latitude": "48.1373",
            "longitude": "11.5755",
            "elevation_m": "520",
            "timezone": "Europe/Berlin",
        }
    ]
    assert loaded.get_setting(DEFAULT_LOCATION_KEY) == MIGRATED_LOCATION_NAME
    # the legacy keys themselves are not stored anymore
    assert not any(key in loaded.settings for key in SITE_SETTINGS_KEYS)
    # ... and the next save writes schema v2 with locations (no site_* keys)
    loaded.save()
    on_disk = json.loads(settings_file.read_text(encoding="utf-8"))
    assert on_disk["schema_version"] == 2
    assert on_disk["settings"][LOCATIONS_KEY][0]["name"] == MIGRATED_LOCATION_NAME
    assert not any(key in on_disk["settings"] for key in SITE_SETTINGS_KEYS)


def test_load_migration_skipped_when_site_unset_or_invalid(settings_file):
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    for site in (
        {},  # nothing set
        {"site_latitude": "48.1373"},  # longitude missing -> no location
        {"site_latitude": "48.1373", "site_longitude": "999"},  # invalid -> dropped
        {"site_latitude": "", "site_longitude": "", "site_timezone": "Mars/Olympus"},
    ):
        settings_file.write_text(
            json.dumps({"schema_version": 1, "settings": {"scope_ip": "1.2.3.4", **site}}),
            encoding="utf-8",
        )
        loaded = AppState(settings_file).load()
        assert loaded.get_setting(LOCATIONS_KEY) == []
        assert loaded.get_setting(DEFAULT_LOCATION_KEY) == ""
        assert loaded.get_setting("scope_ip") == "1.2.3.4"


def test_load_migrates_legacy_keys_even_in_a_v2_file(settings_file):
    # a hand-edited / downgraded v2 file that still carries the flat keys
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings_file.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "settings": {
                    "site_latitude": "48.1373",
                    "site_longitude": "11.5755",
                    "site_elevation_m": "",
                    "site_timezone": "",
                },
            }
        ),
        encoding="utf-8",
    )
    loaded = AppState(settings_file).load()
    assert loaded.get_setting(LOCATIONS_KEY) == [
        {
            "name": MIGRATED_LOCATION_NAME,
            "latitude": "48.1373",
            "longitude": "11.5755",
            "elevation_m": "",
            "timezone": "",
        }
    ]
    assert loaded.get_setting(DEFAULT_LOCATION_KEY) == MIGRATED_LOCATION_NAME


def test_migrate_legacy_site_settings_helper():
    assert migrate_legacy_site_settings({}) is None
    assert migrate_legacy_site_settings({"site_latitude": "48.0"}) is None
    assert migrate_legacy_site_settings({"site_latitude": "48.0", "site_longitude": "abc"}) is None
    migrated = migrate_legacy_site_settings(
        {
            "site_latitude": "48.1373",
            "site_longitude": "11.5755",
            "site_elevation_m": "520",
            "site_timezone": "UTC",
        }
    )
    assert migrated == {
        LOCATIONS_KEY: [
            {
                "name": MIGRATED_LOCATION_NAME,
                "latitude": "48.1373",
                "longitude": "11.5755",
                "elevation_m": "520",
                "timezone": "UTC",
            }
        ],
        DEFAULT_LOCATION_KEY: MIGRATED_LOCATION_NAME,
    }


def test_unknown_setting_key_raises(state):
    with pytest.raises(SettingsValidationError) as excinfo:
        state.set_setting("theme", "dark")
    for key in SETTINGS_KEYS:
        assert key in str(excinfo.value)
    with pytest.raises(SettingsValidationError):
        state.get_setting("nope")


# --- settings path resolution ---------------------------------------------------------------


def test_default_settings_path():
    assert default_settings_path({}) == DEFAULT_CONFIG_DIR / SETTINGS_FILE_NAME
    assert resolve_settings_path(None, env={}) == DEFAULT_CONFIG_DIR / SETTINGS_FILE_NAME
    assert resolve_settings_path() == default_settings_path()


def test_env_var_override(monkeypatch, tmp_path):
    env_file = tmp_path / "env-settings.json"
    monkeypatch.setenv(SETTINGS_PATH_ENV_VAR, str(env_file))
    assert default_settings_path() == env_file
    assert resolve_settings_path() == env_file
    assert AppState().settings_path == env_file
    # explicit arg beats the env var
    explicit = tmp_path / "explicit.json"
    assert resolve_settings_path(explicit) == explicit
    assert AppState(explicit).settings_path == explicit


def test_env_mapping_param_without_touching_os_environ(tmp_path):
    env_file = tmp_path / "from-mapping.json"
    assert default_settings_path({SETTINGS_PATH_ENV_VAR: str(env_file)}) == env_file
    assert resolve_settings_path(None, env={SETTINGS_PATH_ENV_VAR: str(env_file)}) == env_file
    assert AppState(env={SETTINGS_PATH_ENV_VAR: str(env_file)}).settings_path == env_file
    # an empty env value falls back to the default
    assert default_settings_path({SETTINGS_PATH_ENV_VAR: ""}) == (
        DEFAULT_CONFIG_DIR / SETTINGS_FILE_NAME
    )


def test_env_var_round_trip_via_env(monkeypatch, tmp_path):
    env_file = tmp_path / "settings.json"
    monkeypatch.setenv(SETTINGS_PATH_ENV_VAR, str(env_file))
    state = AppState()
    state.select_view("enhance")
    state.set_window_geometry(900, 700, 1, 2)
    state.save()
    assert env_file.is_file()
    assert AppState().load().current_view_id == "enhance"


# --- errors + public API ----------------------------------------------------------------------


def test_error_hierarchy():
    assert issubclass(UnknownViewError, UIStateError)
    assert issubclass(UnknownViewError, ValueError)
    assert issubclass(SettingsValidationError, UIStateError)
    assert issubclass(SettingsValidationError, ValueError)
    assert issubclass(UIStateError, Exception)


def test_public_api_is_exported_from_package():
    # the package is PURE ONLY since pyside6-migration ticket 11 removed the
    # GTK widget layer: every __all__ name is eagerly available, no toolkit
    for name in ui.__all__:
        assert hasattr(ui, name), name
    assert not hasattr(ui, "_WIDGET_EXPORTS")
    assert callable(ui.load_state)
    assert callable(ui.resolve_settings_path)
    assert callable(ui.view_by_id)
    assert isinstance(ui.AppState, type)
    assert ui.VIEW_IDS == VIEW_IDS
    assert ui.SETTINGS_SCHEMA_VERSION == 2


# --- module boundary ------------------------------------------------------------------


def test_ui_package_imports_no_gi_and_widget_layer_stays_lazy():
    code = (
        "import sys;"
        "import seestar_controller.ui;"
        "import seestar_controller.ui.state;"
        "assert 'gi' not in sys.modules, 'GTK imported';"
        "assert 'PySide6' not in sys.modules, 'Qt imported';"
        "print('clean')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "clean" in result.stdout


# --- CLI gui-gtk subcommand is gone ---------------------------------------------------
#
# (`gui` itself is the PySide6 shell — pyside6-migration — and its
# no-PySide6 error path is covered by tests/test_cli_gui_pyside6.py. The
# legacy `gui-gtk` subcommand was removed together with the GTK widget layer
# in pyside6-migration ticket 11.)


def test_cli_gui_gtk_subcommand_was_removed(capsys):
    from seestar_controller import cli

    with pytest.raises(SystemExit) as excinfo:
        cli.main(["gui-gtk"])
    assert excinfo.value.code == 2  # argparse: invalid choice
    err = capsys.readouterr().err
    assert "gui-gtk" in err
    assert "gui" in err  # the remaining `gui` command is still listed
