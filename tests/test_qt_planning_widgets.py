"""Planning mode (ticket 01) — the Qt planning widgets (PySide6, offscreen).

These SKIP when PySide6 is not installed (headless CI without the ``gui``
extra) via ``pytest.importorskip("PySide6")``. When PySide6 IS installed they
run headless on the offscreen QPA platform (``QT_QPA_PLATFORM=offscreen``
from tests/conftest.py).

What is asserted when they run:

- the :class:`~seestar_controller.qt.queue_editor.QueueEditor` planning-mode
  additions: the per-job **duration** spin (minutes) is stored on the entry as
  ``duration_s`` when adding, and once a
  :class:`~seestar_controller.observing.planning.SchedulePlan` is set via
  :meth:`QueueEditor.set_plan` the rows show ``duration | HH:MM–HH:MM`` with
  ⚠/✕ markers for sunrise-clamped jobs (without a plan the rows render plain
  ``entry.describe()``);
- the :class:`~seestar_controller.qt.observe_view.ObserveView` planning
  panel: editable start time (default now, follows the clock until edited),
  sunrise label + clamp warnings from an injected ``sunrise_provider``, queue
  changes recompute the estimated times in the editor rows, Run/Stop plan
  drive the injected ``plan_runner_factory`` (fake runner), runner snapshots
  land on the main thread via the zero-timer ``invoke_on_main``;
- regressions: worker-thread marshalling, destroyed-widget RuntimeError
  guard, listener teardown (queue + runner listeners removed) and timer-stop
  on destroy.
"""

import datetime
import threading
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent, QTime
from PySide6.QtWidgets import QApplication
from test_qt_enhance_widgets import pump
from test_qt_observe_widgets import StubObserveController, wait_until

from seestar_controller.catalog.coords import J2000Coord
from seestar_controller.observing import (
    JOB_DROPPED,
    JOB_SHORTENED,
    PlanQueueController,
    PlanRunnerState,
    plan_schedule,
)
from seestar_controller.ui.connection import ConnectionStatus

UTC = datetime.UTC
COORD_A = J2000Coord.from_hours(5.5, -5.0)  # ~ M 42
COORD_B = J2000Coord.from_hours(10.0, 20.0)
START = datetime.datetime(2026, 1, 15, 22, 0, tzinfo=UTC)


class FakeViewDevice:
    """Minimal device double for a CONNECTED stub: the telemetry listener
    registration must exist (the read RPCs may fail — the view catches)."""

    def add_telemetry_handler(self, handler) -> None:
        pass

    def remove_telemetry_handler(self, handler) -> None:
        pass


@pytest.fixture(scope="session")
def qapp():
    """One QApplication for the whole session (offscreen via conftest)."""
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def controller():
    return PlanQueueController(resolver=lambda name: COORD_A)


@pytest.fixture()
def editor(qapp, controller):
    from seestar_controller.qt.queue_editor import QueueEditor

    w = QueueEditor(controller)
    yield w
    w.deleteLater()


# --- queue editor: duration spin + plan rows ----------------------------------------------


def test_editor_duration_spin_stored_on_added_entry(controller, editor):
    from seestar_controller.qt.queue_editor import (
        DEFAULT_DURATION_MINUTES,
        DURATION_MAX_MINUTES,
        DURATION_MIN_MINUTES,
    )

    assert editor.duration_spin.value() == DEFAULT_DURATION_MINUTES
    assert editor.duration_spin.minimum() == DURATION_MIN_MINUTES
    assert editor.duration_spin.maximum() == DURATION_MAX_MINUTES
    editor.duration_spin.setValue(90)  # 90 min
    editor.ra_entry.setText("5.5")
    editor.dec_entry.setText("-5.0")
    editor.add_button.click()
    assert editor.row_count() == 1
    assert controller[0].duration_s == 90 * 60
    # a resolved name add carries the duration too
    editor.name_entry.setText("M 42")
    editor.resolve_button.click()
    editor.duration_spin.setValue(15)
    editor.add_button.click()
    assert controller[1].duration_s == 15 * 60
    assert controller[1].name == "M 42" and controller[1].coord == COORD_A


def test_editor_rows_show_duration_and_estimated_times_with_plan(controller, editor):
    controller.add_by_coords("5.5", "-5.0", duration_s=5400)  # 1.5 h
    controller.add_by_coords("10.0", "20.0", duration_s=900)  # 15 min
    # without a plan the rows render plain describe()
    assert editor.row_label(0) == controller[0].describe()
    plan = plan_schedule(controller.entries, START)
    editor.set_plan(plan)
    assert editor.plan is plan
    assert "1.5 h" in editor.row_label(0) and "22:01–23:31" in editor.row_label(0)
    assert "15 min" in editor.row_label(1) and "23:32–23:47" in editor.row_label(1)
    # queue edits re-render (and keep showing the plan rows)
    controller.add_by_coords("1.0", "2.0", duration_s=60)
    plan2 = plan_schedule(controller.entries, START)
    editor.set_plan(plan2)
    assert editor.row_count() == 3
    assert "1 min" in editor.row_label(2)


def test_editor_rows_mark_sunrise_clamped_jobs(controller, editor):
    controller.add_by_coords("5.5", "-5.0", duration_s=3600)
    controller.add_by_coords("10.0", "20.0", duration_s=3600)
    sunrise = START + datetime.timedelta(minutes=30)  # 22:30: job 0 shortened, job 1 dropped
    plan = plan_schedule(controller.entries, START, sunrise=sunrise)
    assert plan.jobs[0].status == JOB_SHORTENED
    assert plan.jobs[1].status == JOB_DROPPED
    editor.set_plan(plan)
    assert "⚠" in editor.row_label(0)
    assert "✕" in editor.row_label(1)


# --- observe view: planning panel ------------------------------------------------------------


class FakeRunner:
    """Duck-typed PlanRunner for the view tests: records start/stop/listener."""

    def __init__(self):
        self.listeners: list = []
        self.started = 0
        self.stopped = 0
        self.state = PlanRunnerState.IDLE

    def add_listener(self, listener):
        self.listeners.append(listener)
        return listener

    def remove_listener(self, listener):
        if listener in self.listeners:
            self.listeners.remove(listener)

    def start(self):
        self.started += 1
        self.state = PlanRunnerState.STACKING
        return threading.Thread(target=lambda: None)

    def stop(self):
        self.stopped += 1

    def emit(self, snapshot):
        self.state = snapshot.state  # like the real runner: state follows the snapshot
        for listener in list(self.listeners):
            listener(snapshot)


def make_snapshot(state="done", error=None, sunrise_reached=False):
    from seestar_controller.observing import PlanRunnerState

    planned = SimpleNamespace(label="M 42")
    return SimpleNamespace(
        state=PlanRunnerState(state),
        job_index=0,
        entry=None,
        planned=planned,
        duration_s=60.0,
        elapsed_s=12.0,
        frames_stacked=1,
        sunrise_reached=sunrise_reached,
        error=error,
    )


@pytest.fixture()
def plan_view(qapp, controller):
    """An ObserveView wired for planning tests: connected stub with a fake
    device, injected sunrise provider + plan-runner factory, the app's
    zero-timer invoke_on_main."""
    from seestar_controller.qt.observe_view import ObserveView
    from seestar_controller.qt.viewer import invoke_on_main

    sunrise = datetime.datetime.now().astimezone() + datetime.timedelta(hours=8)
    factory_calls: list = []
    runner = FakeRunner()

    def factory(device, plan, *, sunrise, invoke_on_main):
        factory_calls.append((device, plan, sunrise, invoke_on_main))
        return runner

    stub = StubObserveController(controller, project=object(), device=FakeViewDevice())
    view = ObserveView(
        stub,  # ty: ignore[invalid-argument-type]
        queue_controller=controller,
        invoke_on_main=invoke_on_main,
        plan_runner_factory=factory,
        sunrise_provider=lambda: sunrise,
    )
    yield view, controller, stub, factory_calls, runner, sunrise
    try:
        view.deleteLater()
    except RuntimeError:
        pass  # the test already destroyed the widget


def test_plan_panel_renders_start_time_sunrise_and_estimated_rows(qapp, plan_view):
    view, controller, _stub, _factory_calls, _runner, sunrise = plan_view
    pump(qapp)
    assert wait_until(qapp, lambda: view.sunrise_label.text() != "…")
    # sunrise label shows the injected sunrise clock time
    assert f"{sunrise.hour:02d}:{sunrise.minute:02d}" in view.sunrise_label.text()
    # start time defaults to now
    now = datetime.datetime.now()
    assert abs(view.start_time_edit.time().hour() - now.hour) <= 1
    # add a job: the queue listener recomputes the plan and the editor rows
    # show duration + estimated start–end
    controller.add_by_coords("5.5", "-5.0", duration_s=3600)
    pump(qapp)
    assert view.plan is not None and len(view.plan.jobs) == 1
    label = view.queue_editor.row_label(0)
    assert "1 h" in label and "–" in label
    job = view.plan.jobs[0]
    assert f"{job.start.hour:02d}:{job.start.minute:02d}" in label
    # no clamp warnings without sunrise overlap
    assert view.plan_warnings_label.text() == ""


def test_plan_start_time_edit_changes_estimated_times(qapp, plan_view):
    view, controller, *_rest = plan_view
    pump(qapp)
    controller.add_by_coords("5.5", "-5.0", duration_s=3600)
    pump(qapp)
    before = view.queue_editor.row_label(0)
    view.start_time_edit.setTime(QTime(23, 30))  # user edits the start time
    pump(qapp)
    after = view.queue_editor.row_label(0)
    assert before != after
    assert "23:31–" in after  # start + 60 s slew overhead -> 23:31
    assert view._plan_auto_now is False  # editing stops following the clock
    view.now_button.click()
    assert view._plan_auto_now is True


def test_plan_panel_shows_sunrise_clamp_warnings(qapp, controller):
    from seestar_controller.qt.observe_view import ObserveView
    from seestar_controller.qt.viewer import invoke_on_main

    # sunrise 30 min from now: the single 2 h job is shortened + warned
    sunrise = datetime.datetime.now().astimezone() + datetime.timedelta(minutes=30)
    stub = StubObserveController(controller, project=object(), device=FakeViewDevice())
    view = ObserveView(
        stub,  # ty: ignore[invalid-argument-type]
        queue_controller=controller,
        invoke_on_main=invoke_on_main,
        plan_runner_factory=lambda device, plan, **kw: FakeRunner(),
        sunrise_provider=lambda: sunrise,
    )
    try:
        pump(qapp)
        controller.add_by_coords("5.5", "-5.0", duration_s=7200)  # 2 h
        assert wait_until(qapp, lambda: view.plan is not None and view.plan.clamped)
        assert "plan clamped" in view.sunrise_label.text()
        assert view.plan_warnings_label.text() != ""
        assert "shortened" in view.plan_warnings_label.text()
        assert "⚠" in view.queue_editor.row_label(0)
    finally:
        view.deleteLater()


def test_run_plan_drives_factory_runner_and_stop(qapp, plan_view):
    view, controller, _stub, factory_calls, runner, sunrise = plan_view
    pump(qapp)
    controller.add_by_coords("5.5", "-5.0", duration_s=3600)
    pump(qapp)
    assert view.run_plan_button.isEnabled()
    assert not view.stop_plan_button.isEnabled()
    view.run_plan_button.click()
    pump(qapp)
    # the factory got (device, plan, sunrise, invoke_on_main) and the runner started
    assert len(factory_calls) == 1
    _device, plan, sr, _invoke = factory_calls[0]
    assert plan is view.plan and sr == sunrise
    assert runner.started == 1
    assert view.plan_runner is runner
    assert "plan running" in view.status_label.text()
    assert view.stop_plan_button.isEnabled()
    # a runner snapshot lands on the main thread and updates the status
    runner.emit(make_snapshot("stacking"))
    assert wait_until(qapp, lambda: "stacking" in view.status_label.text())
    runner.emit(make_snapshot("done"))
    assert wait_until(qapp, lambda: "plan done" in view.status_label.text())
    assert not view.stop_plan_button.isEnabled()
    assert view.run_plan_button.isEnabled()
    # stop while running
    view.run_plan_button.click()
    pump(qapp)
    view.stop_plan_button.click()
    assert runner.stopped == 1


def test_run_plan_without_connection_or_jobs_is_inline_error(qapp, controller):
    from seestar_controller.qt.observe_view import ObserveView

    stub = StubObserveController(
        controller, status=ConnectionStatus.DISCONNECTED, project=object(), device=None
    )
    view = ObserveView(
        stub,  # ty: ignore[invalid-argument-type]
        queue_controller=controller,
        plan_runner_factory=lambda device, plan, **kw: FakeRunner(),
        sunrise_provider=lambda: None,
    )
    try:
        pump(qapp)
        assert not view.run_plan_button.isEnabled()  # not connected
        # connected but empty queue: Run is disabled; clicking shows nothing
        stub.set_connection(ConnectionStatus.CONNECTED, device=FakeViewDevice())
        pump(qapp)
        assert not view.run_plan_button.isEnabled()  # no jobs
    finally:
        view.deleteLater()


def test_plan_worker_thread_marshalling_destroyed_widget_and_teardown(qapp, plan_view):
    view, controller, stub, _factory_calls, runner, _sunrise = plan_view
    pump(qapp)
    controller.add_by_coords("5.5", "-5.0", duration_s=3600)
    pump(qapp)
    view.run_plan_button.click()
    pump(qapp)
    assert runner.listeners, "the view subscribed to the runner"

    # worker-thread regression: the runner listener marshals onto the main
    # thread through the injected zero-timer invoke_on_main
    worker = threading.Thread(target=lambda: view._plan_listener(make_snapshot("stacking")))
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert wait_until(qapp, lambda: "stacking" in view.status_label.text())

    # teardown: _on_destroyed stops the plan timer, removes the queue + runner
    # listeners (and stops the runner), and the controller listener
    assert view.plan_timer.isActive()
    assert view._on_queue_changed_for_plan in controller.listeners
    view._on_destroyed()
    assert not view.plan_timer.isActive()
    assert view._on_queue_changed_for_plan not in controller.listeners
    assert view._on_state not in stub.listeners
    assert runner.listeners == []
    assert runner.stopped == 1
    # a real destroy fires the destroyed signal -> _on_destroyed again (idempotent)
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)  # -> destroyed
    pump(qapp)
    assert runner.stopped >= 1

    # destroyed-widget guard: a queued callback that outlives the widget is
    # swallowed by the try/except RuntimeError guard in _marshal
    def boom():
        raise RuntimeError("wrapped C++ object already deleted")

    view._marshal(boom)  # main-thread path: runs directly, guard catches
    captured: list = []
    view._invoke_on_main = captured.append
    worker = threading.Thread(target=lambda: view._marshal(boom))
    worker.start()
    worker.join(timeout=5)
    assert len(captured) == 1
    captured[0]()  # the guard swallows the RuntimeError — must not raise
    view._marshal(lambda: view.sunrise_label.setText("boom"))
    pump(qapp)
