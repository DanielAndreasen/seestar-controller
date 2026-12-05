"""Error hierarchy of the project store.

Pure-Python (module boundary per ``.scratch/project-store/spec.md``): no GTK
imports, no :mod:`seestar_controller.link` imports, stdlib only.
"""


class ProjectError(Exception):
    """Base class for all project-store failures."""


class ProjectExistsError(ProjectError):
    """A project already exists at the target path (slug collision)."""


class ProjectNotFoundError(ProjectError):
    """No project exists at the given path."""


class InvalidProjectError(ProjectError):
    """The path looks like a project but is invalid, corrupt, or unsupported
    (unparseable ``project.json``, missing/corrupt ``db.sqlite``, unsupported
    ``schema_version``)."""


class ProjectOpenError(ProjectError):
    """The project is currently open — a live :class:`~.project.Project`
    handle from :func:`~.project.open_project` (not yet closed) exists, so
    :func:`~.project.delete_project` refuses and the project is left
    untouched. Close the project first."""


class SessionOpenError(ProjectError):
    """A session is already open in the project; starting another one while
    one is open is rejected (see :mod:`.sessions`)."""


class SessionNotFoundError(ProjectError):
    """No session with the given id exists in the project."""


class SessionAlreadyClosedError(ProjectError):
    """The session is already closed (``ended_at`` is set); closing it again
    is rejected."""


class FrameStoreError(ProjectError):
    """Storing or reading a frame failed: the bytes are not a readable FITS
    file, the ``frames`` db row could not be inserted, the frame file is
    missing on disk, or the stored path is unsafe (see :mod:`.frames`)."""


class StarPickError(ProjectError, ValueError):
    """Invalid star picks (see :mod:`.stars`): a bad role/label/pixel
    coordinate/sky coordinate/aperture value on a :class:`~.stars.StarPick`,
    or a pick ensemble that does not contain exactly one target pick.

    Subclasses both :class:`ProjectError` and :class:`ValueError` — pick
    validation failures are value errors, so callers may catch either.
    """


class MeasurementError(ProjectError):
    """A measurement could not be appended or updated (see
    :mod:`.measurements`): the frame FK does not exist, the measurement id is
    unknown, or a ``jd``/``mag``/``mag_err`` value is invalid (non-numeric,
    non-finite, or a negative ``mag_err``)."""


class PresetError(ProjectError):
    """A per-image enhancement preset could not be saved or read (see
    :mod:`.presets`): the frame id is invalid or unknown, the pipeline is not
    a JSON-able mapping, or the stored preset row is corrupt."""


class QualityError(ProjectError):
    """A per-frame quality record could not be saved or read (see
    :mod:`.quality`): the frame FK does not exist, a metric value is invalid
    (non-numeric, non-finite, or a negative star count), the flag/reasons are
    malformed, or a stored row is corrupt."""


class CrossmatchError(ProjectError):
    """A Gaia cross-match table could not be saved or read (see
    :mod:`.crossmatch`): the frame FK does not exist, a row value is invalid
    (non-numeric/non-finite coordinates or magnitudes, a bad ``source_id``,
    a negative separation), or a stored row is corrupt."""


class WcsStoreError(ProjectError):
    """A per-frame solved WCS could not be saved or read (see :mod:`.wcs`):
    the frame FK does not exist, a value is invalid (non-numeric/non-finite
    center or RMS, a negative star count, a bad solver name, non-JSON-able
    WCS cards), or a stored row is corrupt."""


class IsochroneStoreError(ProjectError):
    """The project's isochrone overlay parameters could not be saved or read
    (see :mod:`.isochrone`): a parameter value is invalid (non-numeric,
    non-finite, or out of range), or the stored row is corrupt."""


class WeatherStoreError(ProjectError):
    """A weather-log row could not be saved or read (see :mod:`.weather`):
    the session FK does not exist, the ``utc`` timestamp is not ISO-8601, the
    ``source`` is unknown, a field value is not a JSON scalar (or is a
    non-finite number), or a stored row is corrupt."""
