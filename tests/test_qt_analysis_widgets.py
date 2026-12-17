"""Widget-layer tests for the PySide6 Lightcurve page (pyside6-migration
ticket 06, porting :mod:`seestar_controller.analysis.lightcurve_view` and
:mod:`seestar_controller.analysis.period_view` from GTK) — these SKIP when
PySide6 is not installed (headless CI without the ``gui`` extra) via
``pytest.importorskip("PySide6")``, mirroring the gi guard pattern. When
PySide6 IS installed they run headless on the offscreen QPA platform
(``QT_QPA_PLATFORM=offscreen`` from tests/conftest.py); every widget test
requests the session-scoped ``qapp`` fixture (xdist workers crash if a
QWidget is built without a QApplication). No network: the store fixtures
are synthetic tmp projects (sub-frames + measurements), no catalog/solver.

What is asserted when they run: the wiring —
``build_view("lightcurve", lightcurve_controller=..., period_controller=...,
invoke_on_main=...)`` hands the shared pure analysis controllers to the
Lightcurve page (standalone construction creates a period controller bound
to its own lightcurve controller), "lightcurve" is a pure-layer navigation
entry (:data:`seestar_controller.qt.views.QT_VIEWS` is the grouped
:data:`~seestar_controller.qt.views.NAVIGATION` registry flattened, with
the Qt-only astrometry entry re-homed under Image), and an unknown id still raises
:class:`~seestar_controller.ui.state.UnknownViewError`. Behavior against a
tmp project with two synthetic sessions: the mag-vs-JD matplotlib canvas
(one color per session, legend, excluded points red, inverted mag axis)
plus the per-frame table (one row per point, excluded checkbox), the
empty-state placeholders (no project / no measurements), the Refresh
button, wheel zoom / drag pan / double-click reset through the pure
transform math (the axes rectangle is pinned to the pure
:class:`~seestar_controller.analysis.lightcurve.PlotGeometry`, so
:func:`~...lightcurve.data_to_screen` maps to widget pixels exactly),
click-a-point and table-row outlier flagging (persisted in the store), the
period panel (Compute periodogram on a daemon worker thread with the
result marshalled onto the Qt main thread through
``QTimer.singleShot(0, QApplication.instance(), cb)``, peak click selects
AND persists the period, manual period entry validated + persisted,
invalid entry as a red status, folded plot hit-test toggling the outlier
flag), the CSV export helpers, listener removal on widget destroy, and the
worker-thread regressions (a listener notification from a worker thread
renders on the main thread; the module-level ``invoke_on_main`` delivers a
worker-thread callback on the main thread).
"""

import io
import json
import sys
import threading
import time
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from astropy.io import fits as pyfits

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop
from PySide6.QtWidgets import QApplication

from seestar_controller.analysis.fold import (
    FoldError,
    PeriodController,
    folded_window,
    periodogram_window,
)
from seestar_controller.analysis.lightcurve import (
    ZOOM_FACTOR,
    LightcurveController,
    data_to_screen,
    full_window,
    pan_window,
    session_color,
    zoom_window_at,
)
from seestar_controller.store import (
    KIND_SUB,
    add_measurement,
    close_session,
    create_project,
    lightcurve,
    list_sessions,
    start_session,
    store_frame,
)
from seestar_controller.ui.state import UnknownViewError

T0 = datetime(2026, 11, 20, 22, 0, 0, tzinfo=UTC)
JD0 = 2460000.5


def frozen(dt: datetime):
    return lambda: dt


def fits_bytes(date_obs: str) -> bytes:
    """A small valid FITS file with the given DATE-OBS (drives the frame jd)."""
    hdu = pyfits.PrimaryHDU(data=np.zeros((8, 8), dtype=np.float32))
    hdu.header["DATE-OBS"] = date_obs
    hdu.header["EXPTIME"] = 10.0
    hdu.header["OBJECT"] = "M 42"
    buf = io.BytesIO()
    pyfits.HDUList([hdu]).writeto(buf)
    return buf.getvalue()


def date_obs_str(offset_seconds: float) -> str:
    instant = T0 + timedelta(seconds=offset_seconds)
    return instant.isoformat(timespec="milliseconds").replace("+00:00", "")


def pump(qapp, rounds: int = 10) -> None:
    """Drain the Qt event loop (runs the queued zero-timer ``invoke_on_main``
    callbacks — offscreen there is no real main loop running in tests)."""
    for _ in range(rounds):
        qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
        time.sleep(0.002)


def wait_until(qapp, predicate, timeout: float = 30.0) -> bool:
    """Pump the Qt event loop until ``predicate`` holds (the queued
    zero-timer ``invoke_on_main`` callbacks only run while pumping)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pump(qapp, rounds=5)
        if predicate():
            return True
        time.sleep(0.01)
    pump(qapp)
    return predicate()


@pytest.fixture(scope="session")
def qapp():
    """One QApplication for the whole session (offscreen via conftest)."""
    return QApplication.instance() or QApplication([])


def add_session_points(
    project,
    *,
    clock: datetime,
    jds: list[float],
    mags: list[float],
    mag_errs: list[float | None] | None = None,
    excluded: list[bool] | None = None,
) -> str:
    """One session with one sub-frame + one measurement per (jd, mag) pair.
    Returns the session id (any still-open session is closed first)."""
    for open_session in list_sessions(project):
        if open_session.ended_at is None:
            close_session(project, open_session.id)
    session_id = start_session(project, clock=frozen(clock))
    mag_errs = mag_errs if mag_errs is not None else [None] * len(jds)
    excluded = excluded if excluded is not None else [False] * len(jds)
    for i, (jd, mag) in enumerate(zip(jds, mags)):
        frame = store_frame(
            project, session_id, KIND_SUB, fits_bytes(date_obs_str(10.0 * i))
        )
        add_measurement(
            project,
            frame.id,
            mag,
            jd=jd,
            mag_err=mag_errs[i],
            excluded=excluded[i],
        )
    close_session(project, session_id)
    return session_id


@pytest.fixture()
def project(tmp_path):
    p = create_project("M 42 night", root=tmp_path / "projects")
    yield p
    p.close()


def two_session_project(project) -> tuple[str, str]:
    """Two sessions with interleaved jds; session A has one excluded point."""
    session_a = add_session_points(
        project,
        clock=T0,
        jds=[JD0 + 0.10, JD0 + 0.20, JD0 + 0.30],
        mags=[12.10, 12.40, 12.20],
        mag_errs=[0.02, None, 0.03],
        excluded=[False, True, False],
    )
    session_b = add_session_points(
        project,
        clock=T0 + timedelta(days=1),
        jds=[JD0 + 0.15, JD0 + 0.25],
        mags=[12.30, 12.50],
    )
    return session_a, session_b


@pytest.fixture()
def sinusoid_project(project):
    """One session with 40 points following a 0.1 d sinusoid (a clean
    periodogram peak at ~0.1 d)."""
    n = 40
    jds = [JD0 + 0.5 * i / (n - 1) for i in range(n)]
    mags = [12.3 + 0.2 * np.sin(2.0 * np.pi * jd / 0.1) for jd in jds]
    add_session_points(
        project,
        clock=T0,
        jds=jds,
        mags=mags,
        mag_errs=[0.02] * n,
    )
    return project


def _controllers(project):
    """The shared pure analysis controllers over the tmp project, marshalling
    through the Qt zero-timer like the app binds them. Build them AFTER the
    test data is in the store: the controller's initial ``set_project``
    notification is queued through the zero-timer and would otherwise deliver
    a stale (empty) snapshot at the first pump."""
    from seestar_controller.qt.app import invoke_on_main

    lc = LightcurveController(project, invoke_on_main=invoke_on_main)
    pc = PeriodController(lc, invoke_on_main=invoke_on_main)
    return lc, pc


def _page(qapp, lc, pc):
    from seestar_controller.qt.lightcurve_view import LightcurvePage
    from seestar_controller.qt.viewer import invoke_on_main

    return LightcurvePage(lc, pc, invoke_on_main=invoke_on_main)


def _compute_periodogram(qapp, page) -> None:
    """Click Compute periodogram and pump until the worker finished (the
    store read is marshalled onto the main thread, so the loop must run)."""
    pv = page.period_view
    pv.compute_button.click()
    assert wait_until(qapp, lambda: page.period_controller.result is not None)
    assert wait_until(
        qapp, lambda: pv._compute_thread is not None and not pv._compute_thread.is_alive()
    )
    pump(qapp)


# --- wiring: build_view('lightcurve') + the navigation entries -------------------


def test_build_view_lightcurve_wires_controllers(qapp):
    from seestar_controller.qt.lightcurve_view import LightcurvePage
    from seestar_controller.qt.views import build_view

    lc = LightcurveController()
    pc = PeriodController(lc)
    page = build_view("lightcurve", lightcurve_controller=lc, period_controller=pc)
    try:
        assert isinstance(page, LightcurvePage)
        assert page.view_id == "lightcurve"
        assert page.lightcurve_controller is lc
        assert page.period_controller is pc
        assert page.lightcurve_view.controller is lc
        assert page.period_view.controller is pc
        assert page.period_view.controller.lightcurve_controller is lc
        # the page carries the plot + table, the period panel and the exports
        assert page.lightcurve_view.plot is not None
        assert page.lightcurve_view.table is not None
        assert page.period_view.periodogram_plot is not None
        assert page.period_view.folded_plot is not None
        assert page.export_csv_button.text() == "Export CSV"
        assert page.export_folded_csv_button.text() == "Export folded CSV"
    finally:
        page.deleteLater()
    # standalone: a fresh period controller bound to a fresh lightcurve one
    standalone = build_view("lightcurve")
    try:
        assert isinstance(standalone, LightcurvePage)
        assert (
            standalone.period_controller.lightcurve_controller
            is standalone.lightcurve_controller
        )
    finally:
        standalone.deleteLater()
    # an unknown id still raises UnknownViewError
    with pytest.raises(UnknownViewError):
        build_view("no-such-view")


def test_lightcurve_is_a_pure_layer_navigation_entry(qapp):
    from seestar_controller.qt.views import EXTRA_VIEWS, QT_VIEW_IDS, QT_VIEWS
    from seestar_controller.ui.state import VIEW_IDS, VIEWS

    # ui-layout ticket 01: the pure view list keeps its STABLE original ids
    # (plus the new status/stacking/movers ids); "lightcurve" is a pure-layer
    # view id. The Qt registry is grouped: QT_VIEWS is NAVIGATION flattened
    # in sidebar order, with astrometry (Qt-only) re-homed under Image.
    assert VIEW_IDS[:6] == (
        "observe", "enhance", "photometry", "lightcurve", "hr-diagram", "projects"
    )
    assert VIEW_IDS[6:] == ("status", "stacking", "movers")
    assert [v.id for v in VIEWS] == list(VIEW_IDS)
    assert [v.id for v in EXTRA_VIEWS] == ["astrometry"]
    assert [v.id for v in QT_VIEWS] == [
        "status", "projects", "observe", "stacking", "astrometry", "enhance",
        "photometry", "lightcurve", "movers", "hr-diagram",
    ]
    assert "lightcurve" in QT_VIEW_IDS


# --- lightcurve panel: placeholders, table, colors, refresh ----------------------


def test_lightcurve_page_empty_states(qapp):
    from seestar_controller.qt.lightcurve_view import LightcurveView

    # no project: the placeholder page shows
    view = LightcurveView()
    try:
        assert view.stack.currentWidget() is view.placeholder_label
        assert "No project open" in view.placeholder_label.text()
        assert view.table.rowCount() == 0
    finally:
        view.deleteLater()


def test_lightcurve_empty_project_placeholder(qapp, project):
    from seestar_controller.qt.lightcurve_view import LightcurveView

    lc = LightcurveController(project)  # no points yet
    view = LightcurveView(lc)
    try:
        assert view.stack.currentWidget() is view.placeholder_label
        assert "No measurements yet" in view.placeholder_label.text()
        assert view.table.rowCount() == 0
        assert view.plot_points() == ()
    finally:
        view.deleteLater()


def test_lightcurve_two_sessions_table_and_colors(qapp, project):
    two_session_project(project)
    lc, pc = _controllers(project)
    page = _page(qapp, lc, pc)
    try:
        view = page.lightcurve_view
        pump(qapp)
        assert view.stack.currentWidget() is not view.placeholder_label
        points = view.plot_points()
        assert len(points) == 5
        assert len(view.measurement_rows()) == 5
        # one color per session, from the pure palette assignment
        colors = view.session_colors()
        assert set(colors) == {p.session_id for p in points}
        for sid, color in colors.items():
            assert color == session_color(view.controller.snapshot.sessions, sid)
        # the excluded point's row is checked
        excluded_rows = [r for r in view.measurement_rows() if view.row_excluded(r)]
        assert len(excluded_rows) == 1
        mid = view.row_measurement_id(excluded_rows[0])
        assert mid == next(p.measurement_id for p in points if p.excluded)
        # the store agrees (the excluded point is flagged there too)
        assert sum(1 for m in lightcurve(project, include_excluded=True) if m.excluded) == 1
        # the status line carries the counts
        assert "5 point(s) across 2 session(s)" in view.status_label.text()
        # the canvas legend carries one entry per session
        legend = view.plot.axes.get_legend()
        assert legend is not None
        assert [t.get_text() for t in legend.get_texts()] == list(colors)
    finally:
        page.deleteLater()


def test_lightcurve_refresh_button_reloads(qapp, project):
    two_session_project(project)
    lc, pc = _controllers(project)
    page = _page(qapp, lc, pc)
    try:
        view = page.lightcurve_view
        pump(qapp)
        assert view.table.rowCount() == 5
        # one more measurement lands in the store after the view was built
        add_session_points(
            project, clock=T0 + timedelta(days=2), jds=[JD0 + 0.4], mags=[12.6]
        )
        view.refresh_button.click()
        assert wait_until(qapp, lambda: view.table.rowCount() == 6)
        assert len(view.plot_points()) == 6
        assert "6 point(s)" in view.status_label.text()
    finally:
        page.deleteLater()


# --- outlier flagging: click-a-point + table row ---------------------------------


def test_lightcurve_click_point_toggles_outlier(qapp, project):
    two_session_project(project)
    lc, pc = _controllers(project)
    page = _page(qapp, lc, pc)
    try:
        view = page.lightcurve_view
        pump(qapp)
        view.plot.resize(640, 420)  # a real geometry for the hit-test
        point = next(p for p in view.plot_points() if not p.excluded)
        x, y = data_to_screen(view.plot_window, view._geom(), point.jd, point.mag)
        # the hit-test finds the point at its screen position; the margin
        # corner (outside the plot rect) hits nothing
        assert view.point_at(x, y).measurement_id == point.measurement_id
        assert view.point_at(32.0, 6.0) is None
        view._on_picked(x, y, False)
        # the action status is set synchronously; the store write's snapshot
        # notification re-renders (and rewords the status) on the next pump
        assert "excluded as an outlier" in view.status_label.text()
        assert wait_until(
            qapp,
            lambda: next(
                p for p in view.plot_points() if p.measurement_id == point.measurement_id
            ).excluded,
        )
        # persisted in the store (excluded points drop out of the default read)
        assert point.measurement_id not in {
            m.id for m in lightcurve(project)
        }
        # the table row shows the flag too
        row = next(
            r for r in view.measurement_rows() if view.row_measurement_id(r) == point.measurement_id
        )
        assert view.row_excluded(row)
        # clicking again includes the point again
        view._on_picked(x, y, False)
        assert "included again" in view.status_label.text()  # synchronous
        assert wait_until(
            qapp,
            lambda: not next(
                p for p in view.plot_points() if p.measurement_id == point.measurement_id
            ).excluded,
        )
    finally:
        page.deleteLater()


def test_lightcurve_table_row_click_toggles_outlier(qapp, project):
    two_session_project(project)
    lc, pc = _controllers(project)
    page = _page(qapp, lc, pc)
    try:
        view = page.lightcurve_view
        pump(qapp)
        row = next(
            r for r in view.measurement_rows() if not view.row_excluded(r)
        )
        mid = view.row_measurement_id(row)
        before = next(p for p in view.plot_points() if p.measurement_id == mid).excluded
        view.table.cellClicked.emit(row, 0)
        assert wait_until(qapp, lambda: view.row_excluded(row) != before)
        assert next(
            p for p in lc.snapshot.points if p.measurement_id == mid
        ).excluded == (not before)
    finally:
        page.deleteLater()


# --- zoom / pan / reset through the pure transform math ---------------------------


def test_lightcurve_zoom_pan_reset(qapp, project):
    two_session_project(project)
    lc, pc = _controllers(project)
    page = _page(qapp, lc, pc)
    try:
        view = page.lightcurve_view
        pump(qapp)
        view.plot.resize(640, 420)
        geom = view._geom()
        window0 = view.plot_window
        assert window0 == full_window(view.plot_points())
        cx = geom.margin_left + geom.plot_width / 2.0
        cy = geom.margin_top + geom.plot_height / 2.0
        # wheel up zooms in around the cursor (pure zoom_window_at)
        view._on_wheel(1.0, cx, cy)
        expected = zoom_window_at(window0, geom, cx, cy, ZOOM_FACTOR**1.0)
        assert view.plot_window == expected
        assert view.plot_window.jd_span < window0.jd_span
        # drag pans (pure pan_window)
        view._on_pan(10.0, 5.0)
        assert view.plot_window == pan_window(expected, geom, 10.0, 5.0)
        # double-click / Reset zoom restores the full window
        view._on_picked(cx, cy, True)
        assert view.plot_window == full_window(view.plot_points())
        view._on_wheel(1.0, cx, cy)
        view.reset_zoom()
        assert view.plot_window == window0
    finally:
        page.deleteLater()


# --- period panel: compute on a worker thread, peak click, manual entry -----------


def test_compute_periodogram_runs_on_worker_and_renders_on_main(qapp, sinusoid_project):
    lc, pc = _controllers(sinusoid_project)
    page = _page(qapp, lc, pc)
    main_ident = threading.main_thread().ident
    compute_idents: list[int] = []
    render_idents: list[int] = []
    original_compute = pc.compute_periodogram
    original_render = page.period_view._render

    def spy_compute(**kwargs):
        compute_idents.append(threading.get_ident())
        return original_compute(**kwargs)

    def spy_render(snapshot):
        render_idents.append(threading.get_ident())
        return original_render(snapshot)

    pc.compute_periodogram = spy_compute  # ty: ignore[invalid-assignment]
    page.period_view._render = spy_render  # ty: ignore[invalid-assignment]
    try:
        pv = page.period_view
        pv.compute_button.click()
        assert wait_until(qapp, lambda: pc.result is not None)
        assert wait_until(
            qapp, lambda: pv._compute_thread is not None and not pv._compute_thread.is_alive()
        )
        pump(qapp)
        # the periodogram ran on the worker thread, the render on the main one
        assert compute_idents and compute_idents[0] != main_ident
        assert render_idents and set(render_idents) == {main_ident}
        # peaks + the window from the pure periodogram_window()
        assert pv.peaks()
        assert pv.periodogram_window == periodogram_window(pc.result)
        assert pc.result.peaks[0].period == pytest.approx(0.1, rel=0.05)
        assert "no period selected" in pv.status_label.text()
        assert "peak(s) ready" in pv.status_label.text()
        # the periodogram canvas drew the spectrum line + peak markers
        assert len(pv.periodogram_plot.axes.lines) == 1
        assert len(pv.periodogram_plot.axes.collections) == len(pv.peaks())
    finally:
        page.deleteLater()


def test_peak_click_selects_and_persists_the_period(qapp, sinusoid_project):
    lc, pc = _controllers(sinusoid_project)
    page = _page(qapp, lc, pc)
    try:
        _compute_periodogram(qapp, page)
        pv = page.period_view
        pv.periodogram_plot.resize(640, 420)
        positions = pv.peak_screen_positions()
        assert len(positions) == len(pv.peaks())
        x, y = positions[0]
        pv._on_periodogram_picked(x, y, False)
        assert "selected peak #0" in pv.status_label.text()  # synchronous
        pump(qapp)
        peak = pc.result.peaks[0]
        assert pc.period == peak.period
        assert pc.source == "peak"
        assert pc.snapshot.peak_index == 0
        # persisted into the project's project.json
        persisted = json.loads(pc.project.config_path.read_text(encoding="utf-8"))["period"]
        assert persisted == peak.period
        # the render after the notification carries the period + origin
        assert "peak #0" in pv.status_label.text()
        # the folded plot now carries all (included) points, sorted by phase
        folded = pv.folded_points()
        assert len(folded) == len(lc.snapshot.points)
        assert [fp.phase for fp in folded] == sorted(fp.phase for fp in folded)
        # the manual entry is synced to the selected period
        assert pv.period_spin.value() == pytest.approx(pc.period)
        # a double-click on the periodogram resets its zoom
        window0 = pv.periodogram_window
        pv._on_wheel(pv.periodogram_plot, 1.0, 300.0, 200.0)
        assert pv.periodogram_window != window0
        pv._on_periodogram_picked(300.0, 200.0, True)
        assert pv.periodogram_window == periodogram_window(pc.result)
    finally:
        page.deleteLater()


def test_manual_period_entry_sets_and_persists(qapp, project):
    two_session_project(project)
    lc, pc = _controllers(project)
    page = _page(qapp, lc, pc)
    try:
        pv = page.period_view
        pump(qapp)
        pv.period_spin.setValue(0.25)
        pv._on_set_period()
        assert "period set manually to 0.25 d" in pv.status_label.text()  # sync
        pump(qapp)
        assert pc.period == 0.25
        assert pc.source == "manual"
        persisted = json.loads(pc.project.config_path.read_text(encoding="utf-8"))["period"]
        assert persisted == 0.25
        assert len(pv.folded_points()) == 5  # all points folded
        assert "period 0.25 d (manual)" in pv.status_label.text()
        # an invalid entry -> red status, the state unchanged (FoldError path)
        def boom(days):
            raise FoldError("bad period")

        original = pc.set_manual_period
        pc.set_manual_period = boom  # ty: ignore[invalid-assignment]
        try:
            pv._on_set_period()
        finally:
            pc.set_manual_period = original  # ty: ignore[invalid-assignment]
        assert pc.period == 0.25
        assert "invalid period" in pv.status_label.text()
        assert pv.status_label.property("error") is True
    finally:
        page.deleteLater()


def test_folded_plot_covers_all_sessions_and_click_toggles_outlier(qapp, project):
    session_a, session_b = two_session_project(project)
    lc, pc = _controllers(project)
    page = _page(qapp, lc, pc)
    try:
        pv = page.period_view
        pump(qapp)
        pc.set_manual_period(0.1)
        pump(qapp)
        folded = pv.folded_points()
        assert len(folded) == 5
        assert {fp.point.session_id for fp in folded} == {session_a, session_b}
        colors = pv.session_colors()
        assert set(colors) == {session_a, session_b}
        for sid, color in colors.items():
            assert color == session_color(lc.snapshot.sessions, sid)
        # hit-test a folded point at its screen position and click it
        pv.folded_plot.resize(640, 420)
        fp = next(f for f in folded if not f.point.excluded)
        x, y = data_to_screen(pv.folded_window, pv._geom_for(pv.folded_plot), fp.phase, fp.point.mag)
        assert pv.folded_point_at(x, y).point.measurement_id == fp.point.measurement_id
        assert pv.folded_point_at(32.0, 6.0) is None
        pv._on_folded_picked(x, y, False)
        assert "excluded as an outlier" in pv.status_label.text()  # sync
        assert wait_until(
            qapp,
            lambda: next(
                p for p in lc.snapshot.points if p.measurement_id == fp.point.measurement_id
            ).excluded,
        )
        # excluded points drop out of the periodogram's input
        assert fp.point.measurement_id not in {m.id for m in lightcurve(project)}
        # double-click resets the folded zoom to the full phase window
        pv._on_wheel(pv.folded_plot, 1.0, 300.0, 200.0)
        pv._on_folded_picked(300.0, 200.0, True)
        assert pv.folded_window == folded_window(pv.folded_points())
    finally:
        page.deleteLater()


# --- CSV export helpers ------------------------------------------------------------


def test_lightcurve_page_export_helpers(qapp, project, tmp_path):
    two_session_project(project)
    lc, pc = _controllers(project)
    page = _page(qapp, lc, pc)
    try:
        lc_path = tmp_path / "lc.csv"
        page.export_lightcurve_to(str(lc_path))
        assert lc_path.exists()
        header = lc_path.read_text(encoding="utf-8").splitlines()[0]
        assert header == "jd,utc,mag,mag_err,session,target"
        assert "exported" in page.export_status.text()
        # folded export needs a period first
        folded_path = tmp_path / "folded.csv"
        page.export_folded_to(str(folded_path))
        assert not folded_path.exists()
        assert "no period selected" in page.export_status.text()
        assert page.export_status.property("error") is True
        pc.set_manual_period(0.1)
        pump(qapp)
        page.export_folded_to(str(folded_path))
        assert folded_path.exists()
        assert "phase" in folded_path.read_text(encoding="utf-8").splitlines()[0]
    finally:
        page.deleteLater()


# --- worker-thread regressions + listener teardown --------------------------------


def test_listener_notification_from_worker_thread_renders_on_main(qapp, project):
    """Worker-thread regression: a listener notification delivered ON A
    WORKER THREAD (as happens with a controller whose ``invoke_on_main`` is
    the default direct call) must be marshalled by the view onto the Qt main
    thread through the injected ``invoke_on_main`` (a zero-timer WITH the
    QApplication as context object)."""
    from seestar_controller.qt.lightcurve_view import LightcurveView
    from seestar_controller.qt.viewer import invoke_on_main

    two_session_project(project)
    lc = LightcurveController(project)  # direct invoke: listeners run in-place
    view = LightcurveView(lc, invoke_on_main=invoke_on_main)
    main_ident = threading.main_thread().ident
    assert len(view.plot_points()) == 5  # the initial (main-thread) render
    render_idents: list[int] = []
    original = view._render

    def spy(snapshot):
        render_idents.append(threading.get_ident())
        return original(snapshot)

    view._render = spy  # ty: ignore[invalid-assignment]
    try:
        snapshot = lc.snapshot  # frozen on the main thread (5 points)
        worker = threading.Thread(
            target=lambda: view._on_snapshot(snapshot), name="lc-worker"
        )
        worker.start()
        worker.join(timeout=10)
        assert not worker.is_alive()
        assert wait_until(qapp, lambda: len(render_idents) >= 1)
        assert set(render_idents) == {main_ident}, (
            f"the render did not land on the main thread (got {render_idents!r})"
        )
        assert len(view.plot_points()) == 5
        assert view.table.rowCount() == 5
    finally:
        view.deleteLater()


def test_invoke_on_main_from_worker_thread_lands_on_main_thread(qapp):
    """Review blocker regression (ticket-06 module): the module-level
    ``invoke_on_main`` re-exported by ``qt.lightcurve_view`` must pass a
    context object to ``QTimer.singleShot`` — a context-less zero-timer
    created in a worker thread (which has no event loop) never fires."""
    from seestar_controller.qt.lightcurve_view import (
        invoke_on_main as lightcurve_invoke,
    )

    main_ident = threading.main_thread().ident
    landed: list[int] = []

    worker = threading.Thread(target=lambda: lightcurve_invoke(lambda: landed.append(threading.get_ident())))
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive(), "worker thread stuck"
    assert wait_until(qapp, lambda: bool(landed))
    assert landed == [main_ident]


def test_views_remove_their_listeners_on_destroy(qapp, project):
    """Listener teardown (ticket-05 lesson): destroying the widgets removes
    their listeners from the shared controllers (the GTK originals removed
    theirs on destroy)."""
    two_session_project(project)
    lc, pc = _controllers(project)
    page = _page(qapp, lc, pc)
    pump(qapp)
    lc_listener = page.lightcurve_view._on_snapshot
    pc_listener = page.period_view._on_snapshot
    assert lc_listener in lc.listeners
    assert pc_listener in pc.listeners
    page.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump(qapp)
    assert lc_listener not in lc.listeners
    assert pc_listener not in pc.listeners


def _assert_marshal_guard_swallows_destroyed_widget(qapp, view, listener, snapshot, render):
    """qa-smoke issue-06 shared assertion: after the widget was destroyed
    (``deleteLater`` + DeferredDelete processed), firing the captured
    listener from a WORKER thread must queue a callback that the
    ``try/except RuntimeError`` guard in ``_marshal`` swallows — no
    RuntimeError may escape to ``sys.excepthook`` while pumping the event
    loop, and the direct main-thread path must not raise either. ``render``
    is the real render thunk (it raises RuntimeError on the destroyed
    widget, which is exactly what the guard must catch)."""
    errors: list[tuple] = []
    previous_hook = sys.excepthook
    sys.excepthook = lambda *exc: errors.append(exc)
    try:
        # fire the captured listener from a worker thread: the zero-timer
        # callback is queued and lands on the destroyed widget while pumping
        worker = threading.Thread(
            target=lambda: listener(snapshot),
            name="marshal-guard-worker",
        )
        worker.start()
        worker.join(timeout=10)
        assert not worker.is_alive(), "worker thread stuck"
        pump(qapp, rounds=20)  # runs the queued zero-timer callback
        # the direct main-thread path is guarded as well — must not raise
        view._marshal(render)
    finally:
        sys.excepthook = previous_hook
    assert not errors, f"RuntimeError escaped to sys.excepthook: {errors!r}"


def test_destroyed_lightcurve_view_marshal_guard(qapp, project):
    """qa-smoke issue 06 regression (lightcurve_view.py): destroying the
    LightcurveView removes its listener from the controller, and a queued
    worker callback landing on the destroyed widget is swallowed by the
    ``try/except RuntimeError`` guard in ``_marshal`` instead of raising
    ``RuntimeError: ... Internal C++ object ... already deleted``."""
    from seestar_controller.qt.lightcurve_view import LightcurveView
    from seestar_controller.qt.viewer import invoke_on_main

    two_session_project(project)
    lc = LightcurveController(project, invoke_on_main=invoke_on_main)
    view = LightcurveView(lc, invoke_on_main=invoke_on_main)
    pump(qapp)
    listener = view._on_snapshot
    assert listener in lc.listeners
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump(qapp)
    assert listener not in lc.listeners  # teardown removed the listener
    _assert_marshal_guard_swallows_destroyed_widget(
        qapp, view, listener, lc.snapshot, lambda: view._render(lc.snapshot)
    )


def test_destroyed_period_view_marshal_guard(qapp, project):
    """qa-smoke issue 06 regression (period_view.py): destroying the
    PeriodView removes its listener from the controller, and a queued worker
    callback landing on the destroyed widget is swallowed by the
    ``try/except RuntimeError`` guard in ``_marshal`` instead of raising
    ``RuntimeError: ... Internal C++ object ... already deleted``."""
    from seestar_controller.qt.period_view import PeriodView
    from seestar_controller.qt.viewer import invoke_on_main

    two_session_project(project)
    lc = LightcurveController(project, invoke_on_main=invoke_on_main)
    pc = PeriodController(lc, invoke_on_main=invoke_on_main)
    view = PeriodView(pc, invoke_on_main=invoke_on_main)
    pump(qapp)
    listener = view._on_snapshot
    assert listener in pc.listeners
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump(qapp)
    assert listener not in pc.listeners  # teardown removed the listener
    _assert_marshal_guard_swallows_destroyed_widget(
        qapp, view, listener, pc.snapshot, lambda: view._render(pc.snapshot)
    )
