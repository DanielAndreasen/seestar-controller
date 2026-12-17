"""Widget-layer tests for the PySide6 cross-match overlay panel
(pyside6-migration ticket 08, porting
:mod:`seestar_controller.gaia.overlay_view`) — these SKIP when PySide6 is not
installed (headless CI without the ``gui`` extra) via
``pytest.importorskip("PySide6")``, mirroring the gi guard pattern. When
PySide6 IS installed they run headless on the offscreen QPA platform
(``QT_QPA_PLATFORM=offscreen`` from tests/conftest.py); every widget test
requests the session-scoped ``qapp`` fixture (xdist workers crash if a
QWidget is built without a QApplication). No network: the store fixtures
are synthetic tmp projects (reused from tests/test_gaia_overlay.py) and the
Gaia TAP HTTP boundary ``gaia.query.fetch_gaia_tap_json`` is monkeypatched.

What is asserted when they run: the wiring —
``build_view("astrometry", crossmatch_controller=...)`` hands the shared pure
controller to the Image ▸ "Solve & cross-match" page's cross-match overlay
panel (ui-layout ticket 05 moved the panel here from the Enhance page;
standalone construction creates its own, following the page's viewer
controller), the Enhance page no longer carries an overlay, and an unknown
id still raises
:class:`~seestar_controller.ui.state.UnknownViewError`. Behavior against a
tmp project with one synthetic WCS stack: selecting the stack (through the
page's own frame list) shows the
tone-mapped stack on the :class:`~seestar_controller.qt.viewer.ImageCanvas`,
the Cross-match button runs the pipeline on a worker thread (store calls
marshalled to the Qt main loop through
``QTimer.singleShot(0, QApplication.instance(), cb)``, the Gaia TAP boundary
mocked) and the annotated overlay + status land on the main thread, and the
radius spin re-matches cache-first (no new HTTP). The worker-thread
regression tests assert a listener notification fired from a worker thread is
marshalled onto the main thread, that destroying the widget unregisters the
listener, and that a marshalled callback on a destroyed widget is swallowed
by the ``try/except RuntimeError`` guard in ``_marshal``.
"""

import threading
import time
import urllib.error

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication
from test_gaia_detect import STARS
from test_gaia_overlay import cache, project, stack_frame, tap  # noqa: F401  (fixtures)
from test_qt_enhance_widgets import pump

from seestar_controller.gaia import CrossmatchController
from seestar_controller.gaia import query as gq
from seestar_controller.ui.state import UnknownViewError


@pytest.fixture(scope="session")
def qapp():
    """One QApplication for the whole session (offscreen via conftest)."""
    return QApplication.instance() or QApplication([])


def wait_until(qapp, predicate, timeout: float = 15.0) -> bool:
    """Pump the Qt event loop until ``predicate`` holds (offscreen there is
    no real main loop running in tests, so the queued zero-timer
    ``invoke_on_main`` callbacks only run while pumping)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pump(qapp, rounds=5)
        if predicate():
            return True
        time.sleep(0.01)
    pump(qapp)
    return predicate()


# --- wiring ---------------------------------------------------------------------------------


def test_build_view_astrometry_wires_crossmatch_overlay(qapp):
    """ui-layout ticket 05: the cross-match overlay panel lives on the
    Image ▸ "Solve & cross-match" page (id "astrometry") now, not on the
    Enhance page."""
    from seestar_controller.gaia import CrossmatchController as CC
    from seestar_controller.qt.astrometry_view import AstrometryPage
    from seestar_controller.qt.enhance_view import EnhancePage
    from seestar_controller.qt.gaia_overlay_view import CrossmatchOverlayView
    from seestar_controller.qt.views import build_view

    cc = CC()
    page = build_view("astrometry", crossmatch_controller=cc)
    try:
        assert isinstance(page, AstrometryPage)
        assert page.view_id == "astrometry"
        assert page.crossmatch_controller is cc
        assert isinstance(page.crossmatch_overlay, CrossmatchOverlayView)
        assert page.crossmatch_overlay.controller is cc
        assert page.crossmatch_overlay.crossmatch_controller is cc
        assert page.crossmatch_overlay.run_button.text() == "Cross-match"
    finally:
        page.deleteLater()
    # standalone: no controller passed -> the overlay's controller follows
    # the page's own viewer controller
    standalone = build_view("astrometry")
    try:
        assert isinstance(standalone, AstrometryPage)
        assert (
            standalone.crossmatch_overlay.controller
            is standalone.crossmatch_controller
        )
        assert (
            standalone.crossmatch_controller.viewer_controller
            is standalone.viewer_controller
        )
    finally:
        standalone.deleteLater()
    # the Enhance page is the viewer + editor only now (ui-layout ticket 05)
    enhance = build_view("enhance")
    try:
        assert isinstance(enhance, EnhancePage)
        assert not hasattr(enhance, "crossmatch_overlay")
        assert not hasattr(enhance, "solve_panel")
    finally:
        enhance.deleteLater()
    # an unknown id still raises UnknownViewError
    with pytest.raises(UnknownViewError):
        build_view("no-such-view")


# --- behavior: run + cache-first re-match ----------------------------------------------------


def test_crossmatch_overlay_runs_and_rematches_cache_first(
    qapp, project, stack_frame, tap, cache  # noqa: F811
):
    from seestar_controller.qt.gaia_overlay_view import CrossmatchOverlayView
    from seestar_controller.qt.viewer import invoke_on_main

    frame, header = stack_frame
    calls, arm = tap
    arm(header, jitter_arcsec=0.8)
    # the app binds the Qt zero-timer: store calls made from the worker
    # thread are marshalled to the (pumped) main loop — the store's sqlite
    # connection is thread-bound
    cc = CrossmatchController(project, cache=cache, invoke_on_main=invoke_on_main)
    view = CrossmatchOverlayView(cc, invoke_on_main=invoke_on_main)
    try:
        pump(qapp)
        assert view.controller is cc
        # no stack yet: the placeholder is shown
        assert not view.canvas.has_image()
        assert view.overlay_stack.currentWidget() is view.placeholder
        assert "no stack open" in view.stack_label.text()

        # select the stack (main thread): the tone-mapped stack is shown
        cc.select_stack(frame.id)
        assert wait_until(qapp, lambda: view.canvas.has_image())
        assert cc.snapshot.stack_frame_id == frame.id
        assert view.overlay_stack.currentWidget() is view.canvas
        assert "no stack open" not in view.stack_label.text()
        assert view.status_label.text() == ""

        # click Cross-match: the pipeline runs on a worker thread, the
        # annotated overlay + status land on the main thread
        view.run_button.click()
        assert view.busy
        assert wait_until(
            qapp,
            lambda: bool(cc.snapshot.rows)
            and "matched" in view.status_label.text()
            and not view.busy,
        )
        snap = cc.snapshot
        assert snap.error is None
        assert snap.image is not None
        assert view.canvas.has_image()
        assert "matched" in view.status_label.text()
        assert len(calls) == 1  # one Gaia TAP query
        # every injected star matched its Gaia row (0.8″ jitter < 1.5″
        # radius); DAOStarFinder also finds spurious sources, which stay
        # unmatched
        assert sum(1 for r in snap.rows if r.matched) == len(STARS)

        # shrink the radius below the jitter: re-match, cache-first (no new
        # HTTP)
        view.radius_spin.setValue(0.2)
        assert wait_until(
            qapp,
            lambda: bool(cc.snapshot.rows)
            and all(not r.matched for r in cc.snapshot.rows)
            and not view.busy,
        )
        assert cc.snapshot.radius_arcsec == pytest.approx(0.2)
        assert len(calls) == 1  # the Gaia query was a cache hit
        assert "0/" in view.status_label.text()

        # widen again: matched again, still cache-first
        view.radius_spin.setValue(1.5)
        assert wait_until(
            qapp, lambda: any(r.matched for r in cc.snapshot.rows) and not view.busy
        )
        assert len(calls) == 1
    finally:
        view.deleteLater()
        pump(qapp)


def test_solve_crossmatch_page_lists_and_crossmatches_the_stack(
    qapp, project, stack_frame, tap, cache  # noqa: F811
):
    """ui-layout ticket 05: the cross-match runs from the Image ▸ "Solve &
    cross-match" page itself — select the stack in the page's own frame list,
    click the page's Cross-match button, and the annotated overlay + status
    land on the main thread (Gaia TAP boundary mocked)."""
    from seestar_controller.astrometry import SolveController
    from seestar_controller.enhance import ViewerController
    from seestar_controller.qt.astrometry_view import AstrometryPage
    from seestar_controller.qt.viewer import invoke_on_main

    frame, header = stack_frame
    calls, arm = tap
    arm(header, jitter_arcsec=0.8)
    vc = ViewerController(project)
    sc = SolveController(viewer_controller=vc, invoke_on_main=invoke_on_main)
    cc = CrossmatchController(
        viewer_controller=vc, cache=cache, invoke_on_main=invoke_on_main
    )
    page = AstrometryPage(
        solve_controller=sc,
        viewer_controller=vc,
        crossmatch_controller=cc,
        invoke_on_main=invoke_on_main,
    )
    try:
        pump(qapp)
        # the page's frame list shows the project's stack; selecting the row
        # opens it in the shared viewer, which drives the overlay
        assert page.entries.row_count() == 1
        assert page.entries.row_subtitle(0).startswith("<b>stack</b>")
        page.entries.list_widget.setCurrentRow(0)
        overlay = page.crossmatch_overlay
        assert wait_until(
            qapp,
            lambda: cc.snapshot.stack_frame_id == frame.id
            and overlay.canvas.has_image(),
        )
        # the page's Cross-match button runs the pipeline on a worker thread
        overlay.run_button.click()
        assert overlay.busy
        assert wait_until(
            qapp,
            lambda: bool(cc.snapshot.rows)
            and "matched" in overlay.status_label.text()
            and not overlay.busy,
        )
        snap = cc.snapshot
        assert snap.error is None
        assert snap.image is not None
        assert len(calls) == 1  # one Gaia TAP query
        assert sum(1 for r in snap.rows if r.matched) == len(STARS)
        # the solve panel targets the same frame (solve + cross-match from
        # this one page)
        assert page.solve_panel.solve_button.isEnabled()
        assert sc.snapshot.stack_frame_id == frame.id
    finally:
        page.deleteLater()
        pump(qapp)


def test_crossmatch_overlay_shows_clean_error_when_gaia_unavailable(
    qapp, project, stack_frame, cache, monkeypatch  # noqa: F811
):
    from seestar_controller.qt.gaia_overlay_view import CrossmatchOverlayView
    from seestar_controller.qt.viewer import invoke_on_main

    frame, _header = stack_frame

    def boom(query, **kwargs):
        raise urllib.error.URLError("no network")

    monkeypatch.setattr(gq, "fetch_gaia_tap_json", boom)
    cc = CrossmatchController(project, cache=cache, invoke_on_main=invoke_on_main)
    view = CrossmatchOverlayView(cc, invoke_on_main=invoke_on_main)
    try:
        cc.select_stack(frame.id)
        assert wait_until(qapp, lambda: view.canvas.has_image())
        view.run_button.click()
        # the failure is shown as a clean status, not raised
        assert wait_until(
            qapp,
            lambda: "GaiaUnavailableError" in view.status_label.text() and not view.busy,
        )
        assert cc.snapshot.error is not None
        assert "GaiaUnavailableError" in cc.snapshot.error
        assert cc.snapshot.rows == ()
        assert view.status_label.property("error") is True
    finally:
        view.deleteLater()
        pump(qapp)


# --- worker-thread + destroyed-widget regressions ---------------------------------------------


def test_worker_thread_notification_lands_on_main_thread(qapp):
    """Worker-thread regression: a controller listener notification fired
    from a worker thread is marshalled onto the Qt main thread through the
    injected ``invoke_on_main`` (a zero-timer WITH the ``QApplication`` as
    context object — a context-less timer created in a worker thread would
    never fire), and the render runs there."""
    from seestar_controller.qt.gaia_overlay_view import CrossmatchOverlayView
    from seestar_controller.qt.viewer import invoke_on_main

    cc = CrossmatchController()
    view = CrossmatchOverlayView(cc, invoke_on_main=invoke_on_main)
    try:
        pump(qapp)
        idents: list[int] = []
        original = view._render

        def spy(snapshot):
            idents.append(threading.get_ident())
            return original(snapshot)

        view._render = spy
        worker = threading.Thread(target=lambda: view._on_snapshot(cc.snapshot))
        worker.start()
        worker.join(timeout=5)
        assert not worker.is_alive(), "worker thread stuck"
        assert wait_until(qapp, lambda: bool(idents))
        assert idents == [threading.main_thread().ident]
    finally:
        view.deleteLater()
        pump(qapp)


def test_destroyed_widget_unregisters_listener_and_marshal_guard_holds(qapp):
    """Teardown + destroyed-widget regressions: destroying the view removes
    its controller listener, and a marshalled callback that runs into a
    destroyed widget (``RuntimeError``) is swallowed by the guard inside
    ``_marshal`` instead of crashing the main loop."""
    from seestar_controller.qt.gaia_overlay_view import CrossmatchOverlayView
    from seestar_controller.qt.viewer import invoke_on_main

    cc = CrossmatchController()
    view = CrossmatchOverlayView(cc, invoke_on_main=invoke_on_main)
    pump(qapp)
    assert view._on_snapshot in cc.listeners
    view.deleteLater()
    # process the deferred deletion (not part of AllEvents) -> destroyed
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump(qapp)
    assert view._on_snapshot not in cc.listeners

    # the guard: a callback raising RuntimeError is swallowed on BOTH paths
    def boom() -> None:
        raise RuntimeError("wrapped C++ object already deleted")

    view._marshal(boom)  # main-thread path: runs directly, guard catches
    captured: list = []
    view._invoke_on_main = captured.append
    worker = threading.Thread(target=lambda: view._marshal(boom))
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert len(captured) == 1  # queued through the injected invoke_on_main
    captured[0]()  # the guard swallows the RuntimeError — must not raise
    # the real render path on the destroyed widget is guarded as well
    view._marshal(lambda: view._render(cc.snapshot))
    pump(qapp)
