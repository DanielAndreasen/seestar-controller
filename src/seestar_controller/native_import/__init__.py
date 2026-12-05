"""Native-run import — copy old runs from the scope's native ``MyWorks/``
storage into a project (native-run-import ticket 01).

Pure Python, no GUI toolkit, no :mod:`seestar_controller.link` (the filename
grammar is re-declared in :mod:`.core`); :mod:`seestar_controller.store` IS
imported (the import writes through it). The astropy import is lazy inside
:func:`~.core.read_fits_header`. Covered by ``tests/test_pyside6_boundary.py``
(like every pure module) plus ``tests/test_native_import_boundary.py``.

- :mod:`.errors` — :class:`~.errors.NativeImportError`;
- :mod:`.core` — :func:`~.core.scan_runs` (walk a source folder into
  :class:`~.core.NativeRun` records), :func:`~.core.parse_native_filename` /
  :func:`~.core.classify_file` (one file name), :func:`~.core.read_fits_header`
  (one FITS primary header as :class:`~.core.NativeHeader`),
  :func:`~.core.plan_run` (header read + session split by timestamp gaps into
  :class:`~.core.PlannedSession` groups), and :func:`~.core.import_run`
  (COPY one run into a destination project: one store session per planned
  session via :func:`~seestar_controller.store.start_session` /
  :func:`~seestar_controller.store.store_frame` /
  :func:`~seestar_controller.store.close_session`, files into
  ``subs/<session>/`` / ``stacks/<session>/``, JD from DATE-OBS; the source
  is never modified), returning :class:`~.core.ImportResult`.

The Qt Projects view drives this package on worker threads
(:mod:`seestar_controller.qt.projects_view`).
"""

from .core import (
    DEFAULT_SESSION_GAP_SECONDS,
    FITS_SUFFIXES,
    MYWORKS_DIR,
    SUB_FOLDER_SUFFIXES,
    FilenameMeta,
    ImportedSession,
    ImportResult,
    NativeFile,
    NativeHeader,
    NativeRun,
    PlannedFile,
    PlannedSession,
    ProgressCallback,
    classify_file,
    import_run,
    parse_native_filename,
    plan_run,
    read_fits_header,
    scan_runs,
)
from .errors import NativeImportError

__all__ = [
    "DEFAULT_SESSION_GAP_SECONDS",
    "FITS_SUFFIXES",
    "MYWORKS_DIR",
    "SUB_FOLDER_SUFFIXES",
    "FilenameMeta",
    "ImportResult",
    "ImportedSession",
    "NativeFile",
    "NativeHeader",
    "NativeImportError",
    "NativeRun",
    "PlannedFile",
    "PlannedSession",
    "ProgressCallback",
    "classify_file",
    "import_run",
    "parse_native_filename",
    "plan_run",
    "read_fits_header",
    "scan_runs",
]
