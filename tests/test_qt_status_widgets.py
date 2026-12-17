"""Widget-layer tests for the ui-layout ticket 02 Status page — the
passive scope/environment view — these SKIP when PySide6 is not installed
(headless CI without the `gui` extra) via ``pytest.importorskip("PySide6")``.
When PySide6 IS installed they run headless on the offscreen QPA platform
(``QT_QPA_PLATFORM=offscreen`` from tests/conftest.py).

What is asserted when they run: the Status page
(:class:`~seestar_controller.qt.status_view.StatusView`, built by
:func:`seestar_controller.qt.views.build_view` with ``"status"``) composes
the MOVED widgets — the connection panel (out of the window toolbar), the
live preview, the scope toggles + telemetry panel, the weather panel and a
read-only plan/queue preview (:class:`~seestar_controller.qt.queue_editor.QueueEditor`
in ``read_only`` mode: rows render, the add area is hidden, external queue
changes re-render). The preview widget renders the latest live frame (and
the first stored sub as fallback while the stream has no frame yet — the
preview lives on Status ONLY, also during a running night). The scope
controls panel (moved from the Observe page) is covered like before: the
dew-heater switch + LP filter toggle read their state back once per
connection on a worker thread, flipping them runs the device RPC on a
worker thread with the outcome marshalled onto the main thread, errors
revert the control and toast, everything is gated while disconnected /
offline / busy (R22f), the telemetry poll timer is not starved by fast
state emissions and is only ever touched from the GUI thread, and the
worker-thread / destroyed-widget / listener-teardown regressions hold.
The mock-scope connect/disconnect regression (qa-smoke issue 04) holds for
the Status page too: a Connect enables the panel button + scope controls
without any unrelated event, a Disconnect gates them again.
"""

import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication
from test_qt_enhance_widgets import pump
from test_qt_observe_widgets import (
    COORD_A,
    COORD_B,
    StubObserveController,
    fake_resolver,
    preview_frame,
)

from seestar_controller.link.device import (
    HeaterState,
    LpFilterState,
    NotIdleError,
    ScopeTelemetry,
)
from seestar_controller.observing import ExecutorState, PlanQueueController
from seestar_controller.qt.scope_panels import (
    PreviewWidget,
    ScopeControlsPanel,
    WeatherPanel,
)
from seestar_controller.qt.status_view import StatusView
from seestar_controller.qt.viewer import invoke_on_main
from seestar_controller.ui.connection import ConnectionStatus
from seestar_controller.ui.mode import OFFLINE_PREVIEW_LABEL, OFFLINE_SCOPE_TOOLTIP


@pytest.fixture(scope="session")
def qapp():
    """One QApplication for the whole session (offscreen via conftest)."""
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def controller():
    """A PlanQueueController with a MOCKED catalog resolver (no network)."""
    return PlanQueueController(
        resolver=fake_resolver({"M 42": COORD_A, "M 31": COORD_B})
    )


@pytest.fixture()
def observe_stub(controller):
    return StubObserveController(controller, project=object())


@pytest.fixture()
def preview_widget(qapp, observe_stub):
    """A PreviewWidget wired like the Status page wires it (zero-timer
    ``invoke_on_main``)."""
    w = PreviewWidget(observe_stub, invoke_on_main=invoke_on_main)
    yield w
    w.deleteLater()
    pump(qapp)


# --- the Status page composition (ui-layout ticket 02) -------------------------


def _status_page(qapp, stub, tmp_path, *, device=None, toasts=None):
    """Build a StatusView over a real ConnectionController (fake device
    factory) + the stub observe controller, wired like the app wires it."""
    from seestar_controller.qt.views import build_view
    from seestar_controller.ui.connection import ConnectionController
    from seestar_controller.ui.settings import SettingsController
    from seestar_controller.ui.state import AppState

    state = AppState(tmp_path / "settings.json")
    state.set_setting("scope_ip", "192.168.1.50")
    connection = ConnectionController(
        SettingsController(state),
        device_factory=(lambda ip, key_path: device) if device is not None else None,
        invoke_on_main=invoke_on_main,
    )
    if device is not None:
        stub.set_connection(ConnectionStatus.CONNECTED, device)
    page = build_view(
        "status",
        connection_controller=connection,
        observe_controller=stub,
        queue_controller=stub.queue_controller,
        show_toast=(toasts.append if toasts is not None else None),
        invoke_on_main=invoke_on_main,
    )
    return page, connection


def test_status_page_composes_the_moved_widgets(qapp, observe_stub, tmp_path):
    """The Status page carries the connection panel + live preview + scope
    controls + weather + a read-only queue preview, all driven by the shared
    controllers passed through build_view."""
    from seestar_controller.qt.connection_panel import ConnectionPanel
    from seestar_controller.qt.views import QtStatusPage

    page, connection = _status_page(qapp, observe_stub, tmp_path)
    try:
        assert isinstance(page, QtStatusPage)
        assert page.view_id == "status"
        assert isinstance(page.connection_panel, ConnectionPanel)
        assert page.connection_panel.controller is connection
        assert isinstance(page.preview, PreviewWidget)
        assert isinstance(page.scope_controls, ScopeControlsPanel)
        assert isinstance(page.weather_panel, WeatherPanel)
        assert page.observe_controller is observe_stub
        assert page.queue_controller is observe_stub.queue_controller
        assert page.splitter.count() == 2
        # the read-only plan/queue preview
        assert page.queue_editor.read_only is True
        assert page.queue_editor.controller is observe_stub.queue_controller
    finally:
        page.deleteLater()
        pump(qapp)


def test_status_page_connection_panel_reflects_the_controller(qapp, observe_stub, tmp_path):
    """The connection panel on the Status page (moved out of the toolbar)
    shows Connect while disconnected and Disconnect + the scope state once
    connected (driven through the fake device factory, no network)."""
    device = _FakeHeaterLikeDevice()
    page, connection = _status_page(qapp, observe_stub, tmp_path, device=device)
    try:
        panel = page.connection_panel
        assert panel.button.text() == "Connect"
        assert panel.status_label.text() == "Disconnected"
        worker = connection.connect()
        assert worker is not None
        assert connection.wait(10)
        assert wait_until(qapp, lambda: connection.status == ConnectionStatus.CONNECTED)
        pump(qapp)
        assert panel.button.text() == "Disconnect"
        assert "Connected to 192.168.1.50" in panel.status_label.text()
        connection.disconnect()
        assert wait_until(qapp, lambda: connection.status == ConnectionStatus.DISCONNECTED)
        pump(qapp)
        assert panel.button.text() == "Connect"
        assert panel.status_label.text() == "Disconnected"
    finally:
        connection.disconnect()
        page.deleteLater()
        pump(qapp)


def test_status_page_read_only_queue_preview(qapp, observe_stub, tmp_path, controller):
    """The read-only queue preview renders one label-only row per queued
    entry, hides the whole add area, and re-renders on external queue
    changes (the queue is edited on the Plan page)."""
    page, _connection = _status_page(qapp, observe_stub, tmp_path)
    try:
        editor = page.queue_editor
        assert editor.row_count() == 0
        controller.add_by_name("M 42")
        pump(qapp)
        assert editor.row_count() == 1
        assert "M 42" in editor.row_label(0)
        # label-only rows: no per-row buttons in read-only mode
        assert all(not buttons for buttons in editor._row_buttons)
        # the add area is hidden
        assert editor._add_group.isHidden()
        assert editor._controls_group.isHidden()
        assert editor._buttons_row.isHidden()
        assert editor.status_label.isHidden()
        # ... and it still follows the shared controller
        controller.add_by_name("M 31")
        pump(qapp)
        assert editor.row_count() == 2
        assert "M 31" in editor.row_label(1)
    finally:
        page.deleteLater()
        pump(qapp)


def test_status_page_set_scope_gated_gates_panel_controls_and_preview(
    qapp, observe_stub, tmp_path
):
    """Offline mode (ui-layout ticket 02 wiring): set_scope_gated gates the
    connection panel's button, the scope toggles + power slider, and the
    preview placeholder text; ungating re-enables."""
    device = _FakeHeaterLikeDevice()
    page, _connection = _status_page(qapp, observe_stub, tmp_path, device=device)
    try:
        controls = page.scope_controls
        preview = page.preview
        assert page.connection_panel.button.isEnabled()
        assert controls.heater_switch.isEnabled()
        assert controls.lp_filter_switch.isEnabled()
        assert controls.heater_power_slider.isEnabled()
        page.set_scope_gated(True)
        assert not page.connection_panel.button.isEnabled()
        assert page.connection_panel.button.toolTip() == OFFLINE_SCOPE_TOOLTIP
        assert not controls.heater_switch.isEnabled()
        assert controls.heater_switch.toolTip() == OFFLINE_SCOPE_TOOLTIP
        assert not controls.lp_filter_switch.isEnabled()
        assert not controls.heater_power_slider.isEnabled()
        assert preview.preview_placeholder.text() == OFFLINE_PREVIEW_LABEL
        page.set_scope_gated(False)
        assert page.connection_panel.button.isEnabled()
        assert controls.heater_switch.isEnabled()
        assert preview.preview_placeholder.text() == "no preview yet"
    finally:
        page.deleteLater()
        pump(qapp)


class _FakeHeaterLikeDevice:
    """A minimal device facade for the gating/panel tests (heater + LP +
    telemetry reads succeed; the event-handler surface the ConnectionController
    registers on is a no-op)."""

    def __init__(self):
        self._telemetry_handlers: list = []
        self._handlers: dict = {}
        self.disconnected = False

    def state(self):
        from types import SimpleNamespace

        return SimpleNamespace(mode="idle", target=None, telemetry=self.telemetry())

    def add_event_handler(self, name, handler):
        self._handlers.setdefault(name, []).append(handler)

    def remove_event_handler(self, name, handler):
        if handler in self._handlers.get(name, []):
            self._handlers[name].remove(handler)

    def disconnect(self):
        self.disconnected = True

    def heater_state(self):
        return HeaterState(state=False, value=0.0, is_pwm=True, freq=1000)

    def set_dew_heater(self, on):
        return self.heater_state()

    def set_dew_heater_power(self, value):
        return self.heater_state()

    def lp_filter_state(self):
        return LpFilterState(on=False, wheel_position=1)

    def set_lp_filter(self, on):
        return self.lp_filter_state()

    def telemetry(self):
        return ScopeTelemetry(
            sensor_temp=12.34, soc_temp=33.0, battery_capacity=87.4,
            charger_status="Charging", charge_online=True,
        )

    def add_telemetry_handler(self, handler):
        self._telemetry_handlers.append(handler)

    def remove_telemetry_handler(self, handler):
        if handler in self._telemetry_handlers:
            self._telemetry_handlers.remove(handler)


# --- the live preview (moved from the Observe page; Status only) ---------------

def test_status_preview_preview_frame_lands_in_the_image(observe_stub, preview_widget):
    observe_stub.set_snapshot(preview_frame=preview_frame(frame_id=5))
    assert preview_widget.preview_image.pixmap() is not None
    assert not preview_widget.preview_image.pixmap().isNull()
    assert preview_widget.preview_stack.currentWidget() is preview_widget.preview_image
    assert "tele frame #5" in preview_widget.preview_label.text()
    assert "8×6" in preview_widget.preview_label.text()


def test_status_preview_shows_first_sub_fallback_then_live_takes_over(observe_stub, preview_widget):
    """Port of the observing-ticket-08 widget test (removed with the GTK
    layer): with no live frame yet, the stored first sub of the session is
    the preview fallback; the live preview takes over once it streams, and
    the placeholder returns when neither exists."""
    from seestar_controller.observing import FirstSubFrame

    image = np.arange(6 * 8, dtype=np.uint8).reshape(6, 8) * 30
    first_sub = FirstSubFrame(frame_id=3, path="subs/sess-1/2461365.416668.fits", image=image)

    # no live frame yet: the stored first sub is the preview fallback
    observe_stub.set_snapshot(first_sub_frame=first_sub)
    assert preview_widget.preview_image.pixmap() is not None
    assert not preview_widget.preview_image.pixmap().isNull()
    assert preview_widget.preview_stack.currentWidget() is preview_widget.preview_image
    assert "first sub frame #3" in preview_widget.preview_label.text()
    assert "8×6" in preview_widget.preview_label.text()

    # the live preview stream takes over once it emits a frame
    observe_stub.set_snapshot(preview_frame=preview_frame(9, width=8, height=6))
    assert "tele frame #9" in preview_widget.preview_label.text()
    assert preview_widget.preview_stack.currentWidget() is preview_widget.preview_image

    # and back to the fallback when the live frame is gone again
    observe_stub.set_snapshot(preview_frame=None)
    assert "first sub frame #3" in preview_widget.preview_label.text()
    assert preview_widget.preview_stack.currentWidget() is preview_widget.preview_image

    # with neither a live frame nor a stored sub: the placeholder is back
    observe_stub.set_snapshot(first_sub_frame=None)
    assert preview_widget.preview_stack.currentWidget() is not preview_widget.preview_image



# --- dew-heater switch + status (dew-heater-control ticket 01) -------------------


class FakeHeaterDevice:
    """Duck-typed device facade for the dew-heater widget tests — no network,
    no scope: records the calls, serves a crafted heater state, can fail."""

    def __init__(self, *, on: bool = False, error: Exception | None = None):
        self._on = on
        self._error = error
        self.calls: list[bool] = []
        self.call_threads: list[int] = []
        self.reads = 0

    def heater_state(self) -> HeaterState:
        self.reads += 1
        if self._error is not None:
            raise self._error
        return HeaterState(state=self._on, value=0.0, is_pwm=True, freq=1000)

    def set_dew_heater(self, on: bool) -> HeaterState:
        self.calls.append(bool(on))
        self.call_threads.append(threading.get_ident())
        if self._error is not None:
            raise self._error
        self._on = bool(on)
        return self.heater_state()

    # scope-telemetry ticket 01: the facade interface also carries the
    # telemetry handler registration (a no-op here — this fake has no
    # telemetry; the poll failure is swallowed by the view)
    def telemetry(self):
        raise RuntimeError("no telemetry on this fake")

    def add_telemetry_handler(self, handler) -> None:
        pass

    def remove_telemetry_handler(self, handler) -> None:
        pass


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
def heater_device():
    return FakeHeaterDevice()


@pytest.fixture()
def heater_stub(controller, heater_device):
    """A stub observe controller whose connection carries the fake device."""
    return StubObserveController(controller, project=object(), device=heater_device)


@pytest.fixture()
def heater_view(qapp, heater_stub):
    """A ScopeControlsPanel wired like the app wires it: the zero-timer
    ``invoke_on_main`` (worker callbacks land on the main thread while
    pumping) and a recording ``show_toast``."""
    from seestar_controller.qt.viewer import invoke_on_main

    toasts: list[str] = []
    view = ScopeControlsPanel(
        heater_stub, invoke_on_main=invoke_on_main, show_toast=toasts.append
    )
    yield view, toasts
    view.deleteLater()
    pump(qapp)


def test_status_heater_state_read_back_on_connect(qapp, heater_stub, heater_view, heater_device):
    """While connected, the view reads the heater state once (async, off the
    main loop) and shows it: switch position + status label."""
    view, _toasts = heater_view
    assert view.heater_switch.isEnabled()  # connected -> scope-gated open
    assert view.heater_status_label.text() in ("—", "off")  # read may still be in flight
    assert wait_until(qapp, lambda: view.heater_status_label.text() == "off")
    assert heater_device.reads >= 1
    assert not view.heater_switch.isChecked()
    assert view.heater_state == HeaterState(state=False, value=0.0, is_pwm=True, freq=1000)


def test_status_heater_toggle_drives_device_on_worker_thread(qapp, heater_stub, heater_view, heater_device):
    """Flipping the switch runs ``device.set_dew_heater(on)`` on a worker
    thread (the RPC must not block the main loop) and the read-back lands on
    the main thread via the marshalled callback."""
    view, toasts = heater_view
    assert wait_until(qapp, lambda: view.heater_status_label.text() == "off")

    landed_idents: list[int] = []
    original = view._on_heater_set

    def spy(*args):
        landed_idents.append(threading.get_ident())
        original(*args)

    view._on_heater_set = spy  # looked up at call time inside the worker lambda
    view.heater_switch.setChecked(True)  # the user action
    assert wait_until(qapp, lambda: view.heater_status_label.text() == "on")
    assert heater_device.calls == [True]
    # the RPC ran on a worker thread, the outcome landed on the main thread
    assert heater_device.call_threads[0] != threading.main_thread().ident
    assert landed_idents == [threading.main_thread().ident]
    assert view.heater_switch.isChecked()
    assert view.heater_state is not None and view.heater_state.state is True
    assert toasts == []


def test_status_heater_error_toasts_and_reverts(qapp, heater_stub, heater_view, heater_device):
    """A failing set_dew_heater reverts the switch to the last known state
    and reports the error through the toast (show_toast)."""
    view, toasts = heater_view
    assert wait_until(qapp, lambda: view.heater_status_label.text() == "off")
    view.heater_switch.setChecked(True)  # switch on first (last known state: on)
    assert wait_until(qapp, lambda: view.heater_status_label.text() == "on")
    assert view.heater_switch.isChecked()

    heater_device._error = RuntimeError("scope unreachable")
    view.heater_switch.setChecked(False)  # user tries to switch off -> fails
    assert wait_until(qapp, lambda: bool(toasts))
    assert heater_device.calls == [True, False]  # the successful on, then the failed off
    assert "scope unreachable" in toasts[-1]
    # the switch reverted to the last known state (on) and the status shows it
    assert view.heater_switch.isChecked()
    assert view.heater_status_label.text() == "on"


def test_status_heater_switch_gated_when_disconnected(qapp, controller, heater_device):
    """Scope-gating: while the scope is disconnected the switch is disabled
    and the status is unknown; reconnecting re-reads the state."""
    from seestar_controller.qt.viewer import invoke_on_main

    stub = StubObserveController(
        controller, project=object(), status=ConnectionStatus.DISCONNECTED, device=None
    )
    view = ScopeControlsPanel(stub, invoke_on_main=invoke_on_main)
    try:
        assert not view.heater_switch.isEnabled()
        assert view.heater_status_label.text() == "—"
        assert heater_device.reads == 0  # no read attempted while disconnected

        stub.set_connection(ConnectionStatus.CONNECTED, heater_device)
        assert view.heater_switch.isEnabled()
        assert wait_until(qapp, lambda: view.heater_status_label.text() == "off")
        assert heater_device.reads >= 1
    finally:
        view.deleteLater()
        pump(qapp)


def test_status_heater_switch_gated_in_offline_mode(heater_view):
    """Offline mode gates the dew-heater switch like the night controls
    (disabled + the offline tooltip); ungating re-enables it."""
    view, _toasts = heater_view
    assert view.heater_switch.isEnabled()
    view.set_scope_gated(True)
    assert not view.heater_switch.isEnabled()
    assert view.heater_switch.toolTip() == OFFLINE_SCOPE_TOOLTIP
    view.set_scope_gated(False)
    assert view.heater_switch.isEnabled()


def test_status_heater_marshal_worker_thread_and_destroyed_widget(qapp, controller, heater_stub):
    """Regression tests for the heater worker callbacks: a callback
    marshalled from a worker thread lands on the main thread, a callback
    that outlives the widget (RuntimeError on the deleted C++ object) is
    swallowed by the ``try/except RuntimeError`` guard in ``_marshal``, and
    destroying the view removes its controller listener."""
    from seestar_controller.qt.viewer import invoke_on_main

    view = ScopeControlsPanel(heater_stub, invoke_on_main=invoke_on_main)
    pump(qapp)
    assert view._on_state in heater_stub.listeners

    # worker-thread regression: _marshal from a worker lands on the main thread
    ran: list[int] = []

    def record() -> None:
        ran.append(threading.get_ident())

    worker = threading.Thread(target=lambda: view._marshal(record))
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive(), "worker thread stuck"
    assert wait_until(qapp, lambda: bool(ran))
    assert ran == [threading.main_thread().ident]

    # teardown + destroyed-widget guard
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)  # -> destroyed
    pump(qapp)
    assert view._on_state not in heater_stub.listeners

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
    view._marshal(lambda: view.heater_status_label.setText("boom"))
    pump(qapp)


# --- LP filter (dual-band) toggle + in-use status (lp-filter-toggle ticket 01) --


class FakeLpDevice:
    """Duck-typed device facade for the LP filter widget tests — no network,
    no scope: records the calls, serves a crafted LP filter state, can fail."""

    def __init__(self, *, on: bool = False, position: int = 1, error: Exception | None = None):
        self._on = on
        self._position = position
        self._error = error
        self.calls: list[bool] = []
        self.call_threads: list[int] = []
        self.reads = 0

    def lp_filter_state(self) -> LpFilterState:
        self.reads += 1
        if self._error is not None:
            raise self._error
        return LpFilterState(on=self._on, wheel_position=self._position)

    def set_lp_filter(self, on: bool) -> LpFilterState:
        self.calls.append(bool(on))
        self.call_threads.append(threading.get_ident())
        if self._error is not None:
            raise self._error
        self._on = bool(on)
        self._position = 2 if on else 1
        return self.lp_filter_state()

    # scope-telemetry ticket 01: the facade interface also carries the
    # telemetry handler registration (a no-op here — this fake has no
    # telemetry; the poll failure is swallowed by the view)
    def telemetry(self):
        raise RuntimeError("no telemetry on this fake")

    def add_telemetry_handler(self, handler) -> None:
        pass

    def remove_telemetry_handler(self, handler) -> None:
        pass


@pytest.fixture()
def lp_device():
    return FakeLpDevice()


@pytest.fixture()
def lp_stub(controller, lp_device):
    """A stub observe controller whose connection carries the fake LP device."""
    return StubObserveController(controller, project=object(), device=lp_device)


@pytest.fixture()
def lp_view(qapp, lp_stub):
    """A ScopeControlsPanel wired like the app wires it: the zero-timer
    ``invoke_on_main`` and a recording ``show_toast``."""
    from seestar_controller.qt.viewer import invoke_on_main

    toasts: list[str] = []
    view = ScopeControlsPanel(lp_stub, invoke_on_main=invoke_on_main, show_toast=toasts.append)
    yield view, toasts
    view.deleteLater()
    pump(qapp)


def test_status_lp_state_read_back_on_connect(qapp, lp_stub, lp_view, lp_device):
    """While connected, the view reads the LP filter state once (async, off
    the main loop) and shows the in-use status + switch position."""
    view, _toasts = lp_view
    assert view.lp_filter_switch.isEnabled()  # connected + idle -> open
    assert view.lp_filter_switch.text() == "LP filter (dual-band)"
    assert view.lp_filter_status_label.text() in ("—", "not in use (slot 1)")
    assert wait_until(qapp, lambda: view.lp_filter_status_label.text() == "not in use (slot 1)")
    assert lp_device.reads >= 1
    assert not view.lp_filter_switch.isChecked()
    assert view.lp_filter_state == LpFilterState(on=False, wheel_position=1)


def test_status_lp_toggle_drives_device_on_worker_thread(qapp, lp_stub, lp_view, lp_device):
    """Flipping the switch runs ``device.set_lp_filter(on)`` on a worker
    thread and the read-back lands on the main thread via the marshalled
    callback; the status shows the in-use state."""
    view, toasts = lp_view
    assert wait_until(qapp, lambda: view.lp_filter_status_label.text() == "not in use (slot 1)")

    landed_idents: list[int] = []
    original = view._on_lp_set

    def spy(*args):
        landed_idents.append(threading.get_ident())
        original(*args)

    view._on_lp_set = spy  # looked up at call time inside the worker lambda
    view.lp_filter_switch.setChecked(True)  # the user action
    assert wait_until(qapp, lambda: view.lp_filter_status_label.text() == "in use (slot 2)")
    assert lp_device.calls == [True]
    # the RPC ran on a worker thread, the outcome landed on the main thread
    assert lp_device.call_threads[0] != threading.main_thread().ident
    assert landed_idents == [threading.main_thread().ident]
    assert view.lp_filter_switch.isChecked()
    assert view.lp_filter_state == LpFilterState(on=True, wheel_position=2)
    assert toasts == []


def test_status_lp_error_toasts_and_reverts(qapp, lp_stub, lp_view, lp_device):
    """A failing set_lp_filter reverts the switch to the last known state
    and reports the error through the toast (show_toast)."""
    view, toasts = lp_view
    assert wait_until(qapp, lambda: view.lp_filter_status_label.text() == "not in use (slot 1)")
    view.lp_filter_switch.setChecked(True)  # switch on first (last known state: on)
    assert wait_until(qapp, lambda: view.lp_filter_status_label.text() == "in use (slot 2)")
    assert view.lp_filter_switch.isChecked()

    lp_device._error = RuntimeError("scope unreachable")
    view.lp_filter_switch.setChecked(False)  # user tries to switch off -> fails
    assert wait_until(qapp, lambda: bool(toasts))
    assert lp_device.calls == [True, False]  # the successful on, then the failed off
    assert "scope unreachable" in toasts[-1]
    # the switch reverted to the last known state (on) and the status shows it
    assert view.lp_filter_switch.isChecked()
    assert view.lp_filter_status_label.text() == "in use (slot 2)"


def test_status_lp_not_idle_error_toasts(qapp, lp_stub, lp_view, lp_device):
    """The idle-only gate (R22f) lives in the facade: a NotIdleError from
    set_lp_filter reverts the switch and toasts the reason."""
    from seestar_controller.qt.scope_panels import LP_BUSY_TOOLTIP

    view, toasts = lp_view
    assert wait_until(qapp, lambda: view.lp_filter_status_label.text() == "not in use (slot 1)")
    lp_device._error = NotIdleError("the LP filter can only be switched while the scope is idle")
    view.lp_filter_switch.setChecked(True)
    assert wait_until(qapp, lambda: bool(toasts))
    assert "idle" in toasts[-1]
    assert not view.lp_filter_switch.isChecked()  # reverted (last known: off)
    assert view.lp_filter_status_label.text() == "not in use (slot 1)"
    # the busy tooltip is what the gating shows while a night runs
    lp_stub.set_snapshot(night_active=True)
    assert not view.lp_filter_switch.isEnabled()
    assert view.lp_filter_switch.toolTip() == LP_BUSY_TOOLTIP


def test_status_lp_switch_gated_when_disconnected(qapp, controller, lp_device):
    """Scope-gating: while the scope is disconnected the switch is disabled
    and the status is unknown; reconnecting re-reads the state."""
    from seestar_controller.qt.viewer import invoke_on_main

    stub = StubObserveController(
        controller, project=object(), status=ConnectionStatus.DISCONNECTED, device=None
    )
    view = ScopeControlsPanel(stub, invoke_on_main=invoke_on_main)
    try:
        assert not view.lp_filter_switch.isEnabled()
        assert view.lp_filter_status_label.text() == "—"
        assert lp_device.reads == 0  # no read attempted while disconnected

        stub.set_connection(ConnectionStatus.CONNECTED, lp_device)
        assert view.lp_filter_switch.isEnabled()
        assert wait_until(qapp, lambda: view.lp_filter_status_label.text() == "not in use (slot 1)")
        assert lp_device.reads >= 1
    finally:
        view.deleteLater()
        pump(qapp)


def test_status_lp_switch_gated_in_offline_mode(lp_view):
    """Offline mode gates the LP filter switch like the night controls
    (disabled + the offline tooltip); ungating re-enables it."""
    view, _toasts = lp_view
    assert view.lp_filter_switch.isEnabled()
    view.set_scope_gated(True)
    assert not view.lp_filter_switch.isEnabled()
    assert view.lp_filter_switch.toolTip() == OFFLINE_SCOPE_TOOLTIP
    view.set_scope_gated(False)
    assert view.lp_filter_switch.isEnabled()


def test_status_lp_switch_gated_while_busy(qapp, lp_stub, lp_view):
    """R22f in the UI: while a night runs (or a stop is in flight) the LP
    switch is disabled with the busy tooltip; idle again re-enables it."""
    from seestar_controller.qt.scope_panels import LP_BUSY_TOOLTIP, LP_FILTER_TOOLTIP

    view, _toasts = lp_view
    assert view.lp_filter_switch.isEnabled()
    assert view.lp_filter_switch.toolTip() == LP_FILTER_TOOLTIP
    lp_stub.set_snapshot(night_active=True, executor_state=ExecutorState.STACKING)
    assert not view.lp_filter_switch.isEnabled()
    assert view.lp_filter_switch.toolTip() == LP_BUSY_TOOLTIP
    lp_stub.set_snapshot(night_active=True, stopping=True)
    assert not view.lp_filter_switch.isEnabled()
    lp_stub.set_snapshot(night_active=False, stopping=False, executor_state=ExecutorState.IDLE)
    assert view.lp_filter_switch.isEnabled()
    assert view.lp_filter_switch.toolTip() == LP_FILTER_TOOLTIP


def test_status_lp_marshal_destroyed_widget(qapp, lp_stub):
    """Regression: an LP worker callback marshalled onto a destroyed widget
    is swallowed by the try/except RuntimeError guard in _marshal."""
    from seestar_controller.qt.viewer import invoke_on_main

    view = ScopeControlsPanel(lp_stub, invoke_on_main=invoke_on_main)
    pump(qapp)
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)  # -> destroyed
    pump(qapp)
    # must not raise even though the C++ widget is gone
    view._marshal(lambda: view.lp_filter_status_label.setText("boom"))
    pump(qapp)


# --- Scope status telemetry + dew-heater power slider (scope-telemetry ticket 01) --


class FakeTelemetryDevice:
    """Duck-typed device facade for the scope-telemetry widget tests — no
    network, no scope: records the calls, serves a crafted telemetry + heater
    state, can fail, and can emit merged telemetry push events (dispatched to
    the registered handlers, like the facade's event merge does)."""

    def __init__(self, *, error: Exception | None = None):
        self._error = error
        self._heater = HeaterState(state=False, value=0.0, is_pwm=True, freq=1000)
        self._telemetry = ScopeTelemetry(
            soc_temp=42.5,
            battery_capacity=88.0,
            battery_temp=23.0,
            charger_status="Discharging",
            charge_online=False,
            is_typec_connected=False,
            is_overtemp=False,
            sensor_temp=31.5,
            balance_angle=1.5,
        )
        self.telemetry_reads = 0
        self.power_calls: list[float] = []
        self.power_threads: list[int] = []
        self.telemetry_handlers: list = []

    def heater_state(self) -> HeaterState:
        if self._error is not None:
            raise self._error
        return self._heater

    def set_dew_heater(self, on: bool) -> HeaterState:
        if self._error is not None:
            raise self._error
        self._heater = HeaterState(
            state=bool(on), value=self._heater.value, is_pwm=True, freq=1000
        )
        return self._heater

    def set_dew_heater_power(self, power: float) -> HeaterState:
        self.power_calls.append(power)
        self.power_threads.append(threading.get_ident())
        if self._error is not None:
            raise self._error
        duty = round(power)
        self._heater = HeaterState(
            state=duty > 0, value=float(duty), is_pwm=True, freq=1000
        )
        return self._heater

    def telemetry(self) -> ScopeTelemetry:
        self.telemetry_reads += 1
        if self._error is not None:
            raise self._error
        return self._telemetry

    def add_telemetry_handler(self, handler) -> None:
        self.telemetry_handlers.append(handler)

    def remove_telemetry_handler(self, handler) -> None:
        if handler in self.telemetry_handlers:
            self.telemetry_handlers.remove(handler)

    def emit_telemetry(self, telemetry: ScopeTelemetry) -> None:
        """Simulate a pushed PiStatus/Temperature/BalanceSensor delta: the
        facade merges it into the cached telemetry (sparse delta) and
        dispatches the MERGED snapshot to the registered handlers."""
        self._telemetry = (
            self._telemetry.merged(telemetry) if self._telemetry is not None else telemetry
        )
        for handler in list(self.telemetry_handlers):
            handler(self._telemetry)


@pytest.fixture()
def telemetry_device():
    return FakeTelemetryDevice()


@pytest.fixture()
def telemetry_stub(controller, telemetry_device):
    """A stub observe controller whose connection carries the fake
    telemetry device."""
    return StubObserveController(controller, project=object(), device=telemetry_device)


@pytest.fixture()
def telemetry_view(qapp, telemetry_stub):
    """A ScopeControlsPanel wired like the app wires it: the zero-timer
    ``invoke_on_main`` and a recording ``show_toast``."""
    from seestar_controller.qt.viewer import invoke_on_main

    toasts: list[str] = []
    view = ScopeControlsPanel(
        telemetry_stub, invoke_on_main=invoke_on_main, show_toast=toasts.append
    )
    yield view, toasts
    view.deleteLater()
    pump(qapp)


def test_status_scope_status_read_back_on_connect(qapp, telemetry_view, telemetry_device):
    """While connected, the view polls the telemetry once (async, off the
    main loop), registers the push-event listener on the device, and shows
    the Scope-status rows + the heater power read-back."""
    view, _toasts = telemetry_view
    assert view.scope_status_group.title() == "Scope status"
    assert view.scope_status_rows()["soc_temp"] in ("—", "42.5 °C")  # read may be in flight
    assert wait_until(qapp, lambda: view.scope_status_rows()["soc_temp"] == "42.5 °C")
    assert view.scope_status_rows() == {
        "soc_temp": "42.5 °C",
        "sensor_temp": "31.5 °C",
        "battery": "88 %",
        "battery_temp": "23.0 °C",
        "charging": "Discharging",
        "tilt": "1.5°",
    }
    assert telemetry_device.telemetry_reads >= 1
    assert view.telemetry is not None and view.telemetry.soc_temp == 42.5
    # the push-event listener is registered on the connected device
    assert len(telemetry_device.telemetry_handlers) == 1
    # the heater read-back landed on the power slider (duty 0 %)
    assert wait_until(qapp, lambda: view.heater_power_value_label.text() == "0 %")
    assert view.heater_power_slider.value() == 0


def test_status_telemetry_push_event_updates_labels(qapp, telemetry_view, telemetry_device):
    """A pushed PiStatus/Temperature/BalanceSensor delta (merged by the
    facade, dispatched on a worker thread) lands on the main thread via
    _marshal and updates the Scope-status rows."""
    view, _toasts = telemetry_view
    assert wait_until(qapp, lambda: view.scope_status_rows()["soc_temp"] == "42.5 °C")

    delta = ScopeTelemetry(
        soc_temp=50.0,
        battery_capacity=70.0,
        charger_status="Charging",
        charge_online=True,
        is_typec_connected=True,
        sensor_temp=36.0,
    )
    # emit from a worker thread, like the transport reader does
    worker = threading.Thread(target=telemetry_device.emit_telemetry, args=(delta,))
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert wait_until(qapp, lambda: view.scope_status_rows()["soc_temp"] == "50.0 °C")
    rows = view.scope_status_rows()
    assert rows["battery"] == "70 %"
    assert rows["charging"] == "Charging (USB-C)"
    assert rows["sensor_temp"] == "36.0 °C"
    # merged: tilt keeps the last known value
    assert rows["tilt"] == "1.5°"


def test_status_heater_power_slider_drives_device_on_worker_thread(
    qapp, telemetry_view, telemetry_device
):
    """Moving the power slider runs ``device.set_dew_heater_power(value)``
    on a worker thread and the read-back lands on the main thread via
    _marshal: slider position, value label, and the on/off switch (60 % ->
    state on) all follow."""
    view, toasts = telemetry_view
    assert wait_until(qapp, lambda: view.heater_power_value_label.text() == "0 %")

    landed_idents: list[int] = []
    original = view._on_heater_power_set

    def spy(*args):
        landed_idents.append(threading.get_ident())
        original(*args)

    view._on_heater_power_set = spy  # looked up at call time inside the worker lambda
    view.heater_power_slider.setValue(60)  # a keyboard-style move (not a drag)
    assert wait_until(qapp, lambda: view.heater_power_value_label.text() == "60 %")
    assert telemetry_device.power_calls == [60]
    # the RPC ran on a worker thread, the outcome landed on the main thread
    assert telemetry_device.power_threads[0] != threading.main_thread().ident
    assert landed_idents == [threading.main_thread().ident]
    assert view.heater_power_slider.value() == 60
    assert view.heater_switch.isChecked()  # 60 % -> heater on
    assert view.heater_state is not None and view.heater_state.value == 60.0
    assert view.heater_status_label.text() == "on"
    assert toasts == []


def test_status_heater_power_error_toasts_and_reverts(qapp, telemetry_view, telemetry_device):
    """A failing set_dew_heater_power reverts the slider to the last known
    duty and reports the error through the toast (show_toast)."""
    view, toasts = telemetry_view
    assert wait_until(qapp, lambda: view.heater_power_value_label.text() == "0 %")
    view.heater_power_slider.setValue(40)  # a known duty first
    assert wait_until(qapp, lambda: view.heater_power_value_label.text() == "40 %")

    telemetry_device._error = RuntimeError("scope unreachable")
    view.heater_power_slider.setValue(80)  # user tries 80 % -> fails
    assert wait_until(qapp, lambda: bool(toasts))
    assert telemetry_device.power_calls == [40, 80]
    assert "dew heater power" in toasts[-1] and "scope unreachable" in toasts[-1]
    # the slider reverted to the last known duty (40 %)
    assert view.heater_power_slider.value() == 40
    assert view.heater_power_value_label.text() == "40 %"


def test_status_telemetry_and_power_gated_when_disconnected(
    qapp, controller, telemetry_device
):
    """Scope-gating: while disconnected the slider is disabled, the status
    rows are unknown and no telemetry is read; reconnecting re-registers the
    listener and re-reads; disconnecting again clears the rows and removes
    the listener."""
    from seestar_controller.qt.viewer import invoke_on_main

    stub = StubObserveController(
        controller, project=object(), status=ConnectionStatus.DISCONNECTED, device=None
    )
    view = ScopeControlsPanel(stub, invoke_on_main=invoke_on_main)
    try:
        assert not view.heater_power_slider.isEnabled()
        assert view.scope_status_rows()["soc_temp"] == "—"
        assert view.heater_power_value_label.text() == "—"
        assert telemetry_device.telemetry_reads == 0  # no read while disconnected
        assert telemetry_device.telemetry_handlers == []

        stub.set_connection(ConnectionStatus.CONNECTED, telemetry_device)
        assert view.heater_power_slider.isEnabled()
        assert wait_until(qapp, lambda: view.scope_status_rows()["soc_temp"] == "42.5 °C")
        assert telemetry_device.telemetry_reads >= 1
        assert len(telemetry_device.telemetry_handlers) == 1

        stub.set_connection(ConnectionStatus.DISCONNECTED, None)
        assert view.scope_status_rows()["soc_temp"] == "—"
        assert view.heater_power_value_label.text() == "—"
        assert telemetry_device.telemetry_handlers == []  # listener removed
        assert not view.heater_power_slider.isEnabled()
    finally:
        view.deleteLater()
        pump(qapp)


def test_status_telemetry_gated_in_offline_mode(telemetry_view):
    """Offline mode gates the dew-heater power slider like the night
    controls (disabled + the offline tooltip); ungating re-enables it."""
    view, _toasts = telemetry_view
    assert view.heater_power_slider.isEnabled()
    view.set_scope_gated(True)
    assert not view.heater_power_slider.isEnabled()
    assert view.heater_power_slider.toolTip() == OFFLINE_SCOPE_TOOLTIP
    view.set_scope_gated(False)
    assert view.heater_power_slider.isEnabled()


def test_status_telemetry_marshal_destroyed_widget_and_listener_teardown(
    qapp, telemetry_stub, telemetry_device
):
    """Regressions for the telemetry callbacks: a callback marshalled from a
    worker thread lands on the main thread, a callback that outlives the
    widget (RuntimeError on the deleted C++ object) is swallowed by the
    try/except RuntimeError guard in _marshal, and destroying the view
    removes the telemetry listener from the device."""
    from seestar_controller.qt.viewer import invoke_on_main

    view = ScopeControlsPanel(telemetry_stub, invoke_on_main=invoke_on_main)
    pump(qapp)
    assert len(telemetry_device.telemetry_handlers) == 1
    assert view._on_state in telemetry_stub.listeners

    # worker-thread regression: _marshal from a worker lands on the main thread
    ran: list[int] = []

    def record() -> None:
        ran.append(threading.get_ident())

    worker = threading.Thread(target=lambda: view._marshal(record))
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive(), "worker thread stuck"
    assert wait_until(qapp, lambda: bool(ran))
    assert ran == [threading.main_thread().ident]

    # teardown: destroyed widget -> controller listener AND device telemetry
    # listener removed
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)  # -> destroyed
    pump(qapp)
    assert view._on_state not in telemetry_stub.listeners
    assert telemetry_device.telemetry_handlers == []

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
    view._marshal(lambda: view._render_telemetry())
    view._marshal(lambda: view._render_heater_power())
    pump(qapp)


# --- qa-smoke issue 04: the Status page refreshes on Connect/Disconnect ----------------
#
# Regression test with the REAL pure controllers (ConnectionController +
# ObserveController) wired to the REAL Device facade against the mock Scope,
# and the StatusView wired like the app wires it (zero-timer
# invoke_on_main with the QApplication context). A Connect must enable the
# page's scope-gated controls WITHOUT any unrelated event (previously the
# controller never listened to the connection, so the page kept its
# pre-connect state); Disconnect must gate them again.


def _mock_scope_device_factory(mock_scope, keypair):
    """A device_factory using the real Device facade against the mock Scope
    (same shape as tests/test_ui_connection.py's helper)."""
    from seestar_controller.link.device import Device
    from seestar_controller.link.resilience import ReconnectPolicy

    private_pem, _public_pem = keypair

    def factory(ip, key_path):
        return Device.connect(
            ip,
            mock_scope.command_port,
            pem=private_pem,
            heartbeat_interval=0.1,
            heartbeat_timeout=0.5,
            request_timeout=2.0,
            reconnect=ReconnectPolicy(base_delay=0.05, cap=0.2),
        )

    return factory


def test_status_page_refreshes_on_connect_disconnect_via_mock_scope(
    qapp, mock_scope, keypair, tmp_path, controller
):
    """qa-smoke issue 04, widget level (Status page): connect to the mock
    scope -> the connection-panel button flips to Disconnect and the scope
    controls enable immediately (heater/LP switches, power slider, telemetry
    timer + status read-backs); disconnect -> gated again (button back to
    Connect, switches disabled, timer stopped, status rows cleared). No
    unrelated event (queue add / project open / manual render) is fired in
    between."""
    from seestar_controller.observing.observe_controller import ObserveController
    from seestar_controller.ui.connection import ConnectionController
    from seestar_controller.ui.notifications import NotificationBus
    from seestar_controller.ui.settings import SettingsController
    from seestar_controller.ui.state import AppState

    state = AppState(tmp_path / "settings.json")
    state.set_setting("scope_ip", "127.0.0.1")
    settings = SettingsController(state)
    connection = ConnectionController(
        settings,
        device_factory=_mock_scope_device_factory(mock_scope, keypair),
        invoke_on_main=invoke_on_main,
    )
    bus = NotificationBus()
    observe_controller = ObserveController(
        connection, controller, bus, invoke_on_main=invoke_on_main
    )
    page = StatusView(
        connection, observe_controller, project=object(), invoke_on_main=invoke_on_main
    )
    controls = page.scope_controls
    panel = page.connection_panel
    try:
        # pre-connect: the scope-gated controls are disabled, the telemetry
        # timer is stopped and the status rows are unknown
        assert panel.button.text() == "Connect"
        assert not controls.heater_switch.isEnabled()
        assert not controls.lp_filter_switch.isEnabled()
        assert not controls.heater_power_slider.isEnabled()
        assert not controls._telemetry_timer.isActive()
        assert set(controls.scope_status_rows().values()) == {"—"}
        assert controls.heater_status_label.text() == "—"

        # Connect to the mock scope — no unrelated event afterwards
        worker = connection.connect()
        assert worker is not None
        assert connection.wait(10)
        assert wait_until(qapp, lambda: connection.status == ConnectionStatus.CONNECTED)
        # the connection event re-emitted the observe state -> the page
        # re-rendered: panel button + scope-gated controls enabled right away
        pump(qapp)
        assert panel.button.text() == "Disconnect"
        assert wait_until(qapp, lambda: controls.heater_switch.isEnabled())
        assert controls.lp_filter_switch.isEnabled()  # scope idle -> not busy-gated
        assert controls.heater_power_slider.isEnabled()
        assert controls._telemetry_timer.isActive()
        # the read-backs refreshed on connect (async worker RPCs, marshalled
        # onto the main thread): telemetry rows + heater status
        assert wait_until(qapp, lambda: controls.scope_status_rows()["soc_temp"] != "—")
        assert wait_until(qapp, lambda: controls.heater_status_label.text() == "off")

        # Disconnect — gated again, still without any unrelated event
        connection.disconnect()
        assert wait_until(qapp, lambda: panel.button.text() == "Connect")
        assert not controls.heater_switch.isEnabled()
        assert not controls.lp_filter_switch.isEnabled()
        assert not controls.heater_power_slider.isEnabled()
        assert not controls._telemetry_timer.isActive()
        assert set(controls.scope_status_rows().values()) == {"—"}
        assert controls.heater_status_label.text() == "—"
    finally:
        connection.disconnect()
        observe_controller.detach()
        page.deleteLater()
        pump(qapp)


# --- qa-smoke issue 05: the 5 s telemetry re-poll timer must not be starved by the
# preview stream, nor touched off the GUI thread --------------------------------------
#
# Regression tests for .scratch/qa-smoke/issues/05-telemetry-poll-timer-starved-by-
# preview-stream.md: QTimer.start() on an ACTIVE timer RESTARTS the countdown, and
# preview frames re-emit the view state at up to DEFAULT_PREVIEW_MAX_FPS (10 Hz),
# so an unconditional start() on every _on_state meant 0 telemetry ticks for as
# long as the preview streamed (measured: 10 Hz emits 12 s -> 0 ticks). The view
# now starts the timer only when it is not already active, and only ever from the
# GUI thread (an off-thread _on_state marshals the timer op through _marshal).


def test_status_telemetry_timer_not_starved_by_fast_state_emissions(
    qapp, telemetry_stub, telemetry_device
):
    """qa-smoke issue 05: with a fast state-emitting fake (emitting faster than
    the 10 Hz preview cap) driving _on_state, the poll timer must still fire
    (ticks > 0 over the interval) and start() must not be called on the active
    timer (spy: exactly one start across all emissions, on the GUI thread)."""
    from seestar_controller.qt.viewer import invoke_on_main

    view = ScopeControlsPanel(telemetry_stub, invoke_on_main=invoke_on_main)
    try:
        pump(qapp)
        assert view._telemetry_timer.isActive()  # connected -> started once
        # shrink the poll interval so the test is fast — the cadence logic is
        # what is under test, not the 5 s constant — and force the timer
        # inactive so the next emission has to start it (once)
        view._telemetry_timer.setInterval(150)
        view._telemetry_timer.stop()
        assert not view._telemetry_timer.isActive()
        ticks: list[int] = []
        view._telemetry_timer.timeout.connect(lambda: ticks.append(1))
        start_threads: list[int] = []
        real_start = view._telemetry_timer.start

        def spy_start(*args, **kwargs):
            start_threads.append(threading.get_ident())
            return real_start(*args, **kwargs)

        view._telemetry_timer.start = spy_start  # instance-level spy (PySide6)
        # emit view states at ~50 Hz (faster than the 10 Hz preview cap) for
        # ~1.2 s, pumping the event loop so timer events get delivered
        # (offscreen there is no real main loop running in tests)
        deadline = time.monotonic() + 1.2
        frames = 0
        while time.monotonic() < deadline:
            telemetry_stub.set_snapshot(frames_stacked=frames)
            frames += 1
            pump(qapp, rounds=2)
            time.sleep(0.02)
        assert frames >= 20  # the fake really emitted fast
        # the timer kept firing despite the emissions (with the old
        # unconditional start() every 20 ms emission restarted the 150 ms
        # countdown -> 0 ticks)
        assert len(ticks) >= 3
        # start() was called exactly once — never on the already-active timer —
        # and on the GUI thread
        assert start_threads == [threading.get_ident()]
        # the ticks really re-polled the device (initial read + tick polls)
        assert telemetry_device.telemetry_reads >= 2
    finally:
        view.deleteLater()
        pump(qapp)


def test_status_telemetry_timer_stopped_on_destroy(qapp, telemetry_stub, telemetry_device):
    """qa-smoke issue 05 (teardown half): destroying the view stops the poll
    timer (isActive() == False) — via the destroyed-signal handler directly,
    and through the real DeferredDelete path (stop spy on the timer)."""
    from seestar_controller.qt.viewer import invoke_on_main

    view = ScopeControlsPanel(telemetry_stub, invoke_on_main=invoke_on_main)
    pump(qapp)
    assert view._telemetry_timer.isActive()
    stop_threads: list[int] = []
    real_stop = view._telemetry_timer.stop

    def spy_stop(*args, **kwargs):
        stop_threads.append(threading.get_ident())
        return real_stop(*args, **kwargs)

    view._telemetry_timer.stop = spy_stop
    # the destroyed-signal handler stops the timer (on the GUI thread)
    view._on_destroyed()
    assert not view._telemetry_timer.isActive()
    assert stop_threads == [threading.get_ident()]
    # the real destroy path runs the same handler (idempotent stop)
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)  # -> destroyed
    pump(qapp)
    assert len(stop_threads) == 2  # _on_destroyed ran again from the destroyed signal


def test_status_telemetry_timer_ops_marshalled_to_gui_thread(
    qapp, telemetry_stub, telemetry_device
):
    """qa-smoke issue 05 (thread half): an off-GUI-thread _on_state must not
    start/stop the QTimer on that thread (Qt: "Timers cannot be started from
    another thread") — the timer op is queued through invoke_on_main and lands
    on the main thread."""
    from seestar_controller.qt.viewer import invoke_on_main

    view = ScopeControlsPanel(telemetry_stub, invoke_on_main=invoke_on_main)
    pump(qapp)
    assert view._telemetry_timer.isActive()
    start_threads: list[int] = []
    stop_threads: list[int] = []
    real_start = view._telemetry_timer.start
    real_stop = view._telemetry_timer.stop

    def spy_start(*args, **kwargs):
        start_threads.append(threading.get_ident())
        return real_start(*args, **kwargs)

    def spy_stop(*args, **kwargs):
        stop_threads.append(threading.get_ident())
        return real_stop(*args, **kwargs)

    view._telemetry_timer.start = spy_start
    view._telemetry_timer.stop = spy_stop

    def emit_from_worker(**changes) -> None:
        worker = threading.Thread(target=lambda: telemetry_stub.set_snapshot(**changes))
        worker.start()
        worker.join(timeout=5)
        assert not worker.is_alive(), "worker thread stuck"

    # off-thread DISCONNECTED emission -> the STOP is marshalled, not run on
    # the worker: the timer stays active until the queued op lands
    emit_from_worker(connected=False)
    assert stop_threads == []
    assert view._telemetry_timer.isActive()
    pump(qapp)
    assert stop_threads == [threading.main_thread().ident]
    assert not view._telemetry_timer.isActive()

    # off-thread CONNECTED emission -> the START likewise lands on the main
    # thread only (the connection facade is swapped in on the main thread so
    # _device() resolves, like a real connection event would)
    telemetry_stub.connection = SimpleNamespace(
        status=ConnectionStatus.CONNECTED, device=telemetry_device
    )
    emit_from_worker(connected=True)
    assert start_threads == []
    assert not view._telemetry_timer.isActive()
    pump(qapp)
    assert start_threads == [threading.main_thread().ident]
    assert view._telemetry_timer.isActive()
    view.deleteLater()
    pump(qapp)
