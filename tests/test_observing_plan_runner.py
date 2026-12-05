"""Planning mode (ticket 01) — the app-orchestrated plan runner (headless).

:class:`~seestar_controller.observing.plan_runner.PlanRunner` walks a
:class:`~seestar_controller.observing.planning.SchedulePlan` job by job:
goto → per-entry exposure/gain → stack for the (sunrise-clamped) duration →
next; hard-stopped at sunrise; end of plan: ``scope_park`` → wait
``ScopeHome`` → ``pi_shutdown``.

Two device doubles, per docs/wiki/assumptions.md (no real scope, user AFK):

- a **FakeDevice** (same facade shape, records every call) for the
  deterministic order/parameter assertions (call order incl. park →
  ScopeHome wait → pi_shutdown, per-entry exp/gain, sunrise hard stop, stop
  command, park-failure skips the power-off, listener teardown, double
  start);
- the **real Device facade against the mock Scope** (conftest fixtures) for
  the end-to-end time-scaled run (wire-level: ScopeHome events, pi_shutdown
  acceptance, powered_off).
"""

import datetime
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from seestar_controller.catalog.coords import J2000Coord
from seestar_controller.link.device import Device, StackingProgress
from seestar_controller.link.stacking import START_STACK_METHOD
from seestar_controller.observing import (
    JOB_DROPPED,
    PlanQueue,
    PlanRunner,
    PlanRunnerState,
    PlanRunnerStateError,
    QueueEntry,
    plan_schedule,
)

UTC = datetime.UTC
COORD_A = J2000Coord.from_hours(5.5, -5.0)
COORD_B = J2000Coord.from_hours(10.0, 20.0)
START = datetime.datetime(2026, 1, 15, 22, 0, tzinfo=UTC)


def wait_until(predicate, timeout: float = 5.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def make_plan(durations=(0.25, 0.15), *, exposure=(30.0, 10.0), gains=(80, 50), sunrise=None):
    entries = tuple(
        QueueEntry(
            coord=COORD_A if i == 0 else COORD_B,
            exposure_s=exposure[i],
            gain=gains[i],
            duration_s=durations[i],
        )
        for i in range(len(durations))
    )
    return plan_schedule(entries, START, sunrise=sunrise)


class FakeDevice:
    """Duck-typed stand-in for the link Device facade — no network, no gi.

    Records every call in ``calls``; scripted errors (``goto_error`` /
    ``stack_errors`` / ``home_error`` / ``shutdown_error``); the park/home
    wait returns :attr:`home_payload` (or raises :attr:`home_error`).
    """

    def __init__(self):
        self.calls: list[tuple] = []
        self._handlers: dict[str, list] = {}
        self._progress_handlers: list = []
        self.goto_error: Exception | None = None
        self.stack_errors: list[Exception] = []
        self.home_error: Exception | None = None
        self.home_payload: dict = {"state": "complete"}
        self.shutdown_error: Exception | None = None
        self.mode = "idle"
        self._lock = threading.Lock()

    def goto(self, ra, dec, *, name=None, timeout=None):
        with self._lock:
            self.calls.append(("goto", ra, dec, name))
            error = self.goto_error
        if error is not None:
            raise error
        return SimpleNamespace(mode="idle", target=(ra, dec))

    def park_and_wait_home(self, *, equ_mode=None, timeout=None):
        with self._lock:
            self.calls.append(("park_and_wait_home", timeout))
            error = self.home_error
        if error is not None:
            raise error
        with self._lock:
            self.mode = "parked"
        return dict(self.home_payload), SimpleNamespace(mode="parked")

    def pi_shutdown(self, *, timeout=None):
        with self._lock:
            self.calls.append(("pi_shutdown",))
            error = self.shutdown_error
        if error is not None:
            raise error
        return 0

    def start_stack(self, exposure, gain, mosaic=False, *, timeout=None):
        with self._lock:
            self.calls.append(("start_stack", exposure, gain, mosaic))
            error = self.stack_errors.pop(0) if self.stack_errors else None
        if error is not None:
            raise error
        with self._lock:
            self.mode = "stacking"
        return SimpleNamespace(mode="stacking")

    def stop_stack(self, *, timeout=None):
        with self._lock:
            self.calls.append(("stop_stack",))
            self.mode = "idle"
        return SimpleNamespace(mode="idle")

    def state(self):
        with self._lock:
            mode = self.mode
        return SimpleNamespace(
            mode=mode,
            stacking=SimpleNamespace(
                state="working" if mode == "stacking" else "idle", lapse_ms=0, frames=0
            ),
        )

    def add_event_handler(self, name, handler):
        self._handlers.setdefault(name, []).append(handler)

    def remove_event_handler(self, name, handler):
        handlers = self._handlers.get(name, [])
        if handler in handlers:
            handlers.remove(handler)

    def add_stacking_progress_handler(self, handler):
        self._progress_handlers.append(handler)

    def remove_stacking_progress_handler(self, handler):
        if handler in self._progress_handlers:
            self._progress_handlers.remove(handler)

    def emit_progress(self, frames: int, state: str = "working", lapse_ms: int = 0):
        progress = StackingProgress(state=state, lapse_ms=lapse_ms, frames=frames)
        for handler in list(self._progress_handlers):
            handler(progress)

    def emit_event(self, name: str, payload: dict | None = None):
        event = SimpleNamespace(name=name, payload=payload or {})
        for handler in list(self._handlers.get(name, [])):
            handler(event)

    def calls_of(self, name: str) -> list[tuple]:
        return [c for c in self.calls if c[0] == name]


# --- FakeDevice: deterministic order / parameters -----------------------------------------


def test_full_run_order_goto_stack_per_entry_params_park_home_shutdown():
    dev = FakeDevice()
    plan = make_plan()  # two jobs, 0.25 s / 0.15 s
    runner = PlanRunner(dev, plan, poll_interval_s=0.01)
    snap = runner.run(timeout=10)
    assert snap.state == PlanRunnerState.DONE
    assert snap.error is None
    names = [c[0] for c in dev.calls]
    # per job: goto -> start_stack -> stop_stack; then park+home -> shutdown
    assert names == [
        "goto",
        "start_stack",
        "stop_stack",
        "goto",
        "start_stack",
        "stop_stack",
        "park_and_wait_home",
        "pi_shutdown",
    ]
    # the PER-ENTRY exposure/gain is applied at each start_stack
    stacks = dev.calls_of("start_stack")
    assert stacks[0][1:3] == (30.0, 80)  # job 0: exposure 30 s, gain 80
    assert stacks[1][1:3] == (10.0, 50)  # job 1: exposure 10 s, gain 50
    # the goto carries the coords (and the entry name when resolved)
    gotos = dev.calls_of("goto")
    assert (gotos[0][1], gotos[0][2]) == (COORD_A.ra_hours, COORD_A.dec_deg)
    assert (gotos[1][1], gotos[1][2]) == (COORD_B.ra_hours, COORD_B.dec_deg)
    # park+home BEFORE pi_shutdown (pi_shutdown does not park itself)
    assert names.index("park_and_wait_home") < names.index("pi_shutdown")
    assert dev.calls_of("park_and_wait_home")[0][1] == 120.0  # home_timeout default
    # the log narrates the run
    log_text = " | ".join(e.detail for e in runner.log)
    assert "pi_shutdown accepted" in log_text and "ScopeHome" in log_text


def test_park_and_poweroff_false_skips_end_sequence():
    dev = FakeDevice()
    runner = PlanRunner(dev, make_plan(durations=(0.1,)), park_and_poweroff=False)
    snap = runner.run(timeout=10)
    assert snap.state == PlanRunnerState.DONE
    assert dev.calls_of("park_and_wait_home") == []
    assert dev.calls_of("pi_shutdown") == []


def test_sunrise_hard_stop_stops_stacking_and_skips_remaining_jobs():
    dev = FakeDevice()
    # execution-time backstop: the plan was NOT clamped at planning time
    # (both jobs 30 s), the runner's sunrise deadline hits mid-stack
    sunrise = datetime.datetime.now(UTC) + datetime.timedelta(seconds=0.3)
    entries = (QueueEntry(coord=COORD_A, duration_s=30), QueueEntry(coord=COORD_B, duration_s=30))
    plan = plan_schedule(entries, datetime.datetime.now(UTC))
    assert all(job.status == "ok" for job in plan.jobs)
    runner = PlanRunner(dev, plan, sunrise=sunrise, poll_interval_s=0.01)
    snap = runner.run(timeout=10)
    assert snap.state == PlanRunnerState.DONE
    assert snap.sunrise_reached
    assert runner.sunrise_reached
    # the running stack was stopped at sunrise (long before the 30 s duration)
    assert dev.calls_of("stop_stack")
    # only the first job was slewed to; park+shutdown still ran
    assert len(dev.calls_of("goto")) == 1
    names = [c[0] for c in dev.calls]
    assert "park_and_wait_home" in names and "pi_shutdown" in names
    log_text = " | ".join(e.detail for e in runner.log)
    assert "sunrise hard stop" in log_text


def test_stop_command_ends_run_with_park_and_shutdown():
    dev = FakeDevice()
    plan = make_plan(durations=(30.0,))  # long job; we stop mid-stack
    runner = PlanRunner(dev, plan, poll_interval_s=0.01)
    runner.start()
    assert wait_until(lambda: runner.state == PlanRunnerState.STACKING, timeout=5)
    runner.stop()
    assert runner.wait(timeout=10)
    snap = runner.snapshot
    assert snap.state == PlanRunnerState.DONE
    names = [c[0] for c in dev.calls]
    assert names == ["goto", "start_stack", "stop_stack", "park_and_wait_home", "pi_shutdown"]


def test_park_failure_skips_power_off_and_surfaces_error():
    dev = FakeDevice()
    dev.home_error = RuntimeError("homing failed")
    runner = PlanRunner(dev, make_plan(durations=(0.1,)), poll_interval_s=0.01)
    snap = runner.run(timeout=10)
    assert snap.state == PlanRunnerState.DONE  # the plan itself completed
    assert snap.error is not None and "homing failed" in snap.error
    names = [c[0] for c in dev.calls]
    assert "park_and_wait_home" in names and "pi_shutdown" not in names
    assert any("power-off skipped" in e.detail for e in runner.log)


def test_scope_home_fail_payload_skips_power_off():
    dev = FakeDevice()
    dev.home_payload = {"state": "fail"}
    runner = PlanRunner(dev, make_plan(durations=(0.1,)), poll_interval_s=0.01)
    snap = runner.run(timeout=10)
    assert snap.state == PlanRunnerState.DONE
    assert snap.error is not None and "fail" in snap.error
    assert dev.calls_of("pi_shutdown") == []


def test_dropped_jobs_are_not_run():
    dev = FakeDevice()
    # sunrise 0.05 s after start (no slew overhead): job 0 (0.1 s) is
    # shortened to 0.05 s and runnable, job 1 starts past sunrise -> dropped
    sunrise = START + datetime.timedelta(seconds=0.05)
    entries = (QueueEntry(coord=COORD_A, duration_s=0.1), QueueEntry(coord=COORD_B, duration_s=60))
    plan = plan_schedule(entries, START, slew_overhead_s=0.0, sunrise=sunrise)
    assert plan.jobs[0].status == "shortened" and plan.jobs[1].status == JOB_DROPPED
    runner = PlanRunner(dev, plan, poll_interval_s=0.01)
    snap = runner.run(timeout=10)
    assert snap.state == PlanRunnerState.DONE
    assert len(dev.calls_of("goto")) == 1  # only the runnable job was slewed to
    assert dev.calls_of("pi_shutdown")


def test_goto_error_skips_job_but_plan_continues_and_ends():
    dev = FakeDevice()
    dev.goto_error = RuntimeError("slew failed")
    runner = PlanRunner(dev, make_plan(durations=(0.1, 0.1)), poll_interval_s=0.01)
    snap = runner.run(timeout=10)
    assert snap.state == PlanRunnerState.DONE
    assert snap.error is not None and "slew failed" in snap.error
    # both jobs attempted (the error skipped the first, the second ran)
    assert len(dev.calls_of("goto")) == 2
    assert dev.calls_of("pi_shutdown")


def test_listener_snapshots_invoke_on_main_teardown_and_double_start():
    dev = FakeDevice()
    plan = make_plan(durations=(0.1,))
    marshalled: list = []

    def invoke(cb):
        marshalled.append(cb)
        cb()

    runner = PlanRunner(dev, plan, invoke_on_main=invoke, poll_interval_s=0.01)
    seen: list = []
    runner.add_listener(seen.append)
    worker = runner.start()
    assert isinstance(worker, threading.Thread)
    assert worker is not None
    with pytest.raises(PlanRunnerStateError):
        runner.start()  # a run is in flight
    assert runner.wait(timeout=10)
    assert marshalled, "listener notifications went through invoke_on_main"
    assert seen and seen[-1].state == PlanRunnerState.DONE
    states = [s.state for s in seen]
    assert PlanRunnerState.SLEWING in states and PlanRunnerState.STACKING in states
    assert PlanRunnerState.PARKING in states and PlanRunnerState.SHUTDOWN in states
    # listener teardown: no more notifications after remove_listener
    runner.remove_listener(seen.append)
    assert runner.listeners == ()
    before = len(seen)
    runner._emit(runner.snapshot)
    assert len(seen) == before


def test_plan_and_sunrise_accessors_and_validation():
    dev = FakeDevice()
    plan = make_plan()
    sunrise = datetime.datetime(2026, 1, 16, 6, 0, tzinfo=UTC)
    runner = PlanRunner(dev, plan, sunrise=sunrise)
    assert runner.plan is plan
    assert runner.sunrise_deadline == pytest.approx(sunrise.timestamp())
    assert runner.park_and_poweroff
    with pytest.raises(TypeError):
        PlanRunner(dev, "not a plan")
    with pytest.raises(TypeError):
        PlanRunner(dev, plan, sunrise="06:00")


def test_unresolved_name_entry_is_resolved_at_job_start():
    dev = FakeDevice()
    q = PlanQueue([QueueEntry(name="M 42", duration_s=0.1)])
    plan = plan_schedule(q.entries, START)
    runner = PlanRunner(
        dev, plan, resolver=lambda name: COORD_A, poll_interval_s=0.01
    )
    snap = runner.run(timeout=10)
    assert snap.state == PlanRunnerState.DONE
    assert dev.calls_of("goto")[0][3] == "M 42"  # the name rode along on the slew


# --- end-to-end against the real facade + mock Scope ---------------------------------------


@pytest.fixture()
def device(transport, mock_scope):
    mock_scope.slew_duration = 0.05
    mock_scope.stack_event_interval = 0.02
    mock_scope.park_duration = 0.05
    d = Device.connect("127.0.0.1", transport=transport, goto_timeout=2.0)
    d.home_timeout = 2.0
    yield d
    d.disconnect()


def test_mock_scope_full_plan_run_time_scaled(device, mock_scope):
    """Two timed jobs against the real facade + mock: per-entry exp/gain on
    the wire, ScopeHome waited, pi_shutdown accepted, scope powered off."""
    entries = (
        QueueEntry(coord=COORD_A, exposure_s=30, gain=80, duration_s=0.25),
        QueueEntry(coord=COORD_B, exposure_s=10, gain=50, duration_s=0.15),
    )
    plan = plan_schedule(entries, START)
    gotos: list = []

    def on_goto(event):
        if event.payload.get("state") == "complete":
            gotos.append(event.payload)

    device.add_event_handler("ScopeGoto", on_goto)
    home_events: list = []
    device.add_event_handler("ScopeHome", lambda e: home_events.append(dict(e.payload)))

    runner = PlanRunner(device, plan, poll_interval_s=0.01)
    snap = runner.run(timeout=15)
    assert snap.state == PlanRunnerState.DONE, runner.log
    assert snap.error is None
    # both targets were visited (two slews arrived)
    assert len(gotos) == 2
    assert mock_scope.last_goto == {"ra": COORD_B.ra_hours, "dec": COORD_B.dec_deg}
    # the LAST start_stack on the wire carried job 1's per-entry exp/gain
    assert mock_scope.last_stack_params is not None
    assert mock_scope.last_stack_params["exp_ms"] == 10_000  # 10 s
    assert mock_scope.last_stack_params["gain"] == 50
    wire = mock_scope.last_wire_params[START_STACK_METHOD]
    assert wire["exp_ms"] == 10_000 and wire["gain"] == 50
    # park: ScopeHome working -> complete, then pi_shutdown accepted + off
    assert [e.get("state") for e in home_events] == ["working", "complete"]
    assert mock_scope.shutdown_requested
    assert wait_until(lambda: mock_scope.powered_off, timeout=3.0)
    assert mock_scope.scope_state()["mode"] == "parked"
    log_text = " | ".join(e.detail for e in runner.log)
    assert "scope_park" in log_text and "pi_shutdown accepted" in log_text


def test_mock_scope_sunrise_hard_stop_time_scaled(device, mock_scope):
    """A job still stacking at sunrise is stopped immediately (not run to
    its full duration); the end sequence still parks + powers off."""
    sunrise = datetime.datetime.now(UTC) + datetime.timedelta(seconds=0.35)
    entries = (QueueEntry(coord=COORD_A, exposure_s=10, gain=50, duration_s=30),)
    start = datetime.datetime.now(UTC)
    plan = plan_schedule(entries, start)  # unclamped: the runner's deadline is the backstop
    runner = PlanRunner(device, plan, sunrise=sunrise, poll_interval_s=0.01)
    t0 = time.monotonic()
    snap = runner.run(timeout=15)
    elapsed = time.monotonic() - t0
    assert snap.state == PlanRunnerState.DONE
    assert snap.sunrise_reached
    assert elapsed < 10  # far below the 30 s job duration
    assert mock_scope.scope_state()["mode"] == "parked"
    assert mock_scope.shutdown_requested


# --- package boundary (subprocess) -----------------------------------------------------------


def test_plan_runner_is_lazy_export_and_pulls_no_gi():
    code = (
        "import sys;"
        "import seestar_controller.observing;"
        "assert 'gi' not in sys.modules;"
        "assert 'seestar_controller.link' not in sys.modules, 'link imported eagerly';"
        "assert 'seestar_controller.observing.plan_runner' not in sys.modules;"
        "from seestar_controller.observing import PlanRunner, PlanRunnerState;"
        "assert 'gi' not in sys.modules, 'plan_runner pulled in gi';"
        "assert 'seestar_controller.link' in sys.modules, 'lazy export pulls the link';"
        "assert PlanRunnerState.DONE.value == 'done';"
        "print('clean')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "clean" in result.stdout
