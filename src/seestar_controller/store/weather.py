"""Weather log — persisted per-session meteorological observations.

Pure-Python (module boundary per ``.scratch/project-store/spec.md``): no GTK
imports, no :mod:`seestar_controller.link` imports, stdlib only.

A **weather record** (weather-logging ticket 01) is ONE logged observation of
a session: the Open-Meteo current-weather poll of the default location (or a
manual entry when offline) at a point in time. Records live in the
``weather_log`` table of the project db (see :mod:`.schema`, migration
9 -> 10): ``session_id`` (TEXT FK, cascade-deleted with the session),
``utc`` (the observation time, UTC ISO-8601), ``source`` (``'open-meteo'``
API poll or ``'manual'`` hand entry) and ``fields_json`` (the observed fields
as a JSON object — the Open-Meteo ``current`` variable names, see
:data:`seestar_controller.weather.openmeteo.CURRENT_VARIABLES`).

API (all take the open :class:`~.project.Project` handle first):

- :func:`log_weather` — validate + insert one row in ONE transaction, returns
  the :class:`WeatherRecord`;
- :func:`weather_for_session` — one session's rows ordered by ``utc`` (a
  lookup: an unknown session raises :class:`~.errors.SessionNotFoundError`);
- :func:`latest_weather` — the session's newest row, or None;
- :func:`weather_log` — every row of the project ordered by ``utc``.

Documented choices:

- **Session must exist.** :func:`log_weather` checks the ``sessions`` row
  INSIDE the same transaction as the insert and raises
  :class:`~.errors.SessionNotFoundError` naming the session id — a clear
  error instead of the raw FK :class:`sqlite3.IntegrityError`.
- **Validation** (all raise :class:`~.errors.WeatherStoreError` with the
  field and value in the message, BEFORE anything is written): ``utc`` is a
  non-empty ISO-8601 string (parseable by :meth:`datetime.datetime.fromisoformat`;
  a naive timestamp is accepted and read as UTC); ``source`` is one of
  :data:`SOURCES`; ``fields`` is a mapping of non-empty string names to JSON
  scalars (str / bool / int / finite float / None — non-finite floats like
  NaN are rejected). Structural type errors (``session_id`` not a string,
  ``fields`` not a mapping) raise :class:`TypeError`.
- **Append-only.** Every call inserts a NEW row (polling accumulates one row
  per sample; manual entries too) — there is no upsert, the log is a history.
- **Reads are tolerant of missing rows, loud about corrupt ones.**
  :func:`latest_weather` returns None when the session exists but has no
  rows; a corrupt row (invalid JSON, or JSON that is not an object with
  string keys) raises :class:`~.errors.WeatherStoreError`.
- **Writes** — every mutation runs in one transaction (``with project.db:``),
  so a rejected save leaves no partial row behind.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from .errors import SessionNotFoundError, WeatherStoreError
from .project import Project

#: Source of an API poll (Open-Meteo current-weather).
SOURCE_OPEN_METEO = "open-meteo"
#: Source of a hand-entered row (the offline fallback).
SOURCE_MANUAL = "manual"
#: All valid ``source`` values.
SOURCES: tuple[str, ...] = (SOURCE_OPEN_METEO, SOURCE_MANUAL)

#: Columns selected for a :class:`WeatherRecord`, in field order.
_SELECT_SQL = "SELECT id, session_id, utc, source, fields_json FROM weather_log"


@dataclass(frozen=True)
class WeatherRecord:
    """One row of the ``weather_log`` table (weather-logging ticket 01).

    - ``id`` — the row id (INTEGER primary key);
    - ``session_id`` — the session the observation belongs to;
    - ``utc`` — the observation time as a UTC ISO-8601 string;
    - ``source`` — :data:`SOURCE_OPEN_METEO` or :data:`SOURCE_MANUAL`;
    - ``fields`` — the observed fields as a ``{name: value}`` dict (the JSON
      object of ``fields_json``).
    """

    id: int
    session_id: str
    utc: str
    source: str
    fields: dict[str, Any]


def _validate_utc(utc: Any) -> str:
    """Validate the observation timestamp: a non-empty ISO-8601 string
    (parseable by :meth:`datetime.datetime.fromisoformat`); returns it
    unchanged. Raises :class:`~.errors.WeatherStoreError`."""
    if not isinstance(utc, str) or not utc.strip():
        raise WeatherStoreError(f"utc must be a non-empty ISO-8601 string, got {utc!r}")
    try:
        parsed = datetime.fromisoformat(utc.strip())
    except ValueError:
        raise WeatherStoreError(f"utc is not an ISO-8601 timestamp: {utc!r}") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)  # naive -> UTC (documented choice)
    return utc


def _validate_fields(fields: Any) -> dict[str, Any]:
    """Validate the observed fields: a mapping of non-empty string names to
    JSON scalars (str / bool / int / finite float / None). Returns a plain
    dict copy. Raises :class:`TypeError` for a non-mapping, and
    :class:`~.errors.WeatherStoreError` for a bad key or value."""
    if not isinstance(fields, Mapping):
        raise TypeError(f"fields must be a mapping, got {fields!r}")
    result: dict[str, Any] = {}
    for key, value in fields.items():
        if not isinstance(key, str) or not key:
            raise WeatherStoreError(
                f"field names must be non-empty strings, got {key!r}"
            )
        if value is None or isinstance(value, (str, bool, int)):
            result[key] = value
        elif isinstance(value, float):
            if not math.isfinite(value):
                raise WeatherStoreError(f"field {key!r} must be finite, got {value!r}")
            result[key] = value
        else:
            raise WeatherStoreError(
                f"field {key!r} must be a JSON scalar (str/number/bool/None), got {value!r}"
            )
    return result


def _row_to_record(row: sqlite3.Row | tuple[Any, ...]) -> WeatherRecord:
    """Decode one ``weather_log`` row; a corrupt ``fields_json`` raises
    :class:`~.errors.WeatherStoreError`."""
    try:
        fields = json.loads(row[4])
    except (json.JSONDecodeError, TypeError) as exc:
        raise WeatherStoreError(
            f"corrupt weather_log row {row[0]}: invalid fields_json ({exc})"
        ) from exc
    if not isinstance(fields, dict) or not all(isinstance(k, str) for k in fields):
        raise WeatherStoreError(
            f"corrupt weather_log row {row[0]}: fields_json is not an object with string keys"
        )
    try:
        return WeatherRecord(
            id=int(row[0]),
            session_id=str(row[1]),
            utc=str(row[2]),
            source=str(row[3]),
            fields=fields,
        )
    except (TypeError, ValueError) as exc:
        raise WeatherStoreError(f"corrupt weather_log row {tuple(row)!r}: {exc}") from exc


def _require_session(project: Project, session_id: str) -> None:
    """Raise :class:`~.errors.SessionNotFoundError` when ``project`` has no
    session ``session_id`` (lookup semantics, like
    :func:`.quality.session_quality`)."""
    row = project.db.execute(
        "SELECT 1 FROM sessions WHERE id = ?", (session_id,)
    ).fetchone()
    if row is None:
        raise SessionNotFoundError(
            f"project {project.slug!r} has no session {session_id!r}"
        )


def log_weather(
    project: Project,
    session_id: str,
    utc: str,
    fields: Mapping[str, Any],
    *,
    source: str = SOURCE_OPEN_METEO,
) -> WeatherRecord:
    """Insert one weather observation of ``session_id`` into ``weather_log``
    and return it as a :class:`WeatherRecord`.

    All validation happens BEFORE anything is written; the session-exists
    check and the INSERT run in ONE transaction (``with project.db:``), so a
    rejected save leaves no partial row behind. Every call appends a NEW row
    (the log is append-only history).

    Raises :class:`TypeError` for a non-string ``session_id`` / non-mapping
    ``fields``, :class:`~.errors.WeatherStoreError` for a bad ``utc`` /
    ``source`` / field value, and :class:`~.errors.SessionNotFoundError` when
    the session does not exist.
    """
    if not isinstance(session_id, str):
        raise TypeError(f"session_id must be a string, got {session_id!r}")
    utc_value = _validate_utc(utc)
    if source not in SOURCES:
        raise WeatherStoreError(f"source must be one of {SOURCES}, got {source!r}")
    fields_value = _validate_fields(fields)
    payload = json.dumps(fields_value, sort_keys=True, allow_nan=False)
    with project.db:  # one transaction
        _require_session(project, session_id)
        cursor = project.db.execute(
            "INSERT INTO weather_log (session_id, utc, source, fields_json) "
            "VALUES (?, ?, ?, ?)",
            (session_id, utc_value, source, payload),
        )
        record_id = int(cursor.lastrowid)  # ty: ignore[invalid-argument-type]
    return WeatherRecord(
        id=record_id,
        session_id=session_id,
        utc=utc_value,
        source=source,
        fields=dict(fields_value),
    )


def weather_for_session(project: Project, session_id: str) -> tuple[WeatherRecord, ...]:
    """All weather rows of ``session_id`` ordered by ``utc`` (ties broken by
    row id) as a tuple of :class:`WeatherRecord`.

    Raises :class:`~.errors.SessionNotFoundError` when the project has no
    session with that id (a lookup, not a filter); a session that exists but
    has no rows yields an empty tuple. A corrupt row raises
    :class:`~.errors.WeatherStoreError`.
    """
    if not isinstance(session_id, str):
        raise TypeError(f"session_id must be a string, got {session_id!r}")
    _require_session(project, session_id)
    rows = project.db.execute(
        f"{_SELECT_SQL} WHERE session_id = ? ORDER BY utc, id", (session_id,)
    ).fetchall()
    return tuple(_row_to_record(row) for row in rows)


def latest_weather(project: Project, session_id: str) -> WeatherRecord | None:
    """The newest weather row of ``session_id`` (by ``utc``, ties by row id),
    or None when the session exists but has no rows yet.

    Raises :class:`~.errors.SessionNotFoundError` for an unknown session and
    :class:`~.errors.WeatherStoreError` for a corrupt row.
    """
    if not isinstance(session_id, str):
        raise TypeError(f"session_id must be a string, got {session_id!r}")
    _require_session(project, session_id)
    row = project.db.execute(
        f"{_SELECT_SQL} WHERE session_id = ? ORDER BY utc DESC, id DESC LIMIT 1",
        (session_id,),
    ).fetchone()
    return _row_to_record(row) if row is not None else None


def weather_log(project: Project) -> tuple[WeatherRecord, ...]:
    """Every weather row of the project ordered by ``utc`` (ties by row id),
    across all sessions, as a tuple of :class:`WeatherRecord`."""
    rows = project.db.execute(f"{_SELECT_SQL} ORDER BY utc, id").fetchall()
    return tuple(_row_to_record(row) for row in rows)
