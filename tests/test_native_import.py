"""Tests for :mod:`seestar_controller.native_import` — the pure importer of
old runs from the scope's native ``MyWorks/`` storage (native-run-import
ticket 01, ``.scratch/native-run-import/issues/01-import-native-run.md``).

Pure tests: no ``gi``, no PySide6, no network. The source is a synthetic
``MyWorks`` tree in ``tmp_path`` (volume root, ``MyWorks`` dir, and a single
target folder copied to disk), with minimal FITS headers (DATE-OBS,
EXPTIME, GAIN, OBJECT, RA, DEC, FILTER, SITELAT/SITELONG) built with
astropy — like tests/test_stack_subs.py. Asserted: filename classification
(``Light_*`` -> sub, ``Stacked_<n>_*`` / ``DSO_Stacked_*`` -> stack, ``.jpg``
/ ``_thn.jpg`` / ``.avi`` skipped), folder pairing incl. the legacy
``<Target>-sub`` hyphen form, session splitting by timestamp gaps, the COPY
into ``subs/<session>/`` / ``stacks/<session>/`` with ``frames`` rows, JD
from DATE-OBS, session start/end from the frames, the project ``target``
config fill, the open-session refusal, per-file failure collection, and that
the source is left untouched. The package boundary (no gi/PySide6/link, lazy
astropy) is enforced separately in tests/test_native_import_boundary.py.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits as pyfits
from astropy.time import Time

from seestar_controller.native_import import (
    DEFAULT_SESSION_GAP_SECONDS,
    NativeImportError,
    classify_file,
    import_run,
    parse_native_filename,
    plan_run,
    read_fits_header,
    scan_runs,
)
from seestar_controller.store import (
    KIND_STACK,
    KIND_SUB,
    close_session,
    create_project,
    get_frame_path,
    get_open_session,
    list_frames,
    list_sessions,
    open_project,
    read_frame_bytes,
    start_session,
)

SIZE = 8


def make_fits(
    path: Path,
    date_obs: str,
    *,
    obj: str = "M 81",
    exptime: float = 10.0,
    gain: float = 80,
    ra: float = 98.36667,
    dec: float = 4.880833,
    filt: str = "IRCUT",
) -> bytes:
    """Write a small valid FITS file with a full native header; returns bytes."""
    hdu = pyfits.PrimaryHDU(data=np.full((SIZE, SIZE), 1.0, dtype=np.float32))
    hdu.header["DATE-OBS"] = date_obs
    hdu.header["EXPTIME"] = exptime
    hdu.header["GAIN"] = gain
    hdu.header["OBJECT"] = obj
    hdu.header["RA"] = ra
    hdu.header["DEC"] = dec
    hdu.header["FILTER"] = filt
    hdu.header["SITELAT"] = 48.1
    hdu.header["SITELONG"] = 2.3
    path.parent.mkdir(parents=True, exist_ok=True)
    pyfits.HDUList([hdu]).writeto(path, overwrite=True)
    return path.read_bytes()


# --- the synthetic MyWorks source --------------------------------------------------
#
# volume/
#   MyWorks/
#     M 81/            Stacked_3_...fit + .jpg + _thn.jpg + .avi
#     M 81_sub/        3 subs night 1 + 2 subs night 2 (gap > 10 min)
#     Algol-sub/       legacy hyphen subs, no stack folder
#     Lunar/           one DSO_Stacked_ stack
#   DarLibrary/        MasterDark (sibling of MyWorks — never scanned)

NIGHT1 = [("20250607-221746", "2025-06-07T22:17:46.000"),
          ("20250607-221758", "2025-06-07T22:17:58.000"),
          ("20250607-221810", "2025-06-07T22:18:10.000")]
NIGHT2 = [("20250608-030000", "2025-06-08T03:00:00.000"),
          ("20250608-030010", "2025-06-08T03:00:10.000")]


@pytest.fixture()
def volume(tmp_path) -> Path:
    """A synthetic native capture volume (root containing MyWorks/)."""
    root = tmp_path / "volume"
    myworks = root / "MyWorks"
    for ts, date_obs in NIGHT1:
        make_fits(myworks / "M 81_sub" / f"Light_M 81_10.0s_IRCUT_{ts}.fit", date_obs)
    for ts, date_obs in NIGHT2:
        make_fits(myworks / "M 81_sub" / f"Light_M 81_10.0s_IRCUT_{ts}.fit", date_obs)
    make_fits(
        myworks / "M 81" / "Stacked_3_M 81_10.0s_IRCUT_20250607-221812.fit",
        "2025-06-07T22:18:12.000",
    )
    # previews / thumbnails / video next to the stack — all skipped
    (myworks / "M 81" / "Stacked_3_M 81_10.0s_IRCUT_20250607-221812.jpg").write_bytes(b"jpg")
    (myworks / "M 81" / "Stacked_3_M 81_10.0s_IRCUT_20250607-221812_thn.jpg").write_bytes(b"t")
    (myworks / "M 81" / "session.avi").write_bytes(b"avi")
    # legacy hyphen sub folder, no matching stack folder
    make_fits(
        myworks / "Algol-sub" / "Light_Algol_90.0s_LP_20240319-225247.fit",
        "2024-03-19T22:52:47.000",
        obj="Algol",
        exptime=90.0,
        filt="LP",
        ra=46.0,
        dec=40.9,
    )
    # a DSO batch stack (underscore date-time separator)
    make_fits(
        myworks / "Lunar" / "DSO_Stacked_33_Lunar_20.0s_20250701_201000.fit",
        "2025-07-01T20:10:00.000",
        obj="Lunar",
        exptime=20.0,
    )
    # master darks live BESIDE MyWorks — never scanned
    make_fits(root / "DarLibrary" / "MasterDark_0001.fit", "2025-01-01T00:00:00.000", obj="dark")
    return root


@pytest.fixture()
def project_root(tmp_path) -> Path:
    root = tmp_path / "projects"
    root.mkdir()
    return root


# --- filename classification ---------------------------------------------------------


def test_parse_native_filename_kinds_and_fields():
    sub = parse_native_filename("Light_M 81_10.0s_IRCUT_20250607-221746.fit")
    assert sub is not None
    assert sub.kind == KIND_SUB and sub.target == "M 81"
    assert sub.exposure == 10.0 and sub.filter == "IRCUT" and sub.stacked_count is None
    assert sub.timestamp == datetime(2025, 6, 7, 22, 17, 46, tzinfo=UTC)
    stack = parse_native_filename("Stacked_37_M 81_10.0s_IRCUT_20250607-221810.fits")
    assert stack is not None
    assert stack.kind == KIND_STACK and stack.stacked_count == 37 and stack.filter == "IRCUT"
    dso = parse_native_filename("DSO_Stacked_33_M 81_20.0s_20260311_213509.fit")
    assert dso is not None
    assert dso.kind == KIND_STACK and dso.target == "M 81" and dso.stacked_count == 33
    assert dso.exposure == 20.0 and dso.timestamp == datetime(2026, 3, 11, 21, 35, 9, tzinfo=UTC)
    # no filter token
    noflt = parse_native_filename("Light_X_10.0s_20250607-221746.fit")
    assert noflt is not None and noflt.filter is None and noflt.target == "X"


def test_classify_file_skips_previews_videos_aux_and_darks():
    assert classify_file("Light_M 81_10.0s_IRCUT_20250607-221746.fit") == KIND_SUB
    assert classify_file("Stacked_1_Mizar_10.0s_IRCUT_20250717-203726.fit") == KIND_STACK
    assert classify_file("DSO_Stacked_33_M 81_20.0s_20260311_213509.fit") == KIND_STACK
    assert classify_file("Light_M 81_10.0s_IRCUT_20250607-221746.jpg") is None
    assert classify_file("Light_M 81_10.0s_IRCUT_20250607-221746_thn.jpg") is None
    assert classify_file("session.avi") is None
    assert classify_file("notes.txt") is None
    assert classify_file("MasterDark_0001.fit") is None


# --- scanning --------------------------------------------------------------------------


def test_scan_runs_pairs_sub_suffixes_and_skips_non_runs(volume):
    runs = scan_runs(volume)
    by_target = {r.target: r for r in runs}
    assert set(by_target) == {"M 81", "Algol", "Lunar"}  # DarLibrary is not inside MyWorks
    m81 = by_target["M 81"]
    assert m81.stack_dir == volume / "MyWorks" / "M 81"
    assert m81.sub_dir == volume / "MyWorks" / "M 81_sub"
    assert len(m81.files) == 6  # 5 subs + 1 stack; jpg/_thn/avi skipped
    assert len(m81.subs) == 5 and len(m81.stacks) == 1
    # legacy hyphen form, no stack folder
    algol = by_target["Algol"]
    assert algol.sub_dir == volume / "MyWorks" / "Algol-sub"
    assert algol.stack_dir is None and len(algol.files) == 1
    # sorted by first timestamp
    assert [r.target for r in runs] == ["Algol", "M 81", "Lunar"]


def test_scan_runs_accepts_the_myworks_dir_itself_and_a_single_target_folder(volume):
    myworks = volume / "MyWorks"
    assert {r.target for r in scan_runs(myworks)} == {"M 81", "Algol", "Lunar"}
    target_folder = volume / "MyWorks" / "M 81_sub"
    runs = scan_runs(target_folder)
    assert len(runs) == 1 and runs[0].target == "M 81_sub"
    assert len(runs[0].files) == 5


def test_scan_runs_rejects_a_missing_source(tmp_path):
    with pytest.raises(NativeImportError):
        scan_runs(tmp_path / "nope")


def test_scan_runs_empty_myworks_yields_no_runs(tmp_path):
    (tmp_path / "MyWorks").mkdir()
    assert scan_runs(tmp_path) == []


# --- FITS header reading -----------------------------------------------------------------


def test_read_fits_header_reads_the_native_cards(volume):
    path = volume / "MyWorks" / "M 81_sub" / "Light_M 81_10.0s_IRCUT_20250607-221746.fit"
    header = read_fits_header(path)
    assert header.date_obs == "2025-06-07T22:17:46.000"
    assert header.instant == datetime(2025, 6, 7, 22, 17, 46, tzinfo=UTC)
    assert header.exposure == 10.0 and header.gain == 80.0
    assert header.object == "M 81" and header.ra == 98.36667 and header.dec == 4.880833
    assert header.filter == "IRCUT" and header.sitelat == 48.1 and header.sitelong == 2.3
    # from bytes too
    assert read_fits_header(path.read_bytes()).object == "M 81"
    # non-FITS bytes -> empty header, no raise
    garbage = read_fits_header(b"not a fits file")
    assert garbage.instant is None and garbage.object is None


# --- planning / session split --------------------------------------------------------------


def test_plan_run_splits_sessions_by_timestamp_gap(volume):
    run = next(r for r in scan_runs(volume) if r.target == "M 81")
    plan = plan_run(run, gap_seconds=DEFAULT_SESSION_GAP_SECONDS)
    assert len(plan) == 2
    night1, night2 = plan
    assert night1.started_at == datetime(2025, 6, 7, 22, 17, 46, tzinfo=UTC)
    assert night1.ended_at == datetime(2025, 6, 7, 22, 18, 12, tzinfo=UTC)  # incl. the stack
    assert night1.n_subs == 3 and night1.n_stacks == 1
    assert night1.target == "M 81" and night1.ra_deg == 98.36667 and night1.dec_deg == 4.880833
    assert night2.n_subs == 2 and night2.n_stacks == 0
    assert night2.started_at == datetime(2025, 6, 8, 3, 0, 0, tzinfo=UTC)
    # a tiny gap keeps everything in one session
    assert len(plan_run(run, gap_seconds=3600 * 24)) == 1
    with pytest.raises(ValueError):
        plan_run(run, gap_seconds=0)


def test_plan_run_uses_date_obs_over_filename_timestamp(volume):
    # the filename says 22:17:46 but DATE-OBS says 22:20:00 — DATE-OBS wins
    run = next(r for r in scan_runs(volume) if r.target == "Algol")
    (path,) = [f.path for f in run.files]
    make_fits(path, "2024-03-19T23:59:00.000", obj="Algol", exptime=90.0, filt="LP")
    plan = plan_run(run)
    assert len(plan) == 1
    assert plan[0].started_at == datetime(2024, 3, 19, 23, 59, 0, tzinfo=UTC)


# --- import -----------------------------------------------------------------------------


def test_import_run_copies_files_and_writes_session_and_frame_rows(volume, project_root):
    project = create_project("M 81 history", root=project_root)
    run = next(r for r in scan_runs(volume) if r.target == "M 81")
    result = import_run(project, run)

    assert result.target == "M 81" and result.n_files == 6 and result.failures == ()
    assert len(result.sessions) == 2
    first, second = result.sessions
    assert first.session_id == "20250607T221746000000Z"
    assert first.n_subs == 3 and first.n_stacks == 1
    assert second.n_subs == 2 and second.n_stacks == 0

    # one store session per planned session, started/ended from the frames
    sessions = list_sessions(project)
    assert [s.id for s in sessions] == [first.session_id, second.session_id]
    assert sessions[0].started_at == "2025-06-07T22:17:46.000+00:00"
    assert sessions[0].ended_at == "2025-06-07T22:18:12.000+00:00"
    assert all(s.ended_at is not None for s in sessions)  # imported sessions are closed

    # frames rows: kinds, project-relative paths, JD from DATE-OBS, header meta
    frames = list_frames(project)
    assert len(frames) == 6
    subs1 = [f for f in frames if f.session_id == first.session_id and f.kind == KIND_SUB]
    stacks1 = [f for f in frames if f.session_id == first.session_id and f.kind == KIND_STACK]
    assert len(subs1) == 3 and len(stacks1) == 1
    assert all(f.path.startswith(f"subs/{first.session_id}/") for f in subs1)
    assert all(f.path.startswith(f"stacks/{first.session_id}/") for f in stacks1)
    for f in frames:
        assert f.exposure == 10.0 and f.gain == 80.0 and f.target == "M 81"
    jd0 = subs1[0].jd
    assert jd0 == pytest.approx(float(Time("2025-06-07T22:17:46.000", scale="utc").jd))
    assert subs1[0].utc == "2025-06-07T22:17:46.000+00:00"

    # the files were COPIED into the project (bytes identical to the source)
    source_bytes = (volume / "MyWorks" / "M 81_sub" / "Light_M 81_10.0s_IRCUT_20250607-221746.fit").read_bytes()
    stored = read_frame_bytes(project, subs1[0])
    assert stored == source_bytes
    assert get_frame_path(project, subs1[0]).is_file()

    # the project target placeholder was filled from OBJECT/RA/DEC
    assert project.config["target"] == {"name": "M 81", "ra_deg": 98.36667, "dec_deg": 4.880833}


def test_import_run_leaves_the_source_untouched(volume, project_root):
    before = {
        p: (p.stat().st_mtime_ns, p.read_bytes())
        for p in sorted(volume.rglob("*"))
        if p.is_file()
    }
    project = create_project("import", root=project_root)
    for run in scan_runs(volume):
        import_run(project, run)
    after = {
        p: (p.stat().st_mtime_ns, p.read_bytes())
        for p in sorted(volume.rglob("*"))
        if p.is_file()
    }
    assert before == after  # no file added / modified / removed in the source
    # 6 (M 81) + 1 (Algol) + 1 (Lunar DSO stack)
    assert len(list_frames(project)) == 8


def test_import_run_legacy_hyphen_sub_folder(volume, project_root):
    project = create_project("algol", root=project_root)
    run = next(r for r in scan_runs(volume) if r.target == "Algol")
    result = import_run(project, run)
    assert result.n_files == 1
    (frame,) = list_frames(project)
    assert frame.kind == KIND_SUB
    assert frame.exposure == 90.0 and frame.target == "Algol"
    assert frame.path.startswith(f"subs/{result.sessions[0].session_id}/")
    assert project.config["target"]["name"] == "Algol"


def test_import_run_refuses_a_project_with_an_open_session(volume, project_root):
    project = create_project("live", root=project_root)
    start_session(project, started_at="2026-12-01T20:00:00+00:00")
    run = next(r for r in scan_runs(volume) if r.target == "M 81")
    with pytest.raises(NativeImportError, match="open session"):
        import_run(project, run)
    # nothing was written
    assert list_frames(project) == []
    session = get_open_session(project)
    assert session is not None
    close_session(project, session.id)


def test_import_run_collects_per_file_failures(volume, project_root, tmp_path):
    project = create_project("corrupt", root=project_root)
    run = next(r for r in scan_runs(volume) if r.target == "Lunar")
    # corrupt the only stack file
    run.files[0].path.write_bytes(b"garbage, not FITS")
    result = import_run(project, run)
    assert result.n_files == 0
    assert len(result.failures) == 1
    assert "DSO_Stacked_33" in result.failures[0][0]
    # the session still exists (empty but closed)
    (session,) = list_sessions(project)
    assert session.ended_at is not None
    assert list_frames(project) == []


def test_import_run_empty_run_raises(tmp_path, project_root):
    from seestar_controller.native_import import NativeRun

    project = create_project("empty", root=project_root)
    with pytest.raises(NativeImportError, match="no importable"):
        import_run(project, NativeRun(target="X", stack_dir=None, sub_dir=None, files=[]))


def test_import_run_progress_callback(volume, project_root):
    project = create_project("progress", root=project_root)
    run = next(r for r in scan_runs(volume) if r.target == "M 81")
    calls: list[tuple[int, int, str]] = []
    import_run(project, run, progress=lambda d, t, n: calls.append((d, t, n)))
    assert len(calls) == 6
    assert calls[-1][0] == 6 and calls[-1][1] == 6


def test_import_run_does_not_overwrite_an_existing_project_target(volume, project_root):
    project = create_project("keep target", root=project_root)
    project.config["target"] = {"name": "Custom", "ra_deg": 1.0, "dec_deg": 2.0}
    project.save_config()
    run = next(r for r in scan_runs(volume) if r.target == "M 81")
    import_run(project, run)
    reopened = open_project(project.path)
    assert reopened.config["target"] == {"name": "Custom", "ra_deg": 1.0, "dec_deg": 2.0}
