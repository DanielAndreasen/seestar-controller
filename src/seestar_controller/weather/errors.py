"""Error of the pure weather package (weather-logging ticket 01)."""


class WeatherError(ValueError):
    """A weather input or fetch/parse failure — a :class:`ValueError` with a
    clear message: invalid coordinates, an unreachable/failed Open-Meteo
    call (wrapped from :mod:`urllib` errors), a non-JSON response, or a
    malformed ``current`` block (see :mod:`.openmeteo`)."""
