"""Widget-layer tests for the PySide6 UI chrome — connection panel +
notification log (pyside6-migration ticket 02, porting the GTK
``ui/connection_panel.py`` / ``ui/notification_log.py`` widgets and the
tests in tests/test_ui_widgets.py) — these SKIP when PySide6 is not
installed (headless CI without the `gui` extra) via
``pytest.importorskip("PySide6")``, mirroring the gi guard pattern. When
PySide6 IS installed they run headless on the offscreen QPA platform
(``QT_QPA_PLATFORM=offscreen`` is set in tests/conftest.py before any
PySide6 import — no display needed). No network: the connection
controller is driven with a fake device factory.

What is asserted when they run: the
:class:`~seestar_controller.qt.connection_panel.ConnectionPanel` reflects
every pure :class:`~seestar_controller.ui.connection.ConnectionStatus`
(disconnected -> click -> connected with the scope state in the status
line -> click -> disconnected, error -> Retry with the error styling), the
offline gate disables the button with the offline tooltip, and its
``refresh`` listener callback lands on the Qt MAIN thread even though the
pure controller calls it from its connect worker thread (the
context-carrying ``invoke_on_main`` regression); the
:class:`~seestar_controller.qt.notification_log.NotificationLogDialog`
lists the pure bus log newest-first with a Clear button that empties the
bus; ui-layout ticket 02 moved the panel off the shell window's top
toolbar onto the Status page (the toolbar keeps only the project/scope
strip + Notifications + Settings) against the
shared connection controller, and both the App > Notifications… action and
the toolbar button (and a toast's "View" button) open the log dialog on
the shared bus; the new classes are reachable lazily from
``seestar_controller.qt``.
"""

import threading
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QPushButton, QToolBar

from seestar_controller.ui.notifications import (
    Notification,
    NotificationBus,
    NotificationSeverity,
)
from seestar_controller.ui.state import AppState


class FakeDevice:
    """Duck-typed stand-in for the link Device facade — no network."""

    def __init__(self, scope_state=None):
        self._scope_state = scope_state or SimpleNamespace(
            mode="idle", target=(5.5, 12.25)
        )
        self.handlers: dict[str, list] = {}
        self.disconnected = False

    def state(self):
        return self._scope_state

    def add_event_handler(self, name, handler):
        self.handlers.setdefault(name, []).append(handler)

    def remove_event_handler(self, name, handler):
        handlers = self.handlers.get(name, [])
        if handler in handlers:
            handlers.remove(handler)

    def disconnect(self):
        self.disconnected = True

    def emit(self, name, event=None):
        for handler in list(self.handlers.get(name, ())):
            handler(event)


def _connection_controller(tmp_path, device_factory, invoke_on_main):
    from seestar_controller.ui.connection import ConnectionController
    from seestar_controller.ui.settings import SettingsController

    state = AppState(tmp_path / "settings.json")
    state.set_setting("scope_ip", "192.168.1.50")
    state.set_setting("project_root", str(tmp_path))
    return ConnectionController(
        SettingsController(state),
        device_factory=device_factory,
        invoke_on_main=invoke_on_main,
    )


def _wait_for(qapp, predicate, timeout=5.0) -> bool:
    """Pump the main event loop until ``predicate`` holds (the zero-timer
    ``invoke_on_main`` callbacks land here) or the deadline passes."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    qapp.processEvents()
    return predicate()


@pytest.fixture(scope="session")
def qapp():
    """One QApplication for the whole session (Qt allows only one), offscreen
    via QT_QPA_PLATFORM=offscreen from conftest."""
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def qt_app(qapp, tmp_path):
    """The app-level pure controllers with the Qt ``invoke_on_main`` (the
    same wiring as :class:`~seestar_controller.qt.app.SeestarQtApplication`,
    built on a fresh tmp settings path per test)."""
    from types import SimpleNamespace as NS

    from seestar_controller.astrometry import SolveController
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
    from seestar_controller.ui.settings import SettingsController

    state = AppState(tmp_path / "settings.json")
    state.set_setting("scope_ip", "192.168.1.50")
    state.set_setting("project_root", str(tmp_path))
    settings = SettingsController(state)
    connection = ConnectionController(settings, invoke_on_main=invoke_on_main)
    bus = NotificationBus()
    notifications = NotificationController(bus, connection, invoke_on_main=invoke_on_main)
    queue_controller = PlanQueueController()
    observe_controller = ObserveController(
        connection, queue_controller, bus, invoke_on_main=invoke_on_main
    )
    # pyside6-migration ticket 03: the shared enhance-page controllers
    viewer_controller = ViewerController()
    editor_controller = EditorController(viewer_controller, invoke_on_main=invoke_on_main)
    crossmatch_controller = CrossmatchController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    solve_controller = SolveController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    # pyside6-migration ticket 04: the shared photometry-page controllers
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
    # pyside6-migration ticket 06: the shared analysis-page controllers
    from seestar_controller.analysis import LightcurveController, PeriodController

    lightcurve_controller = LightcurveController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    period_controller = PeriodController(
        lightcurve_controller, invoke_on_main=invoke_on_main
    )
    # pyside6-migration ticket 07: the shared quality controller (the
    # Lightcurve page's session-quality section follows the viewer controller)
    from seestar_controller.frame_quality import QualityController

    quality_controller = QualityController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    # pyside6-migration ticket 08: the shared overlay controllers (the
    # Photometry page's Movers / Variables tabs follow the viewer controller)
    from seestar_controller.moving_objects import MoverController
    from seestar_controller.variable_scan import ScanController

    mover_controller = MoverController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    scan_controller = ScanController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    # pyside6-migration ticket 09: the shared H-R diagram controller (the
    # H-R diagram page follows the viewer controller)
    from seestar_controller.hr_diagram import HrDiagramController

    hr_diagram_controller = HrDiagramController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    # pyside6-migration ticket 10: the shared drift controller (the Observe
    # page's drift plot follows the viewer controller)
    from seestar_controller.astrometry import DriftController

    drift_controller = DriftController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    return NS(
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
    )
    yield win
    win.toasts.detach()
    win.close()
    win.deleteLater()


def _notification(severity, title, message="boom", source="connection"):
    return Notification(severity, title, message, source)


# --- connection panel -----------------------------------------------------------


def test_connection_panel_reflects_controller_states(qapp, tmp_path):
    from seestar_controller.qt.app import invoke_on_main
    from seestar_controller.qt.connection_panel import ConnectionPanel
    from seestar_controller.ui.connection import ConnectionStatus

    device = FakeDevice()
    controller = _connection_controller(
        tmp_path, lambda ip, key_path: device, invoke_on_main
    )
    panel = ConnectionPanel(controller)
    assert panel.controller is controller

    # disconnected: "Connect" button + "Disconnected" status
    assert panel.button.text() == "Connect"
    assert panel.status_label.text() == "Disconnected"
    assert panel.button.property("cssClass") != "suggested-action"
    assert panel.button.isEnabled()

    # click -> connect (worker thread) -> connected, marshalled to main
    panel.button.click()
    assert _wait_for(qapp, lambda: controller.status == ConnectionStatus.CONNECTED)
    assert panel.button.text() == "Disconnect"
    assert panel.button.property("cssClass") == "suggested-action"
    label = panel.status_label.text()
    assert "Connected to 192.168.1.50" in label
    assert "mode idle" in label and "5.50" in label and "+12.25" in label
    assert panel.status_label.property("cssClass") == "success"

    # click again -> disconnect (the state flips synchronously, the listener
    # notification is marshalled onto the main thread)
    panel.button.click()
    assert controller.status == ConnectionStatus.DISCONNECTED
    assert _wait_for(qapp, lambda: panel.button.text() == "Connect")
    assert panel.button.property("cssClass") != "suggested-action"
    assert panel.status_label.text() == "Disconnected"
    assert device.disconnected


def test_connection_panel_error_state(qapp, tmp_path):
    from seestar_controller.qt.app import invoke_on_main
    from seestar_controller.qt.connection_panel import ConnectionPanel
    from seestar_controller.ui.connection import ConnectionStatus

    def failing_factory(ip, key_path):
        raise OSError("connection refused")

    controller = _connection_controller(tmp_path, failing_factory, invoke_on_main)
    panel = ConnectionPanel(controller)
    panel.button.click()
    assert _wait_for(qapp, lambda: controller.status == ConnectionStatus.ERROR)
    assert panel.button.text() == "Retry"
    assert panel.button.property("cssClass") == "error"
    assert panel.button.isEnabled()
    assert panel.status_label.property("cssClass") == "error"
    assert "connection refused" in panel.status_label.text()


def test_connection_panel_scope_gated_disables_button(qapp, tmp_path):
    # qapp: any QWidget needs a QApplication in the process (under xdist a
    # worker may not have one yet — without it Qt aborts the worker)
    from seestar_controller.qt.app import invoke_on_main
    from seestar_controller.qt.connection_panel import ConnectionPanel
    from seestar_controller.ui.mode import OFFLINE_SCOPE_TOOLTIP

    device = FakeDevice()
    controller = _connection_controller(
        tmp_path, lambda ip, key_path: device, invoke_on_main
    )
    panel = ConnectionPanel(controller)
    assert not panel.scope_gated
    assert panel.button.isEnabled()

    # offline gate wins over the status: button disabled + offline tooltip
    panel.set_scope_gated(True)
    assert panel.scope_gated
    assert not panel.button.isEnabled()
    assert panel.button.toolTip() == OFFLINE_SCOPE_TOOLTIP
    # and refresh re-applies the gate on every snapshot
    panel.refresh(controller.snapshot)
    assert not panel.button.isEnabled()
    assert panel.button.toolTip() == OFFLINE_SCOPE_TOOLTIP

    # ungate re-renders from the current snapshot
    panel.set_scope_gated(False)
    assert panel.button.isEnabled()
    assert panel.button.toolTip() != OFFLINE_SCOPE_TOOLTIP


def test_connection_panel_refresh_lands_on_main_thread_from_worker(qapp, tmp_path):
    """Regression (the ticket-01 review lesson): the panel's ``refresh`` is
    a controller listener invoked through the app's ``invoke_on_main`` — a
    zero-timer WITH the QApplication context — so when the pure controller
    calls it from its connect WORKER thread, the callback still lands on the
    Qt main thread. Record the thread id of every listener notification and
    assert main-thread delivery once the event loop is pumped."""
    from seestar_controller.qt.app import invoke_on_main
    from seestar_controller.qt.connection_panel import ConnectionPanel
    from seestar_controller.ui.connection import ConnectionStatus

    device = FakeDevice()
    controller = _connection_controller(
        tmp_path, lambda ip, key_path: device, invoke_on_main
    )
    panel = ConnectionPanel(controller)
    idents: list[int] = []
    controller.add_listener(lambda snapshot: idents.append(threading.get_ident()))

    panel.button.click()  # starts the worker thread; result is marshalled
    assert controller.wait(5)
    assert _wait_for(qapp, lambda: controller.status == ConnectionStatus.CONNECTED)
    main_ident = threading.main_thread().ident
    assert idents, "no listener notification recorded"
    assert all(i == main_ident for i in idents), (
        f"listener callbacks ran off the main thread: {idents!r}"
    )
    # and the panel was re-rendered by that main-thread callback
    assert panel.button.text() == "Disconnect"


# --- notification log dialog ------------------------------------------------------


def test_notification_log_dialog_lists_bus_log_newest_first_with_clear(qapp):
    # qapp: a QDialog needs a QApplication in the process (see the note above)
    from seestar_controller.qt.notification_log import NotificationLogDialog

    bus = NotificationBus()
    bus.push(_notification(NotificationSeverity.INFO, "Reconnected", "link is back"))
    bus.push(_notification(NotificationSeverity.ERROR, "Connection error", "boom"))
    dialog = NotificationLogDialog(bus)
    assert dialog.bus is bus

    # newest first, one row per entry, the row carries the notification
    assert dialog.row_count() == 2
    rows = dialog.rows()
    assert rows[0].notification.title == "Connection error"
    assert rows[1].notification.title == "Reconnected"
    assert rows[0].notification.severity == NotificationSeverity.ERROR
    assert dialog.list_widget.count() == 2

    # Clear empties the bus log and refreshes the rows
    dialog.clear_button.click()
    assert len(bus) == 0
    assert dialog.row_count() == 0
    assert dialog.list_widget.count() == 0

    # new entries appear on refresh
    bus.push(_notification(NotificationSeverity.WARNING, "Link lost", "reconnecting"))
    dialog.refresh()
    assert dialog.row_count() == 1
    assert dialog.rows()[0].notification.title == "Link lost"


# --- shell wiring ---------------------------------------------------------------------


def test_window_toolbar_keeps_only_strip_notifications_settings(window, qt_app):
    """ui-layout ticket 02: the toolbar no longer holds the connection
    panel — it keeps only the project/scope strip + the Notifications and
    Settings buttons; the connection panel lives on the Status page."""
    from seestar_controller.qt.connection_panel import ConnectionPanel
    from seestar_controller.qt.status_view import StatusView
    from seestar_controller.qt.toolbar_strip import ToolbarStrip

    toolbar = window.findChild(QToolBar, "mainToolBar")
    assert toolbar is not None
    assert window.connection_controller is qt_app.connection_controller
    # no connection panel anywhere in the toolbar
    assert toolbar.findChild(ConnectionPanel) is None
    # the strip + notifications + settings buttons live in the toolbar
    assert toolbar.findChild(ToolbarStrip) is window.toolbar_strip
    assert toolbar.findChild(QPushButton, "notificationsButton") is window.notifications_button
    assert toolbar.findChild(QPushButton, "settingsButton") is window.settings_button
    # the connection panel is on the Status page, wired to the shared
    # connection controller
    status_page = window.view_page("status")
    assert isinstance(status_page, StatusView)
    assert isinstance(window.connection_panel, ConnectionPanel)
    assert window.connection_panel is status_page.connection_panel
    assert window.connection_panel.controller is qt_app.connection_controller
    assert status_page.findChild(ConnectionPanel) is window.connection_panel


def test_notifications_action_and_button_open_log_on_shared_bus(qapp, window, qt_app):
    from seestar_controller.qt.notification_log import NotificationLogDialog

    qt_app.notification_bus.push(
        _notification(NotificationSeverity.ERROR, "Connection error", "boom")
    )
    # the App > Notifications… action opens the dialog on the shared bus
    assert window.notifications_action is not None
    window.notifications_action.trigger()
    dialog = window.notification_log_dialog
    assert isinstance(dialog, NotificationLogDialog)
    assert dialog.bus is qt_app.notification_bus
    assert dialog.row_count() == 1  # the pushed error is listed
    dialog.close()
    qapp.processEvents()
    assert window.notification_log_dialog is None  # finished clears the ref

    # the toolbar button opens it too (and refresh picks up new entries)
    qt_app.notification_bus.push(
        _notification(NotificationSeverity.WARNING, "Link lost", "reconnecting")
    )
    window.notifications_button.click()
    dialog = window.notification_log_dialog
    assert dialog is not None and dialog.bus is qt_app.notification_bus
    assert dialog.row_count() == 2
    dialog.close()


def test_toast_view_button_opens_the_notification_log(qapp, window, qt_app):
    qt_app.notification_bus.push(
        _notification(NotificationSeverity.ERROR, "Connection error", "boom")
    )
    assert _wait_for(qapp, lambda: len(window.toast_area.toasts) == 1)
    row = window.toast_area.toasts[0]
    view_buttons = [
        b for b in row.findChildren(QPushButton) if b.text() == "View"
    ]
    assert len(view_buttons) == 1
    view_buttons[0].click()
    dialog = window.notification_log_dialog
    assert dialog is not None
    assert dialog.bus is qt_app.notification_bus
    assert dialog.row_count() == 1
    dialog.close()


def test_ui_chrome_widgets_are_reachable_lazily_from_the_package():
    from seestar_controller import qt

    assert qt.ConnectionPanel is not None
    assert qt.NotificationLogDialog is not None
