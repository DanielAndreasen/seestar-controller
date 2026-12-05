"""Import old runs from the scope's NATIVE storage (``MyWorks/``) into a project.

Pure-Python (module boundary like :mod:`seestar_controller.store` and
:mod:`seestar_controller.weather`): no GUI toolkit (``gi``/``PySide6``), no
:mod:`seestar_controller.link` imports — the filename grammar is re-declared
here (a copy of ``link/frames.py``'s regex, extended with the stack count)
because this package must not import ``link``. The only third-party import,
:mod:`astropy` (FITS header reading), is lazy inside
:func:`read_fits_header`, the same pattern as ``store/frames.py``.
``seestar_controller.store`` IS imported (the importer writes through
:func:`~seestar_controller.store.start_session` /
:func:`~seestar_controller.store.store_frame`).

Source layout (see ``.scratch/native-import-research/findings.md`` §3/§7 —
a USB-mounted volume, an ``EMMC Images`` SMB copy, an HTTP-downloaded folder,
or any folder copied to disk)::

    <source>/                       volume root, or the MyWorks folder itself
    └── MyWorks/
        ├── M 81/                   one folder per target: STACKS
        │   ├── Stacked_37_M 81_10.0s_IRCUT_20250607-221810.fit
        │   ├── DSO_Stacked_33_M 81_20.0s_20260311_213509.fit
        │   └── *.jpg / *_thn.jpg           (previews — skipped)
        ├── M 81_sub/               subs of the same target (fw >= ~7.x)
        ├── Algol-sub/              legacy hyphen form (~2024 firmware)
        └── Lunar/ + Lunar_sub/ + *.avi     (videos — skipped)

File classification is by NAME: ``Light_*`` -> sub-frame (``kind="sub"``),
``Stacked_<n>_*`` / ``DSO_Stacked_<n>_*`` -> stack (``kind="stack"``);
``.jpg`` / ``_thn.jpg`` previews, ``.avi`` videos and aux files never match
and are skipped. Metadata comes from the filename (target, exposure, filter,
``yyyymmdd-hhmmss`` timestamp — provisional) and from the FITS primary header
(``DATE-OBS`` — authoritative UTC, ``EXPTIME``, ``GAIN``, ``OBJECT``, ``RA``,
``DEC``, ``FILTER``, ``SITELAT``/``SITELONG``).

API:

- :func:`classify_file` / :func:`parse_native_filename` — one file name;
- :func:`scan_runs` — walk a source folder into :class:`NativeRun` records
  (one per target folder, subs paired from ``<Target>_sub`` /
  ``<Target>-sub``);
- :func:`read_fits_header` — one FITS primary header as :class:`NativeHeader`;
- :func:`plan_run` — read every file's header and split the run into
  :class:`PlannedSession` groups (a timestamp gap larger than
  ``gap_seconds`` between consecutive frames starts a new session — one
  target folder can accumulate multiple nights);
- :func:`import_run` — copy one run into a destination
  :class:`~seestar_controller.store.Project`: each planned session becomes
  ONE session via :func:`~seestar_controller.store.start_session` (started
  at the first frame's DATE-OBS, closed at the last), every FITS file is
  COPIED through :func:`~seestar_controller.store.store_frame` into
  ``subs/<session>/`` / ``stacks/<session>/`` with its ``frames`` row (JD
  from DATE-OBS, exposure/gain/target from the header with filename
  fallback). The source is never modified — files are only read.

Documented choices:

- **Copy, never reference** — the destination project stays self-contained;
  ``store_frame`` writes the bytes under the project (named by JD, per the
  frame-storage ticket), so no separate copy step exists and the source
  stays untouched.
- **Open destination session** — :func:`import_run` refuses with
  :class:`~.errors.NativeImportError` when the destination project has an
  open session (the store rejects starting while one is open); close it
  first. An import never silently ends a live session.
- **Per-file failures are collected, not raised** — one corrupt FITS does
  not abort the whole run; the file is listed in
  :attr:`ImportResult.failures` and the rest imports.
- **Project target** — when the destination project's ``project.json``
  ``target`` is still the ``None`` placeholder, the import fills it from the
  run (``OBJECT`` header, else the folder name, plus ``RA``/``DEC`` when
  present) as ``{"name", "ra_deg", "dec_deg"}`` — the shape
  :mod:`seestar_controller.astrometry.drift` reads. ``FILTER`` /
  ``SITELAT`` / ``SITELONG`` have no project-level home; they stay in the
  copied FITS headers (the file travels with its header).
- **Re-import** — there is no dedupe: importing the same run twice creates
  the sessions/frames again (session ids collide only at the same start
  microsecond, where the store's ``-2`` suffix applies). Keying re-imports
  on ``MyWorks/<folder>/<file>`` is future work (findings §7.6).
"""

from __future__ import annotations

import io
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from seestar_controller.store import (
    KIND_STACK,
    KIND_SUB,
    Project,
    close_session,
    get_open_session,
    start_session,
    store_frame,
)
from seestar_controller.store.errors import SessionOpenError

from .errors import NativeImportError

#: The scope's album root folder on its native storage.
MYWORKS_DIR = "MyWorks"

#: Folder suffixes marking a sub-frame folder (modern ``_sub``, legacy
#: hyphen ``-sub`` on ~2024 firmware); the target name is the rest.
SUB_FOLDER_SUFFIXES = ("_sub", "-sub")

#: FITS file extensions as they appear on the native storage.
FITS_SUFFIXES = (".fit", ".fits")

#: Default timestamp gap (seconds) that splits one target folder into two
#: sessions — subs of one run are seconds apart, so a gap of more than a few
#: minutes between consecutive frame starts means a new night (findings
#: §7.5). Parameterizable in :func:`plan_run` / :func:`import_run`.
DEFAULT_SESSION_GAP_SECONDS = 600.0

#: Frame filename grammar (a copy of ``link/frames.py``'s ``_FILENAME_RE``,
#: extended to capture the stack frame count separately and to accept both
#: date-time separators — ``Stacked_`` uses ``yyyymmdd-hhmmss``, the
#: ``DSO_Stacked_`` batch form seen in the wild uses ``yyyymmdd_hhmmss``;
#: re-declared because this package must not import ``link``)::
#:
#:     Light_<target>_<exp>s_<FILTER>_<yyyymmdd>-<hhmmss>.fit      -> sub
#:     Stacked_<n>_<target>_<exp>s_<FILTER>_<ts>.fit               -> stack
#:     DSO_Stacked_<n>_<target>_<exp>s_<FILTER>_<ts>.fit           -> stack
_FILENAME_RE = re.compile(
    r"^(?:(?P<sub>Light)|(?P<stack>Stacked|DSO_Stacked)_(?P<count>\d+))"
    r"_(?P<target>.+?)_(?P<exp>\d+(?:\.\d+)?)s"
    r"(?:_(?P<flt>[A-Za-z0-9]+))?"
    r"_(?P<date>\d{8})[-_](?P<tod>\d{6})\.fits?$"
)


@dataclass(frozen=True)
class FilenameMeta:
    """Metadata parsed from one native frame filename.

    - ``kind`` — ``"sub"`` (``Light_*``) or ``"stack"`` (``Stacked_<n>_*`` /
      ``DSO_Stacked_<n>_*``);
    - ``target`` — the target name as encoded in the filename;
    - ``exposure`` — the exposure in seconds;
    - ``filter`` — the filter token (``IRCUT``, ``LP``, …), or None;
    - ``stacked_count`` — the ``n`` of a stack filename, None for subs;
    - ``timestamp`` — the ``yyyymmdd-hhmmss`` filename timestamp as a UTC
      datetime (provisional — the FITS ``DATE-OBS`` is authoritative), or
      None when the date part does not parse.
    """

    kind: str
    target: str
    exposure: float
    filter: str | None
    stacked_count: int | None
    timestamp: datetime | None


def parse_native_filename(name: str) -> FilenameMeta | None:
    """Parse one native frame filename into :class:`FilenameMeta`, or None
    when the name does not match the grammar (``.jpg`` previews,
    ``_thn.jpg`` thumbnails, ``.avi`` videos, ``MasterDark_*``, aux files…).
    """
    match = _FILENAME_RE.match(str(name))
    if match is None:
        return None
    timestamp: datetime | None = None
    try:
        timestamp = datetime.strptime(
            match.group("date") + match.group("tod"), "%Y%m%d%H%M%S"
        ).replace(tzinfo=UTC)
    except ValueError:
        timestamp = None
    if match.group("sub"):
        return FilenameMeta(
            kind=KIND_SUB,
            target=match.group("target"),
            exposure=float(match.group("exp")),
            filter=match.group("flt"),
            stacked_count=None,
            timestamp=timestamp,
        )
    return FilenameMeta(
        kind=KIND_STACK,
        target=match.group("target"),
        exposure=float(match.group("exp")),
        filter=match.group("flt"),
        stacked_count=int(match.group("count")),
        timestamp=timestamp,
    )


def classify_file(name: str) -> str | None:
    """The frame kind (``"sub"`` / ``"stack"``) of one file name, or None
    when the file is not an importable FITS frame (previews, videos, aux).
    """
    meta = parse_native_filename(name)
    return meta.kind if meta is not None else None


@dataclass
class NativeFile:
    """One classifiable file of a native run (on the SOURCE — read only).

    - ``path`` — the absolute file path;
    - ``name`` — the file name;
    - ``kind`` — ``"sub"`` or ``"stack"`` (from the filename);
    - ``size`` — the file size in bytes;
    - ``meta`` — the :class:`FilenameMeta` parsed from the name.
    """

    path: Path
    name: str
    kind: str
    size: int
    meta: FilenameMeta


@dataclass
class NativeRun:
    """One target folder of a native source (``MyWorks/<Target>/`` plus its
    ``<Target>_sub/`` / ``<Target>-sub/`` subs folder, when present).

    - ``target`` — the target name (the folder name without the sub suffix);
    - ``stack_dir`` — the stacks folder, or None when the source only has
      the subs folder;
    - ``sub_dir`` — the subs folder, or None;
    - ``files`` — every classifiable file of both folders, sorted by
      (filename timestamp, name).
    """

    target: str
    stack_dir: Path | None
    sub_dir: Path | None
    files: list[NativeFile] = field(default_factory=list)

    @property
    def subs(self) -> list[NativeFile]:
        """The sub-frame files."""
        return [f for f in self.files if f.kind == KIND_SUB]

    @property
    def stacks(self) -> list[NativeFile]:
        """The stack files."""
        return [f for f in self.files if f.kind == KIND_STACK]

    @property
    def first_timestamp(self) -> datetime | None:
        """The earliest filename timestamp of the run, or None."""
        stamps = [f.meta.timestamp for f in self.files if f.meta.timestamp is not None]
        return min(stamps) if stamps else None

    @property
    def last_timestamp(self) -> datetime | None:
        """The latest filename timestamp of the run, or None."""
        stamps = [f.meta.timestamp for f in self.files if f.meta.timestamp is not None]
        return max(stamps) if stamps else None


def _scan_folder_files(folder: Path) -> list[NativeFile]:
    """All classifiable files directly inside ``folder`` (non-recursive),
    as :class:`NativeFile` records sorted by (filename timestamp, name)."""
    files: list[NativeFile] = []
    try:
        entries = sorted(folder.iterdir())
    except OSError:
        return []
    for entry in entries:
        if not entry.is_file():
            continue
        meta = parse_native_filename(entry.name)
        if meta is None:
            continue  # .jpg / _thn.jpg / .avi / aux / MasterDark — skipped
        try:
            size = entry.stat().st_size
        except OSError:
            size = 0
        files.append(
            NativeFile(path=entry, name=entry.name, kind=meta.kind, size=size, meta=meta)
        )
    files.sort(key=lambda f: (f.meta.timestamp or datetime.max.replace(tzinfo=UTC), f.name))
    return files


def _split_sub_suffix(folder_name: str) -> tuple[str, bool] | None:
    """``(target_base, is_sub_folder)`` for a MyWorks child folder name, or
    None when the name ends in no known sub suffix (a plain target folder).
    """
    for suffix in SUB_FOLDER_SUFFIXES:
        if folder_name.endswith(suffix) and len(folder_name) > len(suffix):
            return folder_name[: -len(suffix)], True
    return folder_name, False


def scan_runs(source: str | Path) -> list[NativeRun]:
    """Scan a native source folder and return its runs (one per target).

    - ``source`` — the volume root (containing ``MyWorks/``), the
      ``MyWorks`` folder itself, or a single target folder copied to disk
      (a folder that directly contains classifiable FITS files is treated
      as one run named after the folder).

    Inside ``MyWorks`` every direct child folder is classified by suffix:
    ``<Target>_sub`` / ``<Target>-sub`` pair with ``<Target>/`` into one
    :class:`NativeRun`. Runs without any classifiable FITS file are
    dropped. The result is sorted by (first filename timestamp, target).

    Raises :class:`NativeImportError` when ``source`` is not a directory.
    Read-only: the source is only listed/stat'ed, never written.
    """
    root = Path(source)
    if not root.is_dir():
        raise NativeImportError(f"source folder {root} is not a directory")
    base = root / MYWORKS_DIR if (root / MYWORKS_DIR).is_dir() else root
    direct = _scan_folder_files(base)
    if direct:
        # the source IS a single target folder copied to disk
        return [NativeRun(target=base.name, stack_dir=base, sub_dir=None, files=direct)]
    runs: dict[str, NativeRun] = {}
    try:
        children = sorted(base.iterdir())
    except OSError as exc:
        raise NativeImportError(f"cannot list source folder {base}: {exc}") from exc
    for child in children:
        if not child.is_dir():
            continue
        split = _split_sub_suffix(child.name)
        if split is None:
            continue
        target_base, is_sub = split
        run = runs.setdefault(
            target_base,
            NativeRun(target=target_base, stack_dir=None, sub_dir=None, files=[]),
        )
        if is_sub:
            run.sub_dir = child
        else:
            run.stack_dir = child
    result: list[NativeRun] = []
    for run in runs.values():
        files: list[NativeFile] = []
        if run.stack_dir is not None:
            files.extend(_scan_folder_files(run.stack_dir))
        if run.sub_dir is not None:
            files.extend(_scan_folder_files(run.sub_dir))
        if not files:
            continue  # no importable FITS in either folder
        files.sort(
            key=lambda f: (f.meta.timestamp or datetime.max.replace(tzinfo=UTC), f.name)
        )
        run.files = files
        result.append(run)
    result.sort(
        key=lambda r: (r.first_timestamp or datetime.max.replace(tzinfo=UTC), r.target)
    )
    return result


@dataclass(frozen=True)
class NativeHeader:
    """The metadata cards of one FITS primary header (all optional).

    - ``date_obs`` / ``instant`` — the raw ``DATE-OBS`` card and the parsed
      UTC datetime (``instant`` is the authoritative frame time; None when
      missing/unparseable);
    - ``exposure`` / ``gain`` — ``EXPTIME`` (s) / ``GAIN``;
    - ``object`` — ``OBJECT`` (the target name);
    - ``ra`` / ``dec`` — ``RA`` / ``DEC`` in degrees;
    - ``filter`` — ``FILTER``;
    - ``sitelat`` / ``sitelong`` — ``SITELAT`` / ``SITELONG`` (the site).
    """

    date_obs: str | None = None
    instant: datetime | None = None
    exposure: float | None = None
    gain: float | None = None
    object: str | None = None
    ra: float | None = None
    dec: float | None = None
    filter: str | None = None
    sitelat: float | None = None
    sitelong: float | None = None


def _parse_date_obs(raw: Any) -> datetime | None:
    """Parse a FITS ``DATE-OBS`` value to an aware UTC datetime, or None.

    Handles ISO-8601 (``Z`` suffix allowed, naive = UTC) and the old FITS
    ``YYYY/MM/DDThh:mm:ss`` form.
    """
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    candidates = [text, text.replace("Z", "+00:00"), text.replace("/", "-", 3)]
    for candidate in candidates:
        try:
            parsed = datetime.fromisoformat(candidate)
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    return None


def _header_float(header: Any, card: str) -> float | None:
    raw = header.get(card) if hasattr(header, "get") else None
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _header_str(header: Any, card: str) -> str | None:
    raw = header.get(card) if hasattr(header, "get") else None
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def read_fits_header(source: str | Path | bytes) -> NativeHeader:
    """Read the FITS primary header of ``source`` (a path or FITS bytes) as
    a :class:`NativeHeader` (lazy astropy import).

    Never raises: unreadable bytes / missing cards yield the corresponding
    None fields (an all-None header for non-FITS bytes) — the caller falls
    back to the filename metadata, and :func:`~seestar_controller.store.store_frame`
    still rejects non-FITS bytes at import time.
    """
    from astropy.io import fits as pyfits

    try:
        if isinstance(source, (bytes, bytearray, memoryview)):
            handle = io.BytesIO(bytes(source))
            with pyfits.open(handle, memmap=False) as hdul:
                header = hdul[0].header
        else:
            with pyfits.open(str(source), memmap=False) as hdul:
                header = hdul[0].header
    except Exception:  # noqa: BLE001 - best-effort read, see docstring
        return NativeHeader()
    date_obs = _header_str(header, "DATE-OBS")
    return NativeHeader(
        date_obs=date_obs,
        instant=_parse_date_obs(date_obs),
        exposure=_header_float(header, "EXPTIME"),
        gain=_header_float(header, "GAIN"),
        object=_header_str(header, "OBJECT"),
        ra=_header_float(header, "RA"),
        dec=_header_float(header, "DEC"),
        filter=_header_str(header, "FILTER"),
        sitelat=_header_float(header, "SITELAT"),
        sitelong=_header_float(header, "SITELONG"),
    )


@dataclass(frozen=True)
class PlannedFile:
    """One file of a planned session, with its resolved time and header.

    - ``file`` — the source :class:`NativeFile`;
    - ``instant`` — the authoritative frame time (FITS ``DATE-OBS``, else
      the filename timestamp, else the file mtime, UTC);
    - ``header`` — the :class:`NativeHeader` read from the file.
    """

    file: NativeFile
    instant: datetime
    header: NativeHeader


@dataclass(frozen=True)
class PlannedSession:
    """One planned import session (one night of one target folder).

    - ``index`` — 0-based position within the run;
    - ``started_at`` / ``ended_at`` — the first / last frame instant (UTC);
    - ``target`` — the target name (``OBJECT`` header of the first file
      that has one, else the run's folder name);
    - ``ra_deg`` / ``dec_deg`` — the first ``RA`` / ``DEC`` found, or None;
    - ``files`` — the :class:`PlannedFile` records, ordered by instant.
    """

    index: int
    started_at: datetime
    ended_at: datetime
    target: str
    ra_deg: float | None
    dec_deg: float | None
    files: tuple[PlannedFile, ...]

    @property
    def n_subs(self) -> int:
        return sum(1 for pf in self.files if pf.file.kind == KIND_SUB)

    @property
    def n_stacks(self) -> int:
        return sum(1 for pf in self.files if pf.file.kind == KIND_STACK)


def _file_instant(native_file: NativeFile, header: NativeHeader) -> datetime:
    """The authoritative instant of one file: DATE-OBS, else the filename
    timestamp, else the file mtime (UTC)."""
    if header.instant is not None:
        return header.instant
    if native_file.meta.timestamp is not None:
        return native_file.meta.timestamp
    try:
        return datetime.fromtimestamp(native_file.path.stat().st_mtime, UTC)
    except OSError:
        return datetime.now(UTC)


def plan_run(
    run: NativeRun, *, gap_seconds: float = DEFAULT_SESSION_GAP_SECONDS
) -> list[PlannedSession]:
    """Plan the import of one :class:`NativeRun`: read every file's FITS
    header and split the run into sessions by timestamp gaps.

    All files (subs and stacks) are ordered by their resolved instant
    (DATE-OBS authoritative, filename fallback); a gap larger than
    ``gap_seconds`` between consecutive frames starts a new session — one
    target folder can accumulate multiple nights. Returns the
    :class:`PlannedSession` list in time order (empty when the run has no
    files). Read-only on the source.
    """
    if gap_seconds <= 0:
        raise ValueError(f"gap_seconds must be positive, got {gap_seconds!r}")
    planned: list[PlannedFile] = []
    for native_file in run.files:
        header = read_fits_header(native_file.path)
        planned.append(
            PlannedFile(file=native_file, instant=_file_instant(native_file, header), header=header)
        )
    planned.sort(key=lambda pf: (pf.instant, pf.file.name))
    sessions: list[PlannedSession] = []
    current: list[PlannedFile] = []
    previous_instant: datetime | None = None
    for pf in planned:
        if previous_instant is not None and (pf.instant - previous_instant).total_seconds() > gap_seconds:
            sessions.append(_make_planned_session(len(sessions), run, current))
            current = []
        current.append(pf)
        previous_instant = pf.instant
    if current:
        sessions.append(_make_planned_session(len(sessions), run, current))
    return sessions


def _make_planned_session(
    index: int, run: NativeRun, files: list[PlannedFile]
) -> PlannedSession:
    target = run.target
    ra_deg: float | None = None
    dec_deg: float | None = None
    for pf in files:
        if pf.header.object:
            target = pf.header.object
            break
    for pf in files:
        if pf.header.ra is not None:
            ra_deg = pf.header.ra
        if pf.header.dec is not None:
            dec_deg = pf.header.dec
        if ra_deg is not None and dec_deg is not None:
            break
    return PlannedSession(
        index=index,
        started_at=files[0].instant,
        ended_at=files[-1].instant,
        target=target,
        ra_deg=ra_deg,
        dec_deg=dec_deg,
        files=tuple(files),
    )


@dataclass(frozen=True)
class ImportedSession:
    """One session created in the destination project by an import.

    - ``session_id`` — the store session id (the UTC start-time slug);
    - ``started_at`` / ``ended_at`` — the ISO-8601 UTC strings stored by the
      session lifecycle;
    - ``n_subs`` / ``n_stacks`` — the stored frame counts.
    """

    session_id: str
    started_at: str
    ended_at: str
    n_subs: int
    n_stacks: int


@dataclass(frozen=True)
class ImportResult:
    """The outcome of :func:`import_run`.

    - ``target`` — the run's target name;
    - ``project_slug`` / ``project_path`` — the destination project;
    - ``sessions`` — the created :class:`ImportedSession` records;
    - ``n_files`` — the number of successfully stored frames;
    - ``failures`` — ``(file name, error message)`` per file that could not
      be stored (the rest of the run still imports);
    - ``target_name`` / ``ra_deg`` / ``dec_deg`` — the target info resolved
      from the headers (used to fill the project config's ``target``).
    """

    target: str
    project_slug: str
    project_path: Path
    sessions: tuple[ImportedSession, ...]
    n_files: int
    failures: tuple[tuple[str, str], ...]
    target_name: str | None
    ra_deg: float | None
    dec_deg: float | None


#: A progress callback: ``progress(done, total, current_file_name)``, called
#: after every stored file (from the importing thread — UI callers marshal to
#: the main thread themselves).
ProgressCallback = Callable[[int, int, str], None]


def import_run(
    project: Project,
    run: NativeRun,
    *,
    gap_seconds: float = DEFAULT_SESSION_GAP_SECONDS,
    progress: ProgressCallback | None = None,
) -> ImportResult:
    """Import one native :class:`NativeRun` into ``project`` (COPY — the
    source is only read, never modified).

    Each planned session (see :func:`plan_run`) becomes ONE session in the
    project: :func:`~seestar_controller.store.start_session` at the first
    frame's instant, every file stored via
    :func:`~seestar_controller.store.store_frame` (COPIED into
    ``subs/<session>/`` / ``stacks/<session>/`` with its ``frames`` row — JD
    from the FITS ``DATE-OBS``, exposure/gain/target from the header with
    the filename as fallback), then
    :func:`~seestar_controller.store.close_session` at the last frame's
    instant.

    - ``gap_seconds`` — the session-split gap (see :func:`plan_run`);
    - ``progress`` — optional ``progress(done, total, name)`` callback.

    When the project's ``project.json`` ``target`` is still the ``None``
    placeholder, it is filled from the run as ``{"name", "ra_deg",
    "dec_deg"}`` and saved (see the module docstring).

    Raises :class:`~.errors.NativeImportError` when the run has no
    importable files or the project has an open session (close it first —
    an import never silently ends a live session). Individual file
    failures are collected in :attr:`ImportResult.failures`.
    """
    plan = plan_run(run, gap_seconds=gap_seconds)
    if not plan:
        raise NativeImportError(
            f"run {run.target!r} has no importable FITS files "
            f"({len(run.files)} file(s) scanned)"
        )
    open_session = get_open_session(project)
    if open_session is not None:
        raise NativeImportError(
            f"project {project.slug!r} has an open session ({open_session.id!r}) — "
            "close it before importing an old run"
        )
    total = sum(len(ps.files) for ps in plan)
    failures: list[tuple[str, str]] = []
    sessions: list[ImportedSession] = []
    done = 0
    for ps in plan:
        try:
            session_id = start_session(project, started_at=ps.started_at)
        except SessionOpenError as exc:
            raise NativeImportError(str(exc)) from exc
        n_subs = 0
        n_stacks = 0
        try:
            for pf in ps.files:
                try:
                    fits_bytes = pf.file.path.read_bytes()
                    exposure = (
                        pf.header.exposure
                        if pf.header.exposure is not None
                        else pf.file.meta.exposure
                    )
                    meta: dict[str, Any] = {
                        "exposure": exposure,
                        "gain": pf.header.gain,
                        "target": {"name": pf.header.object or ps.target},
                    }
                    store_frame(project, session_id, pf.file.kind, fits_bytes, meta=meta)
                except Exception as exc:  # noqa: BLE001 - collected per file
                    failures.append((pf.file.name, f"{type(exc).__name__}: {exc}"))
                else:
                    if pf.file.kind == KIND_SUB:
                        n_subs += 1
                    else:
                        n_stacks += 1
                done += 1
                if progress is not None:
                    progress(done, total, pf.file.name)
        finally:
            closed = close_session(project, session_id, ended_at=ps.ended_at)
        sessions.append(
            ImportedSession(
                session_id=session_id,
                started_at=closed.started_at,
                ended_at=closed.ended_at or "",
                n_subs=n_subs,
                n_stacks=n_stacks,
            )
        )
    # fill the project target placeholder from the run (header OBJECT/RA/DEC)
    target_name: str | None = None
    ra_deg: float | None = None
    dec_deg: float | None = None
    for ps in plan:
        if ps.target and ps.target != run.target:
            target_name = ps.target
        if ra_deg is None:
            ra_deg = ps.ra_deg
        if dec_deg is None:
            dec_deg = ps.dec_deg
        if target_name is not None and ra_deg is not None and dec_deg is not None:
            break
    if target_name is None:
        target_name = run.target
    if project.config.get("target") is None:
        project.config["target"] = {
            "name": target_name,
            "ra_deg": ra_deg,
            "dec_deg": dec_deg,
        }
        project.save_config()
    return ImportResult(
        target=run.target,
        project_slug=project.slug,
        project_path=project.path,
        sessions=tuple(sessions),
        n_files=total - len(failures),
        failures=tuple(failures),
        target_name=target_name,
        ra_deg=ra_deg,
        dec_deg=dec_deg,
    )
