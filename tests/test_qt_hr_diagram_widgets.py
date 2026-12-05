"""Widget-layer tests for the PySide6 H-R diagram page (pyside6-migration
ticket 09, porting :mod:`seestar_controller.hr_diagram.view` to
:mod:`seestar_controller.qt.hr_diagram_view`) — these SKIP when PySide6 is
not installed (headless CI without the ``gui`` extra) via
``pytest.importorskip("PySide6")``, mirroring the gi guard pattern. When
PySide6 IS installed they run headless on the offscreen QPA platform
(``QT_QPA_PLATFORM=offscreen`` from tests/conftest.py); every widget test
requests the session-scoped ``qapp`` fixture (xdist workers crash if a
QWidget is built without a QApplication). No network: the store fixtures
are synthetic tmp projects with a saved cross-match table (reused from
tests/test_hr_diagram.py) and the isochrone fetcher is injected and raises
-> the bundled fallback grid.

What is asserted when they run: the wiring —
``build_view("hr-diagram", hr_diagram_controller=...)`` hands the shared
pure :class:`~seestar_controller.hr_diagram.HrDiagramController` to the
page (standalone construction creates its own), the Qt lazy exports
(``seestar_controller.qt.HrDiagramView`` / ``.HrDiagramCanvas`` /
``.StackImageCanvas``), and the window passes the app's shared controller
down (see tests/test_qt_shell_widgets.py); and the
:class:`~seestar_controller.qt.hr_diagram_view.HrDiagramView` behavior
against a tmp project with one synthetic cross-matched stack: selecting the
stack renders the CMD/H-R pages (pure ``render_diagram_png`` PNGs on the
matplotlib canvases) + the marked stack image, page switching, the
error-bar toggle, zoom reset, click-to-highlight in both directions (via
the public hit-test helpers), the Refresh button on a worker thread (busy
flag committed when the work starts; store calls marshalled to the Qt main
loop through ``QTimer.singleShot(0, QApplication.instance(), cb)``), the
stack dropdown on a worker thread, the PNG/CSV exports (to mkstemp files),
and the isochrone overlay via the bundled fallback. The worker-thread
regressions assert a listener notification from a worker thread renders on
the Qt main thread, the ``try/except RuntimeError`` destroyed-widget guard
swallows a queued callback that outlives the widget, and the listener is
removed on destroy. The HiDPI regression asserts the canvas scales the
matplotlib (physical-pixel) mouse coords by ``1/devicePixelRatioF()``
(the ticket-06 review nit, applied here).
"""

import io
import os
import tempfile
import threading
from datetime import UTC, datetime

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication
from test_hr_diagram import _fits_bytes, cluster_table
from test_qt_analysis_widgets import pump, wait_until

from seestar_controller import store
from seestar_controller.hr_diagram import CMD, HR, HrDiagramController, HrError
from seestar_controller.hr_diagram.plot import (
    DEFAULT_HEIGHT_PX,
    DEFAULT_WIDTH_PX,
    DiagramGeometry,
    data_to_screen,
    full_window,
    point_xy,
    zoom_window_at,
)
from seestar_controller.qt.viewer import invoke_on_main
from seestar_controller.ui.state import UnknownViewError


@pytest.fixture(scope="session")
def qapp():
    """One QApplication for the whole session (offscreen via conftest)."""
    return QApplication.instance() or QApplication([])


def _raising_fetcher(**_kwargs):
    raise RuntimeError("network access blocked in test")


def _png_size(png: bytes) -> tuple[int, int]:
    from PIL import Image

    assert png[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    return Image.open(io.BytesIO(png)).size


def _mkstemp(suffix: str) -> str:
    """A fresh temp file path (created + closed; the exports overwrite it)."""
    fd, name = tempfile.mkstemp(suffix=suffix)
    os.close(fd)
    return name


@pytest.fixture()
def project(tmp_path):
    """A tmp project with one synthetic cross-matched stack (no network)."""
    p = store.create_project("M 42", root=tmp_path / "projects")
    session_id = store.start_session(p, datetime(2026, 11, 20, 22, 0, 0, tzinfo=UTC))
    frame = store.store_frame(
        p, session_id, store.KIND_STACK, _fits_bytes("2026-11-20T22:00:00.000")
    )
    store.save_crossmatch(p, frame.id, cluster_table())
    yield p, frame
    p.close()


@pytest.fixture()
def controller(project, tmp_path):
    """The shared-style controller over the tmp project; the Qt
    ``invoke_on_main`` (zero-timer WITH the QApplication as context) —
    store calls from the view's worker threads are marshalled to the
    pumped Qt main loop."""
    return HrDiagramController(
        project[0],
        invoke_on_main=invoke_on_main,
        isochrone_fetcher=_raising_fetcher,
        cache_dir=tmp_path / "iso-cache",
    )


@pytest.fixture()
def view(qapp, controller):
    from seestar_controller.qt.hr_diagram_view import HrDiagramView

    widget = HrDiagramView(controller, invoke_on_main=invoke_on_main)
    pump(qapp)
    return widget


@pytest.fixture()
def selected_view(qapp, view, controller, project):
    """The view with the tmp project's stack selected (main thread + pump)."""
    _, frame = project
    controller.select_stack(frame.id)
    pump(qapp)
    return view


# --- wiring ---------------------------------------------------------------------------------


def test_build_view_hr_diagram_wires_controller(qapp, controller):
    from seestar_controller.qt.hr_diagram_view import HrDiagramView
    from seestar_controller.qt.views import build_view

    page = build_view(
        "hr-diagram", hr_diagram_controller=controller, invoke_on_main=invoke_on_main
    )
    try:
        assert isinstance(page, HrDiagramView)
        assert page.view_id == "hr-diagram"
        assert page.hr_diagram_controller is controller
        assert page.controller is controller
        assert page.hr_diagram_widget.controller is controller
    finally:
        page.deleteLater()
    # standalone: no controller passed -> the page creates its own
    standalone = build_view("hr-diagram")
    try:
        assert isinstance(standalone, HrDiagramView)
        assert standalone.hr_diagram_controller is not controller
        assert standalone.controller is standalone.hr_diagram_controller
    finally:
        standalone.deleteLater()
    # an unknown id still raises UnknownViewError
    with pytest.raises(UnknownViewError):
        build_view("no-such-view")


def test_qt_package_lazy_exports(qapp):
    from seestar_controller import qt
    from seestar_controller.qt.hr_diagram_view import (
        HrDiagramCanvas,
        HrDiagramView,
        StackImageCanvas,
    )

    assert qt.HrDiagramView is HrDiagramView
    assert qt.HrDiagramCanvas is HrDiagramCanvas
    assert qt.StackImageCanvas is StackImageCanvas


# --- placeholder + selection ------------------------------------------------------------------


def test_view_shows_placeholder_without_project(qapp, tmp_path):
    from seestar_controller.qt.hr_diagram_view import HrDiagramView

    ctl = HrDiagramController(
        invoke_on_main=invoke_on_main,
        isochrone_fetcher=_raising_fetcher,
        cache_dir=tmp_path / "iso-cache",
    )
    view = HrDiagramView(ctl, invoke_on_main=invoke_on_main)
    try:
        pump(qapp)
        assert view.stack.currentIndex() == 0
        assert "No project open" in view.placeholder_label.text()
        assert view.png_bytes() == b""
        assert view.stack_png_bytes == b""
        png_target = _mkstemp(".png")
        try:
            with pytest.raises(HrError):
                view.export_png(png_target)
        finally:
            os.unlink(png_target)
        csv_target = _mkstemp(".csv")
        try:
            with pytest.raises(HrError):
                view.export_csv(csv_target)
        finally:
            os.unlink(csv_target)
    finally:
        view.deleteLater()


def test_selecting_stack_renders_pages_and_stack_image(qapp, selected_view, controller, project):
    _, frame = project
    view = selected_view
    assert controller.frame_id == frame.id
    assert view.stack.currentIndex() == 1
    # both pages rendered at the fixed render size (pure render_diagram_png)
    for kind in (CMD, HR):
        assert _png_size(view.png_bytes(kind)) == (DEFAULT_WIDTH_PX, DEFAULT_HEIGHT_PX)
    # the stack image with markers rendered (8x8 FITS < max -> unscaled)
    assert _png_size(view.stack_png_bytes) == (8, 8)
    # the dropdown lists the cross-matched stack and selects it
    assert view.stack_dropdown.count() == 1
    assert view.stack_dropdown.currentIndex() == 0
    # the status line carries the counts
    assert "matched" in view.status_label.text()
    # the windows were reset to the full data range of the points
    assert view.plot_window(CMD) == full_window(CMD, controller.snapshot.cmd)
    assert view.plot_window(HR) == full_window(HR, controller.snapshot.hr)


def test_page_switching_and_error_toggle(qapp, selected_view):
    view = selected_view
    assert view.kind == CMD
    assert view.pages.currentWidget() is view.plot(CMD)
    view.set_kind(HR)
    assert view.kind == HR
    assert view.pages.currentWidget() is view.plot(HR)
    assert view.png_bytes(HR)
    with pytest.raises(HrError):
        view.set_kind("nope")
    # the error-bar toggle re-renders (parallax-propagated magnitude errors)
    before = view.png_bytes(CMD)
    assert view.show_errors is False
    view.errors_button.setChecked(True)  # emits toggled
    assert view.show_errors is True
    assert view.png_bytes(CMD) != before
    view.errors_button.setChecked(False)
    assert view.show_errors is False
    assert view.png_bytes(CMD) == before


def test_zoom_reset_and_highlight(qapp, selected_view, controller):
    view = selected_view
    geom = DiagramGeometry(DEFAULT_WIDTH_PX, DEFAULT_HEIGHT_PX)
    full = view.plot_window(CMD)
    # zoom in around a pixel, then reset via the button (.click())
    view._windows[CMD] = zoom_window_at(full, geom, 100.0, 100.0, 2.0)
    assert view.plot_window(CMD).x_span < full.x_span
    view.reset_button.click()
    assert view.plot_window(CMD) == full
    # click-to-highlight on the diagram: the public hit-test maps widget px
    # (identity draw transform before the first paint) to PNG px
    point = controller.snapshot.cmd[0]
    sx, sy = data_to_screen(view.plot_window(CMD), geom, *point_xy(CMD, point))
    assert view.point_at(sx, sy, CMD) is point
    assert view.point_at(sx + 500.0, sy + 500.0, CMD) is None
    before = view.png_bytes(CMD)
    view.select_point(point.source_id)
    assert view.selected_source_id == point.source_id
    assert view.png_bytes(CMD) != before  # the highlight ring re-rendered
    view.select_point(None)
    assert view.selected_source_id is None
    with pytest.raises(HrError):
        view.select_point("x")  # type: ignore[arg-type]
    # click-to-highlight on the stack image: the crossmatch pixel positions
    # (the 8x8 image is unscaled, so PNG px == image px here)
    assert view.stack_image_point_at(point.x, point.y) is point
    assert view.stack_image_point_at(4.0, 4.0) is None


def test_refresh_button_runs_on_worker_thread(qapp, selected_view, controller, project):
    _, frame = project
    view = selected_view
    view.refresh_button.click()
    # the busy flag + the disabled button are committed when the work starts
    assert view.busy is True
    assert not view.refresh_button.isEnabled()
    assert wait_until(qapp, lambda: view.refresh_button.isEnabled())
    assert view.busy is False
    assert controller.frame_id == frame.id
    assert view.png_bytes(CMD)


def test_stack_dropdown_selects_on_worker_thread(qapp, controller, project):
    from seestar_controller.qt.hr_diagram_view import HrDiagramView

    _, frame = project
    controller.refresh_stacks()  # list only, no selection yet
    pump(qapp)
    view = HrDiagramView(controller, invoke_on_main=invoke_on_main)
    try:
        pump(qapp)
        assert view.stack.currentIndex() == 0
        assert "Select a cross-matched stack" in view.placeholder_label.text()
        view.stack_dropdown.setCurrentIndex(0)  # currentIndexChanged -> worker
        assert wait_until(
            qapp, lambda: controller.frame_id == frame.id and bool(view.png_bytes(CMD))
        )
        assert view.stack.currentIndex() == 1
        assert _png_size(view.png_bytes(CMD)) == (DEFAULT_WIDTH_PX, DEFAULT_HEIGHT_PX)
    finally:
        view.deleteLater()


def test_exports_write_png_and_csv(qapp, selected_view):
    view = selected_view
    png_target = _mkstemp(".png")
    try:
        png_path = view.export_png(png_target)
        assert png_path.exists()
        assert _png_size(png_path.read_bytes()) == (DEFAULT_WIDTH_PX, DEFAULT_HEIGHT_PX)
    finally:
        os.unlink(png_target)
    csv_target = _mkstemp(".csv")
    try:
        csv_path = view.export_csv(csv_target)
        assert csv_path.exists()
        lines = csv_path.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1 + len(cluster_table())
        assert "source_id" in lines[0]
    finally:
        os.unlink(csv_target)
    # the export buttons exist and are wired (the dialog path needs a display;
    # the programmatic helpers above drive the same writes)
    assert view.export_png_button.text() == "Export PNG"
    assert view.export_csv_button.text() == "Export CSV"


def test_isochrone_overlay_renders_when_params_set(qapp, selected_view, controller, project):
    project_obj, _frame = project
    store.set_isochrone_params(project_obj, age=9.0, feh=-0.2, dist_mod=10.0)
    controller.refresh()
    view = selected_view
    assert wait_until(qapp, lambda: len(controller.snapshot.overlay) > 0)
    pump(qapp)
    assert len(controller.snapshot.overlay) > 0  # fallback grid, no network
    with_overlay = view.png_bytes(CMD)
    assert with_overlay
    # re-render without the overlay for comparison
    controller._overlay = ()
    view._render(controller.snapshot)
    pump(qapp)
    assert view.png_bytes(CMD) != with_overlay


# --- worker-thread regressions + listener teardown --------------------------------


def test_listener_notification_from_worker_thread_renders_on_main(qapp, selected_view, controller):
    """Worker-thread regression: a listener notification delivered ON A
    WORKER THREAD (as happens with a controller whose ``invoke_on_main`` is
    the default direct call) must be marshalled by the view onto the Qt main
    thread through the injected ``invoke_on_main`` (a zero-timer WITH the
    QApplication as context object)."""
    view = selected_view
    main_ident = threading.main_thread().ident
    pump(qapp)
    render_idents: list[int] = []
    original = view._render

    def spy(snapshot):
        render_idents.append(threading.get_ident())
        return original(snapshot)

    view._render = spy  # ty: ignore[invalid-assignment]
    try:
        snapshot = controller.snapshot
        worker = threading.Thread(
            target=lambda: view._on_snapshot(snapshot), name="hr-worker"
        )
        worker.start()
        worker.join(timeout=10)
        assert not worker.is_alive()
        assert wait_until(qapp, lambda: len(render_idents) >= 1)
        assert set(render_idents) == {main_ident}, (
            f"the render did not land on the main thread (got {render_idents!r})"
        )
    finally:
        view.deleteLater()


def test_marshalled_callback_on_destroyed_widget_is_swallowed(qapp, controller):
    """Destroyed-widget guard (ticket-05/06/07/08 lesson, applied from the
    start): a callback marshalled through ``invoke_on_main`` that outlives
    the widget raises ``RuntimeError`` when it touches the deleted C++
    object — the ``try/except RuntimeError`` wrapper in
    :meth:`HrDiagramView._marshal` swallows it instead of crashing the main
    loop; the listener is removed on destroy."""
    from seestar_controller.qt.hr_diagram_view import HrDiagramView

    view = HrDiagramView(controller, invoke_on_main=invoke_on_main)
    pump(qapp)
    assert view._on_snapshot in controller.listeners
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump(qapp)
    assert view._on_snapshot not in controller.listeners  # teardown ran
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


def test_hr_view_stops_listening_on_destroy(qapp, controller):
    """Listener teardown: destroying the widget removes its listener from the
    shared controller (the GTK original removed its listener on destroy)."""
    from seestar_controller.qt.hr_diagram_view import HrDiagramView

    view = HrDiagramView(controller, invoke_on_main=invoke_on_main)
    pump(qapp)
    assert view._on_snapshot in controller.listeners
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump(qapp)
    assert view._on_snapshot not in controller.listeners


def test_canvas_mouse_coords_scaled_by_device_pixel_ratio(qapp, view, monkeypatch):
    """HiDPI regression (the ticket-06 review nit, applied here):
    matplotlib's Qt backend reports mouse events in PHYSICAL pixels while
    the pure geometry uses logical pixels, so
    :meth:`HrDiagramCanvas._logical` scales by ``1/devicePixelRatioF()``."""
    canvas = view.plot(CMD)
    # offscreen the device pixel ratio is 1.0 — identity scaling
    x, y = canvas._logical(100.0, 200.0)
    assert x == 100.0
    assert y == float(canvas.height()) - 200.0
    # a HiDPI display (dpr 2.0): physical -> logical halves the coords
    monkeypatch.setattr(canvas, "devicePixelRatioF", lambda: 2.0)
    x, y = canvas._logical(100.0, 200.0)
    assert x == 50.0
    assert y == float(canvas.height()) - 100.0
