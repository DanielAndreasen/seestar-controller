"""Widget-layer tests for the PySide6 Astrometry page (pyside6-migration
ticket 05, porting the standalone astrometry widgets of
:mod:`seestar_controller.astrometry.view`) — these SKIP when PySide6 is not
installed (headless CI without the ``gui`` extra) via
``pytest.importorskip("PySide6")``, mirroring the gi guard pattern. When
PySide6 IS installed they run headless on the offscreen QPA platform
(``QT_QPA_PLATFORM=offscreen`` from tests/conftest.py); every widget test
requests the session-scoped ``qapp`` fixture (xdist workers crash if a
QWidget is built without a QApplication). No network: the store fixtures
are synthetic tmp projects and the plate-solver boundary
``astrometry.session.solve_frame`` is monkeypatched (or a duck-typed fake
controller is used).

What is asserted when they run: the wiring —
``build_view("astrometry", solve_controller=..., viewer_controller=...,
crossmatch_controller=..., show_toast=..., invoke_on_main=...)`` hands the
shared pure solve AND cross-match controllers to the Image ▸ "Solve &
cross-match" page (ui-layout ticket 05: the combined page — frame list +
solve panel + annotated WCS canvas + the Gaia cross-match overlay moved here
from the Enhance page; standalone construction creates its own controllers
following its own viewer controller), the page is a Qt-shell navigation
entry (:data:`seestar_controller.qt.views.QT_VIEWS` — the grouped
:data:`~seestar_controller.qt.views.NAVIGATION` registry flattened, with
the Qt-only astrometry entry re-homed under Image as "Solve & cross-match"),
and an unknown id still raises
:class:`~seestar_controller.ui.state.UnknownViewError`. Behavior against a
tmp project with two synthetic stacks: the annotated-image canvas follows
the stack open in the shared viewer controller and renders it through the
pure annotated export (PNG on the canvas, placeholder when no stack), the
page's solve controls run the solve on a daemon worker thread with the
completion (toast + WCS-overlay re-render) marshalled onto the Qt main
thread through ``QTimer.singleShot(0, QApplication.instance(), cb)``, and
after a solve the canvas shows the WCS overlay of the re-written frame with
the WCS readout in the info line. The frame-list test asserts the page lists
the project's frames, that "Show all frames" reveals the sub-frames, and that
selecting a SUB row drives BOTH the solve and the cross-match controllers (a
sub is a valid solve + cross-match target — solved from this one page). The
worker-thread regression tests assert the render/solve ops run on the worker
thread and land on the main thread.
"""

import io
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop
from PySide6.QtWidgets import QApplication
from test_astrometry_view import CARDS, REQ_DEC_DEG, REQ_RA_DEG
from test_qt_enhance_widgets import (
    DATE1,
    DATE2,
    T0,
    fits_bytes,
    frozen,
    pump,
    synthetic_image,
)

from seestar_controller.astrometry import SolveController, SolveResult
from seestar_controller.astrometry import session as astrometry_session
from seestar_controller.enhance import ViewerController
from seestar_controller.gaia import CrossmatchController
from seestar_controller.store import (
    KIND_STACK,
    KIND_SUB,
    create_project,
    load_frame_wcs,
    start_session,
    store_frame,
)
from seestar_controller.ui.state import UnknownViewError

PNG_MAGIC = b"\x89PNG"


@pytest.fixture(scope="session")
def qapp():
    """One QApplication for the whole session (offscreen via conftest)."""
    return QApplication.instance() or QApplication([])


def wait_until(qapp, predicate, timeout: float = 10.0) -> bool:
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


@pytest.fixture()
def project(tmp_path):
    """A tmp project with one session and two stored stacks."""
    p = create_project("M 42 astrometry", root=tmp_path / "projects")
    session = start_session(p, clock=frozen(T0))
    store_frame(
        p, session, KIND_STACK,
        fits_bytes(synthetic_image(64, seed=1), date_obs=DATE1, obj="M 42"),
        meta={"target": "M 42"},
    )
    store_frame(
        p, session, KIND_STACK,
        fits_bytes(synthetic_image(64, seed=2), date_obs=DATE2, obj="M 31"),
        meta={"target": "M 31"},
    )
    yield p
    p.close()


@pytest.fixture()
def viewer_controller(project):
    return ViewerController(project)


@pytest.fixture()
def solve_controller(viewer_controller):
    """The shared pure solve controller over the shared viewer controller,
    marshalling through the Qt zero-timer like the app binds it."""
    from seestar_controller.qt.viewer import invoke_on_main

    return SolveController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )


# --- wiring: build_view('astrometry') + the navigation entries -------------------


def test_build_view_astrometry_wires_controllers(qapp):
    from seestar_controller.qt.astrometry_view import AstrometryPage
    from seestar_controller.qt.gaia_overlay_view import CrossmatchOverlayView
    from seestar_controller.qt.views import build_view

    vc = ViewerController()
    sc = SolveController(viewer_controller=vc)
    cm = CrossmatchController(viewer_controller=vc)
    toasts: list[str] = []
    page = build_view(
        "astrometry",
        viewer_controller=vc,
        solve_controller=sc,
        crossmatch_controller=cm,
        show_toast=toasts.append,
    )
    try:
        assert isinstance(page, AstrometryPage)
        assert page.view_id == "astrometry"
        assert page.solve_controller is sc
        assert page.viewer_controller is vc
        assert page.crossmatch_controller is cm
        assert page.solve_panel.controller is sc
        assert page.annotated_view.controller is sc
        # ui-layout ticket 05: the combined page carries the solve controls
        # + the annotated WCS canvas + the Gaia cross-match overlay (moved
        # here from the Enhance page) + the frame list
        assert page.solve_panel.solve_button.text() == "Solve"
        assert page.annotated_view.canvas is not None
        assert isinstance(page.crossmatch_overlay, CrossmatchOverlayView)
        assert page.crossmatch_overlay.controller is cm
        assert page.crossmatch_overlay.run_button.text() == "Cross-match"
        assert page.entries.controller is vc
        assert page.frame_list is page.entries
    finally:
        page.deleteLater()
    # standalone: fresh solve + cross-match controllers following a fresh
    # viewer controller
    standalone = build_view("astrometry")
    try:
        assert isinstance(standalone, AstrometryPage)
        assert (
            standalone.solve_controller.viewer_controller
            is standalone.viewer_controller
        )
        assert (
            standalone.crossmatch_controller.viewer_controller
            is standalone.viewer_controller
        )
    finally:
        standalone.deleteLater()
    # an unknown id still raises UnknownViewError
    with pytest.raises(UnknownViewError):
        build_view("no-such-view")


def test_astrometry_is_a_qt_navigation_entry(qapp):
    from seestar_controller.qt.views import (
        EXTRA_VIEWS,
        QT_VIEW_IDS,
        QT_VIEWS,
        qt_view_by_id,
    )
    from seestar_controller.ui.state import VIEW_IDS

    # ui-layout ticket 01: the pure view list keeps its stable original ids
    # (plus the new status/stacking/movers ids); the astrometry page stays a
    # Qt-only entry, re-homed under the Image group as "Solve & cross-match"
    assert VIEW_IDS[:6] == (
        "observe", "enhance", "photometry", "lightcurve", "hr-diagram", "projects"
    )
    assert VIEW_IDS[6:] == ("status", "stacking", "movers")
    assert [(v.id, v.title) for v in EXTRA_VIEWS] == [("astrometry", "Solve & cross-match")]
    assert [v.id for v in QT_VIEWS] == [
        "status", "projects", "observe", "stacking", "astrometry", "enhance",
        "photometry", "lightcurve", "movers", "hr-diagram",
    ]
    assert "astrometry" in QT_VIEW_IDS
    assert qt_view_by_id("astrometry").title == "Solve & cross-match"
    with pytest.raises(UnknownViewError):
        qt_view_by_id("no-such-view")


def test_astrometry_page_placeholder_without_stack(qapp):
    from seestar_controller.qt.astrometry_view import AstrometryPage

    page = AstrometryPage()
    try:
        av = page.annotated_view
        # no project/stack: the placeholder page shows, the canvas is empty,
        # the solve controls are disabled
        assert av.preview_stack.currentWidget() is av.placeholder
        assert not av.canvas.has_image()
        assert av.png_bytes == b""
        assert "no project" in av.placeholder.text()
        assert not page.solve_panel.solve_button.isEnabled()
        assert not page.solve_panel.export_button.isEnabled()
        # ui-layout ticket 05: the page also carries the frame list + the
        # cross-match overlay
        assert page.entries.row_count() == 0
        assert page.crossmatch_overlay.overlay_stack.currentWidget() is (
            page.crossmatch_overlay.placeholder
        )
    finally:
        page.deleteLater()


@pytest.fixture()
def project_with_sub(tmp_path):
    """A tmp project with one session, one sub-frame and one stack."""
    p = create_project("M 42 subs", root=tmp_path / "projects")
    session = start_session(p, clock=frozen(T0))
    store_frame(
        p, session, KIND_SUB,
        fits_bytes(synthetic_image(32, seed=3), date_obs=DATE1, obj="M 42"),
        meta={"target": "M 42"},
    )
    store_frame(
        p, session, KIND_STACK,
        fits_bytes(synthetic_image(64, seed=1), date_obs=DATE2, obj="M 42"),
        meta={"target": "M 42"},
    )
    yield p
    p.close()


def test_page_frame_list_solves_and_crossmatches_stacks_and_subs(
    qapp, project_with_sub, monkeypatch
):
    """ui-layout ticket 05: the Solve & cross-match page lists the project's
    frames; "Show all frames" reveals the sub-frames, and selecting a SUB row
    drives BOTH the solve and the cross-match controllers (both follow the
    shared viewer controller's open frame) — then the page's Solve button
    plate-solves the selected sub (solver boundary monkeypatched, no
    network), persisting its WCS."""
    from seestar_controller.qt.astrometry_view import AstrometryPage
    from seestar_controller.qt.viewer import invoke_on_main

    def fake_solve(**kwargs) -> SolveResult:
        return SolveResult(
            wcs=None,
            cards=dict(CARDS),
            solver="gaia",
            solved_at="2026-11-20T22:05:00",
            center_ra_deg=REQ_RA_DEG,
            center_dec_deg=REQ_DEC_DEG,
            n_stars=5,
            rms_arcsec=0.4,
            matches=(),
            rows=(),
        )

    monkeypatch.setattr(astrometry_session, "solve_frame", fake_solve)

    vc = ViewerController(project_with_sub)
    sc = SolveController(viewer_controller=vc, invoke_on_main=invoke_on_main)
    cm = CrossmatchController(viewer_controller=vc, invoke_on_main=invoke_on_main)
    page = AstrometryPage(
        solve_controller=sc,
        viewer_controller=vc,
        crossmatch_controller=cm,
        invoke_on_main=invoke_on_main,
    )
    try:
        pump(qapp)
        # the default list filter shows the stack only (the sub is hidden)
        assert page.entries.row_count() == 1
        assert page.entries.row_subtitle(0).startswith("<b>stack</b>")
        # "Show all frames" reveals the sub
        page.entries.show_all_button.setChecked(True)
        assert wait_until(qapp, lambda: page.entries.row_count() == 2)
        sub = next(info for info in vc.all_stacks if info.kind == "sub")
        sub_frame_id = sub.frame_id
        assert sub_frame_id is not None
        sub_row = next(
            index
            for index in range(page.entries.row_count())
            if page.entries.row_subtitle(index).startswith("<b>sub</b>")
        )
        # selecting the sub row opens it in the shared viewer — BOTH the solve
        # and the cross-match controllers follow it
        page.entries.list_widget.setCurrentRow(sub_row)
        assert wait_until(
            qapp,
            lambda: sc.snapshot.stack_frame_id == sub_frame_id
            and cm.snapshot.stack_frame_id == sub_frame_id,
        )
        assert page.solve_panel.solve_button.isEnabled()
        assert page.crossmatch_overlay.stack_label.text() != "no stack open"
        # the annotated canvas renders the selected sub
        assert wait_until(qapp, lambda: page.annotated_view.canvas.has_image())
        # the page's Solve button plate-solves the SUB from this one page
        page.solve_panel.solve_button.click()
        assert wait_until(
            qapp,
            lambda: not page.solve_panel.busy and sc.snapshot.solved is not None,
        )
        assert load_frame_wcs(project_with_sub, sub_frame_id) is not None
        info = page.annotated_view.info_label.text()
        assert info.startswith("WCS")
        assert f"{REQ_RA_DEG:.4f}" in info
    finally:
        page.deleteLater()


# --- behavior: the annotated canvas follows the open stack -------------------------


def test_annotated_view_follows_open_stack_and_renders(qapp, project, viewer_controller, solve_controller):
    from seestar_controller.qt.astrometry_view import AstrometryPage
    from seestar_controller.qt.viewer import invoke_on_main

    page = AstrometryPage(
        solve_controller=solve_controller,
        viewer_controller=viewer_controller,
        invoke_on_main=invoke_on_main,
    )
    try:
        av = page.annotated_view
        assert not av.canvas.has_image()
        viewer_controller.open_stack(viewer_controller.stacks[0].frame_id)
        assert wait_until(qapp, lambda: av.canvas.has_image())
        assert av.png_bytes.startswith(PNG_MAGIC)
        assert av.preview_stack.currentWidget() is av.canvas
        # the info line carries the open stack's label (no WCS yet)
        assert "M 31" in av.info_label.text()
        # the page's solve controls enable for the open stack
        assert page.solve_panel.solve_button.isEnabled()
        assert page.solve_panel.export_button.isEnabled()
        assert "M 31" in page.solve_panel.stack_label.text()
        # the annotated PNG is a decodable image
        with Image.open(io.BytesIO(av.png_bytes)) as img:
            assert img.size[0] > 0 and img.size[1] > 0
        # the Refresh button re-renders (worker thread, lands back on main)
        av.refresh_button.click()
        assert wait_until(qapp, lambda: not av.busy)
        assert av.canvas.has_image()
        assert av.png_bytes.startswith(PNG_MAGIC)
    finally:
        page.deleteLater()


def test_page_solve_runs_on_worker_and_updates_the_wcs_overlay(
    qapp, project, viewer_controller, solve_controller, monkeypatch
):
    """The page's Solve button plate-solves the open stack on a worker thread
    (solver boundary monkeypatched — no network); the completion (toast +
    busy clear) lands on the Qt main thread, and the annotated canvas
    re-renders with the WCS overlay of the re-written frame (the persisted
    solve wrote the WCS into the stored FITS header)."""
    from seestar_controller.qt.astrometry_view import AstrometryPage
    from seestar_controller.qt.viewer import invoke_on_main

    solve_threads: list[int] = []

    def fake_solve(**kwargs) -> SolveResult:
        solve_threads.append(threading.get_ident())
        return SolveResult(
            wcs=None,
            cards=dict(CARDS),
            solver="gaia",
            solved_at="2026-11-20T22:05:00",
            center_ra_deg=REQ_RA_DEG,
            center_dec_deg=REQ_DEC_DEG,
            n_stars=5,
            rms_arcsec=0.4,
            matches=(),
            rows=(),
        )

    monkeypatch.setattr(astrometry_session, "solve_frame", fake_solve)

    toasts: list[str] = []
    toast_idents: list[int] = []
    main_ident = threading.main_thread().ident

    def show_toast(title: str) -> None:
        toasts.append(title)
        toast_idents.append(threading.get_ident())

    page = AstrometryPage(
        solve_controller=solve_controller,
        viewer_controller=viewer_controller,
        show_toast=show_toast,
        invoke_on_main=invoke_on_main,
    )
    try:
        av = page.annotated_view
        frame_id = viewer_controller.stacks[0].frame_id
        viewer_controller.open_stack(frame_id)
        assert wait_until(qapp, lambda: av.canvas.has_image())
        assert page.solve_panel.solve_button.isEnabled()
        first_png = av.png_bytes

        page.solve_panel.solve_button.click()
        assert page.solve_panel.busy
        assert wait_until(
            qapp,
            lambda: not page.solve_panel.busy
            and solve_controller.snapshot.solved is not None,
        )
        # the solve ran on the worker thread, the toast landed on the main one
        assert solve_threads and solve_threads[0] != main_ident
        assert any("Solved" in t for t in toasts)
        assert toast_idents == [main_ident]
        # the WCS was persisted (and written into the stored FITS header)
        assert load_frame_wcs(project, frame_id) is not None
        # the annotated canvas re-rendered after the solve (new WCS overlay)
        assert wait_until(
            qapp,
            lambda: av.canvas.has_image() and av.png_bytes not in (b"", first_png),
        )
        # the info line now carries the WCS readout
        info = av.info_label.text()
        assert info.startswith("WCS")
        assert f"{REQ_RA_DEG:.4f}" in info
        assert f"{REQ_DEC_DEG:+.4f}" in info
        assert "gaia" in info and "5 stars" in info
        with Image.open(io.BytesIO(av.png_bytes)) as img:
            assert img.size[0] > 0
    finally:
        page.deleteLater()


# --- worker-thread regressions ------------------------------------------------------


class FakeSolveController:
    """Duck-typed SolveController for the worker-thread test — records the
    calls, serves a fixed snapshot, and writes a real PNG on export."""

    def __init__(self) -> None:
        self._listeners: list = []
        self.project = object()  # truthy: a project is set
        self.snapshot = SimpleNamespace(
            project_name="fake",
            stack_frame_id=7,
            stack_label="fake stack",
            solving=False,
            solved=None,
            last_solver=None,
            last_center=None,
            last_rms_arcsec=None,
            last_n_stars=None,
            status=None,
            error=None,
        )
        self.export_calls = 0
        self.export_thread_ident: int | None = None

    def add_listener(self, listener):
        if listener not in self._listeners:
            self._listeners.append(listener)
        return listener

    def remove_listener(self, listener):
        if listener in self._listeners:
            self._listeners.remove(listener)

    def export_annotated_png(self, path, **kwargs):
        self.export_calls += 1
        self.export_thread_ident = threading.get_ident()
        time.sleep(0.05)  # simulate the annotated render
        Image.new("RGB", (16, 16), (10, 20, 30)).save(path, format="PNG")
        return SimpleNamespace(error=None)


def test_annotated_view_render_runs_on_worker_and_lands_on_main(qapp):
    """Worker-thread regression: the annotated render runs the controller's
    export on a daemon worker thread and the pixmap update is marshalled
    onto the Qt main thread through
    ``QTimer.singleShot(0, QApplication.instance(), cb)``."""
    from seestar_controller.qt.astrometry_view import AnnotatedImageView
    from seestar_controller.qt.viewer import invoke_on_main

    fake = FakeSolveController()
    main_ident = threading.main_thread().ident
    view = AnnotatedImageView(fake, invoke_on_main=invoke_on_main)  # ty: ignore[invalid-argument-type]
    try:
        assert wait_until(qapp, lambda: view.canvas.has_image())
        assert fake.export_calls >= 1
        # the export ran on the worker thread
        assert fake.export_thread_ident is not None
        assert fake.export_thread_ident != main_ident
        assert view.png_bytes.startswith(PNG_MAGIC)
        # the completion landed on the main thread: spy on _on_render_done
        idents: list[int] = []
        original = view._on_render_done

        def spy(png, error):
            idents.append(threading.get_ident())
            return original(png, error)

        view._on_render_done = spy
        view.refresh_annotated()
        assert wait_until(qapp, lambda: len(idents) >= 1 and not view.busy)
        assert idents == [main_ident]
        assert view.canvas.has_image()
    finally:
        view.deleteLater()


def test_invoke_on_main_from_worker_thread_lands_on_main_thread(qapp):
    """Review blocker regression (ticket-05 module): the module-level
    ``invoke_on_main`` re-exported by ``qt.astrometry_view`` must pass a
    context object to ``QTimer.singleShot`` — a context-less zero-timer
    created in a worker thread (which has no event loop) never fires."""
    from seestar_controller.qt.astrometry_view import (
        invoke_on_main as astrometry_invoke,
    )

    main_ident = threading.main_thread().ident
    landed: list[int] = []

    def callback() -> None:
        landed.append(threading.get_ident())

    worker = threading.Thread(
        target=lambda: astrometry_invoke(callback)
    )
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive(), "worker thread stuck"
    deadline = time.monotonic() + 5.0
    while not landed and time.monotonic() < deadline:
        qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
        time.sleep(0.01)
    assert landed == [main_ident], (
        "qt.astrometry_view.invoke_on_main did not deliver the callback on "
        f"the main thread (got {landed!r})"
    )


# --- review-fix regressions ---------------------------------------------------------


class RaceFakeSolveController:
    """Duck-typed controller whose FIRST export blocks until the test swaps
    the snapshot mid-render — reproduces the missed-re-render race: a
    snapshot change arriving while a render is in flight must still trigger
    a second render (the render key is committed only when a render starts)."""

    def __init__(self) -> None:
        self._listeners: list = []
        self.project = object()
        self.snapshot = SimpleNamespace(
            project_name="fake",
            stack_frame_id=7,
            stack_label="fake stack",
            solving=False,
            solved=None,
            last_solver=None,
            last_center=None,
            last_rms_arcsec=None,
            last_n_stars=None,
            status=None,
            error=None,
        )
        self.export_calls = 0
        self.written: list[bytes] = []
        self.change_gate = threading.Event()

    def add_listener(self, listener):
        if listener not in self._listeners:
            self._listeners.append(listener)
        return listener

    def remove_listener(self, listener):
        if listener in self._listeners:
            self._listeners.remove(listener)

    def notify(self) -> None:
        for listener in list(self._listeners):
            listener(self.snapshot)

    def export_annotated_png(self, path, **kwargs):
        self.export_calls += 1
        call = self.export_calls
        if call == 1:
            self.change_gate.wait(timeout=10)  # hold the first render open
        image = Image.new("RGB", (16, 16), (call * 40 % 255, 20, 30))
        image.save(path, format="PNG")
        self.written.append(Path(path).read_bytes())
        return SimpleNamespace(error=None)


def test_snapshot_change_mid_render_is_not_lost(qapp):
    """Review-fix regression (missed re-render race): a snapshot change
    delivered while a render is in flight must not be swallowed — the
    completion sees the stale render key and renders again, so the canvas
    shows the second (solved) annotated image, not the first one."""
    from seestar_controller.qt.astrometry_view import AnnotatedImageView
    from seestar_controller.qt.viewer import invoke_on_main

    fake = RaceFakeSolveController()
    view = AnnotatedImageView(fake, invoke_on_main=invoke_on_main)  # ty: ignore[invalid-argument-type]
    try:
        assert wait_until(qapp, lambda: fake.export_calls == 1)
        # the snapshot changes mid-render, notified from a worker thread
        # like a real controller notification
        fake.snapshot = SimpleNamespace(
            project_name="fake",
            stack_frame_id=7,
            stack_label="fake stack",
            solving=False,
            solved=SimpleNamespace(
                solved_at="2026-11-20T22:05:00",
                solver="gaia",
                n_stars=5,
                rms_arcsec=0.4,
                center_ra_deg=83.0,
                center_dec_deg=22.0,
                cards={},
            ),
            last_solver="gaia",
            last_center=(83.0, 22.0),
            last_rms_arcsec=0.4,
            last_n_stars=5,
            status="solved",
            error=None,
        )
        worker = threading.Thread(target=fake.notify)
        worker.start()
        worker.join(timeout=5)
        assert not worker.is_alive()
        pump(qapp, rounds=20)  # deliver the marshalled listener notification
        # release the first render: the completion must trigger a second one
        fake.change_gate.set()
        assert wait_until(qapp, lambda: fake.export_calls >= 2 and not view.busy)
        assert view.canvas.has_image()
        assert len(fake.written) >= 2
        # the canvas shows the LATEST render, not the stale first one
        assert view.png_bytes == fake.written[-1]
        assert view.png_bytes != fake.written[0]
    finally:
        fake.change_gate.set()
        view.deleteLater()


def test_annotated_view_stops_listening_on_destroy(qapp):
    """Review-fix regression (listener teardown): the view removes its
    controller listener when the widget is destroyed (the GTK original
    removed its listener on destroy)."""
    from seestar_controller.qt.astrometry_view import AnnotatedImageView
    from seestar_controller.qt.viewer import invoke_on_main

    fake = FakeSolveController()
    view = AnnotatedImageView(fake, invoke_on_main=invoke_on_main)  # ty: ignore[invalid-argument-type]
    assert wait_until(qapp, lambda: view.canvas.has_image())  # render settled
    assert view._on_snapshot in fake._listeners
    view.deleteLater()
    # process the deferred deletion (not part of AllEvents) -> destroyed
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump(qapp)
    assert fake._listeners == []
