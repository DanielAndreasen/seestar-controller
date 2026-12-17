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


def test_stack_dropdown_lists_frames_and_auto_selects_crossmatched(
    qapp, controller, project
):
    """hr-workflow ticket 01: the dropdown lists ALL the project's frames
    with their match status, and with nothing selected the view auto-selects
    the first cross-matched frame (worker thread -> rendered pages)."""
    from seestar_controller.qt.hr_diagram_view import HrDiagramView

    _, frame = project
    controller.refresh_stacks()  # list only, no selection yet
    pump(qapp)
    view = HrDiagramView(controller, invoke_on_main=invoke_on_main)
    try:
        pump(qapp)
        assert view.stack_dropdown.count() == 1
        assert "matched" in view.stack_dropdown.itemText(0)
        assert "not cross-matched" not in view.stack_dropdown.itemText(0)
        assert view.stack_dropdown.itemData(0) == frame.id
        # auto-select: the cross-matched frame is selected + rendered
        assert wait_until(
            qapp, lambda: controller.frame_id == frame.id and bool(view.png_bytes(CMD))
        )
        assert view.stack.currentIndex() == 1
        assert view.stack_dropdown.currentIndex() == 0
        assert _png_size(view.png_bytes(CMD)) == (DEFAULT_WIDTH_PX, DEFAULT_HEIGHT_PX)
        # a cross-matched frame does NOT show the prepare panel
        assert view.prepare_panel.isHidden()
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


# --- hr-workflow ticket 01: guided stack -> cross-match -> plot -------------------


class _FakeCrossmatch:
    """A duck-typed standalone cross-match controller capturing the calls."""

    def __init__(self):
        self.project = None
        self.calls = []
        self.radius_arcsec = 1.5
        self.g_limit = 20.0

    def set_project(self, project):
        self.project = project

    def select_stack(self, frame_id):
        self.calls.append(("select", frame_id))

    def run_crossmatch(self, *, radius_arcsec=None, g_limit=None):
        self.calls.append(("run", radius_arcsec, g_limit))

        class _Snap:
            error = None
            status = "ok"

        return _Snap()


def test_prepare_panel_runs_crossmatch_inline_on_unmatched_frame(qapp, controller, project):
    from seestar_controller import store
    from seestar_controller.qt.hr_diagram_view import HrDiagramView

    p, frame = project
    session_id = store.list_frames(p)[0].session_id
    raw = store.store_frame(
        p, session_id, store.KIND_STACK, _fits_bytes("2026-11-20T22:05:00.000")
    )
    controller.refresh_stacks()  # re-list: now both frames appear
    pump(qapp)
    fake = _FakeCrossmatch()
    view = HrDiagramView(
        controller,
        invoke_on_main=invoke_on_main,
        crossmatch_controller=fake,  # ty: ignore[invalid-argument-type]  # duck-typed fake
    )
    try:
        pump(qapp)
        # auto-selects the cross-matched frame first; both frames listed
        assert wait_until(qapp, lambda: controller.frame_id == frame.id)
        assert view.stack_dropdown.count() == 2
        texts = [view.stack_dropdown.itemText(i) for i in range(2)]
        assert any("matched" in t and "not cross-matched" not in t for t in texts)
        assert any("not cross-matched" in t for t in texts)
        # the standalone cross-match controller was synced to the project
        assert fake.project is p
        # select the un-cross-matched frame -> the prepare panel appears
        idx = next(i for i, t in enumerate(texts) if "not cross-matched" in t)
        assert view.stack_dropdown.itemData(idx) == raw.id
        view.stack_dropdown.setCurrentIndex(idx)
        assert wait_until(qapp, lambda: controller.frame_id == raw.id)
        assert wait_until(qapp, lambda: not view.busy)  # worker done, busy cleared
        pump(qapp)
        assert not view.prepare_panel.isHidden()
        assert view.stack.currentIndex() == 1
        # run the cross-match inline with the spin values
        view.radius_spin.setValue(2.5)
        view.g_limit_spin.setValue(19.0)
        selects = []
        orig_select = controller.select_stack

        def spy(frame_id):
            selects.append(frame_id)
            return orig_select(frame_id)

        controller.select_stack = spy  # instance attribute shadows the method
        view.crossmatch_button.click()
        assert wait_until(
            qapp, lambda: ("run", 2.5, 19.0) in fake.calls and ("select", raw.id) in fake.calls
        )
        # on success the H-R controller was refreshed + the frame re-selected
        # (the spy was installed after the manual dropdown selection, so one
        # recorded select IS the post-crossmatch re-select; the fake persisted
        # nothing, so the panel stays and the status falls back to the
        # refreshed "no cross-match table" line)
        assert wait_until(qapp, lambda: raw.id in selects)
        pump(qapp)
        assert controller.frame_id == raw.id
        assert not view.prepare_panel.isHidden()
        assert "no cross-match table" in view.status_label.text()
    finally:
        view.deleteLater()


def test_prepare_panel_hidden_for_crossmatched_frame(qapp, selected_view):
    view = selected_view
    pump(qapp)
    assert view.stack.currentIndex() == 1
    assert view.prepare_panel.isHidden()


def test_empty_states_guide_to_stacking(qapp, tmp_path):
    """ui-layout ticket 06: actionable empty states — no project and a
    project without frames both explain the next step and offer the
    "Go to Stacking" button, wired to ``show_view("stacking")`` (retargeted
    from Projects to Image ▸ Stacking; hr-workflow ticket 01 introduced
    the button)."""
    from seestar_controller import store
    from seestar_controller.qt.hr_diagram_view import HrDiagramView

    ctl = HrDiagramController(
        invoke_on_main=invoke_on_main,
        isochrone_fetcher=_raising_fetcher,
        cache_dir=tmp_path / "iso-cache",
    )
    shown = []
    view = HrDiagramView(
        ctl, invoke_on_main=invoke_on_main, show_view=lambda vid: shown.append(vid)
    )
    try:
        pump(qapp)
        assert view.stack.currentIndex() == 0
        assert "No project open" in view.placeholder_label.text()
        assert "Stacking" in view.placeholder_label.text()
        assert view.goto_stacking_button.text() == "Go to Stacking"
        assert not view.goto_stacking_button.isHidden()
        view.goto_stacking_button.click()
        assert shown == ["stacking"]
        # a project without any frames
        p = store.create_project("Empty", root=tmp_path / "projects")
        try:
            ctl.set_project(p)
            pump(qapp)
            assert view.stack.currentIndex() == 0
            assert "No frames" in view.placeholder_label.text()
            assert "Stack subs" in view.placeholder_label.text()
            assert "Image ▸ Stacking" in view.placeholder_label.text()
            assert not view.goto_stacking_button.isHidden()
            view.goto_stacking_button.click()
            assert shown == ["stacking", "stacking"]
        finally:
            p.close()
    finally:
        view.deleteLater()


# --- hr-workflow ticket 02: isochrone panel ----------------------------------------------------


def test_isochrone_spins_persist_and_overlay_rerenders(qapp, selected_view, controller, project):
    from seestar_controller.store.isochrone import isochrone_params as store_params

    view = selected_view
    pump(qapp)
    assert controller.snapshot.params is None
    png_before = view.png_bytes(CMD)
    view.age_spin.setValue(9.5)
    view.feh_spin.setValue(-0.5)
    view.dist_mod_spin.setValue(12.0)
    # the spins drive set_isochrone_params on a worker; dropped ticks while
    # busy are re-applied — wait for the final values to land
    assert wait_until(
        qapp,
        lambda: controller.snapshot.params is not None
        and (controller.snapshot.params.age, controller.snapshot.params.feh,
             controller.snapshot.params.dist_mod) == (9.5, -0.5, 12.0),
    )
    assert wait_until(qapp, lambda: controller.snapshot.overlay != ())
    # the pages re-rendered WITH the overlay
    assert wait_until(qapp, lambda: view.png_bytes(CMD) not in (b"", png_before))
    # persisted in the project store
    stored = store_params(project[0])
    assert stored is not None
    assert (stored.age, stored.feh, stored.dist_mod) == (9.5, -0.5, 12.0)


def test_isochrone_checkbox_toggles_overlay_locally(qapp, selected_view, controller):
    view = selected_view
    pump(qapp)
    controller.set_isochrone_params(9.0, 0.0, 0.0)  # main thread; fallback grid
    pump(qapp)
    assert controller.snapshot.overlay != ()
    with_overlay = view.png_bytes(CMD)
    view.isochrone_checkbox.setChecked(False)
    pump(qapp)
    assert view.png_bytes(CMD) not in (b"", with_overlay)
    # the toggle is local — the persisted params are untouched
    assert controller.snapshot.params is not None
    view.isochrone_checkbox.setChecked(True)
    pump(qapp)
    assert view.png_bytes(CMD) == with_overlay


def test_isochrone_spins_init_from_persisted_params(qapp, controller, project):
    from seestar_controller.qt.hr_diagram_view import HrDiagramView
    from seestar_controller.store.isochrone import set_isochrone_params as store_set

    store_set(project[0], age=8.7, feh=-1.2, dist_mod=11.0)
    controller.refresh_stacks()
    pump(qapp)
    view = HrDiagramView(controller, invoke_on_main=invoke_on_main)
    try:
        # the cross-matched frame is auto-selected -> select_stack loads the
        # persisted params -> the spins follow
        assert wait_until(qapp, lambda: controller.frame_id == project[1].id)
        assert wait_until(
            qapp,
            lambda: view.age_spin.value() == 8.7
            and view.feh_spin.value() == -1.2
            and view.dist_mod_spin.value() == 11.0,
        )
    finally:
        view.deleteLater()


# --- hr-workflow ticket 03: Fit isochrone button ---------------------------------------------------


def test_fit_button_fits_persists_and_updates_spins(qapp, selected_view, controller, project):
    from seestar_controller.store.isochrone import isochrone_params as store_params

    view = selected_view
    pump(qapp)
    _, frame = project
    assert controller.snapshot.fit_status is None
    assert wait_until(qapp, lambda: not view.busy)
    png_before = view.png_bytes(CMD)
    view.fit_button.click()
    assert wait_until(qapp, lambda: controller.snapshot.fit_status is not None)
    assert wait_until(qapp, lambda: controller.snapshot.params is not None)
    pump(qapp)
    params = controller.snapshot.params
    # the spins followed the fitted params (persisted via the store)
    assert view.age_spin.value() == params.age
    assert view.feh_spin.value() == params.feh
    assert view.dist_mod_spin.value() == pytest.approx(params.dist_mod, abs=0.005)  # spin has 2 decimals
    stored = store_params(project[0])
    assert stored is not None
    assert stored.age == params.age
    # the overlay re-rendered the page and the status carries the fit line
    assert wait_until(qapp, lambda: view.png_bytes(CMD) not in (b"", png_before))
    assert "fit:" in view.status_label.text()
    assert controller.frame_id == frame.id


# --- hr-workflow ticket 04: the fitted isochrone's giant branch is visible by default ----------


def test_overlay_window_covers_the_giant_branch(qapp, selected_view, controller):
    view = selected_view
    pump(qapp)
    # set isochrone params (fallback grid: bright giant-branch end included)
    controller.set_isochrone_params(9.5, -0.5, 8.0)  # dm 8: giant branch at g~10, brighter than the data (g>=12)
    pump(qapp)
    assert wait_until(qapp, lambda: controller.snapshot.overlay != ())
    overlay = controller.snapshot.overlay
    brightest = min(p.abs_g for p in overlay)  # HR abs_g; CMD uses g = abs_g + dm
    win_cmd = view.plot_window(CMD)
    assert win_cmd.y_min < min(p.g for p in overlay)
    win_hr = view.plot_window(HR)
    assert win_hr.y_min < brightest
    # reset zoom keeps the overlay in range
    view.reset_zoom(CMD)
    assert view.plot_window(CMD).y_min < min(p.g for p in overlay)
    # hiding the overlay (checkbox) shrinks the window back to the data
    view.isochrone_checkbox.setChecked(False)
    pump(qapp)
    win_hidden = view.plot_window(CMD)
    assert win_hidden.y_min > min(p.g for p in overlay)
