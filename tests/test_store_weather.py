"""Project store: the weather log — ``weather_log`` table (schema v10).

Covers :mod:`seestar_controller.store.weather` (weather-logging ticket 01):
``log_weather`` (append-only insert in one transaction, session-exists check,
validation of utc/source/fields), ``weather_for_session`` / ``latest_weather``
/ ``weather_log`` (ordering, unknown-session lookups, corrupt rows), the
cascade delete with the session, the v9 -> v10 migration (``weather_log``
table) via ``open_project`` and via raw
:func:`~seestar_controller.store.migrate_db`, the round-trip across a project
restart, and the store exports. Headless, no network.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from seestar_controller import store
from seestar_controller.store import (
    DB_FILE,
    PROJECT_FILE,
    SCHEMA_VERSION,
    SessionNotFoundError,
    WeatherStoreError,
    create_project,
    initialize_db,
    latest_weather,
    list_sessions,
    log_weather,
    migrate_db,
    open_project,
    start_session,
    weather_for_session,
    weather_log,
)
from seestar_controller.store.weather import (
    SOURCE_MANUAL,
    SOURCE_OPEN_METEO,
    SOURCES,
    WeatherRecord,
)


@pytest.fixture()
def root(tmp_path):
    """A fresh project root."""
    return tmp_path / "projects"


@pytest.fixture()
def project(root):
    """An open project (closed at teardown)."""
    p = create_project("M 42", root=root)
    yield p
    p.close()


def frozen(dt: datetime):
    return lambda: dt


T0 = datetime(2026, 11, 20, 22, 0, 0, tzinfo=UTC)
UTC1 = "2026-11-20T22:00:00+00:00"
UTC2 = "2026-11-20T22:05:00+00:00"
UTC3 = "2026-11-20T22:10:00+00:00"
FIELDS = {
    "temperature_2m": 3.5,
    "relative_humidity_2m": 81.0,
    "wind_speed_10m": 12.1,
    "wind_direction_10m": 240,
    "weather_code": 3,
    "is_day": 0,
}


def table_names(db) -> set[str]:
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


# --- exports + fresh-project schema -----------------------------------------------------------


def test_store_exports_the_weather_api():
    for name in (
        "WeatherRecord",
        "WeatherStoreError",
        "log_weather",
        "weather_for_session",
        "latest_weather",
        "weather_log",
        "SOURCES",
        "SOURCE_OPEN_METEO",
        "SOURCE_MANUAL",
    ):
        assert name in store.__all__
        assert hasattr(store, name)
    assert issubclass(WeatherStoreError, store.ProjectError)
    assert SOURCES == ("open-meteo", "manual")


def test_fresh_project_is_v10_with_the_weather_log_table(project):
    assert SCHEMA_VERSION == 10
    assert project.db.execute("PRAGMA user_version").fetchone()[0] == 10
    assert "weather_log" in table_names(project.db)
    cols = [row[1] for row in project.db.execute("PRAGMA table_info(weather_log)")]
    assert cols == ["id", "session_id", "utc", "source", "fields_json"]
    indexes = {
        row[1]
        for row in project.db.execute("PRAGMA index_list(weather_log)")
    }
    assert {"idx_weather_log_session_id", "idx_weather_log_utc"} <= indexes
    assert project.config["schema_version"] == 10
    assert weather_log(project) == ()


# --- log_weather: validation + round-trip -------------------------------------------------------


def test_log_then_read_round_trip(project):
    sid = start_session(project, clock=frozen(T0))
    record = log_weather(project, sid, UTC1, FIELDS)
    assert isinstance(record, WeatherRecord)
    assert record.id >= 1
    assert record.session_id == sid
    assert record.utc == UTC1
    assert record.source == SOURCE_OPEN_METEO
    assert record.fields == FIELDS
    assert weather_for_session(project, sid) == (record,)
    assert latest_weather(project, sid) == record
    assert weather_log(project) == (record,)


def test_log_is_append_only_and_ordered_by_utc(project):
    sid = start_session(project, clock=frozen(T0))
    r2 = log_weather(project, sid, UTC2, {"temperature_2m": 4.0})
    r1 = log_weather(project, sid, UTC1, {"temperature_2m": 3.0})
    r3 = log_weather(project, sid, UTC3, {"temperature_2m": 5.0}, source=SOURCE_MANUAL)
    rows = weather_for_session(project, sid)
    assert rows == (r1, r2, r3)  # ordered by utc, not insertion order
    assert [r.source for r in rows] == ["open-meteo", "open-meteo", "manual"]
    assert latest_weather(project, sid) == r3
    assert weather_log(project) == (r1, r2, r3)
    assert r1.id != r2.id != r3.id  # three separate rows, no upsert


def test_log_accepts_json_scalars_and_omits_nothing(project):
    sid = start_session(project, clock=frozen(T0))
    fields = {
        "temperature_2m": -3.5,
        "note": "foggy",
        "is_day": 0,
        "gusts_seen": True,
        "extra": None,
    }
    record = log_weather(project, sid, UTC1, fields)
    assert record.fields == fields
    # stored as a JSON object with sorted keys
    raw = project.db.execute(
        "SELECT fields_json FROM weather_log WHERE id = ?", (record.id,)
    ).fetchone()[0]
    assert json.loads(raw) == fields


def test_log_rejects_an_unknown_session_and_writes_nothing(project):
    with pytest.raises(SessionNotFoundError, match="no session"):
        log_weather(project, "no-such-session", UTC1, FIELDS)
    assert weather_log(project) == ()


def test_log_rejects_a_bad_source(project):
    sid = start_session(project, clock=frozen(T0))
    with pytest.raises(WeatherStoreError, match="source"):
        log_weather(project, sid, UTC1, FIELDS, source="guess")
    assert weather_log(project) == ()


@pytest.mark.parametrize("utc", ["", "not-a-date", "2026-13-40T99:00:00", 42, None])
def test_log_rejects_a_bad_utc(project, utc):
    sid = start_session(project, clock=frozen(T0))
    with pytest.raises(WeatherStoreError, match="utc"):
        log_weather(project, sid, utc, FIELDS)
    assert weather_log(project) == ()


def test_log_accepts_a_naive_utc_read_as_utc(project):
    sid = start_session(project, clock=frozen(T0))
    record = log_weather(project, sid, "2026-11-20T22:00:00", FIELDS)
    assert record.utc == "2026-11-20T22:00:00"


@pytest.mark.parametrize(
    "fields",
    [
        {"temp": float("nan")},
        {"temp": float("inf")},
        {"temp": [1, 2]},
        {"temp": {"x": 1}},
        {"": 1.0},
        {1: 2.0},
    ],
)
def test_log_rejects_non_json_scalar_fields(project, fields):
    sid = start_session(project, clock=frozen(T0))
    with pytest.raises((WeatherStoreError, TypeError)):
        log_weather(project, sid, UTC1, fields)
    assert weather_log(project) == ()


def test_log_rejects_non_string_session_id_with_type_error(project):
    with pytest.raises(TypeError):
        log_weather(project, 42, UTC1, FIELDS)  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError):
        log_weather(project, "x", UTC1, ["not", "a", "mapping"])  # ty: ignore[invalid-argument-type]


# --- reads: lookups, corrupt rows, cascade ---------------------------------------------------------


def test_reads_raise_session_not_found_for_unknown_session(project):
    with pytest.raises(SessionNotFoundError):
        weather_for_session(project, "nope")
    with pytest.raises(SessionNotFoundError):
        latest_weather(project, "nope")


def test_latest_returns_none_for_a_session_without_rows(project):
    sid = start_session(project, clock=frozen(T0))
    assert latest_weather(project, sid) is None
    assert weather_for_session(project, sid) == ()


def test_weather_log_lists_across_sessions(project):
    sid1 = start_session(project, clock=frozen(T0))
    r1 = log_weather(project, sid1, UTC1, {"temperature_2m": 1.0})
    # close the first session, open a second one
    from seestar_controller.store import close_session

    close_session(project, sid1, ended_at=UTC2)
    sid2 = start_session(project, clock=frozen(T0))
    r2 = log_weather(project, sid2, UTC3, {"temperature_2m": 2.0})
    assert weather_log(project) == (r1, r2)
    assert weather_for_session(project, sid1) == (r1,)
    assert weather_for_session(project, sid2) == (r2,)


def test_corrupt_fields_json_raises_weather_store_error(project):
    sid = start_session(project, clock=frozen(T0))
    record = log_weather(project, sid, UTC1, FIELDS)
    with project.db:
        project.db.execute(
            "UPDATE weather_log SET fields_json = 'not json' WHERE id = ?", (record.id,)
        )
    with pytest.raises(WeatherStoreError, match="corrupt weather_log row"):
        weather_for_session(project, sid)
    with pytest.raises(WeatherStoreError, match="corrupt weather_log row"):
        latest_weather(project, sid)
    with project.db:
        project.db.execute(
            "UPDATE weather_log SET fields_json = '[1, 2]' WHERE id = ?", (record.id,)
        )
    with pytest.raises(WeatherStoreError, match="not an object"):
        weather_log(project)


def test_weather_rows_are_cascade_deleted_with_the_session(project):
    sid = start_session(project, clock=frozen(T0))
    log_weather(project, sid, UTC1, FIELDS)
    log_weather(project, sid, UTC2, FIELDS)
    assert len(weather_log(project)) == 2
    with project.db:
        project.db.execute("DELETE FROM sessions WHERE id = ?", (sid,))
    assert weather_log(project) == ()


def test_weather_rows_survive_a_project_restart(root):
    p = create_project("M 42", root=root)
    sid = start_session(p, clock=frozen(T0))
    record = log_weather(p, sid, UTC1, FIELDS, source=SOURCE_MANUAL)
    p.close()
    with open_project(root / "m-42") as q:
        assert weather_for_session(q, sid) == (record,)
        assert latest_weather(q, sid) == record


# --- migration 9 -> 10 ---------------------------------------------------------------------------


def make_v9_project(root: Path) -> tuple[Path, str]:
    """A v9 project: the current-build schema MINUS the ``weather_log``
    table, ``user_version=9`` and ``schema_version=9`` in project.json, with
    one session row that must survive the migration."""
    p = create_project("M 42", root=root)
    sid = start_session(p, clock=frozen(T0))
    with p.db:
        p.db.execute("DROP TABLE weather_log")
        p.db.execute("PRAGMA user_version=9")
    p.config["schema_version"] = 9
    p.save_config()
    p.close()
    return root / "m-42", sid


def test_open_migrates_v9_project_creating_weather_log(root):
    project_dir, sid = make_v9_project(root)
    # sanity: the db really is a v9 db without the weather_log table
    conn = sqlite3.connect(project_dir / DB_FILE)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 9
    assert "weather_log" not in table_names(conn)
    conn.close()

    with open_project(project_dir) as p:
        assert p.db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 10
        assert "weather_log" in table_names(p.db)
        cols = [row[1] for row in p.db.execute("PRAGMA table_info(weather_log)")]
        assert cols == ["id", "session_id", "utc", "source", "fields_json"]
        # the pre-existing rows are untouched
        assert [s.id for s in list_sessions(p)] == [sid]
        assert p.config["schema_version"] == SCHEMA_VERSION
        # no weather yet, and the migrated project is fully usable
        assert weather_log(p) == ()
        record = log_weather(p, sid, UTC1, FIELDS)
        assert latest_weather(p, sid) == record
    on_disk = json.loads((project_dir / PROJECT_FILE).read_text(encoding="utf-8"))
    assert on_disk["schema_version"] == SCHEMA_VERSION


def test_migrate_db_9_to_10_creates_weather_log_and_is_idempotent(tmp_path):
    conn = sqlite3.connect(tmp_path / "db.sqlite")
    initialize_db(conn)
    with conn:
        conn.execute("DROP TABLE weather_log")
        conn.execute("PRAGMA user_version=9")
    assert "weather_log" not in table_names(conn)
    assert migrate_db(conn) == SCHEMA_VERSION == 10
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 10
    assert "weather_log" in table_names(conn)
    # re-running the 9 -> 10 step on a db that already has the table is a no-op
    conn.execute("PRAGMA user_version=9")
    assert migrate_db(conn) == SCHEMA_VERSION
    assert "weather_log" in table_names(conn)
    conn.close()


def test_weather_log_foreign_key_is_enforced(project):
    """The session FK: inserting a row for a missing session fails at the db
    level too (the API checks it first with a clear error)."""
    with project.db, pytest.raises(sqlite3.IntegrityError):
        project.db.execute(
            "INSERT INTO weather_log (session_id, utc, source, fields_json) "
            "VALUES ('ghost', ?, 'open-meteo', '{}')",
            (UTC1,),
        )
