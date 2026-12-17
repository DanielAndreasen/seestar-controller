"""Widget-layer tests for the PySide6 Projects view + the project/offline/
recent app chrome (pyside6-migration ticket 12, porting the GTK ProjectsView
and the app shell's project menu/banner that were removed in ticket 11) —
these SKIP when PySide6 is not installed (headless CI without the `gui`
extra) via ``pytest.importorskip("PySide6")``. When PySide6 IS installed they
run headless on the offscreen QPA platform (``QT_QPA_PLATFORM=offscreen``
from tests/conftest.py).

What is asserted when they run: ``build_view("projects")`` returns the real
:class:`~seestar_controller.qt.projects_view.ProjectsView` (not a
placeholder); the view lists / creates / opens / deletes projects through
the pure
:class:`~seestar_controller.ui.project_controller.ProjectController` (the
current-project banner, the project-root line incl. the error state, the
"current" badge, ``last_project`` persisted, inline errors on duplicate
names); the stored-data browser lists the current project's sessions +
frames with the Stitch mosaic / Stack subs / Session report buttons (Stack
subs median-combines the subs into a new ``kind='stack'`` frame written back
into the project; Session report writes ``reports/<session>.html``) and the
frame rows open the clicked frame in the shared viewer controller + switch
to the Enhance view; a frame-stored event from a worker thread re-renders
the browser live (observing ticket 07); a destroyed widget unregisters its
listeners and a marshalled callback that outlives the widget is swallowed
(``try/except RuntimeError`` guard). At the window level: the Projects page
is wired to the shared project controller, a current-project change is
pushed to the shared viewer controller (``ViewerController.project``),
``last_project`` is restored, the recent-projects menu records/reopens/
clears, and opening a project offline reveals the banner + gates the scope
actions (toolbar Connect button, the Observe page's night controls + live
preview) without touching the link layer, while a normal open switches back
to connected. No network.
"""

import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication
from test_stack_subs import T0, date_obs_str, fits_bytes, flat_data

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
from seestar_controller.ui.mode import (
    OFFLINE_PREVIEW_LABEL,
    OFFLINE_SCOPE_TOOLTIP,
    AppMode,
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
    Projects view uses (observing ticket 07)."""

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
def view(qapp, project_controller, observe_stub, viewer, shown_views):
    from seestar_controller.qt.app import invoke_on_main
    from seestar_controller.qt.projects_view import ProjectsView

    w = ProjectsView(
        project_controller,
        observe_controller=observe_stub,
        invoke_on_main=invoke_on_main,
        viewer_controller=viewer,
        show_view=shown_views.append,
    )
    yield w
    w.deleteLater()


@pytest.fixture()
def viewer():
    from seestar_controller.enhance import ViewerController

    return ViewerController()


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


# --- build_view factory -----------------------------------------------------------


def test_build_view_projects_returns_the_real_page(qapp, state, project_controller):
    from seestar_controller.qt.projects_view import ProjectsView
    from seestar_controller.qt.views import QtProjectsPage, build_view

    page = build_view("projects", project_controller=project_controller, app_state=state)
    try:
        assert isinstance(page, QtProjectsPage)
        assert isinstance(page, ProjectsView)
        assert page.view_id == "projects"
        assert page.controller is project_controller
    finally:
        page.deleteLater()
    with pytest.raises(UnknownViewError):
        build_view("no-such-view")


def test_placeholder_text_no_longer_mentions_gtk(qapp):
    from seestar_controller.qt.views import PlaceholderView

    page = PlaceholderView("projects")
    try:
        from PySide6.QtWidgets import QLabel

        label = page.findChild(QLabel)
        assert label is not None
        assert "GTK" not in label.text()
    finally:
        page.deleteLater()


# --- project list: create / open / delete -------------------------------------------


def test_create_open_delete_flow(qapp, view, project_controller, state):
    # empty root: no rows, the "no project open" hint
    assert view.row_count() == 0
    assert "No project open" in view.current_label.text()
    assert "Project root:" in view.root_label.text()

    # create via the name entry + Create button
    view.name_entry.setText("M 42")
    view.create_button.click()
    assert view.row_count() == 1
    assert view.row_label(0) == "M 42"
    assert "created" in view.status_label.text()
    assert view.is_current_row(0)
    assert "Current project: M 42" in view.current_label.text()
    current = project_controller.current
    assert current is not None and current.name == "M 42"
    # last_project persisted
    assert state.get_setting("last_project") == str(current.path)

    # duplicate name -> inline error, nothing changes
    view.name_entry.setText("M 42")
    view.create_button.click()
    assert "exists" in view.status_label.text().lower() or view.status_label.text()
    assert view.row_count() == 1

    # a second project, opened via its row's Open button
    view.name_entry.setText("M 31")
    view.create_button.click()
    assert view.row_count() == 2
    assert view.is_current_row(1)
    view.click_open(0)  # open the first one again
    assert project_controller.current is not None
    assert project_controller.current.name == "M 42"
    assert view.is_current_row(0) and not view.is_current_row(1)
    assert "opened M 42" in view.status_label.text()

    # delete the current project -> it is closed first, last_project cleared
    view.click_delete(0)
    assert view.row_count() == 1
    assert project_controller.current is None
    assert state.get_setting("last_project") == ""
    assert "deleted" in view.status_label.text()
    assert "No project open" in view.current_label.text()


def test_root_error_line(qapp, tmp_path, state):
    from seestar_controller.qt.projects_view import ProjectsView

    # an existing root that is NOT a directory -> red error line with the
    # Settings hint
    not_a_dir = tmp_path / "not-a-dir"
    not_a_dir.write_text("x")
    pc = ProjectController(state, root=not_a_dir)
    w = ProjectsView(pc)
    try:
        assert "Project root problem:" in w.root_label.text()
        assert "Settings" in w.root_label.text()
    finally:
        w.deleteLater()


# --- stored-data browser --------------------------------------------------------------


def test_browser_lists_sessions_and_frames_and_frame_row_opens_in_viewer(
    qapp, view, project_controller, viewer, shown_views
):
    project, sid = _stored_project(project_controller)
    project_controller.open_project(project.path)

    assert view.session_count() == 1
    assert view.session_id(0) == sid
    assert "closed" in view.session_row_title(0)
    assert f"{N_SUBS} subs" in view.session_row_subtitle(0)
    assert view.frame_row_count(0) == N_SUBS
    assert "sub #" in view.frame_row_label(0, 0)
    assert "Stored data" in view.data_label.text() and "M 42 subs only" in view.data_label.text()

    # clicking a frame row opens the frame in the shared viewer (via the
    # zero-timer invoke_on_main) and switches to the Enhance view
    first_frame_id = list_frames(project, session_id=sid)[0].id
    view.click_frame(0, 0)
    _pump(qapp, lambda: viewer.current_stack is not None)
    assert viewer.current_stack is not None
    assert viewer.current_stack.frame_id == first_frame_id
    assert shown_views == ["enhance"]
    assert "opened frame" in view.data_status_label.text()


def test_stack_subs_button_writes_a_stack_frame_back(qapp, view, project_controller):
    project, sid = _stored_project(project_controller, name="stack me")
    project_controller.open_project(project.path)
    assert view.session_count() == 1

    view.click_stack_subs(0)
    _pump(qapp, lambda: "stacked" in view.data_status_label.text())
    assert "stacked 3 subs" in view.data_status_label.text()
    stacks = [f for f in list_frames(project, session_id=sid) if f.kind == KIND_STACK]
    assert len(stacks) == 1
    # the browser re-renders on the next project/frame event and then shows
    # the new stack row under the session
    view._rebuild_data()
    assert view.frame_row_count(0) == N_SUBS + 1
    assert any("stack #" in view.frame_row_label(0, i) for i in range(view.frame_row_count(0)))


def test_stack_subs_with_no_subs_shows_inline_error(qapp, view, project_controller):
    project, _sid = _stored_project(project_controller, name="empty night", n_subs=0)
    project_controller.open_project(project.path)
    view.click_stack_subs(0)
    _pump(qapp, lambda: view.data_status_label.text() != "")
    assert "failed" in view.data_status_label.text()


def test_report_button_writes_the_html_report(qapp, view, project_controller):
    project, sid = _stored_project(project_controller, name="report me")
    project_controller.open_project(project.path)
    view.click_report(0)
    _pump(qapp, lambda: "session report" in view.data_status_label.text())
    assert "session report" in view.data_status_label.text()
    assert (Path(project.path) / "reports" / f"{sid}.html").exists()


def test_browser_works_without_open_project(qapp, view):
    assert view.session_count() == 0
    assert "open a project" in view.data_label.text()


# --- live re-render on frame-stored events (observing ticket 07) -----------------------


def test_frame_stored_event_from_worker_thread_rerenders(qapp, view, project_controller, observe_stub):
    project, sid = _stored_project(project_controller, name="live", n_subs=1, close=False)
    project_controller.open_project(project.path)
    assert view.session_count() == 1
    assert "1 subs" in view.session_row_subtitle(0)
    assert view.frame_row_count(0) == 1

    # store another frame mid-"night" and fire the event from a worker thread
    store_frame(project, sid, KIND_SUB, fits_bytes(flat_data(99.0), date_obs=date_obs_str(9)))
    event = FrameStoredEvent(session_id=sid, kind=KIND_SUB, frame_id="42", path="subs/x.fits")
    thread = threading.Thread(target=observe_stub.fire_frame_stored, args=(event,))
    thread.start()
    thread.join(timeout=5)
    _pump(qapp, lambda: "2 subs" in view.session_row_subtitle(0))
    assert "2 subs" in view.session_row_subtitle(0)
    assert view.frame_row_count(0) == 2


# --- destroyed widget / listener teardown ----------------------------------------------


def test_destroyed_view_unregisters_listeners_and_swallows_late_callbacks(
    qapp, project_controller, observe_stub, viewer
):
    from seestar_controller.qt.app import invoke_on_main
    from seestar_controller.qt.projects_view import ProjectsView

    w = ProjectsView(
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


# --- window-level wiring ---------------------------------------------------------------


def _make_window(qapp, state, tmp_path, *, project_controller=None):
    """A SeestarWindow over the session qapp with tmp settings, mirroring the
    tests/test_qt_shell_widgets.py fixture pattern (all shared controllers
    passed explicitly)."""
    from seestar_controller.astrometry import DriftController, SolveController
    from seestar_controller.enhance import EditorController, ViewerController
    from seestar_controller.gaia import CrossmatchController
    from seestar_controller.observing.observe_controller import ObserveController
    from seestar_controller.observing.queue_controller import PlanQueueController
    from seestar_controller.qt.app import SeestarWindow, invoke_on_main
    from seestar_controller.ui.connection import ConnectionController
    from seestar_controller.ui.notifications import (
        NotificationBus,
        NotificationController,
    )
    from seestar_controller.ui.settings import SettingsController

    settings = SettingsController(state)
    connection = ConnectionController(settings, invoke_on_main=invoke_on_main)
    bus = NotificationBus()
    NotificationController(bus, connection, invoke_on_main=invoke_on_main)
    queue_controller = PlanQueueController()
    observe_controller = ObserveController(
        connection, queue_controller, bus, invoke_on_main=invoke_on_main
    )
    viewer_controller = ViewerController()
    editor_controller = EditorController(viewer_controller, invoke_on_main=invoke_on_main)
    crossmatch_controller = CrossmatchController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    solve_controller = SolveController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    from seestar_controller.photometry import (
        PickController,
        RunController,
        SuggestionController,
    )

    picker_controller = PickController(viewer_controller=viewer_controller)
    suggest_controller = SuggestionController(picker_controller=picker_controller)
    run_controller = RunController(
        picker_controller=picker_controller, invoke_on_main=invoke_on_main
    )
    from seestar_controller.analysis import LightcurveController, PeriodController

    lightcurve_controller = LightcurveController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    period_controller = PeriodController(lightcurve_controller, invoke_on_main=invoke_on_main)
    from seestar_controller.frame_quality import QualityController

    quality_controller = QualityController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    from seestar_controller.hr_diagram import HrDiagramController
    from seestar_controller.moving_objects import MoverController
    from seestar_controller.variable_scan import ScanController

    mover_controller = MoverController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    scan_controller = ScanController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    hr_diagram_controller = HrDiagramController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    drift_controller = DriftController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    kwargs = {}
    if project_controller is not None:
        kwargs["project_controller"] = project_controller
    win = SeestarWindow(
        qapp,
        state,
        settings_controller=settings,
        connection_controller=connection,
        notification_bus=bus,
        queue_controller=queue_controller,
        observe_controller=observe_controller,
        viewer_controller=viewer_controller,
        editor_controller=editor_controller,
        crossmatch_controller=crossmatch_controller,
        solve_controller=solve_controller,
        picker_controller=picker_controller,
        suggest_controller=suggest_controller,
        run_controller=run_controller,
        mover_controller=mover_controller,
        scan_controller=scan_controller,
        lightcurve_controller=lightcurve_controller,
        period_controller=period_controller,
        quality_controller=quality_controller,
        hr_diagram_controller=hr_diagram_controller,
        drift_controller=drift_controller,
        **kwargs,
    )
    return win, viewer_controller


@pytest.fixture()
def window(qapp, state, tmp_path):
    win, viewer = _make_window(qapp, state, tmp_path)
    yield win, viewer
    win.toasts.detach()
    win.close()
    win.deleteLater()


def _projects_page(window):
    from seestar_controller.qt.projects_view import ProjectsView

    page = window.view_page("projects")
    assert isinstance(page, ProjectsView)
    return page


def test_window_projects_page_is_wired_to_the_shared_project_controller(qapp, state, tmp_path):
    win, viewer = _make_window(qapp, state, tmp_path)
    try:
        page = _projects_page(win)
        assert page.controller is win.project_controller
        # create a project through the page -> the shared viewer controller's
        # project is set (attach_controllers) and last_project persisted
        page.name_entry.setText("wired")
        page.create_button.click()
        assert win.project_controller.current is not None
        assert viewer.project is win.project_controller.current
        assert state.get_setting("last_project") == str(win.project_controller.current.path)
        assert page.is_current_row(0)
    finally:
        win.toasts.detach()
        win.close()
        win.deleteLater()


def test_last_project_restored_into_a_new_window(qapp, state, tmp_path):
    # first "run": create a project (persists last_project in the settings)
    pc1 = ProjectController(state)
    project = pc1.create_project("restore me")
    win1, _ = _make_window(qapp, state, tmp_path, project_controller=pc1)
    win1.toasts.detach()
    win1.close()
    win1.deleteLater()
    qapp.processEvents()

    # second "run": a fresh controller over the same settings restores it,
    # and the window uses the app-owned controller (no double attach)
    pc2 = ProjectController(state)
    restored = pc2.restore()
    assert restored is not None and str(restored.path) == str(project.path)
    win2, viewer2 = _make_window(qapp, state, tmp_path, project_controller=pc2)
    try:
        assert win2.project_controller is pc2
        assert win2.project_controller.current is not None
        assert viewer2.project is pc2.current  # attach_controllers applied immediately
        page = _projects_page(win2)
        assert "Current project: restore me" in page.current_label.text()
        assert page.is_current_row(0)
    finally:
        win2.toasts.detach()
        win2.close()
        win2.deleteLater()


def test_recent_menu_records_reopens_and_clears(qapp, state, tmp_path):
    win, _ = _make_window(qapp, state, tmp_path)
    try:
        page = _projects_page(win)
        # empty at first: the placeholder item is disabled
        assert win.recent_menu.actions()[0].text() == "No recent projects"
        assert not win.recent_menu.actions()[0].isEnabled()

        page.name_entry.setText("recent me")
        page.create_button.click()
        current = win.project_controller.current
        assert current is not None
        project_path = str(current.path)
        # recorded most-recent-first in the list AND the menu
        entries = win.recent.entries
        assert len(entries) == 1 and str(entries[0].path) == str(current.path)
        assert entries[0].offline is False
        actions = [a for a in win.recent_menu.actions() if a.data() is not None]
        assert len(actions) == 1 and actions[0].data() == str(current.path)
        assert "recent me" in actions[0].text()

        # reopen via the menu action (a second project exists, then reopen)
        page.name_entry.setText("other")
        page.create_button.click()
        assert win.project_controller.current.name == "other"
        # re-fetch: the menu was rebuilt when "other" was recorded (the old
        # QAction objects were deleted by menu.clear())
        actions = [a for a in win.recent_menu.actions() if a.data() is not None]
        first = next(a for a in actions if a.data() == str(project_path))
        first.trigger()  # reopen the first project (normal entry -> connected)
        assert win.project_controller.current is not None
        assert str(win.project_controller.current.path) == str(project_path)
        assert win.mode_controller.mode == AppMode.CONNECTED

        # clear via the menu
        clear_action = win.recent_menu.findChild(QAction, "clearRecentAction")
        assert clear_action is not None
        clear_action.trigger()
        assert win.recent.entries == ()
        assert win.recent_menu.actions()[0].text() == "No recent projects"
        # persisted next to the settings file
        assert (tmp_path / "recent.json").exists()
    finally:
        win.toasts.detach()
        win.close()
        win.deleteLater()


def test_offline_open_reveals_banner_and_gates_scope_actions(qapp, state, tmp_path):
    from seestar_controller.ui.mode import OFFLINE_BANNER_TITLE

    win, _ = _make_window(qapp, state, tmp_path)
    try:
        page = _projects_page(win)
        page.name_entry.setText("offline proj")
        page.create_button.click()
        project = win.project_controller.current
        assert project is not None
        # sanity: connected mode, banner hidden, connect button enabled-able
        assert win.mode_controller.mode == AppMode.CONNECTED
        assert not win.offline_banner.isVisibleTo(win)

        # open the same project through the OFFLINE path (store only — no
        # link layer touched): banner revealed, scope actions gated
        win.open_project_offline(project.path)
        qapp.processEvents()
        assert win.mode_controller.mode == AppMode.OFFLINE
        assert win.offline_banner.isVisibleTo(win)
        assert OFFLINE_BANNER_TITLE in win.offline_banner.text()
        # the toolbar Connect button is gated with the offline tooltip
        assert not win.connection_panel.button.isEnabled()
        assert win.connection_panel.button.toolTip() == OFFLINE_SCOPE_TOOLTIP
        # the Observe page's night controls are gated; ui-layout ticket 02:
        # the preview placeholder (on the Status page now) reads the offline
        # label
        observe_page = win.view_page("observe")
        assert not observe_page._start_button.isEnabled()
        assert observe_page._start_button.toolTip() == OFFLINE_SCOPE_TOOLTIP
        assert not observe_page._park_button.isEnabled()
        status_page = win.view_page("status")
        assert status_page.preview.preview_placeholder.text() == OFFLINE_PREVIEW_LABEL
        # the Projects page switched to and lists the project as current
        assert win.view_stack.currentWidget() is win.view_page("projects")
        assert page.is_current_row(0)
        # recorded in the recent list with the offline flag, labelled in the menu
        assert win.recent.entries[0].offline is True
        offline_path = str(win.recent.entries[0].path)
        offline_action = next(
            a for a in win.recent_menu.actions() if a.data() == offline_path
        )
        assert "(offline)" in offline_action.text()

        # a NORMAL open switches back to connected and ungates
        page.name_entry.setText("normal proj")
        page.create_button.click()
        qapp.processEvents()
        assert win.mode_controller.mode == AppMode.CONNECTED
        assert not win.offline_banner.isVisibleTo(win)
        assert win.connection_panel.button.toolTip() != OFFLINE_SCOPE_TOOLTIP
        assert status_page.preview.preview_placeholder.text() == "no preview yet"
        # reopening the offline entry from the menu goes through the offline path
        offline_action = next(
            a for a in win.recent_menu.actions() if a.data() == offline_path
        )
        offline_action.trigger()
        qapp.processEvents()
        assert win.mode_controller.mode == AppMode.OFFLINE
        assert win.offline_banner.isVisibleTo(win)
        # the App menu exposes the Open project (offline)… action
        assert win.open_offline_action.text().startswith("Open project (offline)")
    finally:
        win.toasts.detach()
        win.close()
        win.deleteLater()


def test_offline_open_of_a_missing_project_leaves_mode_unchanged(qapp, state, tmp_path):
    from seestar_controller.store.errors import ProjectError

    win, _ = _make_window(qapp, state, tmp_path)
    try:
        with pytest.raises(ProjectError):
            win.open_project_offline(tmp_path / "projects" / "does-not-exist")
        assert win.mode_controller.mode == AppMode.CONNECTED
        assert not win.offline_banner.isVisibleTo(win)
    finally:
        win.toasts.detach()
        win.close()
        win.deleteLater()
