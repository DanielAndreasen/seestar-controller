"""Widget-layer tests for the PySide6 variable-candidate view
(pyside6-migration ticket 08, porting
:mod:`seestar_controller.variable_scan.view`) — these SKIP when PySide6 is
not installed (headless CI without the ``gui`` extra) via
``pytest.importorskip("PySide6")``, mirroring the gi guard pattern. When
PySide6 IS installed they run headless on the offscreen QPA platform
(``QT_QPA_PLATFORM=offscreen`` from tests/conftest.py); every widget test
requests the session-scoped ``qapp`` fixture. No network anywhere: the store
fixtures are the synthetic ``scannable`` project of tests/test_variable_scan.py.

What is asserted when they run: the wiring —
``build_view("photometry", scan_controller=...)`` hands the shared pure
controller to the Photometry page's Variables tab (standalone construction
creates its own, following the page's viewer controller), and an unknown id
still raises
:class:`~seestar_controller.ui.state.UnknownViewError`. Behavior against the
synthetic ``scannable`` project (10 subs, one injected variable at source_id
1004): Run scan on a worker thread (store calls marshalled to the Qt main
loop through ``QTimer.singleShot(0, QApplication.instance(), cb)``) fills the
ranked candidate list, activating a row shows the candidate's lightcurve (the
reused ported analysis LightcurveView) and its blink cutout on the
:class:`~seestar_controller.qt.viewer.ImageCanvas`, the threshold slider
re-filters live, the Prev/Next frame controls step the blink, and the CSV/GIF
exports write files. The worker-thread regression tests assert a listener
notification fired from a worker thread lands on the main thread, that
destroying the widget stops the blink timer and unregisters the listener, and
that a marshalled callback on a destroyed widget is swallowed by the
``try/except RuntimeError`` guard in ``_marshal``.
"""

import csv
import threading
import time

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication
from test_qt_enhance_widgets import pump
from test_variable_scan import (  # noqa: F401  (fixtures)
    ALL_XYS,
    VARIABLE_XY,
    project,
    root,
    scannable,
)

from seestar_controller.ui.state import UnknownViewError
from seestar_controller.variable_scan import CANDIDATES_CSV_HEADER, ScanController

VARIABLE_SOURCE_ID = 1000 + ALL_XYS.index(VARIABLE_XY)


@pytest.fixture(scope="session")
def qapp():
    """One QApplication for the whole session (offscreen via conftest)."""
    return QApplication.instance() or QApplication([])


def wait_until(qapp, predicate, timeout: float = 30.0) -> bool:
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


# --- wiring ---------------------------------------------------------------------------------


def test_build_view_photometry_wires_scan_controller(qapp):
    from seestar_controller.qt.photometry_view import PhotometryPage
    from seestar_controller.qt.variable_scan_view import VariableScanView
    from seestar_controller.qt.views import build_view
    from seestar_controller.variable_scan import ScanController as SC

    sc = SC()
    page = build_view("photometry", scan_controller=sc)
    try:
        assert isinstance(page, PhotometryPage)
        assert page.view_id == "photometry"
        assert page.scan_controller is sc
        assert isinstance(page.variable_scan_view, VariableScanView)
        assert page.variable_scan_view.controller is sc
        assert page.variable_scan_view.scan_controller is sc
        # the Variables tab is the candidate view itself
        assert page.tab_widget.widget(2) is page.variable_scan_view
    finally:
        page.deleteLater()
    # standalone: no controller passed -> the view creates its own, following
    # the page's own viewer controller
    standalone = build_view("photometry")
    try:
        assert isinstance(standalone, PhotometryPage)
        assert standalone.variable_scan_view.controller is standalone.scan_controller
        assert (
            standalone.scan_controller.viewer_controller
            is standalone.viewer_controller
        )
    finally:
        standalone.deleteLater()
    with pytest.raises(UnknownViewError):
        build_view("no-such-view")


# --- behavior: run scan, select, threshold, frame controls, exports ---------------------------


def test_variable_scan_view_run_select_threshold_export(
    qapp, project, scannable, tmp_path  # noqa: F811
):
    from seestar_controller.qt.variable_scan_view import VariableScanView
    from seestar_controller.qt.viewer import invoke_on_main

    # the app binds the Qt zero-timer: store calls made from the worker
    # thread are marshalled to the (pumped) main loop — the store's sqlite
    # connection is thread-bound
    sc = ScanController(project, invoke_on_main=invoke_on_main)
    view = VariableScanView(sc, invoke_on_main=invoke_on_main)
    try:
        pump(qapp)
        assert view.controller is sc
        # no scan run yet: empty list, placeholder blink, placeholder lightcurve
        assert view.candidates_list.count() == 0
        assert view.blink_stack.currentWidget() is view.blink_placeholder
        assert not view.blink_canvas.has_image()
        assert view.lightcurve_widget.stack.currentIndex() == 0

        # click Run scan: the scan runs on a worker thread, the ranked
        # candidate list lands on the main thread
        view.run_button.click()
        assert view.busy
        assert wait_until(
            qapp, lambda: view.candidates_list.count() > 0 and not view.busy
        )
        snap = sc.snapshot
        assert snap.error is None
        assert len(snap.candidates) >= 1
        texts = view.candidate_row_texts()
        assert len(texts) == len(snap.candidates)
        # ranked: the first row is the injected variable with its ratio
        assert texts[0].startswith("#1")
        assert str(VARIABLE_SOURCE_ID) in texts[0]
        assert "ratio=" in texts[0]
        assert "frames=10" in texts[0]
        # the first candidate is auto-selected: lightcurve + blink rendered
        assert view.selected_candidate_index() == 0
        assert view.lightcurve_widget.stack.currentIndex() == 1
        assert view.blink_stack.currentWidget() is view.blink_canvas
        assert view.blink_canvas.has_image()
        assert "frame 1/10" in view.frame_label.text()
        assert "candidate" in view.status_label.text()

        # activate the first row explicitly: selection stays
        item = view.candidates_list.item(0)
        assert item is not None
        view.candidates_list.itemActivated.emit(item)
        assert wait_until(qapp, lambda: sc.snapshot.selected_index == 0)

        # Prev / Next step the blink frames (wrapping) and update the label
        view.next_button.click()
        assert wait_until(qapp, lambda: "frame 2/10" in view.frame_label.text())
        view.prev_button.click()
        assert wait_until(qapp, lambda: "frame 1/10" in view.frame_label.text())

        # threshold slider: setValue fires valueChanged -> persisted +
        # re-filtered (the injected variable's ratio is ~91, above the slider
        # max, so it stays listed at every slider position)
        view.threshold_scale.setValue(100)  # 10.0
        assert wait_until(qapp, lambda: sc.snapshot.threshold == 10.0)
        assert view.threshold_label.text() == "10.0"
        assert len(view.candidate_row_texts()) == len(sc.snapshot.candidates) == 1
        assert str(VARIABLE_SOURCE_ID) in view.candidate_row_texts()[0]
        view.threshold_scale.setValue(5)  # 0.5
        assert wait_until(qapp, lambda: sc.snapshot.threshold == 0.5)
        assert view.threshold_label.text() == "0.5"
        assert len(view.candidate_row_texts()) == 1
        view.threshold_scale.setValue(30)  # 3.0
        assert wait_until(qapp, lambda: sc.snapshot.threshold == 3.0)
        assert view.threshold_label.text() == "3.0"

        # exports (the QFileDialog path is synchronous in Qt; drive the
        # export directly like the GTK test does)
        csv_path = tmp_path / "candidates.csv"
        view._do_export(str(csv_path), "csv")
        pump(qapp)
        with open(csv_path, encoding="utf-8", newline="") as handle:
            rows = list(csv.reader(handle))
        assert tuple(rows[0]) == CANDIDATES_CSV_HEADER
        assert len(rows) == len(sc.snapshot.candidates) + 1
        assert rows[1][1] == str(VARIABLE_SOURCE_ID)
        gif_path = tmp_path / "blink.gif"
        view._do_export(str(gif_path), "gif")
        pump(qapp)
        assert gif_path.read_bytes()[:6] in (b"GIF87a", b"GIF89a")
        assert "wrote" in view.status_label.text()

        # teardown unregisters the listener
        assert view._on_snapshot in sc.listeners
        view._on_destroyed()
        pump(qapp)
        assert view._on_snapshot not in sc.listeners
    finally:
        view.deleteLater()
        pump(qapp)


def test_variable_scan_view_standalone_creates_own_controller(qapp):
    from seestar_controller.qt.variable_scan_view import VariableScanView

    view = VariableScanView()
    try:
        pump(qapp)
        assert isinstance(view.controller, ScanController)
        assert view.controller.project is None
        assert view.candidates_list.count() == 0
        assert view.blink_stack.currentWidget() is view.blink_placeholder
    finally:
        view.deleteLater()
        pump(qapp)


# --- worker-thread + destroyed-widget regressions ---------------------------------------------


def test_worker_thread_notification_lands_on_main_thread(qapp, project):  # noqa: F811
    """Worker-thread regression: a controller listener notification fired
    from a worker thread is marshalled onto the Qt main thread through the
    injected ``invoke_on_main`` (a zero-timer WITH the ``QApplication`` as
    context object), and the render runs there."""
    from seestar_controller.qt.variable_scan_view import VariableScanView
    from seestar_controller.qt.viewer import invoke_on_main

    sc = ScanController()
    view = VariableScanView(sc, invoke_on_main=invoke_on_main)
    try:
        pump(qapp)
        idents: list[int] = []
        original = view._render

        def spy(snapshot):
            idents.append(threading.get_ident())
            return original(snapshot)

        view._render = spy
        worker = threading.Thread(target=lambda: view._on_snapshot(sc.snapshot))
        worker.start()
        worker.join(timeout=5)
        assert not worker.is_alive(), "worker thread stuck"
        assert wait_until(qapp, lambda: bool(idents))
        assert idents == [threading.main_thread().ident]
    finally:
        view.deleteLater()
        pump(qapp)


def test_destroyed_widget_stops_blink_and_unregisters_listener(qapp, project):  # noqa: F811
    """Teardown + destroyed-widget regressions: destroying the view stops the
    blink timer, removes its controller listener, and a marshalled callback
    that runs into a destroyed widget (``RuntimeError``) is swallowed by the
    guard inside ``_marshal`` instead of crashing the main loop."""
    from seestar_controller.qt.variable_scan_view import VariableScanView
    from seestar_controller.qt.viewer import invoke_on_main

    sc = ScanController()
    view = VariableScanView(sc, invoke_on_main=invoke_on_main)
    pump(qapp)
    stopped: list[bool] = []
    original_stop = view._stop_blink

    def spy_stop():
        stopped.append(True)
        original_stop()

    view._stop_blink = spy_stop
    view.blink_button.setChecked(True)
    assert view.blink_timer.isActive()
    assert view._on_snapshot in sc.listeners
    view.deleteLater()
    # process the deferred deletion (not part of AllEvents) -> destroyed
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump(qapp)
    assert stopped, "destroy did not stop the blink timer"
    assert view._on_snapshot not in sc.listeners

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
    view._marshal(lambda: view._render(sc.snapshot))
    pump(qapp)
