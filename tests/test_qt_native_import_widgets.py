"""Widget-layer tests for the native-run import UI of the PySide6 Projects
view (native-run-import ticket 01,
``.scratch/native-run-import/issues/01-import-native-run.md``) — these SKIP
when PySide6 is not installed (headless CI without the `gui` extra) via
``pytest.importorskip("PySide6")``; when PySide6 IS installed they run
headless on the offscreen QPA platform (``QT_QPA_PLATFORM=offscreen`` from
tests/conftest.py).

What is asserted when they run: the Projects view's "Import from native
scope storage (MyWorks)" area scans a synthetic native source folder on a
worker thread (marshalled back through the app's ``invoke_on_main``
zero-timer with the RuntimeError guard), lists the target runs (incl. the
legacy ``<Target>-sub`` folder), and imports the selected run — into a NEW
project (created through the shared project controller, prefilled name
from the run) or into an EXISTING project — on a worker thread against a
fresh store handle: one session per timestamp-gap-split night, FITS files
copied into ``subs/<session>/`` / ``stacks/<session>/`` with ``frames`` rows
(JD from DATE-OBS), the source left untouched, the browser re-rendered with
the imported sessions, and inline errors for a missing source / an empty
source / clicking import before scanning. No network.
"""

import time
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication
from test_native_import import make_fits

from seestar_controller.store import (
    KIND_STACK,
    KIND_SUB,
    list_frames,
    list_sessions,
)
from seestar_controller.ui.project_controller import ProjectController
from seestar_controller.ui.state import AppState

NIGHT1 = [("20250607-221746", "2025-06-07T22:17:46.000"),
          ("20250607-221758", "2025-06-07T22:17:58.000"),
          ("20250607-221810", "2025-06-07T22:18:10.000")]
NIGHT2 = [("20250608-030000", "2025-06-08T03:00:00.000"),
          ("20250608-030010", "2025-06-08T03:00:10.000")]


@pytest.fixture(scope="session")
def qapp():
    """One QApplication for the whole session (offscreen via conftest)."""
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def state(tmp_path):
    """An AppState rooted in tmp_path with the project root in tmp_path."""
    state = AppState(tmp_path / "settings.json")
    (tmp_path / "projects").mkdir()
    state.set_setting("project_root", str(tmp_path / "projects"))
    state.save()
    return state


@pytest.fixture()
def project_controller(state):
    return ProjectController(state)


@pytest.fixture()
def volume(tmp_path) -> Path:
    """A synthetic native capture volume: MyWorks/M 81 (+ _sub, two nights),
    the legacy Algol-sub folder, previews/avi that must be skipped."""
    myworks = tmp_path / "volume" / "MyWorks"
    for ts, date_obs in NIGHT1 + NIGHT2:
        make_fits(myworks / "M 81_sub" / f"Light_M 81_10.0s_IRCUT_{ts}.fit", date_obs)
    make_fits(
        myworks / "M 81" / "Stacked_3_M 81_10.0s_IRCUT_20250607-221812.fit",
        "2025-06-07T22:18:12.000",
    )
    (myworks / "M 81" / "Stacked_3_M 81_10.0s_IRCUT_20250607-221812.jpg").write_bytes(b"jpg")
    (myworks / "M 81" / "Stacked_3_M 81_10.0s_IRCUT_20250607-221812_thn.jpg").write_bytes(b"t")
    (myworks / "M 81" / "session.avi").write_bytes(b"avi")
    make_fits(
        myworks / "Algol-sub" / "Light_Algol_90.0s_LP_20240319-225247.fit",
        "2024-03-19T22:52:47.000",
        obj="Algol",
        exptime=90.0,
        filt="LP",
    )
    return tmp_path / "volume"


@pytest.fixture()
def view(qapp, project_controller):
    from seestar_controller.qt.app import invoke_on_main
    from seestar_controller.qt.projects_view import ProjectsView

    w = ProjectsView(project_controller, invoke_on_main=invoke_on_main)
    yield w
    w.deleteLater()


def _pump(qapp, predicate=None, timeout: float = 10.0) -> None:
    """Process pending events (the app's ``invoke_on_main`` is a zero-timer
    WITH the QApplication as context) until ``predicate()`` is true."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate is None or predicate():
            qapp.processEvents()
            return
        time.sleep(0.02)
    qapp.processEvents()


def _scan(qapp, view, source: Path) -> None:
    """Set the source, click Scan, and pump until the scan worker is done."""
    view.import_source_entry.setText(str(source))
    view.click_import_scan()
    _pump(qapp, lambda: not view.import_busy)


def _run_index(view, prefix: str) -> int:
    for i in range(view.import_run_count()):
        if view.import_run_label(i).startswith(prefix):
            return i
    raise AssertionError(f"no run labelled {prefix!r} in {[view.import_run_label(i) for i in range(view.import_run_count())]}")


# --- scan -----------------------------------------------------------------------------


def test_scan_lists_the_native_runs(qapp, view, volume):
    _scan(qapp, view, volume)
    assert view.import_run_count() == 2
    labels = [view.import_run_label(i) for i in range(view.import_run_count())]
    # sorted by first timestamp: Algol (2024) first, then M 81
    assert labels[0].startswith("Algol — 1 subs, 0 stacks")
    assert labels[1].startswith("M 81 — 5 subs, 1 stacks")
    assert "2025-06-07" in labels[1]
    assert "found 2 run(s)" in view.import_status_label.text()


def test_scan_missing_source_shows_inline_error(qapp, view, tmp_path):
    _scan(qapp, view, tmp_path / "does-not-exist")
    assert "scan failed" in view.import_status_label.text()
    assert view.import_run_count() == 0


def test_scan_empty_myworks_reports_no_runs(qapp, view, tmp_path):
    (tmp_path / "empty" / "MyWorks").mkdir(parents=True)
    _scan(qapp, view, tmp_path / "empty")
    assert "no runs found" in view.import_status_label.text()


def test_import_before_scan_shows_hint(qapp, view, volume):
    view.click_import()
    assert "pick a run" in view.import_status_label.text()


# --- import into a NEW project ----------------------------------------------------------


def test_import_run_into_a_new_project(qapp, view, project_controller, volume, tmp_path):
    assert view.import_dest_count() == 1
    assert view.import_dest_label(0) == "New project…"  # no projects yet
    _scan(qapp, view, volume)
    view.select_import_run(_run_index(view, "M 81"))
    # the new-project name was prefilled from the run's target
    assert view.import_new_name_entry.text() == "M 81"
    view.click_import()
    _pump(qapp, lambda: "imported" in view.import_status_label.text() or "failed" in view.import_status_label.text())
    assert "imported M 81" in view.import_status_label.text()
    assert "2 session(s), 6 frame(s)" in view.import_status_label.text()

    # the new project was created through the controller and is current
    current = project_controller.current
    assert current is not None and current.name == "M 81"
    assert view.row_count() == 1 and view.is_current_row(0)
    assert view.import_dest_count() == 2  # current + New project…
    assert view.import_dest_label(0) == "Current project — M 81"

    # one session per night (timestamp gap), frames copied + rows written
    sessions = list_sessions(current)
    assert len(sessions) == 2
    assert sessions[0].started_at == "2025-06-07T22:17:46.000+00:00"
    assert sessions[0].ended_at == "2025-06-07T22:18:12.000+00:00"
    frames = list_frames(current)
    assert len(frames) == 6
    assert sum(1 for f in frames if f.kind == KIND_SUB) == 5
    assert sum(1 for f in frames if f.kind == KIND_STACK) == 1
    assert all(f.path.startswith(("subs/", "stacks/")) for f in frames)
    assert all(f.target == "M 81" and f.exposure == 10.0 for f in frames)
    # JD from DATE-OBS
    from astropy.time import Time

    first_sub = next(f for f in frames if f.kind == KIND_SUB)
    assert first_sub.jd == pytest.approx(float(Time("2025-06-07T22:17:46.000", scale="utc").jd))
    # the copied file exists in the project with the source bytes
    source = volume / "MyWorks" / "M 81_sub" / "Light_M 81_10.0s_IRCUT_20250607-221746.fit"
    stored = (current.path / first_sub.path).read_bytes()
    assert stored == source.read_bytes()
    # the project target was filled from the header (persisted project.json;
    # the main-thread handle's in-memory config is not reloaded)
    import json

    persisted = json.loads((current.path / "project.json").read_text())
    assert persisted["target"]["name"] == "M 81"

    # the browser re-rendered with the imported sessions
    assert view.session_count() == 2
    assert "3 subs" in view.session_row_subtitle(0)

    # the source was not touched
    assert source.is_file() and len(list((volume / "MyWorks" / "M 81_sub").iterdir())) == 5


# --- import into an EXISTING project ------------------------------------------------------


def test_import_run_into_an_existing_project(qapp, view, project_controller, volume):
    existing = project_controller.create_project("Existing campaign")
    assert view.import_dest_label(0) == "Current project — Existing campaign"
    _scan(qapp, view, volume)
    view.select_import_run(_run_index(view, "Algol"))  # legacy -sub run, 1 sub
    view.select_import_dest(0)  # the current (existing) project
    view.click_import()
    _pump(qapp, lambda: "imported" in view.import_status_label.text() or "failed" in view.import_status_label.text())
    assert "imported Algol" in view.import_status_label.text()
    assert "1 session(s), 1 frame(s)" in view.import_status_label.text()
    sessions = list_sessions(existing)
    assert len(sessions) == 1
    (frame,) = list_frames(existing)
    assert frame.kind == KIND_SUB and frame.exposure == 90.0 and frame.target == "Algol"
    assert frame.path.startswith(f"subs/{sessions[0].id}/")
    # the existing project's target placeholder was filled from the run header
    # (persisted project.json — the main-thread handle's config is not reloaded)
    import json

    persisted = json.loads((existing.path / "project.json").read_text())
    assert persisted["target"]["name"] == "Algol"
    assert view.session_count() == 1


def test_import_while_busy_is_ignored(qapp, view, volume):
    _scan(qapp, view, volume)
    view.select_import_run(_run_index(view, "M 81"))
    # force the busy flag (a second click while a worker runs is ignored)
    view._import_busy = True
    view.click_import()
    assert "importing" not in view.import_status_label.text()
    assert view.import_run_count() == 2  # unchanged, no worker started
