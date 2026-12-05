"""Pure weather package — Open-Meteo client/parsing + session logger, no network.

Covers :mod:`seestar_controller.weather` (weather-logging ticket 01): URL
building, coordinate validation, response parsing (full/partial/corrupt
payloads), the INJECTABLE fetcher (fake fetchers only — the suite never
touches the network; a failing fetcher is the offline path), the WMO code
text, and the :class:`~seestar_controller.weather.WeatherLogger` cadence
(5-min ``maybe_poll``), forced ``poll_now`` and ``log_manual`` against a real
tmp project db.
"""

import json
from datetime import UTC, datetime, timedelta

import pytest

from seestar_controller.store import (
    SessionNotFoundError,
    create_project,
    latest_weather,
    start_session,
    weather_for_session,
)
from seestar_controller.weather import (
    API_BASE_URL,
    CURRENT_VARIABLES,
    WEATHER_POLL_INTERVAL_S,
    WeatherError,
    WeatherLogger,
    build_current_url,
    fetch_current_json,
    fetch_current_weather,
    parse_current,
    validate_coordinates,
    weather_code_description,
)

T0 = datetime(2026, 11, 20, 22, 0, 0, tzinfo=UTC)

#: A realistic Open-Meteo current-weather payload (timezone=UTC requested).
SAMPLE_PAYLOAD = {
    "latitude": 52.0,
    "longitude": 13.4,
    "elevation": 50.0,
    "current": {
        "time": "2026-11-20T22:00",
        "interval": 900,
        "temperature_2m": 3.5,
        "relative_humidity_2m": 81,
        "apparent_temperature": 0.9,
        "precipitation": 0.0,
        "weather_code": 3,
        "cloud_cover": 100,
        "pressure_msl": 1002.4,
        "wind_speed_10m": 12.1,
        "wind_direction_10m": 240,
        "wind_gusts_10m": 25.3,
        "is_day": 0,
    },
    "current_units": {"temperature_2m": "°C", "wind_speed_10m": "km/h"},
}


def fake_fetcher(payload, calls: list | None = None):
    """A fetcher returning ``payload`` (a dict -> JSON-encoded) as bytes and
    recording the requested urls."""

    def fetch(url: str, timeout_s: float) -> bytes:
        if calls is not None:
            calls.append((url, timeout_s))
        return json.dumps(payload).encode("utf-8")

    return fetch


@pytest.fixture()
def root(tmp_path):
    return tmp_path / "projects"


@pytest.fixture()
def project(root):
    p = create_project("M 42", root=root)
    yield p
    p.close()


# --- coordinates + URL -----------------------------------------------------------------


def test_validate_coordinates_accepts_bounds_and_returns_floats():
    assert validate_coordinates("52.0", 13.4, "50") == (52.0, 13.4, 50.0)
    assert validate_coordinates(-90, -180, -500) == (-90.0, -180.0, -500.0)
    assert validate_coordinates(90, 180, 9000) == (90.0, 180.0, 9000.0)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"latitude": 91, "longitude": 0},
        {"latitude": -90.1, "longitude": 0},
        {"latitude": 0, "longitude": 180.1},
        {"latitude": 0, "longitude": -181},
        {"latitude": 0, "longitude": 0, "elevation_m": 9001},
        {"latitude": 0, "longitude": 0, "elevation_m": -501},
        {"latitude": "abc", "longitude": 0},
        {"latitude": True, "longitude": 0},
        {"latitude": float("nan"), "longitude": 0},
        {"latitude": float("inf"), "longitude": 0},
    ],
)
def test_validate_coordinates_rejects_bad_values(kwargs):
    with pytest.raises(WeatherError):
        validate_coordinates(**kwargs)


def test_build_current_url_requests_the_current_variables_in_utc_kmh_mm():
    url = build_current_url(52.0, 13.4, 50)
    assert url.startswith(API_BASE_URL + "?")
    assert "latitude=52.000000" in url
    assert "longitude=13.400000" in url
    assert "elevation=50.000" in url
    for variable in CURRENT_VARIABLES:
        assert variable in url
    assert "wind_speed_unit=kmh" in url
    assert "precipitation_unit=mm" in url
    assert "timezone=UTC" in url


def test_build_current_url_rejects_bad_coordinates():
    with pytest.raises(WeatherError, match="latitude"):
        build_current_url(123.0, 0.0)


# --- parsing ---------------------------------------------------------------------------


def test_parse_current_full_payload():
    weather = parse_current(SAMPLE_PAYLOAD)
    assert weather.utc == "2026-11-20T22:00:00+00:00"
    assert weather.temperature_2m == 3.5
    assert weather.relative_humidity_2m == 81.0
    assert weather.wind_speed_10m == 12.1
    assert weather.wind_direction_10m == 240.0
    assert weather.wind_gusts_10m == 25.3
    assert weather.pressure_msl == 1002.4
    assert weather.cloud_cover == 100.0
    assert weather.precipitation == 0.0
    assert weather.weather_code == 3
    assert weather.is_day is False
    fields = weather.to_fields()
    assert fields["weather_code"] == 3
    assert fields["is_day"] is False
    assert set(fields) == set(CURRENT_VARIABLES)


def test_parse_current_tolerates_missing_fields_and_nulls():
    weather = parse_current({"current": {"time": "2026-11-20T22:00", "temperature_2m": 3.5, "wind_speed_10m": None}})
    assert weather.temperature_2m == 3.5
    assert weather.wind_speed_10m is None
    assert weather.relative_humidity_2m is None
    assert weather.to_fields() == {"temperature_2m": 3.5}


def test_parse_current_missing_time_gives_utc_none():
    assert parse_current({"current": {"temperature_2m": 1.0}}).utc is None


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"current": None},
        {"current": []},
        {"current": {"temperature_2m": "warm"}},
        {"current": {"temperature_2m": True}},
        {"current": {"wind_speed_10m": float("nan")}},
        {"current": {"weather_code": "storm"}},
        ["not", "a", "mapping"],
    ],
)
def test_parse_current_rejects_corrupt_payloads(payload):
    with pytest.raises(WeatherError):
        parse_current(payload)


def test_weather_code_description():
    assert weather_code_description(0) == "Clear sky"
    assert weather_code_description(95) == "Thunderstorm"
    assert weather_code_description(999) == "code 999"
    assert weather_code_description(None) == "—"


# --- fetching (injectable fetcher — no network) ------------------------------------------


def test_fetch_current_json_uses_the_injected_fetcher():
    calls: list = []
    payload = fetch_current_json(
        "https://example.test/x", fetcher=fake_fetcher(SAMPLE_PAYLOAD, calls), timeout_s=3.0
    )
    assert payload == SAMPLE_PAYLOAD
    assert calls == [("https://example.test/x", 3.0)]


def test_fetch_current_json_wraps_fetcher_failures_and_bad_json():
    def boom(url, timeout_s):
        raise OSError("offline")

    with pytest.raises(WeatherError, match="weather fetch failed"):
        fetch_current_json("https://example.test/x", fetcher=boom)
    with pytest.raises(WeatherError, match="not JSON"):
        fetch_current_json("https://example.test/x", fetcher=lambda u, t: b"<html>")
    with pytest.raises(WeatherError, match="not a JSON object"):
        fetch_current_json("https://example.test/x", fetcher=lambda u, t: b"[1, 2]")


def test_fetch_current_weather_pipeline_with_fake_fetcher():
    calls: list = []
    weather = fetch_current_weather(
        52.0, 13.4, elevation_m=50, fetcher=fake_fetcher(SAMPLE_PAYLOAD, calls)
    )
    assert weather.utc == "2026-11-20T22:00:00+00:00"
    assert weather.temperature_2m == 3.5
    (url, timeout_s) = calls[0]
    assert "latitude=52.000000" in url and timeout_s > 0


def test_fetch_current_weather_falls_back_to_the_clock_when_time_missing():
    payload = {"current": {"temperature_2m": 1.0}}
    weather = fetch_current_weather(
        52.0, 13.4, fetcher=fake_fetcher(payload), clock=lambda: T0
    )
    assert weather.utc == "2026-11-20T22:00:00+00:00"


def test_fetch_current_weather_offline_raises_weather_error():
    def offline(url, timeout_s):
        raise WeatherError("weather fetch failed: offline")

    with pytest.raises(WeatherError):
        fetch_current_weather(52.0, 13.4, fetcher=offline)


# --- the session logger (cadence, forced poll, manual entry) ------------------------------


def test_logger_poll_now_logs_an_openmeteo_row(project):
    session_id = start_session(project, clock=lambda: T0)
    logger = WeatherLogger(project, fetcher=fake_fetcher(SAMPLE_PAYLOAD), clock=lambda: T0)
    record, weather = logger.poll_now(session_id, 52.0, 13.4, elevation_m=50)
    assert record.source == "open-meteo"
    assert record.session_id == session_id
    assert record.utc == "2026-11-20T22:00:00+00:00"
    assert record.fields["wind_speed_10m"] == 12.1
    assert weather.temperature_2m == 3.5
    assert latest_weather(project, session_id) == record


def test_logger_poll_now_rejects_an_unknown_session(project):
    logger = WeatherLogger(project, fetcher=fake_fetcher(SAMPLE_PAYLOAD), clock=lambda: T0)
    with pytest.raises(SessionNotFoundError):
        logger.poll_now("no-such-session", 52.0, 13.4)


def test_logger_maybe_poll_cadence(project):
    """The cadence trigger: the first poll of a session happens immediately;
    a second call within the 5-minute interval fetches NOTHING; after the
    interval it polls again."""
    session_id = start_session(project, clock=lambda: T0)
    calls: list = []
    now = T0
    logger = WeatherLogger(
        project, fetcher=fake_fetcher(SAMPLE_PAYLOAD, calls), clock=lambda: now
    )
    assert WEATHER_POLL_INTERVAL_S == 300.0
    # first sample of the session: due immediately
    assert logger.maybe_poll(session_id, 52.0, 13.4) is not None
    assert len(calls) == 1
    # 4 minutes later: not due
    now = T0 + timedelta(seconds=299)
    assert logger.maybe_poll(session_id, 52.0, 13.4) is None
    assert len(calls) == 1
    # 5 minutes after the last sample: due again
    now = T0 + timedelta(seconds=300)
    assert logger.maybe_poll(session_id, 52.0, 13.4) is not None
    assert len(calls) == 2
    assert len(weather_for_session(project, session_id)) == 2


def test_logger_maybe_poll_uses_the_stored_row_time_not_the_clock_drift(project):
    session_id = start_session(project, clock=lambda: T0)
    logger = WeatherLogger(project, fetcher=fake_fetcher(SAMPLE_PAYLOAD), clock=lambda: T0)
    logger.poll_now(session_id, 52.0, 13.4)  # logs the API time 22:00
    # the stored row is 22:00 (the API time); 4 min later -> not due
    result = logger.maybe_poll(session_id, 52.0, 13.4, now=T0 + timedelta(seconds=240))
    assert result is None


def test_logger_log_manual_is_the_offline_fallback(project):
    session_id = start_session(project, clock=lambda: T0)
    logger = WeatherLogger(project, fetcher=None, clock=lambda: T0)
    record = logger.log_manual(session_id, {"temperature_2m": -1.5, "relative_humidity_2m": 90})
    assert record.source == "manual"
    assert record.utc == "2026-11-20T22:00:00+00:00"
    assert record.fields == {"temperature_2m": -1.5, "relative_humidity_2m": 90.0}
    assert logger.latest(session_id) == record


def test_logger_open_session_id_drives_the_poll(project):
    logger = WeatherLogger(project, fetcher=fake_fetcher(SAMPLE_PAYLOAD), clock=lambda: T0)
    assert logger.open_session_id() is None
    session_id = start_session(project, clock=lambda: T0)
    assert logger.open_session_id() == session_id


def test_logger_offline_fetch_logs_nothing(project):
    """The offline path: a failing fetcher raises and leaves the log empty —
    the manual-entry fallback covers it."""
    session_id = start_session(project, clock=lambda: T0)

    def offline(url, timeout_s):
        raise OSError("no route to host")

    logger = WeatherLogger(project, fetcher=offline, clock=lambda: T0)
    with pytest.raises(WeatherError, match="weather fetch failed"):
        logger.poll_now(session_id, 52.0, 13.4)
    assert weather_for_session(project, session_id) == ()
    record = logger.log_manual(session_id, {"temperature_2m": 2.0})
    assert weather_for_session(project, session_id) == (record,)
