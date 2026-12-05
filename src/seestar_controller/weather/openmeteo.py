"""Open-Meteo current-weather client + response parsing — pure, stdlib only.

Weather-logging ticket 01. The source is the Open-Meteo current-weather API
(:data:`API_BASE_URL`, free non-commercial tier, no API key — terms at
https://open-meteo.com/en/terms allow 10,000 calls/day, so a 5-minute poll =
288 calls/day is well inside the limit) queried at the DEFAULT LOCATION's
coordinates.

Module boundary: this package is pure Python — stdlib only (``urllib`` /
``json`` / ``datetime``), no GTK/PySide6, no :mod:`seestar_controller.link`,
no astropy — so it is covered by ``tests/test_pyside6_boundary.py`` and its
own ``tests/test_weather_boundary.py``. The default-location resolution
(``Site.from_settings`` / ``default_location_entry`` with the legacy
``site_*`` fallback) lives in :mod:`seestar_controller.visibility.site` and
needs astropy, so the Qt layer resolves the coordinates and passes plain
floats in here.

API:

- :func:`validate_coordinates` — lat/lon/elevation bounds check;
- :func:`build_current_url` — the request URL for one location (the
  ``current`` variables of :data:`CURRENT_VARIABLES`, wind in km/h,
  precipitation in mm, times in UTC);
- :func:`default_fetcher` — the real network fetch (``urllib.request``);
- :func:`fetch_current_json` — fetch + JSON-decode through an INJECTABLE
  fetcher (:data:`Fetcher`), so tests never touch the network;
- :func:`parse_current` — the response payload -> :class:`CurrentWeather`;
- :func:`fetch_current_weather` — the whole pipeline (validate -> url ->
  fetch -> parse) in one call;
- :func:`weather_code_description` — the WMO weather-code text for the UI.

Documented choices:

- **Injectable fetcher.** Every network touch goes through a
  :data:`Fetcher` (``(url, timeout_s) -> bytes``); the default is
  :func:`default_fetcher`. Tests inject a fake — no network in tests.
- **Network/JSON errors are wrapped.** :func:`default_fetcher` converts
  :class:`urllib.error.URLError` / :class:`OSError` / timeouts into
  :class:`~.errors.WeatherError`; a non-JSON or non-object payload raises
  :class:`~.errors.WeatherError` too, so callers catch ONE error type.
- **Parsing is strict about types, tolerant about missing fields.** Each
  known ``current`` variable is optional (missing/``null`` -> None in the
  :class:`CurrentWeather`); a present value must be a real number (bools
  rejected) — anything else is a corrupt response and raises
  :class:`~.errors.WeatherError`. ``weather_code`` becomes an ``int``,
  ``is_day`` a ``bool``.
- **The observation time.** The API is asked for ``timezone=UTC``, so
  ``current.time`` is UTC; it is parsed to an aware datetime and stored as a
  UTC ISO-8601 string with ``+00:00``. A missing/unparseable time yields
  ``utc=None`` and :func:`fetch_current_weather` falls back to the injected
  clock (default: now, UTC).
"""

from __future__ import annotations

import json
import math
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from .errors import WeatherError

#: Base URL of the Open-Meteo forecast API (free non-commercial tier, no API
#: key; terms https://open-meteo.com/en/terms — 10,000 calls/day free).
API_BASE_URL = "https://api.open-meteo.com/v1/forecast"

#: The ``current`` variables requested from the API (weather-logging ticket
#: 01): temperature, humidity, wind (+ gusts / direction), pressure, cloud
#: cover, precipitation, the WMO weather code and day/night.
CURRENT_VARIABLES: tuple[str, ...] = (
    "temperature_2m",
    "relative_humidity_2m",
    "apparent_temperature",
    "precipitation",
    "weather_code",
    "cloud_cover",
    "pressure_msl",
    "wind_speed_10m",
    "wind_direction_10m",
    "wind_gusts_10m",
    "is_day",
)

#: Default HTTP timeout (seconds) for one API call.
DEFAULT_TIMEOUT_S = 10.0

#: Latitude bounds, degrees (mirrored from
#: :mod:`seestar_controller.visibility.site` — kept in sync by hand, the pure
#: package cannot import it).
LATITUDE_MIN_DEG = -90.0
LATITUDE_MAX_DEG = 90.0
#: Longitude bounds, degrees (mirrored).
LONGITUDE_MIN_DEG = -180.0
LONGITUDE_MAX_DEG = 180.0
#: Elevation bounds, metres (mirrored).
ELEVATION_MIN_M = -500.0
ELEVATION_MAX_M = 9000.0

#: User-Agent sent with the request (Open-Meteo asks clients to identify).
USER_AGENT = "seestar-controller (weather-logging; +https://open-meteo.com)"

#: A fetcher: ``(url, timeout_s) -> raw response bytes``. Injectable so tests
#: never touch the network; the default is :func:`default_fetcher`.
Fetcher = Callable[[str, float], bytes]

#: A clock: returns the current time (aware or naive; naive is read as UTC).
Clock = Callable[[], datetime]


@dataclass(frozen=True)
class CurrentWeather:
    """One parsed Open-Meteo ``current`` block (weather-logging ticket 01).

    - ``utc`` — the observation time as a UTC ISO-8601 string with ``+00:00``
      (None when the payload carried no usable ``time`` and no clock was
      given to :func:`fetch_current_weather`);
    - one field per :data:`CURRENT_VARIABLES` entry, in API units (wind in
      km/h, precipitation in mm, pressure in hPa, …) — ``None`` when the API
      did not offer the variable. ``weather_code`` is an ``int``, ``is_day``
      a ``bool``.
    """

    utc: str | None
    temperature_2m: float | None = None
    relative_humidity_2m: float | None = None
    apparent_temperature: float | None = None
    precipitation: float | None = None
    weather_code: int | None = None
    cloud_cover: float | None = None
    pressure_msl: float | None = None
    wind_speed_10m: float | None = None
    wind_direction_10m: float | None = None
    wind_gusts_10m: float | None = None
    is_day: bool | None = None

    def to_fields(self) -> dict[str, Any]:
        """The offered variables as a flat ``{api_name: value}`` dict (None
        values omitted) — the shape stored in the ``weather_log`` row's
        ``fields_json`` (see :mod:`seestar_controller.store.weather`)."""
        fields: dict[str, Any] = {}
        for name in CURRENT_VARIABLES:
            value = getattr(self, name)
            if value is not None:
                fields[name] = value
        return fields


#: WMO weather interpretation codes (the ``weather_code`` the API reports) ->
#: short human text, used for the Observe-tab readout. Source: Open-Meteo's
#: documented code table.
_WMO_CODE_TEXT: dict[int, str] = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Drizzle",
    55: "Dense drizzle",
    56: "Light freezing drizzle",
    57: "Freezing drizzle",
    61: "Light rain",
    63: "Rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Freezing rain",
    71: "Light snow",
    73: "Snow",
    75: "Heavy snow",
    77: "Snow grains",
    80: "Light showers",
    81: "Showers",
    82: "Heavy showers",
    85: "Light snow showers",
    86: "Snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm, light hail",
    99: "Thunderstorm, heavy hail",
}


def weather_code_description(code: Any) -> str:
    """The human text for a WMO ``weather_code`` ("—" when unknown/None)."""
    if code is None:
        return "—"
    try:
        return _WMO_CODE_TEXT.get(int(code), f"code {code}")
    except (TypeError, ValueError):
        return "—"


def _as_finite_float(value: Any, name: str) -> float:
    """Coerce ``value`` to a finite float; bools and non-numbers raise
    :class:`WeatherError`. Numeric STRINGS are accepted too (the settings
    dict stores strings — same coercion as
    :meth:`seestar_controller.visibility.site.Site.from_settings`)."""
    if isinstance(value, bool):
        raise WeatherError(f"{name} must be a number, got {value!r}")
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            raise WeatherError(f"{name} must be a number, got {value!r}") from None
    if not isinstance(value, (int, float)):
        raise WeatherError(f"{name} must be a number, got {value!r}")
    result = float(value)
    if not math.isfinite(result):
        raise WeatherError(f"{name} must be finite, got {value!r}")
    return result


def validate_coordinates(
    latitude: Any, longitude: Any, elevation_m: Any = 0.0
) -> tuple[float, float, float]:
    """Validate the location coordinates and return them as floats
    ``(latitude, longitude, elevation_m)``.

    Bounds: latitude ``[-90, 90]`` deg, longitude ``[-180, 180]`` deg,
    elevation ``[-500, 9000]`` m (mirrored from
    :mod:`seestar_controller.visibility.site`); all must be finite numbers
    (bools rejected). Violations raise :class:`WeatherError` with the field
    and value in the message.
    """
    latitude_f = _as_finite_float(latitude, "latitude")
    longitude_f = _as_finite_float(longitude, "longitude")
    elevation_f = _as_finite_float(elevation_m, "elevation_m")
    if not LATITUDE_MIN_DEG <= latitude_f <= LATITUDE_MAX_DEG:
        raise WeatherError(
            f"latitude must be in [{LATITUDE_MIN_DEG}, {LATITUDE_MAX_DEG}] deg, got {latitude!r}"
        )
    if not LONGITUDE_MIN_DEG <= longitude_f <= LONGITUDE_MAX_DEG:
        raise WeatherError(
            f"longitude must be in [{LONGITUDE_MIN_DEG}, {LONGITUDE_MAX_DEG}] deg, "
            f"got {longitude!r}"
        )
    if not ELEVATION_MIN_M <= elevation_f <= ELEVATION_MAX_M:
        raise WeatherError(
            f"elevation_m must be in [{ELEVATION_MIN_M}, {ELEVATION_MAX_M}] m, got {elevation_m!r}"
        )
    return latitude_f, longitude_f, elevation_f


def build_current_url(latitude: Any, longitude: Any, elevation_m: Any = 0.0) -> str:
    """The Open-Meteo current-weather request URL for one location.

    Asks for exactly the :data:`CURRENT_VARIABLES` with wind in km/h,
    precipitation in mm and times in UTC, so the parsed ``current.time`` is
    already UTC. Coordinates are validated first (see
    :func:`validate_coordinates`).
    """
    latitude_f, longitude_f, elevation_f = validate_coordinates(
        latitude, longitude, elevation_m
    )
    query = urllib.parse.urlencode(
        {
            "latitude": f"{latitude_f:.6f}",
            "longitude": f"{longitude_f:.6f}",
            "elevation": f"{elevation_f:.3f}",
            "current": ",".join(CURRENT_VARIABLES),
            "wind_speed_unit": "kmh",
            "precipitation_unit": "mm",
            "timezone": "UTC",
        }
    )
    return f"{API_BASE_URL}?{query}"


def default_fetcher(url: str, timeout_s: float = DEFAULT_TIMEOUT_S) -> bytes:
    """The real network fetch: GET ``url`` via :mod:`urllib.request` with a
    ``User-Agent`` header and the given timeout; returns the raw body bytes.

    Every :class:`urllib.error.URLError` (HTTP errors included),
    :class:`OSError` and timeout is wrapped into :class:`WeatherError`, so
    callers catch one error type (offline machines land here too — the manual
    entry fallback of the Observe tab covers that path).
    """
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            return response.read()
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise WeatherError(f"weather fetch failed for {url}: {exc}") from exc


def fetch_current_json(
    url: str,
    *,
    fetcher: Fetcher | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> dict[str, Any]:
    """Fetch ``url`` through ``fetcher`` (default :func:`default_fetcher`) and
    JSON-decode the body; the payload must be a JSON object, else
    :class:`WeatherError`. Fetcher exceptions are wrapped into
    :class:`WeatherError` as well — no raw network error escapes.
    """
    fetch = fetcher if fetcher is not None else default_fetcher
    try:
        raw = fetch(url, timeout_s)
    except WeatherError:
        raise
    except Exception as exc:  # the injected fetcher's own failure — wrap it
        raise WeatherError(f"weather fetch failed for {url}: {exc}") from exc
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        raise WeatherError(f"weather response of {url} is not JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise WeatherError(
            f"weather response of {url} is not a JSON object: {type(payload).__name__}"
        )
    return payload


def _parse_utc_time(value: Any) -> str | None:
    """Parse the API's ``current.time`` (``"2026-11-20T22:15"``, UTC because
    ``timezone=UTC`` was requested) into a UTC ISO-8601 string with
    ``+00:00``; None when missing/unparseable."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)  # naive -> UTC (documented choice)
    return parsed.astimezone(UTC).isoformat(timespec="seconds")


def parse_current(payload: Mapping[str, Any]) -> CurrentWeather:
    """Parse an Open-Meteo response ``payload`` into a :class:`CurrentWeather`.

    The ``current`` block must be a mapping (missing/empty/non-mapping raises
    :class:`WeatherError` — a payload without it is not a current-weather
    response); each :data:`CURRENT_VARIABLES` entry is optional but, when
    present, must be a real number (``weather_code`` -> ``int``, ``is_day``
    -> ``bool``). The observation time is parsed from ``current.time``
    (UTC ISO-8601, see :func:`_parse_utc_time`); ``utc`` is None when absent.
    """
    if not isinstance(payload, Mapping):
        raise WeatherError(f"weather payload must be a mapping, got {payload!r}")
    current = payload.get("current")
    if not isinstance(current, Mapping):
        raise WeatherError(
            f"weather payload has no 'current' object: keys {sorted(payload)!r}"
        )
    values: dict[str, Any] = {"utc": _parse_utc_time(current.get("time"))}
    for name in CURRENT_VARIABLES:
        value = current.get(name)
        if value is None:
            values[name] = None
        elif name == "weather_code":
            values[name] = int(_as_finite_float(value, name))
        elif name == "is_day":
            if isinstance(value, bool):
                values[name] = value
            else:
                values[name] = bool(int(_as_finite_float(value, name)))
        else:
            values[name] = _as_finite_float(value, name)
    return CurrentWeather(**values)


def _default_clock() -> datetime:
    return datetime.now(UTC)


def fetch_current_weather(
    latitude: Any,
    longitude: Any,
    *,
    elevation_m: Any = 0.0,
    fetcher: Fetcher | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    clock: Clock | None = None,
) -> CurrentWeather:
    """The whole pipeline: validate the coordinates, build the URL (see
    :func:`build_current_url`), fetch + parse (see :func:`fetch_current_json`
    / :func:`parse_current`) and return the :class:`CurrentWeather`.

    When the payload carries no usable observation time, ``utc`` falls back
    to ``clock()`` (default: now, UTC) formatted like :func:`_parse_utc_time`.
    """
    url = build_current_url(latitude, longitude, elevation_m)
    payload = fetch_current_json(url, fetcher=fetcher, timeout_s=timeout_s)
    weather = parse_current(payload)
    if weather.utc is None:
        now = (clock or _default_clock)()
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        weather = CurrentWeather(
            utc=now.astimezone(UTC).isoformat(timespec="seconds"), **weather.to_fields()
        )
    return weather
