"""Widget-layer tests for the PySide6 session-quality section (pyside6-migration
ticket 07, porting :mod:`seestar_controller.frame_quality.quality_view` — the
per-frame quality table + summary card + FWHM / background / airmass trend
plots — to :mod:`seestar_controller.qt.quality_view`, carried at the bottom
of the Lightcurve page) — these SKIP when PySide6 is not installed (headless
CI without the ``gui`` extra) via ``pytest.importorskip("PySide6")``, mirroring
the gi guard pattern. When PySide6 IS installed they run headless on the
offscreen QPA platform (``QT_QPA_PLATFORM=offscreen`` from tests/conftest.py);
every widget test requests the session-scoped ``qapp`` fixture (xdist workers
crash if a QWidget is built without a QApplication). No network: the store
fixtures are synthetic tmp projects with saved quality records (no FITS
scoring, no solver, no catalog).

What is asserted when they run: the wiring —
``build_view("lightcurve", quality_controller=...)`` hands the shared pure
:class:`~seestar_controller.frame_quality.QualityController` to the
Lightcurve page's session-quality section (standalone construction creates
its own following the lightcurve controller's viewer controller), and the
window passes the app's shared quality controller down (see
tests/test_qt_shell_widgets.py); the Qt lazy exports
(``seestar_controller.qt.SessionQualityView`` / ``.TrendPlot``); and the
:class:`~seestar_controller.qt.quality_view.SessionQualityView` behavior
against a tmp project with saved quality records across TWO sessions — the
session dropdown lists both sessions, the summary card shows the selected
session's counts / rejected percent / median FWHM / median background, the
per-frame table carries one row per scored frame (flagged row checked), the
three trend plots carry one point per scored frame (flagged points red),
switching the dropdown selects the other session on the controller, Refresh
re-reads the store, and the no-project / no-sessions / no-target-coords
states show their hints. The :class:`~...quality_view.TrendPlot`
series/window helpers are checked directly too (values alignment, the
full-data window reset, the placeholder). The worker-thread regressions
assert a listener notification from a worker thread renders on the Qt main
thread through ``QTimer.singleShot(0, QApplication.instance(), cb)``, the
``try/except RuntimeError`` destroyed-widget guard swallows a queued
callback that outlives the widget, and the listener is removed on destroy.
"""

import json
import threading
from datetime import timedelta

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication
from test_qt_analysis_widgets import (
    T0,
    date_obs_str,
    fits_bytes,
    frozen,
    pump,
    wait_until,
)

from seestar_controller.frame_quality import (
    DEFAULT_TREND_WINDOW,
    MAX_AIRMASS,
    QualityController,
    full_trend_window,
)
from seestar_controller.store import (
    KIND_SUB,
    close_session,
    create_project,
    list_sessions,
    save_frame_quality,
    start_session,
    store_frame,
)
from seestar_controller.ui.state import UnknownViewError

#: The session target coords (stored as the JSON sidecar text via meta).
TARGET_COORDS = {"ra": 5.5, "dec": 22.0}


@pytest.fixture(scope="session")
def qapp():
    """One QApplication for the whole session (offscreen via conftest)."""
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def project(tmp_path):
    p = create_project("M 42 night", root=tmp_path / "projects")
    yield p
    p.close()


def add_scored_session(
    project,
    *,
    clock,
    n_frames: int = 3,
    fwhms=(3.5, 3.6, 3.7),
    flagged_index: int | None = None,
    with_coords: bool = True,
) -> str:
    """One closed session with ``n_frames`` scored sub frames; returns its id."""
    for open_session in list_sessions(project):
        if open_session.ended_at is None:
            close_session(project, open_session.id)
    session_id = start_session(project, clock=frozen(clock))
    meta = {"target": dict(TARGET_COORDS)} if with_coords else {"target": {"name": "M 42"}}
    for i in range(n_frames):
        frame = store_frame(
            project, session_id, KIND_SUB, fits_bytes(date_obs_str(10.0 * i)), meta=meta
        )
        save_frame_quality(
            project,
            frame.id,
            fwhm=fwhms[i % len(fwhms)],
            bg_median=100.0 + i,
            bg_std=5.0,
            star_count=10,
            flagged=(i == flagged_index),
            flag_reasons=("fwhm",) if i == flagged_index else (),
        )
    close_session(project, session_id, clock=frozen(clock + timedelta(hours=1)))
    return session_id


@pytest.fixture()
def two_session_project(project):
    """A tmp project with scored frames across TWO sessions (one flagged)."""
    session_a = add_scored_session(project, clock=T0, n_frames=3, flagged_index=1)
    session_b = add_scored_session(
        project, clock=T0 + timedelta(days=1), n_frames=2, fwhms=(4.0, 4.1)
    )
    return session_a, session_b


def _quality_controller(project):
    """The shared pure quality controller over the tmp project, marshalling
    through the Qt zero-timer like the app binds it."""
    from seestar_controller.qt.viewer import invoke_on_main

    return QualityController(project, invoke_on_main=invoke_on_main)


# --- wiring: build_view('lightcurve') + the lazy package exports ----------------


def test_build_view_lightcurve_wires_quality_controller(qapp):
    from seestar_controller.analysis import LightcurveController, PeriodController
    from seestar_controller.qt.lightcurve_view import LightcurvePage
    from seestar_controller.qt.views import build_view

    lc = LightcurveController()
    pc = PeriodController(lc)
    qc = QualityController()
    page = build_view(
        "lightcurve", lightcurve_controller=lc, period_controller=pc, quality_controller=qc
    )
    try:
        assert isinstance(page, LightcurvePage)
        assert page.quality_controller is qc
        assert page.quality_view.controller is qc
        # the section carries the selector, the summary card, the table, the plots
        assert page.quality_view.session_dropdown is not None
        assert page.quality_view.summary_card is not None
        assert page.quality_view.table is not None
        assert page.quality_view.fwhm_plot is not None
        assert page.quality_view.background_plot is not None
        assert page.quality_view.airmass_plot is not None
    finally:
        page.deleteLater()
    # standalone: a fresh quality controller (following the lightcurve
    # controller's viewer controller, here None) is created
    standalone = build_view("lightcurve")
    try:
        assert isinstance(standalone, LightcurvePage)
        assert standalone.quality_controller is not qc
        assert standalone.quality_view.controller is standalone.quality_controller
    finally:
        standalone.deleteLater()
    # an unknown id still raises UnknownViewError
    with pytest.raises(UnknownViewError):
        build_view("no-such-view")


def test_lazy_widget_exports_from_qt_package(qapp):
    from seestar_controller import qt
    from seestar_controller.qt.quality_view import (
        SessionQualityView,
        TrendPlot,
    )

    assert qt.SessionQualityView is SessionQualityView
    assert qt.TrendPlot is TrendPlot
    assert "SessionQualityView" in qt.__all__
    assert "TrendPlot" in qt.__all__


# --- the TrendPlot widget ----------------------------------------------------------


def test_trend_plot_series_window_and_placeholder(qapp, project, two_session_project):
    from seestar_controller.frame_quality.trends import session_trends
    from seestar_controller.qt.quality_view import TrendPlot

    session_a, _ = two_session_project
    trends = session_trends(project, session_a)
    plot = TrendPlot("FWHM vs time", "FWHM (px)")
    try:
        assert plot.title == "FWHM vs time" and plot.y_label == "FWHM (px)"
        assert plot.points() == () and plot.values() == ()
        plot.set_series(trends.points, tuple(p.fwhm for p in trends.points))
        assert plot.points() == trends.points
        assert plot.values() == (3.5, 3.6, 3.7)
        # the window reset to the full data range (x = jd, y = fwhm)
        assert plot.plot_window == full_trend_window(trends.jds, [3.5, 3.6, 3.7])
        # the connecting line + one marker collection per flagged state
        assert len(plot.axes.lines) == 1
        assert len(plot.axes.collections) == 2  # 2 included + 1 flagged
        # empty series -> the default window + the placeholder text
        plot.set_series((), (), placeholder="nothing here")
        assert plot.points() == () and plot.values() == ()
        assert plot.plot_window == DEFAULT_TREND_WINDOW
        assert plot.placeholder == "nothing here"
        assert plot.axes.texts and plot.axes.texts[0].get_text() == "nothing here"
        # misaligned values are rejected
        with pytest.raises(ValueError, match="align"):
            plot.set_series(trends.points, (3.5,))
    finally:
        plot.deleteLater()


def test_trend_plot_does_not_shadow_qwidget_window_and_shows(qapp, project, two_session_project):
    """qa-smoke issue 01 regression: :class:`TrendPlot` must NOT define a
    ``window`` member — :meth:`QWidget.window` is called by matplotlib's
    ``FigureCanvasQT.showEvent`` (``self.window().windowHandle()``); a
    property shadowing it returns a non-callable, the call raises TypeError
    inside C++ event delivery, and shiboken segfaults unwinding on the first
    ``show()``. The view window is exposed as ``plot_window`` instead (the
    ticket-06 lightcurve-view convention). The guard asserts the shadow is
    absent AND that a bare plot (and the whole quality section) actually
    SHOWS offscreen without an exception — a segfault kills the xdist worker,
    failing the suite."""
    from PySide6.QtWidgets import QWidget

    from seestar_controller.qt.quality_view import SessionQualityView, TrendPlot

    # no `window` in the class dict — QWidget.window() stays the bound method
    assert "window" not in TrendPlot.__dict__
    plot = TrendPlot("FWHM vs time", "FWHM (px)")
    try:
        assert callable(plot.window)  # the real QWidget.window(), not a TrendWindow
        assert isinstance(plot.window(), QWidget)
        assert plot.plot_window == DEFAULT_TREND_WINDOW
        plot.show()
        qapp.processEvents()
        assert plot.isVisible()
    finally:
        plot.hide()
        plot.deleteLater()
        qapp.processEvents()
    # the whole section (three trend plots inside, with scored data from
    # two_session_project) shows offscreen too
    qc = _quality_controller(project)
    view = SessionQualityView(qc)
    try:
        view.show()
        qapp.processEvents()
        assert view.isVisible()
        assert view.fwhm_plot.isVisible()
        qapp.processEvents()
    finally:
        view.hide()
        view.deleteLater()
        qapp.processEvents()


# --- the SessionQualityView widget -------------------------------------------------


def test_quality_view_renders_summary_table_and_plots(qapp, project, two_session_project):
    from seestar_controller.qt.quality_view import SessionQualityView
    from seestar_controller.qt.viewer import invoke_on_main

    session_a, session_b = two_session_project
    qc = _quality_controller(project)
    view = SessionQualityView(qc, invoke_on_main=invoke_on_main)
    try:
        pump(qapp)
        # the dropdown lists both sessions, the first selected
        assert view.refresh_sessions() == [session_a, session_b]
        assert view.selected_session_id() == session_a
        # the summary card
        assert view.session_value_label.text() == session_a
        assert view.target_value_label.text() == json.dumps(TARGET_COORDS, sort_keys=True)
        assert view.frames_value_label.text() == "3"
        assert view.flagged_value_label.text() == "1 (33.3%)"
        assert view.fwhm_value_label.text() == "3.60 px"
        assert view.background_value_label.text() == "101.0 ADU"
        # the per-frame table: one row per scored frame, the flagged row checked
        assert view.table.rowCount() == 3
        from PySide6.QtCore import Qt

        flagged_states = []
        for row in range(view.table.rowCount()):
            item = view.table.item(row, 5)
            assert item is not None
            flagged_states.append(item.checkState())
        assert flagged_states == [
            Qt.CheckState.Unchecked,
            Qt.CheckState.Checked,
            Qt.CheckState.Unchecked,
        ]
        flagged_item = view.table.item(1, 5)
        assert flagged_item is not None
        assert flagged_item.toolTip() == "fwhm"
        # the three trend plots carry one point per scored frame
        assert len(view.fwhm_plot.points()) == 3
        assert view.fwhm_plot.values() == (3.5, 3.6, 3.7)
        assert len(view.background_plot.points()) == 3
        assert view.background_plot.values() == (100.0, 101.0, 102.0)
        assert len(view.airmass_plot.points()) == 3
        airmass = [v for v in view.airmass_plot.values() if v is not None]
        assert len(airmass) == 3
        assert all(1.0 <= a <= MAX_AIRMASS for a in airmass)
        # the status line reports the counts
        assert "3 scored frame(s)" in view.status_label.text()
        assert "1 rejected" in view.status_label.text()
    finally:
        view.deleteLater()


def test_quality_view_session_switch_selects_on_controller(qapp, project, two_session_project):
    from seestar_controller.qt.quality_view import SessionQualityView
    from seestar_controller.qt.viewer import invoke_on_main

    session_a, session_b = two_session_project
    qc = _quality_controller(project)
    view = SessionQualityView(qc, invoke_on_main=invoke_on_main)
    try:
        pump(qapp)
        assert view.selected_session_id() == session_a
        # switch the dropdown to the second session
        view.session_dropdown.setCurrentIndex(1)
        assert wait_until(qapp, lambda: qc.selected_session == session_b)
        pump(qapp)
        assert view.selected_session_id() == session_b
        assert view.session_value_label.text() == session_b
        assert view.frames_value_label.text() == "2"
        assert view.flagged_value_label.text() == "0 (0.0%)"
        assert view.fwhm_value_label.text() == "4.05 px"
        assert len(view.fwhm_plot.points()) == 2
        assert view.table.rowCount() == 2
    finally:
        view.deleteLater()


def test_quality_view_refresh_button_reloads(qapp, project, two_session_project):
    from seestar_controller.qt.quality_view import SessionQualityView
    from seestar_controller.qt.viewer import invoke_on_main

    session_a, _ = two_session_project
    qc = _quality_controller(project)
    view = SessionQualityView(qc, invoke_on_main=invoke_on_main)
    try:
        pump(qapp)
        assert view.selected_session_id() == session_a
        # a third session appears in the store
        session_c = add_scored_session(project, clock=T0 + timedelta(days=2), n_frames=1)
        view.refresh_button.click()
        assert wait_until(qapp, lambda: len(view.refresh_sessions()) == 3)
        sessions = view.refresh_sessions()
        assert session_c in sessions
        assert len(sessions) == 3
        # the selection is kept (session_a still exists)
        assert view.selected_session_id() == session_a
    finally:
        view.deleteLater()


def test_quality_view_no_coords_shows_airmass_placeholder(qapp, project):
    from seestar_controller.qt.quality_view import SessionQualityView
    from seestar_controller.qt.viewer import invoke_on_main

    sid = add_scored_session(project, clock=T0, n_frames=2, with_coords=False)
    qc = _quality_controller(project)
    view = SessionQualityView(qc, invoke_on_main=invoke_on_main)
    try:
        pump(qapp)
        assert view.selected_session_id() == sid
        assert view.target_value_label.text() == "M 42"
        assert view.airmass_plot.points() == ()
        assert view.airmass_plot.values() == ()
        assert "no airmass" in view.airmass_plot.placeholder
        # the fwhm/background plots still carry the points
        assert len(view.fwhm_plot.points()) == 2
        assert view.table.rowCount() == 2
    finally:
        view.deleteLater()


def test_quality_view_no_project_shows_hint(qapp):
    from seestar_controller.qt.quality_view import SessionQualityView
    from seestar_controller.qt.viewer import invoke_on_main

    view = SessionQualityView(QualityController(), invoke_on_main=invoke_on_main)
    try:
        pump(qapp)
        assert view.selected_session_id() is None
        assert "No project open" in view.status_label.text()
        assert view.frames_value_label.text() == "0"
        assert view.fwhm_plot.points() == ()
        assert view.table.rowCount() == 0
    finally:
        view.deleteLater()


def test_quality_view_empty_project_shows_no_sessions_hint(qapp, project):
    from seestar_controller.qt.quality_view import SessionQualityView
    from seestar_controller.qt.viewer import invoke_on_main

    qc = _quality_controller(project)
    view = SessionQualityView(qc, invoke_on_main=invoke_on_main)
    try:
        pump(qapp)
        assert view.selected_session_id() is None
        assert "No sessions yet" in view.status_label.text()
    finally:
        view.deleteLater()


# --- worker-thread regressions + listener teardown --------------------------------


def test_listener_notification_from_worker_thread_renders_on_main(qapp, project, two_session_project):
    """Worker-thread regression: a listener notification delivered ON A
    WORKER THREAD (as happens with a controller whose ``invoke_on_main`` is
    the default direct call) must be marshalled by the view onto the Qt main
    thread through the injected ``invoke_on_main`` (a zero-timer WITH the
    QApplication as context object)."""
    from seestar_controller.qt.quality_view import SessionQualityView
    from seestar_controller.qt.viewer import invoke_on_main

    qc = QualityController(project)  # direct invoke: listeners run in-place
    view = SessionQualityView(qc, invoke_on_main=invoke_on_main)
    main_ident = threading.main_thread().ident
    pump(qapp)
    assert view.table.rowCount() == 3  # the initial (main-thread) render
    render_idents: list[int] = []
    original = view._render

    def spy(snapshot):
        render_idents.append(threading.get_ident())
        return original(snapshot)

    view._render = spy  # ty: ignore[invalid-assignment]
    try:
        snapshot = qc.snapshot  # frozen on the main thread (3 frames)
        worker = threading.Thread(
            target=lambda: view._on_snapshot(snapshot), name="qc-worker"
        )
        worker.start()
        worker.join(timeout=10)
        assert not worker.is_alive()
        assert wait_until(qapp, lambda: len(render_idents) >= 1)
        assert set(render_idents) == {main_ident}, (
            f"the render did not land on the main thread (got {render_idents!r})"
        )
        assert view.table.rowCount() == 3
    finally:
        view.deleteLater()


def test_marshalled_callback_on_destroyed_widget_is_swallowed(qapp, project):
    """Destroyed-widget guard (ticket-05/06 lesson, applied from the start):
    a callback marshalled through ``invoke_on_main`` that outlives the widget
    raises ``RuntimeError`` when it touches the deleted C++ object — the
    ``try/except RuntimeError`` wrapper in :meth:`SessionQualityView._marshal`
    swallows it instead of crashing the main loop; the listener is removed on
    destroy."""
    from seestar_controller.qt.quality_view import SessionQualityView
    from seestar_controller.qt.viewer import invoke_on_main

    qc = _quality_controller(project)
    view = SessionQualityView(qc, invoke_on_main=invoke_on_main)
    pump(qapp)
    assert view._on_snapshot in qc.listeners
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump(qapp)
    assert view._on_snapshot not in qc.listeners  # teardown ran
    ran: list[int] = []

    def touch_destroyed_widget() -> None:
        ran.append(threading.get_ident())
        view.status_label.setText("boom")  # RuntimeError: C++ object deleted

    worker = threading.Thread(target=lambda: view._marshal(touch_destroyed_widget))
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive(), "worker thread stuck"
    # the queued callback ran on the main thread and its RuntimeError was
    # swallowed by the guard (the test would have crashed otherwise)
    assert wait_until(qapp, lambda: bool(ran))
    assert ran == [threading.main_thread().ident]


def test_quality_view_stops_listening_on_destroy(qapp, project, two_session_project):
    """Listener teardown: destroying the widget removes its listener from the
    shared controller (the GTK original removed its listener on destroy)."""
    from seestar_controller.qt.quality_view import SessionQualityView
    from seestar_controller.qt.viewer import invoke_on_main

    qc = _quality_controller(project)
    view = SessionQualityView(qc, invoke_on_main=invoke_on_main)
    pump(qapp)
    assert view._on_snapshot in qc.listeners
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump(qapp)
    assert view._on_snapshot not in qc.listeners


def test_invoke_on_main_from_worker_thread_lands_on_main_thread(qapp):
    """Module-level regression: the ``invoke_on_main`` re-exported by
    ``qt.quality_view`` must pass a context object to ``QTimer.singleShot``
    — a context-less zero-timer created in a worker thread (which has no
    event loop) never fires."""
    from seestar_controller.qt.quality_view import (
        invoke_on_main as quality_invoke,
    )

    main_ident = threading.main_thread().ident
    landed: list[int] = []

    worker = threading.Thread(
        target=lambda: quality_invoke(lambda: landed.append(threading.get_ident()))
    )
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive(), "worker thread stuck"
    assert wait_until(qapp, lambda: bool(landed))
    assert landed == [main_ident]
