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
The dew-heater switch (dew-heater-control ticket 01) is covered too: the
heater state is read back once per connection on a worker thread and
marshalled onto the main thread, flipping the switch runs
``device.set_dew_heater`` on a worker thread with the outcome landed via
``_marshal``, a failing RPC reverts the switch and toasts the error, the
switch is scope-gated (disabled while disconnected / offline), and the
worker-thread / destroyed-widget / listener-teardown regressions hold.
The LP filter (dual-band) toggle (lp-filter-toggle ticket 01) is covered the
same way, next to the dew-heater switch: the in-use status is read back once
per connection on a worker thread, flipping the switch runs
``device.set_lp_filter`` on a worker thread with the outcome landed via
``_marshal``, errors (incl. the idle-only NotIdleError, R22f) revert the
switch and toast, and the switch is gated while disconnected / offline /
busy.
The scope-telemetry ticket 01 is covered the same way: the "Scope status"
area is read back once per connection on a worker thread (and re-polled by a
timer), the pushed PiStatus / Temperature / BalanceSensor deltas merged by
the facade land on the main thread via ``_marshal``, the dew-heater power
slider next to the on/off switch runs ``device.set_dew_heater_power`` on a
worker thread with the read-back duty landed on the slider, errors revert
the slider and toast, everything is gated while disconnected / offline, and
the worker-thread / destroyed-widget / listener-teardown regressions hold
(the telemetry listener is removed from the device on destroy).
"""

import dataclasses
import threading
import time
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication
from test_qt_enhance_widgets import pump

from seestar_controller.catalog.coords import J2000Coord
from seestar_controller.catalog.simbad import NameNotFoundError
from seestar_controller.link.device import (
    HeaterState,
    LpFilterState,
    NotIdleError,
    ScopeTelemetry,
)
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
from seestar_controller.ui.mode import OFFLINE_SCOPE_TOOLTIP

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
    # two panes: editor + controls | preview + progress
    assert widget.splitter.count() == 2
    assert widget.preview_image is not None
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
    # placeholder shown initially (no preview frame yet)
    assert widget.preview_stack.currentWidget() is widget.preview_placeholder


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


def test_observe_view_preview_frame_lands_in_the_image(observe_stub, observe_view):
    observe_stub.set_snapshot(preview_frame=preview_frame(frame_id=5))
    assert observe_view.preview_image.pixmap() is not None
    assert not observe_view.preview_image.pixmap().isNull()
    assert observe_view.preview_stack.currentWidget() is observe_view.preview_image
    assert "tele frame #5" in observe_view.preview_label.text()
    assert "8×6" in observe_view.preview_label.text()


def test_observe_view_shows_first_sub_fallback_then_live_takes_over(observe_stub, observe_view):
    """Port of the observing-ticket-08 widget test (removed with the GTK
    layer): with no live frame yet, the stored first sub of the session is
    the preview fallback; the live preview takes over once it streams, and
    the placeholder returns when neither exists."""
    from seestar_controller.observing import FirstSubFrame

    image = np.arange(6 * 8, dtype=np.uint8).reshape(6, 8) * 30
    first_sub = FirstSubFrame(frame_id=3, path="subs/sess-1/2461365.416668.fits", image=image)

    # no live frame yet: the stored first sub is the preview fallback
    observe_stub.set_snapshot(first_sub_frame=first_sub)
    assert observe_view.preview_image.pixmap() is not None
    assert not observe_view.preview_image.pixmap().isNull()
    assert observe_view.preview_stack.currentWidget() is observe_view.preview_image
    assert "first sub frame #3" in observe_view.preview_label.text()
    assert "8×6" in observe_view.preview_label.text()

    # the live preview stream takes over once it emits a frame
    observe_stub.set_snapshot(preview_frame=preview_frame(9, width=8, height=6))
    assert "tele frame #9" in observe_view.preview_label.text()
    assert observe_view.preview_stack.currentWidget() is observe_view.preview_image

    # and back to the fallback when the live frame is gone again
    observe_stub.set_snapshot(preview_frame=None)
    assert "first sub frame #3" in observe_view.preview_label.text()
    assert observe_view.preview_stack.currentWidget() is observe_view.preview_image

    # with neither a live frame nor a stored sub: the placeholder is back
    observe_stub.set_snapshot(first_sub_frame=None)
    assert observe_view.preview_stack.currentWidget() is not observe_view.preview_image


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
    """An ObserveView wired like the app wires it: the zero-timer
    ``invoke_on_main`` (worker callbacks land on the main thread while
    pumping) and a recording ``show_toast``."""
    from seestar_controller.qt.observe_view import ObserveView
    from seestar_controller.qt.viewer import invoke_on_main

    toasts: list[str] = []
    view = ObserveView(
        heater_stub, invoke_on_main=invoke_on_main, show_toast=toasts.append
    )
    yield view, toasts
    view.deleteLater()
    pump(qapp)


def test_observe_view_heater_state_read_back_on_connect(qapp, heater_stub, heater_view, heater_device):
    """While connected, the view reads the heater state once (async, off the
    main loop) and shows it: switch position + status label."""
    view, _toasts = heater_view
    assert view.heater_switch.isEnabled()  # connected -> scope-gated open
    assert view.heater_status_label.text() in ("—", "off")  # read may still be in flight
    assert wait_until(qapp, lambda: view.heater_status_label.text() == "off")
    assert heater_device.reads >= 1
    assert not view.heater_switch.isChecked()
    assert view.heater_state == HeaterState(state=False, value=0.0, is_pwm=True, freq=1000)


def test_observe_view_heater_toggle_drives_device_on_worker_thread(qapp, heater_stub, heater_view, heater_device):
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


def test_observe_view_heater_error_toasts_and_reverts(qapp, heater_stub, heater_view, heater_device):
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


def test_observe_view_heater_switch_gated_when_disconnected(qapp, controller, heater_device):
    """Scope-gating: while the scope is disconnected the switch is disabled
    and the status is unknown; reconnecting re-reads the state."""
    from seestar_controller.qt.observe_view import ObserveView
    from seestar_controller.qt.viewer import invoke_on_main

    stub = StubObserveController(
        controller, project=object(), status=ConnectionStatus.DISCONNECTED, device=None
    )
    view = ObserveView(stub, invoke_on_main=invoke_on_main)  # ty: ignore[invalid-argument-type]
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


def test_observe_view_heater_switch_gated_in_offline_mode(heater_view):
    """Offline mode gates the dew-heater switch like the night controls
    (disabled + the offline tooltip); ungating re-enables it."""
    view, _toasts = heater_view
    assert view.heater_switch.isEnabled()
    view.set_scope_gated(True)
    assert not view.heater_switch.isEnabled()
    assert view.heater_switch.toolTip() == OFFLINE_SCOPE_TOOLTIP
    view.set_scope_gated(False)
    assert view.heater_switch.isEnabled()


def test_observe_view_heater_marshal_worker_thread_and_destroyed_widget(qapp, controller, heater_stub):
    """Regression tests for the heater worker callbacks: a callback
    marshalled from a worker thread lands on the main thread, a callback
    that outlives the widget (RuntimeError on the deleted C++ object) is
    swallowed by the ``try/except RuntimeError`` guard in ``_marshal``, and
    destroying the view removes its controller listener."""
    from seestar_controller.qt.observe_view import ObserveView
    from seestar_controller.qt.viewer import invoke_on_main

    view = ObserveView(heater_stub, invoke_on_main=invoke_on_main)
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
    """An ObserveView wired like the app wires it: the zero-timer
    ``invoke_on_main`` and a recording ``show_toast``."""
    from seestar_controller.qt.observe_view import ObserveView
    from seestar_controller.qt.viewer import invoke_on_main

    toasts: list[str] = []
    view = ObserveView(lp_stub, invoke_on_main=invoke_on_main, show_toast=toasts.append)
    yield view, toasts
    view.deleteLater()
    pump(qapp)


def test_observe_view_lp_state_read_back_on_connect(qapp, lp_stub, lp_view, lp_device):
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


def test_observe_view_lp_toggle_drives_device_on_worker_thread(qapp, lp_stub, lp_view, lp_device):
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


def test_observe_view_lp_error_toasts_and_reverts(qapp, lp_stub, lp_view, lp_device):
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


def test_observe_view_lp_not_idle_error_toasts(qapp, lp_stub, lp_view, lp_device):
    """The idle-only gate (R22f) lives in the facade: a NotIdleError from
    set_lp_filter reverts the switch and toasts the reason."""
    from seestar_controller.qt.observe_view import LP_BUSY_TOOLTIP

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


def test_observe_view_lp_switch_gated_when_disconnected(qapp, controller, lp_device):
    """Scope-gating: while the scope is disconnected the switch is disabled
    and the status is unknown; reconnecting re-reads the state."""
    from seestar_controller.qt.observe_view import ObserveView
    from seestar_controller.qt.viewer import invoke_on_main

    stub = StubObserveController(
        controller, project=object(), status=ConnectionStatus.DISCONNECTED, device=None
    )
    view = ObserveView(stub, invoke_on_main=invoke_on_main)  # ty: ignore[invalid-argument-type]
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


def test_observe_view_lp_switch_gated_in_offline_mode(lp_view):
    """Offline mode gates the LP filter switch like the night controls
    (disabled + the offline tooltip); ungating re-enables it."""
    view, _toasts = lp_view
    assert view.lp_filter_switch.isEnabled()
    view.set_scope_gated(True)
    assert not view.lp_filter_switch.isEnabled()
    assert view.lp_filter_switch.toolTip() == OFFLINE_SCOPE_TOOLTIP
    view.set_scope_gated(False)
    assert view.lp_filter_switch.isEnabled()


def test_observe_view_lp_switch_gated_while_busy(qapp, lp_stub, lp_view):
    """R22f in the UI: while a night runs (or a stop is in flight) the LP
    switch is disabled with the busy tooltip; idle again re-enables it."""
    from seestar_controller.qt.observe_view import LP_BUSY_TOOLTIP, LP_FILTER_TOOLTIP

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


def test_observe_view_lp_marshal_destroyed_widget(qapp, lp_stub):
    """Regression: an LP worker callback marshalled onto a destroyed widget
    is swallowed by the try/except RuntimeError guard in _marshal."""
    from seestar_controller.qt.observe_view import ObserveView
    from seestar_controller.qt.viewer import invoke_on_main

    view = ObserveView(lp_stub, invoke_on_main=invoke_on_main)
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
    """An ObserveView wired like the app wires it: the zero-timer
    ``invoke_on_main`` and a recording ``show_toast``."""
    from seestar_controller.qt.observe_view import ObserveView
    from seestar_controller.qt.viewer import invoke_on_main

    toasts: list[str] = []
    view = ObserveView(
        telemetry_stub, invoke_on_main=invoke_on_main, show_toast=toasts.append
    )
    yield view, toasts
    view.deleteLater()
    pump(qapp)


def test_observe_view_scope_status_read_back_on_connect(qapp, telemetry_view, telemetry_device):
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


def test_observe_view_telemetry_push_event_updates_labels(qapp, telemetry_view, telemetry_device):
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


def test_observe_view_heater_power_slider_drives_device_on_worker_thread(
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


def test_observe_view_heater_power_error_toasts_and_reverts(qapp, telemetry_view, telemetry_device):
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


def test_observe_view_telemetry_and_power_gated_when_disconnected(
    qapp, controller, telemetry_device
):
    """Scope-gating: while disconnected the slider is disabled, the status
    rows are unknown and no telemetry is read; reconnecting re-registers the
    listener and re-reads; disconnecting again clears the rows and removes
    the listener."""
    from seestar_controller.qt.observe_view import ObserveView
    from seestar_controller.qt.viewer import invoke_on_main

    stub = StubObserveController(
        controller, project=object(), status=ConnectionStatus.DISCONNECTED, device=None
    )
    view = ObserveView(stub, invoke_on_main=invoke_on_main)  # ty: ignore[invalid-argument-type]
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


def test_observe_view_telemetry_gated_in_offline_mode(telemetry_view):
    """Offline mode gates the dew-heater power slider like the night
    controls (disabled + the offline tooltip); ungating re-enables it."""
    view, _toasts = telemetry_view
    assert view.heater_power_slider.isEnabled()
    view.set_scope_gated(True)
    assert not view.heater_power_slider.isEnabled()
    assert view.heater_power_slider.toolTip() == OFFLINE_SCOPE_TOOLTIP
    view.set_scope_gated(False)
    assert view.heater_power_slider.isEnabled()


def test_observe_view_telemetry_marshal_destroyed_widget_and_listener_teardown(
    qapp, telemetry_stub, telemetry_device
):
    """Regressions for the telemetry callbacks: a callback marshalled from a
    worker thread lands on the main thread, a callback that outlives the
    widget (RuntimeError on the deleted C++ object) is swallowed by the
    try/except RuntimeError guard in _marshal, and destroying the view
    removes the telemetry listener from the device."""
    from seestar_controller.qt.observe_view import ObserveView
    from seestar_controller.qt.viewer import invoke_on_main

    view = ObserveView(telemetry_stub, invoke_on_main=invoke_on_main)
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


# --- qa-smoke issue 04: the Observe page refreshes on Connect/Disconnect ----------------
#
# Regression test with the REAL pure controllers (ConnectionController +
# ObserveController) wired to the REAL Device facade against the mock Scope,
# and the ObserveView wired like the app wires it (zero-timer
# invoke_on_main with the QApplication context). A toolbar Connect must
# enable the scope-gated controls WITHOUT any unrelated event (previously
# the controller never listened to the connection, so the page kept its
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


def test_observe_view_refreshes_on_connect_disconnect_via_mock_scope(
    qapp, mock_scope, keypair, tmp_path, controller
):
    """qa-smoke issue 04, widget level: connect to the mock scope -> the
    Observe controls enable immediately (heater/LP switches, Start, Run
    plan, telemetry timer + status read-backs); disconnect -> gated again
    (switches disabled, timer stopped, status rows cleared). No unrelated
    event (queue add / project open / manual render) is fired in between."""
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
        # pre-connect: every scope-gated control is disabled, the telemetry
        # timer is stopped and the status rows are unknown
        assert not view.heater_switch.isEnabled()
        assert not view.lp_filter_switch.isEnabled()
        assert not view.heater_power_slider.isEnabled()
        assert not view.start_button.isEnabled()
        assert not view.park_button.isEnabled()
        assert not view.run_plan_button.isEnabled()
        assert not view._telemetry_timer.isActive()
        assert set(view.scope_status_rows().values()) == {"—"}
        assert view.heater_status_label.text() == "—"

        # toolbar Connect to the mock scope — no unrelated event afterwards
        worker = connection.connect()
        assert worker is not None
        assert connection.wait(10)
        assert wait_until(qapp, lambda: connection.status == ConnectionStatus.CONNECTED)
        # the connection event re-emitted the observe state -> the view
        # re-rendered: scope-gated controls enabled right away
        assert wait_until(qapp, lambda: view.heater_switch.isEnabled())
        assert view.lp_filter_switch.isEnabled()  # scope idle -> not busy-gated
        assert view.heater_power_slider.isEnabled()
        assert view.start_button.isEnabled()
        assert view.park_button.isEnabled()
        assert view.run_plan_button.isEnabled()
        assert view._telemetry_timer.isActive()
        # the read-backs refreshed on connect (async worker RPCs, marshalled
        # onto the main thread): telemetry rows + heater status
        assert wait_until(qapp, lambda: view.scope_status_rows()["soc_temp"] != "—")
        assert wait_until(qapp, lambda: view.heater_status_label.text() == "off")

        # Disconnect — gated again, still without any unrelated event
        connection.disconnect()
        assert wait_until(qapp, lambda: not view.heater_switch.isEnabled())
        assert not view.lp_filter_switch.isEnabled()
        assert not view.heater_power_slider.isEnabled()
        assert not view.start_button.isEnabled()
        assert not view.park_button.isEnabled()
        assert not view.run_plan_button.isEnabled()
        assert not view._telemetry_timer.isActive()
        assert set(view.scope_status_rows().values()) == {"—"}
        assert view.heater_status_label.text() == "—"
    finally:
        connection.disconnect()
        observe_controller.detach()
        view.deleteLater()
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


def test_observe_view_telemetry_timer_not_starved_by_fast_state_emissions(
    qapp, telemetry_stub, telemetry_device
):
    """qa-smoke issue 05: with a fast state-emitting fake (emitting faster than
    the 10 Hz preview cap) driving _on_state, the poll timer must still fire
    (ticks > 0 over the interval) and start() must not be called on the active
    timer (spy: exactly one start across all emissions, on the GUI thread)."""
    from seestar_controller.qt.observe_view import ObserveView
    from seestar_controller.qt.viewer import invoke_on_main

    view = ObserveView(telemetry_stub, invoke_on_main=invoke_on_main)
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


def test_observe_view_telemetry_timer_stopped_on_destroy(qapp, telemetry_stub, telemetry_device):
    """qa-smoke issue 05 (teardown half): destroying the view stops the poll
    timer (isActive() == False) — via the destroyed-signal handler directly,
    and through the real DeferredDelete path (stop spy on the timer)."""
    from seestar_controller.qt.observe_view import ObserveView
    from seestar_controller.qt.viewer import invoke_on_main

    view = ObserveView(telemetry_stub, invoke_on_main=invoke_on_main)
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


def test_observe_view_telemetry_timer_ops_marshalled_to_gui_thread(
    qapp, telemetry_stub, telemetry_device
):
    """qa-smoke issue 05 (thread half): an off-GUI-thread _on_state must not
    start/stop the QTimer on that thread (Qt: "Timers cannot be started from
    another thread") — the timer op is queued through invoke_on_main and lands
    on the main thread."""
    from seestar_controller.qt.observe_view import ObserveView
    from seestar_controller.qt.viewer import invoke_on_main

    view = ObserveView(telemetry_stub, invoke_on_main=invoke_on_main)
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
