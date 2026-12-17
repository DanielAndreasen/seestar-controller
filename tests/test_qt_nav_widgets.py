"""Widget-layer tests for the ui-layout ticket 01 navigation skeleton — the
grouped sidebar registry (Status, Projects, Plan, Image ▸ (Stacking, Solve &
cross-match, Enhance), Science ▸ (Photometry, Lightcurve, Astrometry,
H-R diagram)) and the toolbar strip (current project + scope stats when
connected) — these SKIP when PySide6 is not installed (headless CI without the
``gui`` extra) via ``pytest.importorskip("PySide6")``. When PySide6 IS
installed they run headless on the offscreen QPA platform
(``QT_QPA_PLATFORM=offscreen`` from tests/conftest.py — no display needed).

What is asserted when they run: the Qt navigation registry
(:data:`~seestar_controller.qt.views.NAVIGATION`) is grouped with non-selectable
group headers and keeps the pure-layer view ids stable where a page is
re-homed (observe -> "Plan", astrometry -> Image "Solve & cross-match",
enhance -> Image "Enhance"), with new ids only for the genuinely new pages
(status got its real Status page in ticket 02, stacking its real Image ▸
Stacking page in ticket 04, movers its real Science ▸ Astrometry page in
ticket 07 — the page hosting the Movers overlay moved out of the Photometry
page); the
window's sidebar renders one row per view plus one disabled header row per
group; selecting any entry switches the stacked page and round-trips through
the pure :class:`~seestar_controller.ui.state.AppState` (the Qt-only
astrometry entry keeps the last pure view, as documented); group-header rows
never change the page; and the toolbar strip shows the current project name
and, only when connected, the scope stats (temperature, battery/charging)
read from the connection controller's scope-state telemetry — driven with a
fake device factory, no network.
"""

import time
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QToolBar

from seestar_controller.link.device import ScopeTelemetry
from seestar_controller.ui.state import VIEW_IDS


def pump(qapp, rounds: int = 10) -> None:
    """Drain the Qt event loop (runs the queued zero-timer ``invoke_on_main``
    callbacks — offscreen there is no real main loop running in tests)."""
    from PySide6.QtCore import QEventLoop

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


class FakeDevice:
    """Duck-typed stand-in for the link Device facade — no network."""

    def __init__(self, scope_state=None):
        self._scope_state = scope_state or SimpleNamespace(
            mode="idle", target=None, telemetry=None
        )
        self.handlers: dict[str, list] = {}
        self._telemetry_handlers: list = []
        self.disconnected = False

    def state(self):
        return self._scope_state

    def telemetry(self):
        return self._scope_state.telemetry

    def add_event_handler(self, name, handler):
        self.handlers.setdefault(name, []).append(handler)

    def remove_event_handler(self, name, handler):
        handlers = self.handlers.get(name, [])
        if handler in handlers:
            handlers.remove(handler)

    def add_telemetry_handler(self, handler):
        self._telemetry_handlers.append(handler)

    def remove_telemetry_handler(self, handler):
        if handler in self._telemetry_handlers:
            self._telemetry_handlers.remove(handler)

    def disconnect(self):
        self.disconnected = True


#: A scope state with telemetry, as the link's DeviceState would carry it
#: (the real ScopeTelemetry dataclass — the Observe page renders every field).
TELEMETRY_STATE = SimpleNamespace(
    mode="idle",
    target=None,
    telemetry=ScopeTelemetry(
        sensor_temp=12.34,
        soc_temp=33.0,
        battery_capacity=87.4,
        charger_status="Charging",
        charge_online=True,
    ),
)


@pytest.fixture(scope="session")
def qapp():
    """One QApplication for the whole session (Qt allows only one), offscreen
    via QT_QPA_PLATFORM=offscreen from conftest."""
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def qt_app(qapp, tmp_path):
    """The app-level pure controllers on a fresh tmp settings path (the same
    wiring as :class:`~seestar_controller.qt.app.SeestarQtApplication`), with
    a fake device factory carrying telemetry and a project controller rooted
    in tmp_path."""
    from seestar_controller.astrometry import DriftController, SolveController
    from seestar_controller.enhance import EditorController, ViewerController
    from seestar_controller.gaia import CrossmatchController
    from seestar_controller.observing.observe_controller import ObserveController
    from seestar_controller.observing.queue_controller import PlanQueueController
    from seestar_controller.qt.app import invoke_on_main
    from seestar_controller.ui.connection import ConnectionController
    from seestar_controller.ui.notifications import (
        NotificationBus,
        NotificationController,
    )
    from seestar_controller.ui.project_controller import ProjectController
    from seestar_controller.ui.settings import SettingsController
    from seestar_controller.ui.state import AppState

    state = AppState(tmp_path / "settings.json")
    state.set_setting("scope_ip", "192.168.1.50")
    state.set_setting("project_root", str(tmp_path))
    settings = SettingsController(state)
    connection = ConnectionController(
        settings,
        device_factory=lambda scope_ip, key_path: FakeDevice(TELEMETRY_STATE),
        invoke_on_main=invoke_on_main,
    )
    bus = NotificationBus()
    notifications = NotificationController(bus, connection, invoke_on_main=invoke_on_main)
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
    period_controller = PeriodController(
        lightcurve_controller, invoke_on_main=invoke_on_main
    )
    from seestar_controller.frame_quality import QualityController

    quality_controller = QualityController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    from seestar_controller.moving_objects import MoverController
    from seestar_controller.variable_scan import ScanController

    mover_controller = MoverController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    scan_controller = ScanController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    from seestar_controller.hr_diagram import HrDiagramController

    hr_diagram_controller = HrDiagramController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    drift_controller = DriftController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    project_controller = ProjectController(state)
    return SimpleNamespace(
        qt_app=qapp,
        state=state,
        settings_controller=settings,
        connection_controller=connection,
        notification_bus=bus,
        notification_controller=notifications,
        queue_controller=queue_controller,
        observe_controller=observe_controller,
        viewer_controller=viewer_controller,
        editor_controller=editor_controller,
        crossmatch_controller=crossmatch_controller,
        solve_controller=solve_controller,
        picker_controller=picker_controller,
        suggest_controller=suggest_controller,
        run_controller=run_controller,
        lightcurve_controller=lightcurve_controller,
        period_controller=period_controller,
        quality_controller=quality_controller,
        mover_controller=mover_controller,
        scan_controller=scan_controller,
        hr_diagram_controller=hr_diagram_controller,
        drift_controller=drift_controller,
        project_controller=project_controller,
    )


@pytest.fixture()
def window(qt_app):
    from seestar_controller.qt.app import SeestarWindow

    win = SeestarWindow(
        qt_app.qt_app,
        qt_app.state,
        settings_controller=qt_app.settings_controller,
        connection_controller=qt_app.connection_controller,
        notification_bus=qt_app.notification_bus,
        queue_controller=qt_app.queue_controller,
        observe_controller=qt_app.observe_controller,
        viewer_controller=qt_app.viewer_controller,
        editor_controller=qt_app.editor_controller,
        crossmatch_controller=qt_app.crossmatch_controller,
        solve_controller=qt_app.solve_controller,
        picker_controller=qt_app.picker_controller,
        suggest_controller=qt_app.suggest_controller,
        run_controller=qt_app.run_controller,
        lightcurve_controller=qt_app.lightcurve_controller,
        period_controller=qt_app.period_controller,
        quality_controller=qt_app.quality_controller,
        mover_controller=qt_app.mover_controller,
        scan_controller=qt_app.scan_controller,
        hr_diagram_controller=qt_app.hr_diagram_controller,
        drift_controller=qt_app.drift_controller,
        project_controller=qt_app.project_controller,
    )
    yield win
    win.toasts.detach()
    win.close()
    win.deleteLater()


def _row_map(window):
    """sidebar row -> (text, view id or None for a group header)."""
    sidebar = window.sidebar
    return [
        (
            sidebar.item(i).text(),
            sidebar.item(i).data(Qt.ItemDataRole.UserRole),
        )
        for i in range(sidebar.count())
    ]


# --- the grouped navigation registry -------------------------------------------


def test_navigation_registry_is_grouped_with_stable_ids():
    from seestar_controller.qt.views import (
        EXTRA_VIEWS,
        NAVIGATION,
        QT_VIEW_IDS,
        QT_VIEWS,
        NavGroup,
        qt_view_by_id,
    )

    # top level: Status, Projects, Plan (the re-homed/relabeled observe page)
    top = [node for node in NAVIGATION if not isinstance(node, NavGroup)]
    assert [(v.id, v.title) for v in top] == [
        ("status", "Status"),
        ("projects", "Projects"),
        ("observe", "Plan"),  # id stable, relabeled
    ]
    groups = {node.label: node.views for node in NAVIGATION if isinstance(node, NavGroup)}
    assert list(groups) == ["Image", "Science"]
    # Image ▸ Stacking (new), Solve & cross-match (re-homed astrometry),
    # Enhance (re-homed under Image) — ids stable
    assert [(v.id, v.title) for v in groups["Image"]] == [
        ("stacking", "Stacking"),
        ("astrometry", "Solve & cross-match"),
        ("enhance", "Enhance"),
    ]
    # Science ▸ Photometry, Lightcurve, Astrometry (new id "movers"), H-R diagram
    assert [(v.id, v.title) for v in groups["Science"]] == [
        ("photometry", "Photometry"),
        ("lightcurve", "Lightcurve"),
        ("movers", "Astrometry"),
        ("hr-diagram", "H-R diagram"),
    ]
    # flattened sidebar order
    assert QT_VIEW_IDS == (
        "status", "projects", "observe", "stacking", "astrometry", "enhance",
        "photometry", "lightcurve", "movers", "hr-diagram",
    )
    assert [v.id for v in QT_VIEWS] == list(QT_VIEW_IDS)
    # every registry id is a pure-layer view id except the Qt-only astrometry
    assert set(QT_VIEW_IDS) - set(VIEW_IDS) == {"astrometry"}
    assert [v.id for v in EXTRA_VIEWS] == ["astrometry"]
    assert qt_view_by_id("observe").title == "Plan"
    assert qt_view_by_id("astrometry").title == "Solve & cross-match"


def test_new_ids_have_real_pages(qapp):
    from seestar_controller.enhance import ViewerController
    from seestar_controller.moving_objects import MoverController
    from seestar_controller.qt.mover_overlay_view import MoverOverlayView
    from seestar_controller.qt.views import (
        QtMoversPage,
        QtStackingPage,
        QtStatusPage,
        build_view,
    )

    # ui-layout ticket 02: status got its real Status page; ui-layout ticket
    # 04: stacking got its real Image ▸ Stacking page; ui-layout ticket 07:
    # movers got its real Science ▸ Astrometry page hosting the Movers overlay
    status_page = build_view("status")
    try:
        assert isinstance(status_page, QtStatusPage)
        assert status_page.view_id == "status"
    finally:
        status_page.deleteLater()
    stacking_page = build_view("stacking")
    try:
        assert isinstance(stacking_page, QtStackingPage)
        assert stacking_page.view_id == "stacking"
    finally:
        stacking_page.deleteLater()
    # ticket 07: build_view("movers") wires the shared mover + viewer
    # controllers (and the window's show_view) into the page's overlay
    viewer_controller = ViewerController()
    mover_controller = MoverController(
        viewer_controller=viewer_controller, invoke_on_main=lambda cb: cb()
    )
    shown: list[str] = []

    def show_view(view_id: str) -> None:
        shown.append(view_id)

    movers = build_view(
        "movers",
        mover_controller=mover_controller,
        viewer_controller=viewer_controller,
        show_view=show_view,
    )
    try:
        assert isinstance(movers, QtMoversPage)
        assert movers.view_id == "movers"
        assert isinstance(movers.mover_overlay, MoverOverlayView)
        assert movers.mover_overlay.controller is mover_controller
        assert movers.mover_controller is mover_controller
        assert movers.viewer_controller is viewer_controller
        assert movers.show_view is show_view
    finally:
        movers.deleteLater()
    # standalone: no controllers passed -> the page creates its own, the mover
    # controller following the page's own viewer controller
    standalone = build_view("movers")
    try:
        assert isinstance(standalone, QtMoversPage)
        assert standalone.mover_controller is not mover_controller
        assert (
            standalone.mover_controller.viewer_controller
            is standalone.viewer_controller
        )
        assert standalone.mover_overlay.controller is standalone.mover_controller
    finally:
        standalone.deleteLater()
    qapp.processEvents()


# --- the sidebar: rows / labels / non-selectable group headers -------------------


def test_sidebar_rows_labels_and_group_headers(window):
    rows = _row_map(window)
    assert rows == [
        ("Status", "status"),
        ("Projects", "projects"),
        ("Plan", "observe"),
        ("Image", None),  # group header
        ("Stacking", "stacking"),
        ("Solve & cross-match", "astrometry"),
        ("Enhance", "enhance"),
        ("Science", None),  # group header
        ("Photometry", "photometry"),
        ("Lightcurve", "lightcurve"),
        ("Astrometry", "movers"),
        ("H-R diagram", "hr-diagram"),
    ]
    sidebar = window.sidebar
    for row, (text, view_id) in enumerate(rows):
        item = sidebar.item(row)
        if view_id is None:
            # non-selectable header: no view id, no item flags at all
            assert item.flags() == Qt.ItemFlag.NoItemFlags
            assert item.data(Qt.ItemDataRole.UserRole) is None
        else:
            assert item.flags() & Qt.ItemFlag.ItemIsSelectable
    # one stack page per view, with the matching view_id property
    from seestar_controller.qt.views import QT_VIEWS

    assert window.view_stack.count() == len(QT_VIEWS)
    for view in QT_VIEWS:
        assert window.view_page(view.id).property("view_id") == view.id
    # ui-layout ticket 02: the status page is the real Status page; ticket
    # 04: the stacking page is the real Image ▸ Stacking page; ticket 07:
    # the movers page is the real Science ▸ Astrometry page hosting the
    # Movers overlay, wired to the shared mover controller
    from seestar_controller.qt.mover_overlay_view import MoverOverlayView
    from seestar_controller.qt.stacking_view import StackingView
    from seestar_controller.qt.views import (
        QtMoversPage,
        QtStackingPage,
        QtStatusPage,
    )

    assert isinstance(window.view_page("status"), QtStatusPage)
    movers_page = window.view_page("movers")
    assert isinstance(movers_page, QtMoversPage)
    assert movers_page.view_id == "movers"
    assert isinstance(movers_page.mover_overlay, MoverOverlayView)
    assert movers_page.mover_overlay.controller is window.mover_controller
    assert movers_page.mover_controller is window.mover_controller
    assert movers_page.viewer_controller is window.viewer_controller
    # selecting the Astrometry sidebar row switches to it and round-trips
    window.show_view("movers")
    assert window.view_stack.currentWidget() is movers_page
    assert window.state.current_view_id == "movers"
    # ui-layout ticket 04: the Stacking page is the real page, wired to the
    # shared project / observe / viewer controllers
    stacking_page = window.view_page("stacking")
    assert isinstance(stacking_page, QtStackingPage)
    assert isinstance(stacking_page, StackingView)
    assert stacking_page.view_id == "stacking"
    assert stacking_page.controller is window.project_controller
    assert stacking_page.observe_controller is window.observe_controller
    assert stacking_page.viewer_controller is window.viewer_controller
    # selecting the sidebar row switches to the page and round-trips the state
    window.show_view("stacking")
    assert window.view_stack.currentWidget() is stacking_page
    assert window.state.current_view_id == "stacking"
    # ui-layout ticket 03: the "Plan" sidebar entry (id "observe") opens the
    # re-homed Observe page — queue editor + night controls + timeline +
    # finding chart + drift plot (asserted in test_qt_shell_widgets /
    # test_qt_finding_chart_widgets)
    from seestar_controller.qt.views import QtObservePage

    assert isinstance(window.view_page("observe"), QtObservePage)
    assert window.view_page("observe").view_id == "observe"


# --- selection: page switch + round-trip through the pure app state ---------------


def test_selecting_every_pure_entry_switches_page_and_round_trips_state(window):
    from seestar_controller.qt.views import QT_VIEW_IDS

    pure_ids = [vid for vid in QT_VIEW_IDS if vid != "astrometry"]
    assert set(pure_ids) <= set(VIEW_IDS)
    for view_id in pure_ids:
        window.show_view(view_id)
        assert window.view_stack.currentWidget().property("view_id") == view_id
        assert window.state.current_view_id == view_id
        # the sidebar row follows too
        row = window.sidebar.currentRow()
        assert window.sidebar.item(row).data(Qt.ItemDataRole.UserRole) == view_id


def test_sidebar_row_click_switches_page_and_state(window):
    sidebar = window.sidebar
    row = next(
        i for i, (_text, vid) in enumerate(_row_map(window)) if vid == "enhance"
    )
    sidebar.setCurrentRow(row)  # user click path -> _on_sidebar_changed
    assert window.view_stack.currentWidget().property("view_id") == "enhance"
    assert window.state.current_view_id == "enhance"


def test_qt_only_astrometry_entry_switches_page_but_keeps_last_pure_view(window):
    window.show_view("photometry")
    assert window.state.current_view_id == "photometry"
    window.show_view("astrometry")  # Image > Solve & cross-match
    assert window.view_stack.currentWidget().property("view_id") == "astrometry"
    # the id is not a pure-layer view id: the pure state keeps the last pure view
    assert window.state.current_view_id == "photometry"


def test_group_header_selection_never_changes_the_page(window):
    window.show_view("observe")
    before_page = window.view_stack.currentWidget()
    for header_text in ("Image", "Science"):
        row = next(
            i
            for i, (text, vid) in enumerate(_row_map(window))
            if vid is None and text == header_text
        )
        window.sidebar.setCurrentRow(row)  # programmatic selection of a header
        assert window.view_stack.currentWidget() is before_page
        assert window.state.current_view_id == "observe"
        # the current row is restored off the header
        assert window.sidebar.currentRow() != row
        assert window.sidebar.item(window.sidebar.currentRow()).data(
            Qt.ItemDataRole.UserRole
        ) == "observe"


def test_initial_selection_follows_the_pure_state(qapp, qt_app):
    from seestar_controller.qt.app import SeestarWindow

    qt_app.state.select_view("status")
    win = SeestarWindow(
        qt_app.qt_app,
        qt_app.state,
        settings_controller=qt_app.settings_controller,
        connection_controller=qt_app.connection_controller,
        notification_bus=qt_app.notification_bus,
        queue_controller=qt_app.queue_controller,
        observe_controller=qt_app.observe_controller,
        viewer_controller=qt_app.viewer_controller,
        editor_controller=qt_app.editor_controller,
        crossmatch_controller=qt_app.crossmatch_controller,
        solve_controller=qt_app.solve_controller,
        picker_controller=qt_app.picker_controller,
        suggest_controller=qt_app.suggest_controller,
        run_controller=qt_app.run_controller,
        lightcurve_controller=qt_app.lightcurve_controller,
        period_controller=qt_app.period_controller,
        quality_controller=qt_app.quality_controller,
        mover_controller=qt_app.mover_controller,
        scan_controller=qt_app.scan_controller,
        hr_diagram_controller=qt_app.hr_diagram_controller,
        drift_controller=qt_app.drift_controller,
        project_controller=qt_app.project_controller,
    )
    try:
        page = win.view_stack.currentWidget()
        assert page is not None
        assert page.property("view_id") == "status"
        row_item = win.sidebar.item(win.sidebar.currentRow())
        assert row_item is not None
        assert row_item.data(Qt.ItemDataRole.UserRole) == "status"
    finally:
        win.toasts.detach()
        win.close()
        win.deleteLater()


# --- the toolbar strip: project name + scope stats when connected ---------------


def test_toolbar_carries_the_strip_next_to_notifications_and_settings(window):
    from seestar_controller.qt.toolbar_strip import ToolbarStrip

    toolbar = window.findChild(QToolBar, "mainToolBar")
    assert toolbar is not None
    # the strip and the Notifications + Settings buttons all live in the
    # toolbar, on the right side next to each other
    assert toolbar.findChild(ToolbarStrip) is window.toolbar_strip
    assert toolbar.findChild(QToolBar) is None  # sanity: one toolbar
    from PySide6.QtWidgets import QPushButton

    assert toolbar.findChild(QPushButton, "notificationsButton") is window.notifications_button
    assert toolbar.findChild(QPushButton, "settingsButton") is window.settings_button
    # ui-layout ticket 02: the connection panel left the toolbar — it lives on
    # the Status page now
    from seestar_controller.qt.connection_panel import ConnectionPanel

    assert toolbar.findChild(ConnectionPanel) is None
    assert window.view_page("status").findChild(ConnectionPanel) is window.connection_panel
    strip = window.toolbar_strip
    assert strip.connection_controller is window.connection_controller
    assert strip.project_controller is window.project_controller


def test_strip_shows_project_only_while_disconnected(qapp, window, qt_app):
    strip = window.toolbar_strip
    # no project open yet
    assert strip.project_label.text() == "No project open"
    # not connected: no scope stats, the label is hidden (isHidden, not
    # isVisible — the window itself is not shown in this headless test)
    assert strip.scope_stats_label.text() == ""
    assert strip.scope_stats_label.isHidden()
    # open a project -> the strip follows the project controller
    qt_app.project_controller.create_project("M 42")
    pump(qapp)
    assert strip.project_label.text() == "M 42"
    # still disconnected -> still no scope stats
    assert strip.scope_stats_label.text() == ""
    assert strip.scope_stats_label.isHidden()


def test_strip_shows_scope_stats_while_connected(qapp, window, qt_app):
    from seestar_controller.ui.connection import ConnectionStatus

    strip = window.toolbar_strip
    qt_app.project_controller.create_project("M 42")
    pump(qapp)
    assert strip.project_label.text() == "M 42"
    assert strip.scope_stats_label.text() == ""

    qt_app.connection_controller.connect()
    assert wait_until(
        qapp, lambda: qt_app.connection_controller.status == ConnectionStatus.CONNECTED
    )
    pump(qapp)
    # connected with telemetry: temperature + battery/charging
    assert strip.scope_stats_label.text() == "12.3 °C · 87% (charging)"
    assert not strip.scope_stats_label.isHidden()
    # the project name stays
    assert strip.project_label.text() == "M 42"

    # disconnect -> the scope stats disappear again, the project stays
    qt_app.connection_controller.disconnect()
    pump(qapp)
    assert strip.scope_stats_label.text() == ""
    assert strip.scope_stats_label.isHidden()
    assert strip.project_label.text() == "M 42"


def test_settings_button_opens_the_settings_dialog(window):
    assert window.settings_button is not None
    window.settings_button.click()
    assert window.settings_dialog is not None
