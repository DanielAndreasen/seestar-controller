"""Meteorological observations for the Observe tab (weather-logging ticket 01).

Pure Python (module boundary per ``.scratch/project-store/spec.md`` /
``tests/test_pyside6_boundary.py``): stdlib + :mod:`seestar_controller.store`
only — no GTK/PySide6, no link, no ui, no astropy.

- :mod:`.errors` — :class:`~.errors.WeatherError`;
- :mod:`.openmeteo` — the Open-Meteo current-weather client (stdlib
  :mod:`urllib`, INJECTABLE fetcher so tests never touch the network) and
  response parsing: :class:`~.openmeteo.CurrentWeather`,
  :func:`~.openmeteo.build_current_url`, :func:`~.openmeteo.fetch_current_weather`,
  :func:`~.openmeteo.parse_current`, :func:`~.openmeteo.weather_code_description`,
  the constants :data:`~.openmeteo.API_BASE_URL`,
  :data:`~.openmeteo.CURRENT_VARIABLES`, :data:`~.openmeteo.DEFAULT_TIMEOUT_S`;
- :mod:`.logger` — :class:`~.logger.WeatherLogger`, the synchronous
  poll/log coordinator over a project's sessions (5-minute cadence
  :data:`~.logger.WEATHER_POLL_INTERVAL_S`, manual-entry fallback), writing
  the ``weather_log`` table via :mod:`seestar_controller.store.weather`.

The Qt Observe tab (:mod:`seestar_controller.qt.observe_view`) drives the
logger on a worker thread, resolves the default location's coordinates from
the settings (:meth:`seestar_controller.visibility.site.Site.from_settings`),
and shows the live readout.
"""

from .errors import WeatherError
from .logger import WEATHER_POLL_INTERVAL_S, WeatherLogger
from .openmeteo import (
    API_BASE_URL,
    CURRENT_VARIABLES,
    DEFAULT_TIMEOUT_S,
    LATITUDE_MAX_DEG,
    LATITUDE_MIN_DEG,
    LONGITUDE_MAX_DEG,
    LONGITUDE_MIN_DEG,
    USER_AGENT,
    CurrentWeather,
    Fetcher,
    build_current_url,
    default_fetcher,
    fetch_current_json,
    fetch_current_weather,
    parse_current,
    validate_coordinates,
    weather_code_description,
)

__all__ = [
    "API_BASE_URL",
    "CURRENT_VARIABLES",
    "DEFAULT_TIMEOUT_S",
    "LATITUDE_MAX_DEG",
    "LATITUDE_MIN_DEG",
    "LONGITUDE_MAX_DEG",
    "LONGITUDE_MIN_DEG",
    "USER_AGENT",
    "WEATHER_POLL_INTERVAL_S",
    "CurrentWeather",
    "Fetcher",
    "WeatherError",
    "WeatherLogger",
    "build_current_url",
    "default_fetcher",
    "fetch_current_json",
    "fetch_current_weather",
    "parse_current",
    "validate_coordinates",
    "weather_code_description",
]
