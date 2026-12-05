"""Pure-Python app state + navigation controller for the ui shell.

This is the PURE layer of :mod:`seestar_controller.ui` (the two-layer split
required by ``.scratch/ui-shell/spec.md``): **no ``gi`` import anywhere in
this module** — stdlib only — so it is fully unit-testable headless (the
sandbox has no GTK, see docs/wiki/assumptions.md; a subprocess test enforces
the boundary). The widget layer (:mod:`seestar_controller.qt`, :mod:`seestar_controller.qt`) imports ``PySide6``
at module top and is never imported by this module or by the package
``__init__`` eagerly.

What lives here:

- the six views as an ordered list of :class:`View` (id, title) —
  Observe, Enhance, Photometry, Lightcurve, H-R diagram, Projects — and navigation:
  :meth:`AppState.select_view` validates the id and raises
  :class:`UnknownViewError` on anything else;
- window geometry (width/height/x/y) with validation;
- the dark-theme flag (default :data:`DEFAULT_DARK_THEME` = ``True`` —
  night-time use must not blind the user);
- the settings dict (``scope_ip``, ``key_path``, ``project_root``,
  ``last_project``, ``photometry_comp_search_radius_deg``, and the observing
  site ``site_latitude`` / ``site_longitude`` / ``site_elevation_m`` /
  ``site_timezone`` used by the visibility planner) with defaults +
  validation. ``project_root`` defaults to **unset** (``""`` — projects-view
  ticket 02): the project controller then falls back to the store default
  (:func:`seestar_controller.store.default_project_root`, i.e.
  ``SEESTAR_PROJECT_ROOT`` > ``~/SeestarProjects/``, created on demand), so a
  fresh install never hard-errors on a not-yet-existing default root. The
  site keys likewise default to unset (``""`` — no sane default location;
  ``site_timezone`` defaults to ``"UTC"``); since visibility-planner issue 03
  they are editable in the settings dialog's "Observing site" group (see
  :data:`EDITABLE_SETTINGS_KEYS` / :data:`SITE_SETTINGS_KEYS`);
- persistence: one JSON file at ``~/.config/seestar-controller/settings.json``
  (the app config dir — the same dir as the PEM key and the protocol log;
  re-declared here because this package must not import
  :mod:`seestar_controller.link`), overridable with the
  ``SEESTAR_SETTINGS_PATH`` environment variable — the same
  explicit-arg > env-var > default precedence as ``SEESTAR_KEY_PATH`` /
  ``SEESTAR_CACHE_DIR`` / ``SEESTAR_PROJECT_ROOT``.

On-disk shape (``schema_version`` :data:`SETTINGS_SCHEMA_VERSION`)::

    {
      "schema_version": 1,
      "current_view": "observe",
      "dark_theme": true,
      "window": {"width": 1280, "height": 800, "x": null, "y": null},
      "settings": {
        "scope_ip": "",                                  # unset placeholder
        "key_path": "/home/.../.config/seestar-controller/key.pem",
        "project_root": "",                              # unset -> store default (projects-view 02)
        "last_project": "",                              # unset placeholder (projects-view 01)
        "photometry_comp_search_radius_deg": "0.5",      # catalog-assist cone radius (issue 08: ~S50 FOV)
        "site_latitude": "",                             # unset -> no default location (visibility 01)
        "site_longitude": "",                            # unset -> no default location (visibility 01)
        "site_elevation_m": "",                          # unset -> 0 m (visibility 01)
        "site_timezone": "UTC"                           # IANA name of the night date (visibility 01)
      }
    }

Robustness (documented choice): :meth:`AppState.load` NEVER raises for a
missing, unreadable, corrupt, or wrongly-shaped settings file — every field
falls back to its default independently, so a corrupt file yields defaults
and no crash. Writes are atomic (temp file in the same dir + fsync +
:func:`os.replace`, the same pattern as ``catalog/cache.py`` and
``link/frames.py`` — re-declared here because this package must not import
them), so a crash never leaves a partial settings file and no ``*.tmp``
leftover survives a failed write.
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

#: Config dir of the app — the same dir as the PEM key and the protocol log
#: (``seestar_controller.link.keys`` / ``link.protocol_log`` use the same
#: default; re-declared here because this package must not import link).
DEFAULT_CONFIG_DIR = Path.home() / ".config" / "seestar-controller"

#: File name of the UI settings inside the config dir.
SETTINGS_FILE_NAME = "settings.json"

#: Environment variable that overrides the default settings path (same
#: explicit-arg > env-var > default precedence as the key path / cache dir).
SETTINGS_PATH_ENV_VAR = "SEESTAR_SETTINGS_PATH"

#: Version of the on-disk settings schema; a file with any other version is
#: treated as corrupt and falls back to defaults.
SETTINGS_SCHEMA_VERSION = 1

#: Default PEM key path mirrored into the settings defaults — the same value
#: as ``seestar_controller.link.keys.DEFAULT_KEY_PATH`` (re-declared, see
#: module docstring).
DEFAULT_KEY_PATH = DEFAULT_CONFIG_DIR / "key.pem"

#: Default project root mirrored for reference — the same value as
#: ``seestar_controller.store.project.DEFAULT_PROJECT_ROOT`` (re-declared).
#: The ``project_root`` SETTING defaults to unset (``""``, projects-view
#: ticket 02); the fallback to this default lives in
#: :class:`~seestar_controller.ui.project_controller.ProjectController.root`.
DEFAULT_PROJECT_ROOT = Path.home() / "SeestarProjects"

#: File name of the project settings inside a project directory — the same
#: value as ``seestar_controller.store.project.PROJECT_FILE`` (re-declared,
#: same pattern as :data:`DEFAULT_PROJECT_ROOT` above).
PROJECT_FILE_NAME = "project.json"

@dataclass(frozen=True)
class View:
    """One navigable view: a stable ``id`` (used as the stack page name and
    persisted in settings) and a human ``title`` (sidebar row / page title)."""

    id: str
    title: str


#: The six views, in sidebar order.
VIEWS: tuple[View, ...] = (
    View("observe", "Observe"),
    View("enhance", "Enhance"),
    View("photometry", "Photometry"),
    View("lightcurve", "Lightcurve"),
    View("hr-diagram", "H-R diagram"),
    View("projects", "Projects"),
)

#: The view ids, in sidebar order.
VIEW_IDS: tuple[str, ...] = tuple(view.id for view in VIEWS)

#: The view selected on first launch.
DEFAULT_VIEW_ID = VIEWS[0].id

#: Default window size (position starts unset: ``x``/``y`` are ``None`` until
#: the window manager has placed the window once).
DEFAULT_WINDOW_WIDTH = 1280
DEFAULT_WINDOW_HEIGHT = 800

#: Window-size validation bounds (pixels).
MIN_WINDOW_SIZE = 200
MAX_WINDOW_SIZE = 16384

#: Window-position validation bound (pixels; positions may be negative on
#: multi-monitor setups).
MAX_WINDOW_COORD = 32768

#: Dark theme is ON by default (night-time observing).
DEFAULT_DARK_THEME = True

#: The keys of the settings dict.
SETTINGS_KEYS: tuple[str, ...] = (
    "scope_ip",
    "key_path",
    "project_root",
    "last_project",
    "photometry_comp_search_radius_deg",
    "site_latitude",
    "site_longitude",
    "site_elevation_m",
    "site_timezone",
)

#: The settings keys the settings DIALOG edits (user-facing entry rows).
#: ``last_project`` is app-managed (written by the project controller when a
#: project is opened, see :mod:`.project_controller`) — it is persisted with
#: the rest of the settings but not shown as an editable dialog row. The
#: ``site_*`` keys (the observing site, visibility planner ticket 01) ARE
#: dialog-editable too (visibility-planner issue 03) — see
#: :data:`SITE_SETTINGS_KEYS`.
EDITABLE_SETTINGS_KEYS: tuple[str, ...] = (
    "scope_ip",
    "key_path",
    "project_root",
    "photometry_comp_search_radius_deg",
    "site_latitude",
    "site_longitude",
    "site_elevation_m",
    "site_timezone",
)

#: The observing-site keys among :data:`EDITABLE_SETTINGS_KEYS` (visibility
#: planner ticket 01, issue 03) — the settings dialog shows them in their own
#: "Observing site" preferences group. Mirrors
#: :data:`seestar_controller.visibility.site.SITE_SETTINGS_KEYS` (the same
#: re-declaration pattern as the other cross-package constants; a test asserts
#: the names match).
SITE_SETTINGS_KEYS: tuple[str, ...] = (
    "site_latitude",
    "site_longitude",
    "site_elevation_m",
    "site_timezone",
)

#: Default catalog-assist comp-search radius, in degrees (photometry ticket
#: 02) — a sane cone around the target for standard-star suggestions. Issue
#: 08: 0.5 deg, not 1.5 — the Seestar S50 FOV is well under 1.5 deg across, so
#: the old default searched far outside the open frame; when the open frame
#: is plate-solved, suggestions are additionally limited to the frame
#: footprint (see photometry.suggest).
DEFAULT_COMP_SEARCH_RADIUS_DEG = 0.5

#: Largest comp-search radius accepted, in degrees (mirrors the catalog's
#: cone-search limit, ``catalog.standards.MAX_RADIUS_DEG``).
MAX_COMP_SEARCH_RADIUS_DEG = 180.0

#: Observing-site latitude bounds, in degrees (visibility planner ticket 01).
SITE_LATITUDE_MIN_DEG = -90.0
SITE_LATITUDE_MAX_DEG = 90.0

#: Observing-site longitude bounds, in degrees (visibility planner ticket 01).
SITE_LONGITUDE_MIN_DEG = -180.0
SITE_LONGITUDE_MAX_DEG = 180.0

#: Observing-site elevation bounds, in metres — below the Dead Sea shore to
#: above Mt Everest (visibility planner ticket 01).
SITE_ELEVATION_MIN_M = -500.0
SITE_ELEVATION_MAX_M = 9000.0

#: Default observing-site timezone (an IANA name) when unset is not allowed —
#: the night date is expressed in this timezone (visibility planner 01).
DEFAULT_SITE_TIMEZONE = "UTC"

#: The default settings dict (``scope_ip`` empty = unset placeholder, see
#: docs/wiki/assumptions.md). ``project_root`` is empty (unset) on a fresh
#: install — the project controller falls back to the store default root
#: (:data:`DEFAULT_PROJECT_ROOT` / ``SEESTAR_PROJECT_ROOT``), created on
#: demand (projects-view ticket 02). The ``site_*`` keys are empty (unset) on
#: a fresh install — there is no sane default location — except
#: ``site_timezone``, which defaults to UTC.
DEFAULT_SETTINGS: dict[str, str] = {
    "scope_ip": "",
    "key_path": str(DEFAULT_KEY_PATH),
    "project_root": "",
    "last_project": "",
    "photometry_comp_search_radius_deg": f"{DEFAULT_COMP_SEARCH_RADIUS_DEG:g}",
    "site_latitude": "",
    "site_longitude": "",
    "site_elevation_m": "",
    "site_timezone": DEFAULT_SITE_TIMEZONE,
}

#: A scope address: an IPv4 address or a hostname (labels of letters, digits,
#: underscores, hyphens; total length <= 253).
_HOST_RE = re.compile(
    r"^(?=.{1,253}$)"
    r"([a-zA-Z0-9_]([a-zA-Z0-9_-]{0,61}[a-zA-Z0-9_])?\.)*"
    r"[a-zA-Z0-9_]([a-zA-Z0-9_-]{0,61}[a-zA-Z0-9_])?$"
)

#: A dotted-quad IPv4 candidate (octets validated separately).
_IPV4_RE = re.compile(r"^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$")


class UIStateError(Exception):
    """Base class for ui-shell state failures."""


class UnknownViewError(UIStateError, ValueError):
    """The given view id is not one of :data:`VIEW_IDS`.

    Subclasses both :class:`UIStateError` and :class:`ValueError` — an
    unknown view is a value error, so callers may catch either.
    """


class SettingsValidationError(UIStateError, ValueError):
    """An invalid settings value: unknown settings key, bad scope address,
    non-string path setting, or out-of-range window geometry.

    Subclasses both :class:`UIStateError` and :class:`ValueError`.
    """


def view_by_id(view_id: Any) -> View:
    """Look up a :class:`View` by id; raises :class:`UnknownViewError`."""
    for view in VIEWS:
        if view.id == view_id:
            return view
    raise UnknownViewError(
        f"unknown view {view_id!r} — valid views are {', '.join(VIEW_IDS)}"
    )


def default_settings_path(env: Mapping[str, str] | None = None) -> Path:
    """Resolve the default settings path.

    Precedence: the ``SEESTAR_SETTINGS_PATH`` environment variable > the
    default ``~/.config/seestar-controller/settings.json``.
    """
    environ = os.environ if env is None else env
    value = environ.get(SETTINGS_PATH_ENV_VAR)
    if value:
        return Path(value)
    return DEFAULT_CONFIG_DIR / SETTINGS_FILE_NAME


def resolve_settings_path(
    path: str | Path | None = None, *, env: Mapping[str, str] | None = None
) -> Path:
    """Resolve the settings file path.

    Precedence: explicit ``path`` > ``SEESTAR_SETTINGS_PATH`` env var > the
    default ``~/.config/seestar-controller/settings.json``.
    """
    if path is not None:
        return Path(path)
    return default_settings_path(env)


def _validate_int(
    value: Any, name: str, *, minimum: int | None = None, maximum: int | None = None
) -> int:
    """Validate an int setting (bools rejected); raise SettingsValidationError."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise SettingsValidationError(f"{name} must be an int, got {value!r}")
    if minimum is not None and value < minimum:
        raise SettingsValidationError(f"{name} must be >= {minimum}, got {value!r}")
    if maximum is not None and value > maximum:
        raise SettingsValidationError(f"{name} must be <= {maximum}, got {value!r}")
    return value


def _validate_geometry_field(value: Any, name: str) -> Any:
    """Coerce one loaded window field: int in range, or None for x/y."""
    if value is None:
        return None
    if name in ("width", "height"):
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not MIN_WINDOW_SIZE <= value <= MAX_WINDOW_SIZE
        ):
            return None  # invalid -> caller falls back to the default
        return value
    # x / y
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not -MAX_WINDOW_COORD <= value <= MAX_WINDOW_COORD
    ):
        return None
    return value


def validate_scope_ip(value: Any) -> str:
    """Validate a scope address: empty (unset), an IPv4 address (octets
    0-255), or a hostname string.

    Public (not underscore-private) because the settings-dialog layer
    (:mod:`.settings`) reuses it for per-field validation."""
    if not isinstance(value, str):
        raise SettingsValidationError(f"scope_ip must be a string, got {value!r}")
    address = value.strip()
    if not address:
        return ""
    ipv4 = _IPV4_RE.match(address)
    if ipv4:
        if all(0 <= int(part) <= 255 for part in ipv4.groups()):
            return address
        raise SettingsValidationError(
            f"scope_ip {value!r} is not a valid IPv4 address (octets must be 0-255)"
        )
    if not _HOST_RE.match(address):
        raise SettingsValidationError(
            f"scope_ip {value!r} is not a valid IPv4 address or hostname "
            "(e.g. '192.168.1.50' or 'seestar.local')"
        )
    return address


def validate_path_setting(value: Any, name: str) -> str:
    """Validate a path setting: a string; empty (or whitespace-only) means
    "unset" and is normalized to ``""``.

    Empty is allowed (the settings dialog lets the user unset a path — e.g.
    the PEM key may not have been extracted yet, see
    docs/wiki/assumptions.md); existence is NOT checked here. Public because
    the settings-dialog layer (:mod:`.settings`) reuses it.
    """
    if not isinstance(value, str) or isinstance(value, bool):
        raise SettingsValidationError(f"{name} must be a string, got {value!r}")
    if not value.strip():
        return ""  # empty = unset
    return value


def validate_last_project(value: Any) -> str:
    """Validate the ``last_project`` setting (projects-view ticket 01): empty
    (unset) or a path to an **existing project directory** — a directory
    containing a ``project.json`` (see
    :data:`PROJECT_FILE_NAME`). Anything else raises
    :class:`SettingsValidationError`, so :meth:`AppState.load` drops a stale
    value (e.g. the project directory was deleted since the last save) and
    falls back to the default ``""``.

    Public because the settings-dialog layer (:mod:`.settings`) reuses it.
    """
    if not isinstance(value, str) or isinstance(value, bool):
        raise SettingsValidationError(f"last_project must be a string, got {value!r}")
    if not value.strip():
        return ""  # empty = unset
    path = Path(value)
    if not path.is_dir() or not (path / PROJECT_FILE_NAME).is_file():
        raise SettingsValidationError(
            f"last_project {value!r} is not an existing project directory "
            f"(no {PROJECT_FILE_NAME})"
        )
    return value


def validate_comp_search_radius(value: Any) -> str:
    """Validate the photometry comp-search radius setting (photometry ticket
    02): a number in ``(0, MAX_COMP_SEARCH_RADIUS_DEG]`` degrees, given as a
    string (settings values are strings) or a number; bools rejected.

    Returns the normalized string form (``f"{radius:g}"``). Raises
    :class:`SettingsValidationError` naming the value otherwise. Public
    because the settings-dialog layer (:mod:`.settings`) reuses it.
    """
    name = "photometry_comp_search_radius_deg"
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise SettingsValidationError(f"{name} must be a number, got {value!r}")
    try:
        radius = float(value)
    except (TypeError, ValueError):
        raise SettingsValidationError(
            f"{name} must be a number of degrees, got {value!r}"
        ) from None
    if not math.isfinite(radius) or not 0.0 < radius <= MAX_COMP_SEARCH_RADIUS_DEG:
        raise SettingsValidationError(
            f"{name} must be in (0, {MAX_COMP_SEARCH_RADIUS_DEG:g}] degrees, got {value!r}"
        )
    return f"{radius:g}"


def _validate_number_setting(
    value: Any, name: str, *, minimum: float, maximum: float
) -> str:
    """Validate a numeric setting that may also be unset (``""``).

    Accepts a string or a number (settings values are strings); bools rejected.
    Empty/whitespace-only means "unset" and is normalized to ``""``. Otherwise
    the value must be a finite number in ``[minimum, maximum]`` and is
    normalized to its ``%g`` string form. Raises
    :class:`SettingsValidationError` naming the value otherwise.
    """
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise SettingsValidationError(f"{name} must be a number, got {value!r}")
    if isinstance(value, str) and not value.strip():
        return ""  # empty = unset
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise SettingsValidationError(f"{name} must be a number, got {value!r}") from None
    if not math.isfinite(number) or not minimum <= number <= maximum:
        raise SettingsValidationError(
            f"{name} must be in [{minimum:g}, {maximum:g}], got {value!r}"
        )
    return f"{number:g}"


def validate_site_latitude(value: Any) -> str:
    """Validate the ``site_latitude`` setting (visibility planner ticket 01):
    unset (``""``) or a latitude in degrees ``[-90, 90]`` (string or number),
    normalized to its ``%g`` string form. Raises
    :class:`SettingsValidationError` otherwise. Public because the
    settings-dialog layer (:mod:`.settings`) may reuse it.
    """
    return _validate_number_setting(
        value, "site_latitude", minimum=SITE_LATITUDE_MIN_DEG, maximum=SITE_LATITUDE_MAX_DEG
    )


def validate_site_longitude(value: Any) -> str:
    """Validate the ``site_longitude`` setting (visibility planner ticket 01):
    unset (``""``) or a longitude in degrees ``[-180, 180]`` (east positive),
    normalized to its ``%g`` string form. Raises
    :class:`SettingsValidationError` otherwise.
    """
    return _validate_number_setting(
        value, "site_longitude", minimum=SITE_LONGITUDE_MIN_DEG, maximum=SITE_LONGITUDE_MAX_DEG
    )


def validate_site_elevation_m(value: Any) -> str:
    """Validate the ``site_elevation_m`` setting (visibility planner ticket 01):
    unset (``""`` — the planner then uses 0 m) or an elevation in metres in
    ``[-500, 9000]`` (below the Dead Sea shore to above Mt Everest), normalized
    to its ``%g`` string form. Raises :class:`SettingsValidationError`
    otherwise.
    """
    return _validate_number_setting(
        value, "site_elevation_m", minimum=SITE_ELEVATION_MIN_M, maximum=SITE_ELEVATION_MAX_M
    )


def validate_site_timezone(value: Any) -> str:
    """Validate the ``site_timezone`` setting (visibility planner ticket 01):
    unset (``""`` — the planner then uses UTC) or a valid IANA timezone name
    (``"UTC"`` always works, no tzdata needed; any other name must resolve
    through :class:`zoneinfo.ZoneInfo` on this machine). Returns the stripped
    name. Raises :class:`SettingsValidationError` otherwise.
    """
    name = "site_timezone"
    if not isinstance(value, str) or isinstance(value, bool):
        raise SettingsValidationError(f"{name} must be a string, got {value!r}")
    tz = value.strip()
    if not tz:
        return ""  # empty = unset -> UTC at the planner
    if tz == "UTC":
        return tz
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError, KeyError, OSError) as exc:
        raise SettingsValidationError(
            f"{name} {value!r} is not a valid IANA timezone name ({exc})"
        ) from exc
    return tz


def _atomic_write_json(path: Path, obj: Any) -> Path:
    """Write ``obj`` as pretty JSON to ``path`` atomically.

    Same pattern as ``catalog/cache.py``'s writer: temp file in the same
    directory, flush + fsync, then :func:`os.replace` onto the destination.
    On any failure (including :class:`KeyboardInterrupt`) the temp file is
    removed and the destination is left untouched — a reader never sees a
    partial file and no ``*.tmp`` leftover survives. Returns ``path``.
    """
    data = (json.dumps(obj, indent=2, sort_keys=True) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.close(fd)  # already closed when the with-block exited
        except OSError:
            pass
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


class AppState:
    """The pure-Python application state: current view, window geometry,
    dark-theme flag, and the settings dict, with JSON persistence.

    - ``settings_path`` — the settings file (default:
      :func:`resolve_settings_path`, i.e. ``SEESTAR_SETTINGS_PATH`` >
      ``~/.config/seestar-controller/settings.json``);
    - ``env`` — environment mapping used for path resolution when
      ``settings_path`` is None (default :data:`os.environ`; tests inject a
      mapping).

    A fresh instance starts at the defaults; :meth:`load` reads the file
    (missing/corrupt -> defaults, never raises) and :meth:`save` writes it
    atomically.
    """

    def __init__(
        self,
        settings_path: str | Path | None = None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.settings_path = resolve_settings_path(settings_path, env=env)
        self._view_id: str = DEFAULT_VIEW_ID
        self._dark_theme: bool = DEFAULT_DARK_THEME
        self._window: dict[str, Any] = {
            "width": DEFAULT_WINDOW_WIDTH,
            "height": DEFAULT_WINDOW_HEIGHT,
            "x": None,
            "y": None,
        }
        self._settings: dict[str, str] = dict(DEFAULT_SETTINGS)

    # -- navigation -----------------------------------------------------------

    @property
    def views(self) -> tuple[View, ...]:
        """The six views, in sidebar order."""
        return VIEWS

    @property
    def current_view_id(self) -> str:
        """The id of the currently selected view."""
        return self._view_id

    @property
    def current_view(self) -> View:
        """The currently selected :class:`View`."""
        return view_by_id(self._view_id)

    def select_view(self, view_id: Any) -> View:
        """Select a view by id; returns the selected :class:`View`.

        Raises :class:`UnknownViewError` (a :class:`ValueError`) for any id
        not in :data:`VIEW_IDS`; the current view is left unchanged then.
        """
        view = view_by_id(view_id)
        self._view_id = view.id
        return view

    # -- dark theme -----------------------------------------------------------

    @property
    def dark_theme(self) -> bool:
        """Whether dark theme is requested (default True)."""
        return self._dark_theme

    def set_dark_theme(self, dark: Any) -> bool:
        """Set the dark-theme flag (must be a bool); returns it."""
        if not isinstance(dark, bool):
            raise SettingsValidationError(f"dark_theme must be a bool, got {dark!r}")
        self._dark_theme = dark
        return self._dark_theme

    # -- window geometry ------------------------------------------------------

    @property
    def window_width(self) -> int:
        return self._window["width"]

    @property
    def window_height(self) -> int:
        return self._window["height"]

    @property
    def window_x(self) -> int | None:
        return self._window["x"]

    @property
    def window_y(self) -> int | None:
        return self._window["y"]

    def window_geometry(self) -> dict[str, Any]:
        """The window geometry as a dict ``{"width", "height", "x", "y"}``
        (``x``/``y`` are ``None`` until the window has been positioned)."""
        return dict(self._window)

    def set_window_geometry(
        self,
        width: Any,
        height: Any,
        x: Any = None,
        y: Any = None,
    ) -> dict[str, Any]:
        """Set the window geometry; returns :meth:`window_geometry`.

        ``width``/``height`` must be ints in
        [MIN_WINDOW_SIZE, MAX_WINDOW_SIZE]; ``x``/``y`` must be ``None``
        (unset) or ints in [-MAX_WINDOW_COORD, MAX_WINDOW_COORD] (positions
        may be negative on multi-monitor setups). Raises
        :class:`SettingsValidationError` otherwise.
        """
        width = _validate_int(
            width, "window width", minimum=MIN_WINDOW_SIZE, maximum=MAX_WINDOW_SIZE
        )
        height = _validate_int(
            height, "window height", minimum=MIN_WINDOW_SIZE, maximum=MAX_WINDOW_SIZE
        )
        if x is not None:
            x = _validate_int(
                x, "window x", minimum=-MAX_WINDOW_COORD, maximum=MAX_WINDOW_COORD
            )
        if y is not None:
            y = _validate_int(
                y, "window y", minimum=-MAX_WINDOW_COORD, maximum=MAX_WINDOW_COORD
            )
        self._window = {"width": width, "height": height, "x": x, "y": y}
        return self.window_geometry()

    # -- settings dict --------------------------------------------------------

    @property
    def settings(self) -> dict[str, str]:
        """A copy of the settings dict (``scope_ip``, ``key_path``,
        ``project_root``, ``last_project``,
        ``photometry_comp_search_radius_deg``, ``site_latitude``,
        ``site_longitude``, ``site_elevation_m``, ``site_timezone``)."""
        return dict(self._settings)

    def get_setting(self, key: str) -> str:
        """The value of one settings ``key``; raises
        :class:`SettingsValidationError` for an unknown key."""
        if key not in SETTINGS_KEYS:
            raise SettingsValidationError(
                f"unknown setting {key!r} — valid settings are {', '.join(SETTINGS_KEYS)}"
            )
        return self._settings[key]

    def set_setting(self, key: str, value: Any) -> str:
        """Set one settings ``key`` to ``value`` (validated); returns it.

        - ``scope_ip`` — empty string (unset) or an IPv4 address / hostname;
        - ``key_path`` / ``project_root`` — a path string; empty (unset)
          allowed and normalized to ``""``;
        - ``last_project`` — empty (unset) or an existing project directory
          (a directory containing ``project.json``);
        - ``photometry_comp_search_radius_deg`` — a number of degrees in
          ``(0, MAX_COMP_SEARCH_RADIUS_DEG]`` (string or number), normalized
          to its ``%g`` string form;
        - ``site_latitude`` / ``site_longitude`` — unset (``""``) or a number
          of degrees in ``[-90, 90]`` / ``[-180, 180]``, normalized to its
          ``%g`` string form (the observing site, visibility planner 01);
        - ``site_elevation_m`` — unset (``""``) or a number of metres in
          ``[-500, 9000]``, normalized to its ``%g`` string form;
        - ``site_timezone`` — unset (``""``) or a valid IANA timezone name
          (``"UTC"`` needs no tzdata).

        Raises :class:`SettingsValidationError` for an unknown key or an
        invalid value.
        """
        if key not in SETTINGS_KEYS:
            raise SettingsValidationError(
                f"unknown setting {key!r} — valid settings are {', '.join(SETTINGS_KEYS)}"
            )
        if key == "scope_ip":
            value = validate_scope_ip(value)
        elif key == "last_project":
            value = validate_last_project(value)
        elif key == "photometry_comp_search_radius_deg":
            value = validate_comp_search_radius(value)
        elif key == "site_latitude":
            value = validate_site_latitude(value)
        elif key == "site_longitude":
            value = validate_site_longitude(value)
        elif key == "site_elevation_m":
            value = validate_site_elevation_m(value)
        elif key == "site_timezone":
            value = validate_site_timezone(value)
        else:
            value = validate_path_setting(value, key)
        self._settings[key] = value
        return value

    # -- persistence ----------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        """The serializable state: the exact on-disk shape (see module
        docstring)."""
        return {
            "schema_version": SETTINGS_SCHEMA_VERSION,
            "current_view": self._view_id,
            "dark_theme": self._dark_theme,
            "window": dict(self._window),
            "settings": dict(self._settings),
        }

    def load(self, path: str | Path | None = None) -> AppState:
        """Load state from the settings file into this instance; returns self.

        ``path`` overrides (and updates) :attr:`settings_path`. A missing,
        unreadable, corrupt, or wrongly-shaped file NEVER raises: every field
        falls back to its default independently (a file whose
        ``schema_version`` is not :data:`SETTINGS_SCHEMA_VERSION` is treated
        as corrupt wholesale).
        """
        if path is not None:
            self.settings_path = Path(path)
        try:
            raw = self.settings_path.read_bytes()
        except OSError:
            return self  # missing/unreadable -> keep the defaults
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return self  # corrupt -> defaults
        if not isinstance(data, dict):
            return self
        version = data.get("schema_version", SETTINGS_SCHEMA_VERSION)
        if version != SETTINGS_SCHEMA_VERSION:
            return self  # unknown schema version -> defaults
        view_id = data.get("current_view")
        if view_id in VIEW_IDS:
            self._view_id = view_id
        dark = data.get("dark_theme")
        if isinstance(dark, bool):
            self._dark_theme = dark
        window = data.get("window")
        if isinstance(window, dict):
            width = _validate_geometry_field(
                window.get("width", DEFAULT_WINDOW_WIDTH), "width"
            )
            height = _validate_geometry_field(
                window.get("height", DEFAULT_WINDOW_HEIGHT), "height"
            )
            x = _validate_geometry_field(window.get("x"), "x")
            y = _validate_geometry_field(window.get("y"), "y")
            self._window = {
                "width": DEFAULT_WINDOW_WIDTH if width is None else width,
                "height": DEFAULT_WINDOW_HEIGHT if height is None else height,
                "x": x,
                "y": y,
            }
        settings = data.get("settings")
        if isinstance(settings, dict):
            for key in SETTINGS_KEYS:
                value = settings.get(key)
                if value is None:
                    continue
                try:
                    self.set_setting(key, value)
                except SettingsValidationError:
                    pass  # invalid value -> keep the default for this key
        return self

    def save(self, path: str | Path | None = None) -> Path:
        """Atomically write the state to the settings file; returns the path.

        ``path`` overrides (and updates) :attr:`settings_path`. The write is
        temp-file + fsync + :func:`os.replace` (see :func:`_atomic_write_json`),
        so no partial file is ever visible and a failed write leaves no
        ``*.tmp`` leftover.
        """
        if path is not None:
            self.settings_path = Path(path)
        return _atomic_write_json(self.settings_path, self.to_dict())


def load_state(
    path: str | Path | None = None, *, env: Mapping[str, str] | None = None
) -> AppState:
    """Construct an :class:`AppState` and :meth:`~AppState.load` it from disk.

    Convenience for the app entry point: ``load_state()`` gives the state
    with the resolved settings path already applied (missing/corrupt file ->
    defaults, never raises).
    """
    return AppState(path, env=env).load()
