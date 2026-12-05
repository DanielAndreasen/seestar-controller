"""Errors of the native-run importer (:mod:`seestar_controller.native_import`).

Pure-Python: no GUI toolkit, no :mod:`seestar_controller.link`.
"""


class NativeImportError(Exception):
    """An import of a native scope run failed.

    Raised for an unusable source folder (not a directory, no ``MyWorks``
    layout found), a run without importable FITS files, and a destination
    project that has an open session (the store rejects starting a session
    while one is open — close it first). Store-level failures of individual
    files (unreadable FITS, …) are NOT raised: they are collected per file in
    :class:`~seestar_controller.native_import.core.ImportResult.failures`
    while the rest of the run imports.
    """
