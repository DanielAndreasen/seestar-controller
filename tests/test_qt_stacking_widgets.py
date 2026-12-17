"""Widget-layer tests for the PySide6 Image ▸ Stacking page (ui-layout
ticket 04) — these SKIP when PySide6 is not installed (headless CI without
the `gui` extra) via ``pytest.importorskip("PySide6")``. When PySide6 IS
installed they run headless on the offscreen QPA platform
(``QT_QPA_PLATFORM=offscreen`` from tests/conftest.py).

What is asserted when they run: ``build_view("stacking")`` returns the real
:class:`~seestar_controller.qt.stacking_view.StackingView` (not a
placeholder; ``movers`` got its real Science ▸ Astrometry page in ui-layout
ticket 07); the page lists the open
project's sessions (id, status, per-kind frame counts) with **Stack subs**
/ **Stitch mosaic** buttons — the actions MOVED out of the Projects page
(asserted in test_qt_projects_widgets.py); Stack subs median-combines the
session's subs into a new ``kind='stack'`` frame written back into the
project and refreshes the counts; Stitch mosaic stitches the session's tile
stacks into ``mosaics/<session>.fits``, opens the mosaic in the shared viewer
controller and switches to the Enhance view (``show_view``); failures (no
subs / no stacks) are surfaced inline, never raised; with no project open the
page shows a hint; a frame-stored event from a worker thread re-renders the
session rows live (observing ticket 07); a destroyed widget unregisters its
listeners and a marshalled callback that outlives the widget is swallowed
(``try/except RuntimeError`` guard). The window-level wiring (the sidebar's
Stacking page is the real page bound to the shared project / observe /
viewer controllers) is covered in tests/test_qt_nav_widgets.py. No network.
"""

import threading
import time

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication
from test_mosaic_stitch import make_canvas, store_tiles
from test_stack_subs import T0, date_obs_str, fits_bytes, flat_data

from seestar_controller.mosaic import mosaic_path
from seestar_controller.observing.capture import FrameStoredEvent
from seestar_controller.store import (
    KIND_STACK,
    KIND_SUB,
    close_session,
    create_project,
    list_frames,
    start_session,
    store_frame,
)
from seestar_controller.ui.project_controller import ProjectController
from seestar_controller.ui.state import AppState, UnknownViewError

N_SUBS = 3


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


class FakeObserveController:
    """Duck-typed observe controller exposing only the frame-listener API the
    Stacking view uses (observing ticket 07)."""

    def __init__(self):
        self.frame_listeners: list = []

    def add_frame_listener(self, listener):
        self.frame_listeners.append(listener)
        return listener

    def remove_frame_listener(self, listener):
        if listener in self.frame_listeners:
            self.frame_listeners.remove(listener)

    def fire_frame_stored(self, event: FrameStoredEvent) -> None:
        for listener in list(self.frame_listeners):
            listener(event)


@pytest.fixture()
def observe_stub():
    return FakeObserveController()


@pytest.fixture()
def shown_views():
    return []


@pytest.fixture()
def viewer():
    from seestar_controller.enhance import ViewerController

    return ViewerController()


@pytest.fixture()
def view(qapp, project_controller, observe_stub, viewer, shown_views):
    from seestar_controller.qt.app import invoke_on_main
    from seestar_controller.qt.stacking_view import StackingView

    w = StackingView(
        project_controller,
        observe_controller=observe_stub,
        invoke_on_main=invoke_on_main,
        viewer_controller=viewer,
        show_view=shown_views.append,
    )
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


def _stored_project(project_controller, name="M 42 subs only", n_subs=N_SUBS, close=True):
    """A synthetic project with one session and ``n_subs`` flat subs."""
    project = create_project(name, root=project_controller.root)
    sid = start_session(project, started_at=T0)
    for i in range(n_subs):
        store_frame(
            project,
            sid,
            KIND_SUB,
            fits_bytes(flat_data(float(i + 1)), date_obs=date_obs_str(i)),
        )
    if close:
        close_session(project, sid)
    return project, sid


def _tile_project(project_controller, name="mosaic me"):
    """A synthetic project with one session and two overlapping tile stacks
    (from tests/test_mosaic_stitch.py's synthetic canvas)."""
    project = create_project(name, root=project_controller.root)
    sid = start_session(project, started_at=T0)
    store_tiles(project, sid, make_canvas(), [(0, 0), (64, 0)])
    close_session(project, sid)
    return project, sid


# --- build_view factory -----------------------------------------------------------


def test_build_view_stacking_returns_the_real_page(qapp, state, project_controller):
    from seestar_controller.qt.stacking_view import StackingView
    from seestar_controller.qt.views import (
        QtStackingPage,
        build_view,
    )

    page = build_view("stacking", project_controller=project_controller, app_state=state)
    try:
        assert isinstance(page, QtStackingPage)
        assert isinstance(page, StackingView)
        assert page.view_id == "stacking"
        assert page.controller is project_controller
    finally:
        page.deleteLater()
    # ui-layout ticket 07: movers is the real Science ▸ Astrometry page now
    from seestar_controller.qt.movers_view import MoversPage

    movers = build_view("movers")
    try:
        assert isinstance(movers, MoversPage)
        assert movers.view_id == "movers"
    finally:
        movers.deleteLater()
    with pytest.raises(UnknownViewError):
        build_view("no-such-view")


# --- session list -------------------------------------------------------------------


def test_lists_sessions_of_the_open_project(qapp, view, project_controller):
    # no project open -> the hint, no rows
    assert view.session_count() == 0
    assert "open a project" in view.header_label.text()

    project, sid = _stored_project(project_controller)
    project_controller.open_project(project.path)

    assert view.session_count() == 1
    assert view.session_id(0) == sid
    assert "closed" in view.session_row_title(0)
    assert f"{N_SUBS} subs" in view.session_row_subtitle(0)
    assert "Stacking" in view.header_label.text() and "M 42 subs only" in view.header_label.text()
    assert view.stack_subs_button(0).text() == "Stack subs"
    assert view.stitch_button(0).text() == "Stitch mosaic"


# --- Stack subs ----------------------------------------------------------------------


def test_stack_subs_button_writes_a_stack_frame_back(qapp, view, project_controller):
    project, sid = _stored_project(project_controller, name="stack me")
    project_controller.open_project(project.path)
    assert view.session_count() == 1

    view.click_stack_subs(0)
    _pump(qapp, lambda: "stacked" in view.status_label.text())
    assert "stacked 3 subs" in view.status_label.text()
    stacks = [f for f in list_frames(project, session_id=sid) if f.kind == KIND_STACK]
    assert len(stacks) == 1
    # the page re-rendered after the action: the new stack is counted
    assert "1 stacks" in view.session_row_subtitle(0)


def test_stack_subs_with_no_subs_shows_inline_error(qapp, view, project_controller):
    project, _sid = _stored_project(project_controller, name="empty night", n_subs=0)
    project_controller.open_project(project.path)
    view.click_stack_subs(0)
    _pump(qapp, lambda: view.status_label.text() != "")
    assert "failed" in view.status_label.text()


# --- Stitch mosaic -------------------------------------------------------------------


def test_stitch_button_stitches_opens_in_viewer_and_switches_view(
    qapp, view, project_controller, viewer, shown_views
):
    project, sid = _tile_project(project_controller)
    project_controller.open_project(project.path)
    assert view.session_count() == 1
    assert "2 stacks" in view.session_row_subtitle(0)

    view.click_stitch(0)
    _pump(qapp, lambda: "stitched mosaic" in view.status_label.text())
    assert "stitched mosaic" in view.status_label.text()
    assert mosaic_path(project, sid).exists()
    # the mosaic was opened in the shared viewer and the Enhance view shown
    assert viewer.current_stack is not None
    assert shown_views == ["enhance"]


def test_stitch_with_no_stacks_shows_inline_error(qapp, view, project_controller):
    project, _sid = _stored_project(project_controller, name="no tiles")
    project_controller.open_project(project.path)
    view.click_stitch(0)
    _pump(qapp, lambda: view.status_label.text() != "")
    assert "failed" in view.status_label.text()


# --- live re-render on frame-stored events (observing ticket 07) -----------------------


def test_frame_stored_event_from_worker_thread_rerenders(qapp, view, project_controller, observe_stub):
    project, sid = _stored_project(project_controller, name="live", n_subs=1, close=False)
    project_controller.open_project(project.path)
    assert view.session_count() == 1
    assert "1 subs" in view.session_row_subtitle(0)

    # store another frame mid-"night" and fire the event from a worker thread
    store_frame(project, sid, KIND_SUB, fits_bytes(flat_data(99.0), date_obs=date_obs_str(9)))
    event = FrameStoredEvent(session_id=sid, kind=KIND_SUB, frame_id="42", path="subs/x.fits")
    thread = threading.Thread(target=observe_stub.fire_frame_stored, args=(event,))
    thread.start()
    thread.join(timeout=5)
    _pump(qapp, lambda: "2 subs" in view.session_row_subtitle(0))
    assert "2 subs" in view.session_row_subtitle(0)


# --- destroyed widget / listener teardown ----------------------------------------------


def test_destroyed_view_unregisters_listeners_and_swallows_late_callbacks(
    qapp, project_controller, observe_stub, viewer
):
    from seestar_controller.qt.app import invoke_on_main
    from seestar_controller.qt.stacking_view import StackingView

    w = StackingView(
        project_controller,
        observe_controller=observe_stub,
        invoke_on_main=invoke_on_main,
        viewer_controller=viewer,
    )
    assert w._on_project_event in project_controller.listeners
    assert w._on_frame_stored in observe_stub.frame_listeners
    listener = w._on_project_event
    w.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()
    assert listener not in project_controller.listeners
    assert w._on_frame_stored not in observe_stub.frame_listeners
    # a late controller event marshalled from a worker thread must not crash
    # (the try/except RuntimeError guard at the call site)
    project_controller.refresh()
    thread = threading.Thread(target=lambda: listener(None))  # ty: ignore[invalid-argument-type]
    thread.start()
    thread.join(timeout=5)
    qapp.processEvents()  # must not raise


# --- window-level wiring is covered in tests/test_qt_nav_widgets.py ----------------
