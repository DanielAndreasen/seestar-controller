"""Session weather-logging coordinator — pure (stdlib + :mod:`.store` only).

Weather-logging ticket 01. :class:`WeatherLogger` ties the Open-Meteo client
(:mod:`.openmeteo`, injectable fetcher — no network in tests) to the
``weather_log`` table of a project (:mod:`seestar_controller.store.weather`)
and implements the polling cadence: while a session is open, the Qt Observe
tab re-arms a 5-minute timer and calls :meth:`WeatherLogger.maybe_poll`;
:meth:`WeatherLogger.poll_now` forces a sample (the "Log now" button) and
:meth:`WeatherLogger.log_manual` is the offline/manual-entry fallback.

Module boundary: pure Python — stdlib plus :mod:`seestar_controller.store`
only (no GTK/PySide6, no link, no ui, no astropy — the location coordinates
are plain floats passed in by the caller, resolved from the settings by the
Qt layer via :meth:`seestar_controller.visibility.site.Site.from_settings`).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from seestar_controller.store.project import Project
from seestar_controller.store.sessions import get_open_session
from seestar_controller.store.weather import (
    SOURCE_MANUAL,
    SOURCE_OPEN_METEO,
    WeatherRecord,
    latest_weather,
    log_weather,
)

from .openmeteo import (
    Clock,
    CurrentWeather,
    Fetcher,
    fetch_current_weather,
)

#: Default poll interval (seconds) while a session is open: 5 minutes =
#: 288 calls/day against Open-Meteo's free 10,000 calls/day tier
#: (https://open-meteo.com/en/terms).
WEATHER_POLL_INTERVAL_S = 300.0


def _default_clock() -> datetime:
    return datetime.now(UTC)


def _utc_iso(dt: datetime) -> str:
    """Format ``dt`` as a UTC ISO-8601 string with ``+00:00`` (naive is read
    as UTC — same documented choice as the store)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat(timespec="seconds")


def _parse_utc(utc: str) -> datetime:
    """Parse a stored UTC ISO-8601 string back to an aware UTC datetime."""
    parsed = datetime.fromisoformat(utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


class WeatherLogger:
    """Logs the weather of a project's sessions into ``weather_log``.

    - ``project`` — the open :class:`~seestar_controller.store.project.Project`
      handle whose db receives the rows;
    - ``fetcher`` — the injectable Open-Meteo fetcher (default: the real
      urllib fetch — tests inject a fake, no network);
    - ``clock`` — the clock for timestamps and the cadence (default: now UTC;
      tests inject a frozen clock);
    - ``interval_s`` — the poll cadence in seconds (default
      :data:`WEATHER_POLL_INTERVAL_S` = 5 min).

    All methods are SYNCHRONOUS and blocking (the network fetch blocks) — the
    Qt view runs them on a worker thread and marshals the outcome back.
    """

    def __init__(
        self,
        project: Project,
        *,
        fetcher: Fetcher | None = None,
        clock: Clock | None = None,
        interval_s: float = WEATHER_POLL_INTERVAL_S,
    ) -> None:
        self.project = project
        self._fetcher = fetcher
        self._clock = clock or _default_clock
        self._interval_s = float(interval_s)

    def open_session_id(self) -> str | None:
        """The project's currently open session id (``ended_at IS NULL``), or
        None — the session-open state that drives the polling."""
        session = get_open_session(self.project)
        return session.id if session is not None else None

    def fetch_now(
        self, latitude: Any, longitude: Any, *, elevation_m: Any = 0.0
    ) -> CurrentWeather:
        """The NETWORK half of a poll: fetch + parse the current weather at
        the location (blocking). No db access, so it is safe to run on a
        worker thread — the sqlite connection of ``project`` is thread-affine
        (``check_same_thread=True``, the same constraint the other controllers
        handle with their ``_call_store``), which is why the db half
        (:meth:`log_sample`) is a separate method."""
        return fetch_current_weather(
            latitude,
            longitude,
            elevation_m=elevation_m,
            fetcher=self._fetcher,
            clock=self._clock,
        )

    def log_sample(
        self, session_id: str, weather: CurrentWeather, *, utc: str | None = None
    ) -> WeatherRecord:
        """The STORE half of a poll: log a parsed sample into ``weather_log``
        (``source='open-meteo'``). A db write — must run on the db-owning
        thread (the Qt view marshals it onto the main thread). ``utc``
        overrides the observation time (default: the sample's ``utc``, falling
        back to the clock)."""
        return log_weather(
            self.project,
            session_id,
            utc if utc is not None else (weather.utc or _utc_iso(self._clock())),
            weather.to_fields(),
            source=SOURCE_OPEN_METEO,
        )

    def due(self, session_id: str, now: datetime | None = None) -> bool:
        """The cadence check alone (a db read — db-owning thread): True when
        the session has no ``weather_log`` row yet, or its newest row is at
        least ``interval_s`` old."""
        last = latest_weather(self.project, session_id)
        if last is None:
            return True
        moment = now if now is not None else self._clock()
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        elapsed = (moment.astimezone(UTC) - _parse_utc(last.utc)).total_seconds()
        return elapsed >= self._interval_s

    def poll_now(
        self,
        session_id: str,
        latitude: Any,
        longitude: Any,
        *,
        elevation_m: Any = 0.0,
        utc: str | None = None,
    ) -> tuple[WeatherRecord, CurrentWeather]:
        """Fetch the current weather at the location NOW and log it into
        ``weather_log`` (``source='open-meteo'``); returns the stored
        :class:`~seestar_controller.store.weather.WeatherRecord` and the
        parsed :class:`~.openmeteo.CurrentWeather`.

        Single-threaded convenience (= :meth:`fetch_now` + :meth:`log_sample`)
        — call on the db-owning thread, like every store access. ``utc``
        overrides the observation time. The session must exist —
        :class:`~seestar_controller.store.errors.SessionNotFoundError` is
        raised otherwise (the row is written in one transaction).
        """
        weather = self.fetch_now(latitude, longitude, elevation_m=elevation_m)
        return self.log_sample(session_id, weather, utc=utc), weather

    def maybe_poll(
        self,
        session_id: str,
        latitude: Any,
        longitude: Any,
        *,
        elevation_m: Any = 0.0,
        now: datetime | None = None,
    ) -> tuple[WeatherRecord, CurrentWeather] | None:
        """Poll only when DUE under the cadence (see :meth:`due`): returns
        None (and fetches nothing) when the session's latest ``weather_log``
        row is younger than ``interval_s``; otherwise polls now and returns
        the ``(record, weather)`` pair. Single-threaded, like
        :meth:`poll_now`."""
        if not self.due(session_id, now=now):
            return None
        return self.poll_now(session_id, latitude, longitude, elevation_m=elevation_m)

    def log_manual(
        self,
        session_id: str,
        fields: Mapping[str, Any],
        *,
        utc: str | None = None,
    ) -> WeatherRecord:
        """The manual-entry fallback (offline): log hand-entered ``fields``
        (``{name: value}``) into ``weather_log`` with ``source='manual'`` and
        return the stored record. ``utc`` defaults to the clock.
        """
        return log_weather(
            self.project,
            session_id,
            utc if utc is not None else _utc_iso(self._clock()),
            dict(fields),
            source=SOURCE_MANUAL,
        )

    def latest(self, session_id: str) -> WeatherRecord | None:
        """The session's newest ``weather_log`` row, or None."""
        return latest_weather(self.project, session_id)
