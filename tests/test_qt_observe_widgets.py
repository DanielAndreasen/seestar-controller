"""Widget-layer tests for the PySide6 Observe view + queue editor
(pyside6-migration ticket 01, porting tests/test_observing_widgets.py) —
these SKIP when PySide6 is not installed (headless CI without the `gui`
extra) via ``pytest.importorskip("PySide6")``, mirroring the gi guard
pattern. When PySide6 IS installed they run headless on the offscreen QPA
platform (``QT_QPA_PLATFORM=offscreen`` from tests/conftest.py).

What is asserted when they run: the
:class:`~seestar_controller.qt.queue_editor.QueueEditor` renders one row
per queued entry (``row_count`` / ``row_label`` matching
``QueueEntry.describe()``), the per-row up/down/duplicate/remove buttons
drive the pure controller's ops and the list re-renders on every queue
event, the Add area adds by name (only after Resolve looked the name up
through an injected fake resolver — the catalog is mocked, never hit; an
unresolved or mismatched name is an inline error that queues nothing) and by
RA/Dec (validated through the real ``catalog.coords`` parsers), with inline
status errors for name+coords together, invalid coordinates, or an unknown
name; and the
:class:`~seestar_controller.qt.observe_view.ObserveView` two-pane layout
(queue editor + night controls on the left, preview + progress on the
right) built against a stub observe controller — the
Start/Pause/Skip/Stop/Park buttons call the controller's passthroughs (with
an inline error when start fails), ObserveViewState snapshots re-render the
progress rows / preview / button sensitivity, a stale open session opens
the resume/close dialog, and a preview frame lands in the preview image.
ui-layout ticket 02: the live preview, the dew-heater / LP-filter toggles +
power slider, the "Scope status" telemetry and the "Weather" readout moved
OFF this page ONTO the Status page — they are covered in
``tests/test_qt_status_widgets.py`` (the widgets now live in
:mod:`seestar_controller.qt.scope_panels`, composed by
:mod:`seestar_controller.qt.status_view`). This file keeps the queue editor
and the Observe view's queue / planning / night-control / progress coverage,
plus the mock-scope connect/disconnect gating regression for the night
controls.
"""

import dataclasses
import time
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication
from test_qt_enhance_widgets import pump

from seestar_controller.catalog.coords import J2000Coord
from seestar_controller.catalog.simbad import NameNotFoundError
from seestar_controller.link.image import Frame
from seestar_controller.link.preview import PreviewFrame, decode_payload
from seestar_controller.observing import (
    EVENT_ADDED,
    ExecutorState,
    ObserveStateError,
    ObserveViewState,
    PlanQueueController,
    QueueEntry,
    StaleSessionError,
)
from seestar_controller.store.sessions import Session
from seestar_controller.ui.connection import ConnectionStatus

COORD_A = J2000Coord(ra_deg=83.8215, dec_deg=-5.39114)  # ~ M 42
COORD_B = J2000Coord(ra_deg=10.68, dec_deg=41.27)  # ~ M 31


def fake_resolver(mapping):
    """A fake catalog resolver: name -> J2000Coord; unknown names raise."""

    def resolver(name):
        if name not in mapping:
            raise NameNotFoundError(f"SIMBAD has no object named {name!r}")
        return mapping[name]

    return resolver


@pytest.fixture(scope="session")
def qapp():
    """One QApplication for the whole session (offscreen via conftest)."""
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def controller():
    """A PlanQueueController with a MOCKED catalog resolver (no network)."""
    return PlanQueueController(resolver=fake_resolver({"M 42": COORD_A, "M 31": COORD_B}))


@pytest.fixture()
def editor(qapp, controller):
    from seestar_controller.qt.queue_editor import QueueEditor

    w = QueueEditor(controller)
    yield w
    w.deleteLater()


# --- queue editor ---------------------------------------------------------------


def test_editor_renders_entries(controller, editor):
    assert editor.controller is controller
    assert editor.row_count() == 0
    controller.add_by_name("M 42", exposure_s=30, gain=80)
    controller.add_by_coords("10.68", "41.27", mosaic=(2.0, 1.0))
    assert editor.row_count() == 2
    assert editor.row_label(0) == controller[0].describe()
    assert editor.row_label(0).startswith("M 42 (unresolved) | no mosaic | 30 s | gain 80")
    assert editor.row_label(1).startswith("RA 10.6800h Dec +41.2700° | mosaic 2°×1° | 10 s | gain 50")


def test_editor_rerenders_on_external_queue_changes(controller, editor):
    """The editor is a controller listener: changes from anywhere re-render."""
    controller.add_by_name("A")
    assert editor.row_count() == 1
    controller.queue.add(QueueEntry(name="B"))  # direct queue op, still an event
    assert editor.row_count() == 2
    controller.clear()
    assert editor.row_count() == 0


def test_row_buttons_drive_controller_ops(controller, editor):
    controller.add_by_name("A")
    controller.add_by_name("B")
    controller.add_by_name("C")
    assert editor.row_count() == 3
    seen = []
    controller.add_listener(seen.append)

    editor.click_row_button(1, "up")  # B above A
    assert [e.name for e in controller.entries] == ["B", "A", "C"]
    assert editor.row_label(0).startswith("B")
    assert seen[-1].kind == "moved"

    editor.click_row_button(0, "down")  # B back below A
    assert [e.name for e in controller.entries] == ["A", "B", "C"]

    editor.click_row_button(0, "duplicate")  # A A B C
    assert [e.name for e in controller.entries] == ["A", "A", "B", "C"]
    assert editor.row_count() == 4
    assert seen[-1].kind == "duplicated"

    editor.click_row_button(1, "remove")  # A B C
    assert [e.name for e in controller.entries] == ["A", "B", "C"]
    assert editor.row_count() == 3
    assert seen[-1].kind == "removed"
    assert [e.kind for e in seen] == ["moved", "moved", "duplicated", "removed"]


def test_add_by_name_requires_a_successful_resolve(controller, editor):
    # Add with a name that was never resolved: inline "resolve first" error,
    # nothing queued (ticket 06)
    editor.name_entry.setText("M 42")
    editor.exposure_spin.setValue(30)
    editor.gain_spin.setValue(80)
    editor.add_button.click()
    assert editor.row_count() == 0
    assert "resolve" in editor.status_label.text()
    assert editor.status_kind == "error"

    # Resolve looks the name up via the (mocked) catalog and shows the coord
    editor.resolve_button.click()
    status = editor.status_label.text()
    assert "M 42" in status and "RA 5.5881h" in status and "-5.3911" in status
    assert editor.status_kind == "success"

    # Add now stores the RESOLVED entry (name + coord)
    editor.add_button.click()
    assert editor.row_count() == 1
    resolved = controller[0]
    assert resolved.name == "M 42" and resolved.coord == COORD_A
    assert resolved.exposure_s == 30.0 and resolved.gain == 80
    assert editor.row_label(0).startswith("M 42 (RA 5.5881h Dec -5.3911°)")
    assert editor.name_entry.text() == ""  # fields cleared after a successful add


def test_resolve_button_shows_inline_error_for_unknown_name(controller, editor):
    editor.name_entry.setText("NO SUCH OBJECT")
    editor.resolve_button.click()
    status = editor.status_label.text()
    assert "NO SUCH OBJECT" in status and "NameNotFoundError" in status
    assert editor.status_kind == "error"
    assert editor.row_count() == 0  # nothing added
    assert editor._resolved is None  # the failed resolve cleared the resolution

    # after a failed resolve, Add with the name errors ("resolve first")
    editor.add_button.click()
    assert editor.row_count() == 0
    assert "resolve" in editor.status_label.text()
    assert editor.status_kind == "error"

    # an empty name is an inline error too
    editor.name_entry.setText("   ")
    editor.resolve_button.click()
    assert editor.status_kind == "error"
    assert editor.row_count() == 0


def test_add_with_a_name_different_from_the_resolved_one_errors(controller, editor):
    """A resolution only counts for the exact name it was resolved for."""
    editor.name_entry.setText("M 42")
    editor.resolve_button.click()
    assert "RA 5.5881h" in editor.status_label.text()

    editor.name_entry.setText("M 31")  # name mismatch, no new Resolve
    editor.add_button.click()
    assert editor.row_count() == 0
    assert "resolve" in editor.status_label.text()
    assert editor.status_kind == "error"
    assert controller.entries == ()

    # resolving the new name properly, then Add queues M 31 with its own coord
    editor.resolve_button.click()
    editor.add_button.click()
    assert len(controller) == 1
    assert controller[0].name == "M 31" and controller[0].coord == COORD_B


def test_quick_resolve_then_add_never_queues_the_stale_target(qapp):
    """The acceptance scenario of ticket 06: resolve a target, then
    re-Resolve another name and click Add while the (slow) lookup is still
    in flight — the stale resolution must already be invalidated."""
    from seestar_controller.qt.queue_editor import QueueEditor

    in_flight: dict[str, Any] = {}

    def slow_resolver(mapping):
        def resolver(name):
            # mid-lookup: capture the editor state and simulate the user
            # clicking Add while the resolve is in flight
            in_flight["resolved"] = editor._resolved
            in_flight["resolving"] = editor._resolving
            in_flight["add_enabled"] = editor.add_button.isEnabled()
            in_flight["status"] = editor.status_label.text()
            editor.add_button.click()
            in_flight["rows_after_add"] = editor.row_count()
            in_flight["add_status"] = editor.status_label.text()
            if name not in mapping:
                raise NameNotFoundError(f"SIMBAD has no object named {name!r}")
            return mapping[name]

        return resolver

    controller = PlanQueueController(
        resolver=slow_resolver({"M 42": COORD_A, "M 31": COORD_B})
    )
    editor = QueueEditor(controller)

    # resolve the first target (the in-flight Add is rejected there too)
    editor.name_entry.setText("M 42")
    editor.resolve_button.click()
    assert editor.row_count() == 0
    assert editor.add_button.isEnabled()  # gate released after the lookup

    # re-Resolve another name; the Add click lands mid-lookup this time
    editor.name_entry.setText("M 31")
    editor.resolve_button.click()
    assert in_flight["resolved"] is None  # stale resolution already cleared
    assert in_flight["resolving"] is True
    assert in_flight["add_enabled"] is False  # Add gated while resolving
    assert "resolving" in in_flight["status"]
    assert in_flight["rows_after_add"] == 0  # the quick Add queued nothing
    assert "resolving" in in_flight["add_status"]
    assert controller.entries == ()

    # the lookup finished: Add now queues the NEW target, never the old one
    assert editor.add_button.isEnabled()
    editor.add_button.click()
    assert len(controller) == 1
    assert controller[0].name == "M 31" and controller[0].coord == COORD_B
    assert editor.row_label(0).startswith("M 31 (RA 0.7120h Dec +41.2700°)")
    editor.deleteLater()


def test_add_by_coords_valid_and_invalid(controller, editor):
    editor.ra_entry.setText("5h35m17.3s")
    editor.dec_entry.setText("-05°23′28″")
    editor.mosaic_switch.setChecked(True)
    editor.pan_spin.setValue(2.0)
    editor.tilt_spin.setValue(1.0)
    editor.add_button.click()
    assert editor.row_count() == 1
    entry = controller[0]
    assert entry.name is None and entry.coord is not None
    assert entry.coord.ra_deg == pytest.approx((5 + 35 / 60 + 17.3 / 3600) * 15.0)
    assert entry.coord.dec_deg == pytest.approx(-(5 + 23 / 60 + 28 / 3600))
    assert entry.mosaic == (2.0, 1.0)
    assert "added RA" in editor.status_label.text()

    # invalid coordinates: inline error, nothing added
    editor.ra_entry.setText("abc")
    editor.dec_entry.setText("0")
    editor.add_button.click()
    assert editor.row_count() == 1
    assert "invalid coordinates" in editor.status_label.text()
    assert editor.status_kind == "error"

    # RA without Dec: inline error, nothing added
    editor.ra_entry.setText("5.5")
    editor.dec_entry.setText("")
    editor.add_button.click()
    assert editor.row_count() == 1
    assert "together" in editor.status_label.text()


def test_add_rejects_name_and_coords_together(controller, editor):
    editor.name_entry.setText("M 42")
    editor.ra_entry.setText("5.5")
    editor.dec_entry.setText("0")
    editor.add_button.click()
    assert editor.row_count() == 0
    assert "not both" in editor.status_label.text()
    assert editor.status_kind == "error"


def test_add_with_nothing_entered_is_an_inline_error(editor):
    editor.add_button.click()
    assert editor.row_count() == 0
    assert "name or RA/Dec" in editor.status_label.text()
    assert editor.status_kind == "error"


def test_mosaic_switch_enables_pan_tilt_spins(editor):
    assert not editor.pan_spin.isEnabled()
    assert not editor.tilt_spin.isEnabled()
    editor.mosaic_switch.setChecked(True)
    assert editor.pan_spin.isEnabled() and editor.tilt_spin.isEnabled()
    editor.mosaic_switch.setChecked(False)
    assert not editor.pan_spin.isEnabled()


def test_editor_events_flow_to_controller_listeners(controller, editor):
    seen = []
    controller.add_listener(seen.append)
    editor.name_entry.setText("M 42")
    editor.resolve_button.click()
    editor.add_button.click()
    assert [e.kind for e in seen] == [EVENT_ADDED]
    assert seen[0].entry is controller[0]


# --- Observe view -----------------------------------------------------------------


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


def preview_frame(frame_id: int = 1, width: int = 8, height: int = 6) -> PreviewFrame:
    """A small decoded preview frame (grayscale raw wire frame)."""
    size = width * height
    payload = bytes([frame_id % 256]) * size
    frame = Frame(code=0, id=frame_id, width=width, height=height, size=size, payload=payload)
    return PreviewFrame(
        source="tele", image=decode_payload(frame), frame=frame, timestamp=0.0
    )


class StubObserveController:
    """Duck-typed ObserveController for widget tests — records the calls,
    serves crafted snapshots."""

    def __init__(
        self,
        queue_controller,
        *,
        status=ConnectionStatus.CONNECTED,
        project=None,
        device=None,
    ):
        self._queue_controller = queue_controller
        self.connection = SimpleNamespace(status=status, device=device)
        self.project = project
        self._snapshot = ObserveViewState(
            executor_state=ExecutorState.IDLE,
            queue_index=None,
            entry=None,
            frames_stacked=0,
            elapsed_s=0.0,
            error=None,
            session=None,
            queue_entries=queue_controller.entries,
            preview_frame=None,
            preview_running=False,
            night_active=False,
            connected=status == ConnectionStatus.CONNECTED,
        )
        self.listeners: list = []
        self.calls: list = []
        self.start_error: Exception | None = None
        self.park_error: Exception | None = None
        self.capture = None

    @property
    def queue_controller(self):
        return self._queue_controller

    @property
    def snapshot(self):
        return self._snapshot

    def set_snapshot(self, **changes):
        """Replace the snapshot and notify the view listeners."""
        self._snapshot = dataclasses.replace(self._snapshot, **changes)
        for listener in list(self.listeners):
            listener(self._snapshot)

    def set_connection(self, status, device=None):
        """Mutate the connection (test hook) and re-notify the listeners —
        the re-emitted snapshot carries the new ``connected`` flag, like the
        real controller does on a connection event (qa-smoke issue 04)."""
        self.connection = SimpleNamespace(status=status, device=device)
        self.set_snapshot(connected=status == ConnectionStatus.CONNECTED)

    def add_listener(self, listener):
        self.listeners.append(listener)
        return listener

    def remove_listener(self, listener):
        if listener in self.listeners:
            self.listeners.remove(listener)

    def start_night(self, project=None, **kwargs):
        self.calls.append(("start_night", project, kwargs))
        if self.start_error is not None:
            raise self.start_error
        return SimpleNamespace()

    def resume_stale_session(self, project=None, session_id=None, **kwargs):
        self.calls.append(("resume_stale_session", project, session_id, kwargs))
        if self.start_error is not None:
            raise self.start_error
        return SimpleNamespace()

    def close_and_start_new(self, project=None, session_id=None, **kwargs):
        self.calls.append(("close_and_start_new", project, session_id, kwargs))
        if self.start_error is not None:
            raise self.start_error
        return SimpleNamespace()

    def pause(self):
        self.calls.append(("pause",))

    def resume(self):
        self.calls.append(("resume",))

    def skip(self):
        self.calls.append(("skip",))

    def stop(self):
        self.calls.append(("stop",))
        # a stop on an active night marks the snapshot ``stopping`` right away
        if self._snapshot.night_active:
            self.set_snapshot(stopping=True)

    def park(self):
        self.calls.append(("park",))
        if self.park_error is not None:
            raise self.park_error


@pytest.fixture()
def observe_stub(controller):
    return StubObserveController(controller, project=object())


@pytest.fixture()
def observe_view(qapp, controller, observe_stub):
    from seestar_controller.qt.observe_view import ObserveView

    view = ObserveView(observe_stub)
    yield view
    view.deleteLater()


def test_observe_view_two_pane_layout(controller, observe_stub, observe_view):
    widget = observe_view
    assert widget.controller is observe_stub
    assert widget.queue_controller is controller
    assert widget.queue_editor.controller is controller
    # two panes: editor + plan + controls | night progress (ui-layout ticket
    # 02: the live preview moved to the Status page — Status only)
    assert widget.splitter.count() == 2
    assert not hasattr(widget, "preview_stack")
    for name in ("start_button", "pause_button", "skip_button", "stop_button", "park_button"):
        assert getattr(widget, name) is not None
    assert set(widget.row_subtitles()) == {
        "target",
        "state",
        "frames",
        "elapsed",
        "queue",
        "session",
    }


def test_observe_view_buttons_call_controller_passthroughs(observe_stub, observe_view):
    observe_view.start_button.click()
    assert observe_stub.calls[0][0] == "start_night"
    assert "night running" in observe_view.status_label.text()

    observe_stub.set_snapshot(night_active=True)
    observe_view.pause_button.click()
    assert ("pause",) in observe_stub.calls
    observe_stub.set_snapshot(executor_state=ExecutorState.PAUSED)
    assert observe_view.pause_button.text() == "Resume"
    observe_view.pause_button.click()
    assert ("resume",) in observe_stub.calls

    observe_view.skip_button.click()
    assert ("skip",) in observe_stub.calls
    observe_view.park_button.click()
    assert ("park",) in observe_stub.calls
    assert observe_view.status_label.text() == "scope parked"
    observe_view.stop_button.click()
    assert ("stop",) in observe_stub.calls


def test_observe_view_start_error_is_inline(observe_stub, observe_view):
    observe_stub.start_error = ObserveStateError("not connected")
    observe_view.start_button.click()
    assert "not connected" in observe_view.status_label.text()
    assert observe_view.status_label.property("error") is True


def test_observe_view_park_error_is_inline(observe_stub, observe_view):
    observe_stub.park_error = ObserveStateError("scope is not connected")
    observe_view.park_button.click()
    assert "scope is not connected" in observe_view.status_label.text()
    assert observe_view.status_label.property("error") is True


def test_observe_view_snapshot_rerenders_rows_and_buttons(observe_stub, observe_view, controller):
    controller.add_by_name("M 42")
    entry = controller[0]
    observe_stub.set_snapshot(
        executor_state=ExecutorState.STACKING,
        queue_index=0,
        entry=entry,
        frames_stacked=7,
        elapsed_s=65.0,
        session="20261120T220000000000Z",
        queue_entries=controller.entries,
        night_active=True,
    )
    rows = observe_view.row_subtitles()
    assert "M 42" in rows["target"]
    assert rows["state"] == "stacking"
    assert rows["frames"] == "7"
    assert rows["elapsed"] == "65 s"
    assert rows["queue"] == "1 / 1"
    assert rows["session"] == "20261120T220000000000Z"
    # night active -> pause/skip/stop enabled, start disabled
    assert not observe_view.start_button.isEnabled()
    assert observe_view.pause_button.isEnabled()
    assert observe_view.skip_button.isEnabled()
    assert observe_view.stop_button.isEnabled()
    assert observe_view.park_button.isEnabled()


def test_observe_view_stopping_gates_night_controls(observe_stub, observe_view):
    observe_stub.set_snapshot(night_active=True)
    assert observe_view.stop_button.isEnabled()
    observe_view.stop_button.click()  # the stub marks stopping on an active night
    assert ("stop",) in observe_stub.calls
    from seestar_controller.qt.observe_view import STOPPING_STATUS_TEXT

    assert observe_view.status_label.text() == STOPPING_STATUS_TEXT
    assert not observe_view.stop_button.isEnabled()
    assert not observe_view.start_button.isEnabled()
    # terminal snapshot re-enables
    observe_stub.set_snapshot(
        night_active=False, stopping=False, executor_state=ExecutorState.DONE
    )
    assert observe_view.status_label.text() == "night done"


STALE_SESSION = Session(
    id="20261120T220000000000Z",
    started_at="2026-11-20T22:00:00+00:00",
    ended_at=None,
)


def _dialog_button(dialog, text):
    from PySide6.QtWidgets import QPushButton

    for button in dialog.findChildren(QPushButton):
        if button.text() == text:
            return button
    raise AssertionError(f"no button {text!r} in the stale dialog")


def test_observe_view_stale_session_opens_resume_close_dialog(qapp, controller, observe_stub, observe_view):
    observe_stub.start_error = StaleSessionError(STALE_SESSION)
    observe_view.start_button.click()
    qapp.processEvents()  # the invoke_on_main marshalling lands
    dialog = observe_view.stale_dialog
    assert dialog is not None
    observe_stub.start_error = None  # the resume itself succeeds now
    # Resume calls the controller's resume_stale_session
    _dialog_button(dialog, "Resume").click()
    assert any(c[0] == "resume_stale_session" for c in observe_stub.calls)
    assert "resumed session" in observe_view.status_label.text()


def test_observe_view_stale_session_close_and_start_new(qapp, controller, observe_stub, observe_view):
    observe_stub.start_error = StaleSessionError(STALE_SESSION)
    observe_view.start_button.click()
    qapp.processEvents()
    dialog = observe_view.stale_dialog
    assert dialog is not None
    observe_stub.start_error = None  # the close-and-start-new itself succeeds now
    _dialog_button(dialog, "Close and start new").click()
    assert any(c[0] == "close_and_start_new" for c in observe_stub.calls)


def test_observe_view_log_button_without_capture_shows_status(observe_view):
    observe_view.log_button.click()
    assert "no session yet" in observe_view.status_label.text()
    assert observe_view.log_dialog is None


# --- dew-heater switch + status (dew-heater-control ticket 01) -------------------


class FakeHeaterDevice:
    """Duck-typed device facade for the dew-heater widget tests — no network,
    no scope: records the calls, serves a crafted heater state, can fail."""

    def __init__(self, *, on: bool = False, error: Exception | None = None):
        self._on = on


# --- qa-smoke issue 04 (trimmed): the night controls refresh on Connect/Disconnect ----
#
# The full scope-control version of this regression (heater/LP switches,
# telemetry timer + read-backs) moved with the widgets to the Status page —
# see tests/test_qt_status_widgets.py. This one keeps the Observe page's own
# gating covered: the REAL pure controllers against the mock Scope, the
# ObserveView wired like the app wires it.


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


def test_observe_view_night_controls_refresh_on_connect_disconnect_via_mock_scope(
    qapp, mock_scope, keypair, tmp_path, controller
):
    """qa-smoke issue 04, widget level (Observe page): connect to the mock
    scope -> the Start/Park night controls enable immediately (the Run-plan
    button too, with one runnable job queued); disconnect -> gated again.
    No unrelated event is fired in between."""
    from seestar_controller.observing.observe_controller import ObserveController
    from seestar_controller.qt.observe_view import ObserveView
    from seestar_controller.qt.viewer import invoke_on_main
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
    # one runnable job so the Run-plan button has something to run
    controller.add_entry(QueueEntry(coord=COORD_A))
    observe_controller = ObserveController(
        connection, controller, bus, invoke_on_main=invoke_on_main
    )
    view = ObserveView(observe_controller, project=object(), invoke_on_main=invoke_on_main)
    try:
        # pre-connect: every scope-gated night control is disabled
        assert not view.start_button.isEnabled()
        assert not view.park_button.isEnabled()
        assert not view.run_plan_button.isEnabled()

        # Connect to the mock scope — no unrelated event afterwards
        worker = connection.connect()
        assert worker is not None
        assert connection.wait(10)
        assert wait_until(qapp, lambda: connection.status == ConnectionStatus.CONNECTED)
        # the connection event re-emitted the observe state -> the view
        # re-rendered: scope-gated controls enabled right away
        assert wait_until(qapp, lambda: view.start_button.isEnabled())
        assert view.park_button.isEnabled()
        assert view.run_plan_button.isEnabled()

        # Disconnect — gated again, still without any unrelated event
        connection.disconnect()
        assert wait_until(qapp, lambda: not view.start_button.isEnabled())
        assert not view.park_button.isEnabled()
        assert not view.run_plan_button.isEnabled()
    finally:
        connection.disconnect()
        observe_controller.detach()
        view.deleteLater()
        pump(qapp)
