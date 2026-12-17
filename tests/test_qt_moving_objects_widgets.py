"""Widget-layer tests for the PySide6 mover overlay/blink view
(pyside6-migration ticket 08, porting
:mod:`seestar_controller.moving_objects.overlay_view`) — these SKIP when
PySide6 is not installed (headless CI without the ``gui`` extra) via
``pytest.importorskip("PySide6")``, mirroring the gi guard pattern. When
PySide6 IS installed they run headless on the offscreen QPA platform
(``QT_QPA_PLATFORM=offscreen`` from tests/conftest.py); every widget test
requests the session-scoped ``qapp`` fixture. No network: the store fixtures
are synthetic tmp projects (reused from tests/test_moving_objects.py) and the
MPC HTTP boundary ``moving_objects.mpc.fetch_mpc_checker_json`` is
monkeypatched.

What is asserted when they run: the wiring —
``build_view("movers", mover_controller=..., viewer_controller=...)`` hands the
shared pure controller to the Science ▸ Astrometry page's
:class:`~seestar_controller.qt.mover_overlay_view.MoverOverlayView` (the
Movers overlay moved out of the Photometry page in ui-layout ticket 07;
standalone construction creates its own, following the page's viewer
controller), and an unknown id still raises
:class:`~seestar_controller.ui.state.UnknownViewError`. Behavior against a
tmp project with one synthetic session (one injected linear mover): the
session dropdown lists/selects the session, the annotated frame shows on the
:class:`~seestar_controller.qt.viewer.ImageCanvas`, the Detect button runs
the pipeline on a worker thread (store calls marshalled to the Qt main loop
through ``QTimer.singleShot(0, QApplication.instance(), cb)``) and the
movers list + status update on the main thread, the MPC lookup button records
the match (mocked HTTP boundary), and the Blink toggle steps through the
frames via a ``QTimer``. The worker-thread regression tests assert a listener
notification fired from a worker thread lands on the main thread, that
destroying the widget stops the blink timer and unregisters the listener, and
that a marshalled callback on a destroyed widget is swallowed by the
``try/except RuntimeError`` guard in ``_marshal``.
"""

import threading
import time

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication
from test_moving_objects import make_session_with_subs
from test_qt_enhance_widgets import pump

from seestar_controller.catalog.cache import QueryCache
from seestar_controller.moving_objects import MoverController
from seestar_controller.moving_objects import mpc as mpc_module
from seestar_controller.store import create_project
from seestar_controller.ui.state import UnknownViewError


@pytest.fixture(scope="session")
def qapp():
    """One QApplication for the whole session (offscreen via conftest)."""
    return QApplication.instance() or QApplication([])


def wait_until(qapp, predicate, timeout: float = 15.0) -> bool:
    """Pump the Qt event loop until ``predicate`` holds (offscreen there is
    no real main loop running in tests, so the queued zero-timer
    ``invoke_on_main`` callbacks and due timers only run while pumping)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pump(qapp, rounds=5)
        if predicate():
            return True
        time.sleep(0.01)
    pump(qapp)
    return predicate()


@pytest.fixture()
def project(tmp_path):
    p = create_project("M 42 night", root=tmp_path / "projects")
    yield p
    p.close()


def _controller(project, tmp_path):
    """The shared pure mover controller over the tmp project, marshalling
    through the Qt zero-timer like the app binds it (store calls made from a
    worker thread land on the pumped main loop — the sqlite connection is
    thread-bound)."""
    from seestar_controller.qt.viewer import invoke_on_main

    return MoverController(
        project,
        cache=QueryCache(cache_dir=tmp_path / "mpc-cache"),
        invoke_on_main=invoke_on_main,
    )


# --- wiring ---------------------------------------------------------------------------------


def test_build_view_movers_wires_mover_controller(qapp):
    from seestar_controller.enhance import ViewerController
    from seestar_controller.moving_objects import MoverController as MC
    from seestar_controller.qt.mover_overlay_view import MoverOverlayView
    from seestar_controller.qt.movers_view import MoversPage
    from seestar_controller.qt.photometry_view import PhotometryPage
    from seestar_controller.qt.views import build_view

    # ui-layout ticket 07: the Movers overlay lives on the Science ▸
    # Astrometry page (id "movers"), not on the Photometry page anymore
    vc = ViewerController()
    mc = MC(viewer_controller=vc)
    page = build_view("movers", mover_controller=mc, viewer_controller=vc)
    try:
        assert isinstance(page, MoversPage)
        assert page.view_id == "movers"
        assert page.mover_controller is mc
        assert page.viewer_controller is vc
        assert isinstance(page.mover_overlay, MoverOverlayView)
        assert page.mover_overlay.controller is mc
        assert page.mover_overlay.mover_controller is mc
    finally:
        page.deleteLater()
    # the Photometry page no longer hosts the overlay (Variables stays)
    photometry = build_view("photometry")
    try:
        assert isinstance(photometry, PhotometryPage)
        assert not hasattr(photometry, "mover_overlay")
        assert not hasattr(photometry, "mover_controller")
        assert photometry.tab_widget.count() == 3
    finally:
        photometry.deleteLater()
    # standalone: no controllers passed -> the page creates its own, following
    # the page's own viewer controller
    standalone = build_view("movers")
    try:
        assert isinstance(standalone, MoversPage)
        assert standalone.mover_overlay.controller is standalone.mover_controller
        assert (
            standalone.mover_controller.viewer_controller
            is standalone.viewer_controller
        )
    finally:
        standalone.deleteLater()
    with pytest.raises(UnknownViewError):
        build_view("no-such-view")


# --- behavior: session list, detect, MPC lookup, blink ----------------------------------------


def test_mover_overlay_lists_session_and_shows_frame(qapp, project, tmp_path):
    from seestar_controller.qt.mover_overlay_view import MoverOverlayView
    from seestar_controller.qt.viewer import invoke_on_main

    sid = make_session_with_subs(project, n=6)
    mc = _controller(project, tmp_path)
    view = MoverOverlayView(mc, invoke_on_main=invoke_on_main)
    try:
        # the dropdown lists the session and auto-selects it
        assert wait_until(qapp, lambda: view.session_dropdown.count() == 1)
        assert view.selected_session_id() == sid
        assert wait_until(qapp, lambda: mc.session_id == sid)
        # the frame is shown (not the placeholder)
        assert wait_until(qapp, lambda: view.canvas.has_image())
        assert view.overlay_stack.currentWidget() is view.canvas
        # no movers yet
        assert view.movers_list.count() == 0
        assert "frame 1/6" in view.frame_label.text()
    finally:
        view.deleteLater()
        pump(qapp)


def test_mover_overlay_detect_button_finds_mover(qapp, project, tmp_path):
    from seestar_controller.qt.mover_overlay_view import MoverOverlayView
    from seestar_controller.qt.viewer import invoke_on_main

    make_session_with_subs(project, wcs=True, n=6)
    mc = _controller(project, tmp_path)
    view = MoverOverlayView(mc, invoke_on_main=invoke_on_main)
    try:
        assert wait_until(qapp, lambda: mc.session_id is not None)
        # click Detect: the pipeline runs on a worker thread, the render lands
        # on the main thread via the Qt zero-timer
        view.detect_button.click()
        assert view.busy
        assert wait_until(
            qapp,
            lambda: bool(mc.snapshot.movers)
            and view.movers_list.count() > 0
            and not view.busy,
        )
        item = view.movers_list.item(0)
        assert item is not None
        label = item.text()
        assert "T" in label and "px/f" in label
        assert "1 mover(s)" in view.status_label.text()
        assert view.canvas.has_image()
    finally:
        view.deleteLater()
        pump(qapp)


def test_mover_overlay_lookup_button_records_match(qapp, project, tmp_path, monkeypatch):
    from seestar_controller.qt.mover_overlay_view import MoverOverlayView
    from seestar_controller.qt.viewer import invoke_on_main

    make_session_with_subs(project, wcs=True, n=6)
    mc = _controller(project, tmp_path)
    view = MoverOverlayView(mc, invoke_on_main=invoke_on_main)
    try:
        assert wait_until(qapp, lambda: mc.session_id is not None)
        mc.analyze_session()
        assert wait_until(qapp, lambda: len(mc.snapshot.movers) == 1)

        def fake_fetch(params, *, timeout=30.0, url=""):
            return {
                "objects": [
                    {
                        "designation": "(99999) 2026 XX",
                        "name": "Mock Planet",
                        "ra": float(params["ra"]),
                        "dec": float(params["dec"]),
                        "motion": float(params["motion"]),
                        "pa": float(params["pa"]),
                        "v": 17.0,
                    }
                ]
            }

        monkeypatch.setattr(mpc_module, "fetch_mpc_checker_json", fake_fetch)
        view.lookup_button.click()
        assert wait_until(
            qapp,
            lambda: bool(mc.snapshot.movers)
            and mc.snapshot.movers[0].mpc_match is not None
            and not view.busy,
        )
        assert "MPC: 1/1 matched" in view.status_label.text()
        item = view.movers_list.item(0)
        assert item is not None
        assert "(99999) 2026 XX" in item.text()
    finally:
        view.deleteLater()
        pump(qapp)


def test_mover_overlay_blink_and_frame_controls(qapp, project, tmp_path, monkeypatch):
    from seestar_controller.qt import mover_overlay_view as mover_module
    from seestar_controller.qt.mover_overlay_view import MoverOverlayView
    from seestar_controller.qt.viewer import invoke_on_main

    # a short blink interval so the test's event-loop pumping fires it
    monkeypatch.setattr(mover_module, "BLINK_INTERVAL_MS", 20)
    make_session_with_subs(project, n=6)
    mc = _controller(project, tmp_path)
    view = MoverOverlayView(mc, invoke_on_main=invoke_on_main)
    try:
        assert wait_until(qapp, lambda: mc.frame_index == 0 and mc.session_id is not None)
        # Blink toggle: the QTimer steps through the frames
        view.blink_button.setChecked(True)
        assert view.blink_timer.isActive()
        assert wait_until(qapp, lambda: mc.frame_index is not None and mc.frame_index > 0)
        view.blink_button.setChecked(False)
        assert not view.blink_timer.isActive()
        index_after_blink = mc.frame_index
        # Prev / Next buttons step the frame (wrapping) and update the label
        view.next_button.click()
        assert wait_until(
            qapp,
            lambda: mc.frame_index == (index_after_blink + 1) % 6
            and f"frame {(index_after_blink + 1) % 6 + 1}/6" in view.frame_label.text(),
        )
        view.prev_button.click()
        assert wait_until(
            qapp,
            lambda: mc.frame_index == index_after_blink
            and f"frame {index_after_blink + 1}/6" in view.frame_label.text(),
        )
    finally:
        view.deleteLater()
        pump(qapp)


def test_mover_overlay_refresh_and_selection(qapp, project, tmp_path):
    from seestar_controller.qt.mover_overlay_view import MoverOverlayView
    from seestar_controller.qt.viewer import invoke_on_main

    sid = make_session_with_subs(project, n=2)
    mc = _controller(project, tmp_path)
    view = MoverOverlayView(mc, invoke_on_main=invoke_on_main)
    try:
        assert wait_until(qapp, lambda: view.session_dropdown.count() == 1)
        assert view.refresh_sessions() == [sid]
        # selecting the dropdown entry selects the session on the controller
        view.session_dropdown.setCurrentIndex(0)
        assert wait_until(qapp, lambda: mc.session_id == sid)
    finally:
        view.deleteLater()
        pump(qapp)


# --- worker-thread + destroyed-widget regressions ---------------------------------------------


def test_worker_thread_notification_lands_on_main_thread(qapp, project, tmp_path):
    """Worker-thread regression: a controller listener notification fired
    from a worker thread is marshalled onto the Qt main thread through the
    injected ``invoke_on_main`` (a zero-timer WITH the ``QApplication`` as
    context object), and the render runs there."""
    from seestar_controller.qt.mover_overlay_view import MoverOverlayView
    from seestar_controller.qt.viewer import invoke_on_main

    mc = _controller(project, tmp_path)
    view = MoverOverlayView(mc, invoke_on_main=invoke_on_main)
    try:
        pump(qapp)
        idents: list[int] = []
        original = view._render

        def spy(snapshot):
            idents.append(threading.get_ident())
            return original(snapshot)

        view._render = spy
        worker = threading.Thread(target=lambda: view._on_snapshot(mc.snapshot))
        worker.start()
        worker.join(timeout=5)
        assert not worker.is_alive(), "worker thread stuck"
        assert wait_until(qapp, lambda: bool(idents))
        assert idents == [threading.main_thread().ident]
    finally:
        view.deleteLater()
        pump(qapp)


def test_destroyed_widget_stops_blink_and_unregisters_listener(qapp, project, tmp_path):
    """Teardown + destroyed-widget regressions: destroying the view stops the
    blink timer, removes its controller listener, and a marshalled callback
    that runs into a destroyed widget (``RuntimeError``) is swallowed by the
    guard inside ``_marshal`` instead of crashing the main loop."""
    from seestar_controller.qt.mover_overlay_view import MoverOverlayView
    from seestar_controller.qt.viewer import invoke_on_main

    mc = _controller(project, tmp_path)
    view = MoverOverlayView(mc, invoke_on_main=invoke_on_main)
    pump(qapp)
    stopped: list[bool] = []
    original_stop = view._stop_blink

    def spy_stop():
        stopped.append(True)
        original_stop()

    view._stop_blink = spy_stop
    view.blink_button.setChecked(True)
    assert view.blink_timer.isActive()
    assert view._on_snapshot in mc.listeners
    view.deleteLater()
    # process the deferred deletion (not part of AllEvents) -> destroyed
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump(qapp)
    assert stopped, "destroy did not stop the blink timer"
    assert view._on_snapshot not in mc.listeners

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
    view._marshal(lambda: view._render(mc.snapshot))
    pump(qapp)
