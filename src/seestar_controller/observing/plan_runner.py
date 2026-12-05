r"""The planning-mode run executor — app-orchestrated timed schedule execution.

This is the EXECUTOR layer of planning mode
(``.scratch/planning-mode/issues/01-timed-schedule.md``): **no ``gi`` import**
— stdlib + :mod:`seestar_controller.link` + :mod:`.queue` + :mod:`.planning`
only — so the whole planned night can be driven and verified headless against
the mock Scope (the sandbox has no GTK, see docs/wiki/assumptions.md; a
subprocess test enforces the boundary). The widget layer
(:mod:`seestar_controller.qt`) only subscribes to snapshots.

Execution is **APP-ORCHESTRATED**, NOT the firmware's ViewPlan: the modern
``set_view_plan`` parser consumes no per-item exposure/gain (research:
``.scratch/plan-mode-research/findings.md``), so :class:`PlanRunner` walks the
:class:`~.planning.SchedulePlan` job by job through an explicit state machine::

    IDLE -> SLEWING -> STACKING -> (next job | sunrise | stop | DONE)
                     \-> PARKING -> SHUTDOWN -> DONE

- **SLEWING** — ``device.goto(ra_hours, dec_deg, name=...)`` per job (the
  entry's name rides along, a coord-only entry falls back to its RA-Dec
  string), after resolving an unresolved name entry through the injected
  ``resolver``;
- **STACKING** — ``device.start_stack(entry.exposure_s, entry.gain,
  entry.mosaic)`` — the PER-ENTRY exposure/gain is applied here (what ViewPlan
  cannot do) — then frames are counted from the facade's ``Stack`` progress
  events until the job's (sunrise-clamped) ``duration_s`` elapsed, a
  ``stack_finished`` event arrives, or a command (``stop()``) / the **sunrise
  hard stop** ends it; then ``device.stop_stack()``;
- **sunrise hard stop** — when a ``sunrise`` limit was given, any stacking
  job still running at sunrise (``now() >= sunrise``) is stopped immediately
  and all remaining jobs are skipped (``sunrise_reached`` in the snapshot);
  the plan was already clamped at planning time (:func:`~.planning.plan_schedule`),
  this is the execution-time backstop;
- **end of plan** — with ``park_and_poweroff=True`` (default):
  ``device.park_and_wait_home()`` (``scope_park`` + wait for the terminal
  ``ScopeHome`` event — the reply is acceptance only) then
  ``device.pi_shutdown()`` (powers the scope OFF; it does not park itself, so
  park+wait comes first). A park/home failure skips the power-off (safety)
  and is surfaced as ``error``; the run still ends ``DONE``.

**Threading** (same idiom as :class:`~.executor.NightExecutor`):
:meth:`PlanRunner.start` spawns a daemon worker thread running the loop, so
the blocking facade calls (``goto`` waits for the slew, ``park_and_wait_home``
waits for ``ScopeHome``) never run on the caller's thread; :meth:`run` =
start + join; :meth:`wait` joins. ``stop()`` is a thread-safe command (a
:class:`queue.Queue` consumed by the loop). Every listener notification is
marshalled through ``invoke_on_main`` (the widget layer binds it to the app's
main-loop marshalling; the default calls it directly), and listeners receive
a frozen :class:`PlanRunnerSnapshot` on every transition **and** on every
stacking progress tick.

The ``now`` clock is injectable (``now() -> epoch seconds``, default
:func:`time.time`) together with ``sunrise`` as a wall-clock
:class:`datetime.datetime`, so tests run the whole night time-scaled against
the mock Scope or a fake device.

NOTE (user AFK, no real scope — docs/wiki/assumptions.md): all link interaction
is exercised against the mock Scope only.
"""

from __future__ import annotations

import datetime
import logging
import queue as queue_module
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any

from seestar_controller.link.compat import ALREADY_RUNNING_CODE
from seestar_controller.link.device import (
    MODE_STACKING,
    SCOPE_HOME_COMPLETE_STATE,
    StackingProgress,
    plain_rpc_message,
)
from seestar_controller.link.resilience import (
    CONNECTION_LOST_EVENT,
    SCOPE_ERROR_EVENT,
    STACK_FINISHED_EVENT,
)
from seestar_controller.link.transport import RpcError

from .planning import JOB_DROPPED, PlannedJob, SchedulePlan
from .queue import (
    NameResolver,
    QueueEntry,
    _as_coord,
    default_name_resolver,
)

logger = logging.getLogger(__name__)

# --- internal commands ------------------------------------------------------------

_CMD_STOP = "stop"


class PlanRunnerState(str, Enum):
    """The plan runner's caller-visible state."""

    IDLE = "idle"
    SLEWING = "slewing"
    STACKING = "stacking"
    PARKING = "parking"
    SHUTDOWN = "shutdown"
    DONE = "done"
    ABORTED = "aborted"

    def __str__(self) -> str:  # pragma: no cover - convenience
        return self.value


#: All plan-runner states.
PLAN_RUNNER_STATES: tuple[PlanRunnerState, ...] = tuple(PlanRunnerState)

#: The states in which commands (stop) are accepted.
_ACTIVE_STATES: tuple[PlanRunnerState, ...] = (
    PlanRunnerState.SLEWING,
    PlanRunnerState.STACKING,
)


class PlanRunnerStateError(RuntimeError):
    """An invalid plan-runner transition (e.g. :meth:`PlanRunner.start`
    while a run is already in flight)."""


@dataclass(frozen=True)
class PlanRunnerEvent:
    """One entry of the runner's event log.

    - ``ts`` — wall-clock timestamp (:func:`time.time`);
    - ``state`` — the runner state when the event happened;
    - ``detail`` — human-readable detail (job, error, park/shutdown, ...).
    """

    ts: float
    state: PlanRunnerState
    detail: str


@dataclass(frozen=True)
class PlanRunnerSnapshot:
    """An immutable view of the runner, handed to listeners on every
    transition and every stacking progress tick.

    - ``state`` — the :class:`PlanRunnerState`;
    - ``job_index`` — the queue index of the job being processed (None in IDLE);
    - ``entry`` — the current :class:`~.queue.QueueEntry` (None in IDLE);
    - ``planned`` — the current :class:`~.planning.PlannedJob` (None in IDLE);
    - ``duration_s`` — the job's effective (sunrise-clamped) duration in seconds;
    - ``elapsed_s`` — seconds spent on the current job so far;
    - ``frames_stacked`` — sub-frames stacked so far on the current job;
    - ``sunrise_reached`` — the sunrise hard stop fired (remaining jobs skipped);
    - ``error`` — the last error message, else None.
    """

    state: PlanRunnerState
    job_index: int | None
    entry: QueueEntry | None
    planned: PlannedJob | None
    duration_s: float
    elapsed_s: float
    frames_stacked: int
    sunrise_reached: bool
    error: str | None


#: A plan-runner listener: called with a :class:`PlanRunnerSnapshot` after
#: every transition and progress tick (always via ``invoke_on_main``).
PlanRunnerListener = Callable[[PlanRunnerSnapshot], None]

#: Marshals a zero-argument callback onto the "main" thread. The widget layer
#: binds this to the app's main-loop marshalling; the default calls it directly.
InvokeOnMain = Callable[[Callable[[], None]], Any]


def _direct_invoke(callback: Callable[[], None]) -> None:
    """The default ``invoke_on_main``: run the callback directly (tests)."""
    callback()


#: Sentinel for "leave the field unchanged" in :meth:`PlanRunner._transition`.
_UNSET: Any = object()


def _error_message(error: Any) -> str:
    """The user-facing message for a step error (same shape as the night
    executor's): known state-conflict :class:`~.link.transport.RpcError` codes
    lead with the plain-language message."""
    if isinstance(error, BaseException):
        message = f"{type(error).__name__}: {error}"
        plain = plain_rpc_message(error)
        if plain is not None:
            return f"{plain} [{message}]"
        return message
    return str(error)


def _as_epoch(value: datetime.datetime, name: str) -> float:
    """A wall-clock datetime -> epoch seconds (naive read as local)."""
    if not isinstance(value, datetime.datetime):
        raise TypeError(f"{name} must be a datetime.datetime, got {value!r}")
    if value.tzinfo is None:
        value = value.astimezone()
    return value.timestamp()


class PlanRunner:
    """The planning-mode runner: drives the device facade through a
    :class:`~.planning.SchedulePlan` (timed jobs), sunrise-stopped, ending
    with park + power off.

    - ``device`` — the link Device facade shape (``goto`` /
      ``park_and_wait_home`` / ``pi_shutdown`` / ``start_stack`` /
      ``stop_stack`` / ``add_event_handler`` /
      ``add_stacking_progress_handler`` ...) — injectable, so tests drive it
      with the real facade against the mock Scope or with a fake;
    - ``plan`` — the :class:`~.planning.SchedulePlan` to run (jobs with status
      ``dropped`` are skipped);
    - ``sunrise`` — the sunrise limit as a wall-clock
      :class:`datetime.datetime` (naive read as local): execution hard-stops
      at it; None = no limit. Usually the same value the plan was clamped
      with (:func:`~.planning.plan_schedule`);
    - ``resolver`` — the name resolver for unresolved entries (default:
      :func:`~.queue.default_name_resolver`);
    - ``park_and_poweroff`` — end of plan: ``scope_park`` + wait
      ``ScopeHome`` + ``pi_shutdown`` (default True);
    - ``home_timeout`` — how long :meth:`park_and_wait_home` waits for the
      terminal ``ScopeHome`` event (default 120 s);
    - ``shutdown_timeout`` — RPC timeout for ``pi_shutdown`` (default: the
      transport's request timeout);
    - ``invoke_on_main`` — the marshalling callable for listener
      notifications (default: direct call);
    - ``now`` — the clock: ``now() -> epoch seconds`` (default
      :func:`time.time`) — injectable so tests run time-scaled;
    - ``poll_interval_s`` — how often the stacking loop wakes to check
      commands/deadlines (default 0.05 s).
    """

    def __init__(
        self,
        device: Any,
        plan: SchedulePlan,
        *,
        sunrise: datetime.datetime | None = None,
        resolver: NameResolver | None = None,
        park_and_poweroff: bool = True,
        home_timeout: float = 120.0,
        shutdown_timeout: float | None = None,
        invoke_on_main: InvokeOnMain | None = None,
        now: Callable[[], float] = time.time,
        poll_interval_s: float = 0.05,
    ) -> None:
        if not isinstance(plan, SchedulePlan):
            raise TypeError(f"plan must be a SchedulePlan, got {plan!r}")
        if poll_interval_s <= 0:
            raise ValueError(f"poll_interval_s must be > 0, got {poll_interval_s}")
        if not callable(now):
            raise TypeError(f"now must be a callable returning epoch seconds, got {now!r}")
        self._device = device
        self._plan = plan
        self._sunrise_deadline: float | None = (
            _as_epoch(sunrise, "sunrise") if sunrise is not None else None
        )
        self._resolver: NameResolver = (
            resolver if resolver is not None else default_name_resolver
        )
        self._park_and_poweroff = bool(park_and_poweroff)
        self._home_timeout = float(home_timeout)
        self._shutdown_timeout = shutdown_timeout
        self._invoke_on_main: InvokeOnMain = invoke_on_main or _direct_invoke
        self._now = now
        self._poll_interval_s = float(poll_interval_s)

        self._lock = threading.Lock()
        self._state = PlanRunnerState.IDLE
        self._job_index: int | None = None
        self._entry: QueueEntry | None = None
        self._planned: PlannedJob | None = None
        self._frames_stacked = 0
        self._job_start: float | None = None
        self._sunrise_reached = False
        self._error: str | None = None
        self._log: list[PlanRunnerEvent] = []
        self._listeners: list[PlanRunnerListener] = []
        self._commands: queue_module.Queue[str] = queue_module.Queue()
        self._worker: threading.Thread | None = None
        # async flags, set by device event handlers (reader thread)
        self._pending_error: str | None = None
        self._stack_finished = False

    # -- accessors ---------------------------------------------------------------

    @property
    def device(self) -> Any:
        """The device facade being driven."""
        return self._device

    @property
    def plan(self) -> SchedulePlan:
        """The schedule being run."""
        return self._plan

    @property
    def sunrise_deadline(self) -> float | None:
        """The sunrise limit as epoch seconds (None = no limit)."""
        return self._sunrise_deadline

    @property
    def park_and_poweroff(self) -> bool:
        """Whether the run ends with park + power off."""
        return self._park_and_poweroff

    @property
    def state(self) -> PlanRunnerState:
        """The current :class:`PlanRunnerState`."""
        with self._lock:
            return self._state

    @property
    def error(self) -> str | None:
        """The last error message, else None."""
        with self._lock:
            return self._error

    @property
    def sunrise_reached(self) -> bool:
        """Whether the sunrise hard stop fired."""
        with self._lock:
            return self._sunrise_reached

    @property
    def snapshot(self) -> PlanRunnerSnapshot:
        """An immutable :class:`PlanRunnerSnapshot` of the current state."""
        with self._lock:
            return self._snapshot_locked()

    @property
    def log(self) -> tuple[PlanRunnerEvent, ...]:
        """The runner's event log as a tuple of frozen :class:`PlanRunnerEvent`."""
        with self._lock:
            return tuple(self._log)

    def _snapshot_locked(self) -> PlanRunnerSnapshot:
        elapsed = 0.0
        if self._job_start is not None:
            elapsed = max(0.0, self._now() - self._job_start)
        duration = self._planned.duration_s if self._planned is not None else 0.0
        return PlanRunnerSnapshot(
            state=self._state,
            job_index=self._job_index,
            entry=self._entry,
            planned=self._planned,
            duration_s=duration,
            elapsed_s=elapsed,
            frames_stacked=self._frames_stacked,
            sunrise_reached=self._sunrise_reached,
            error=self._error,
        )

    # -- listeners ---------------------------------------------------------------

    @property
    def listeners(self) -> tuple[PlanRunnerListener, ...]:
        """The registered observer callbacks, in registration order."""
        return tuple(self._listeners)

    def add_listener(self, listener: PlanRunnerListener) -> PlanRunnerListener:
        """Register an observer callback (idempotent); returns it, so it can
        be used as a decorator. The listener receives a
        :class:`PlanRunnerSnapshot` after every transition and progress tick,
        marshalled via ``invoke_on_main``."""
        if listener not in self._listeners:
            self._listeners.append(listener)
        return listener

    def remove_listener(self, listener: PlanRunnerListener) -> None:
        """Unregister an observer callback (no-op when not registered)."""
        if listener in self._listeners:
            self._listeners.remove(listener)

    def _notify(self, snapshot: PlanRunnerSnapshot) -> None:
        """Call every listener with ``snapshot`` (a failing listener never
        breaks the runner or the other listeners)."""
        for listener in list(self._listeners):
            try:
                listener(snapshot)
            except Exception:
                logger.exception("plan runner listener failed")

    def _emit(self, snapshot: PlanRunnerSnapshot) -> None:
        """Marshal a listener notification through ``invoke_on_main``."""
        self._invoke_on_main(lambda: self._notify(snapshot))

    # -- event log -----------------------------------------------------------------

    def _log_event(self, state: PlanRunnerState, detail: str) -> None:
        """Append one :class:`PlanRunnerEvent` to the log (thread-safe)."""
        with self._lock:
            self._log.append(PlanRunnerEvent(ts=time.time(), state=state, detail=detail))

    # -- transitions -----------------------------------------------------------------

    def _transition(
        self,
        state: PlanRunnerState,
        *,
        job_index: Any = _UNSET,
        entry: Any = _UNSET,
        planned: Any = _UNSET,
        frames: Any = _UNSET,
        sunrise_reached: Any = _UNSET,
        error: Any = _UNSET,
        log_detail: str | None = None,
    ) -> PlanRunnerSnapshot:
        """Apply a state transition on the worker thread and notify the
        listeners (via ``invoke_on_main``) with the new snapshot."""
        with self._lock:
            self._state = state
            if job_index is not _UNSET:
                self._job_index = job_index
            if entry is not _UNSET:
                self._entry = entry
            if planned is not _UNSET:
                self._planned = planned
            if frames is not _UNSET:
                self._frames_stacked = frames
            if sunrise_reached is not _UNSET:
                self._sunrise_reached = sunrise_reached
            if error is not _UNSET:
                self._error = error
            if state in (PlanRunnerState.SLEWING, PlanRunnerState.STACKING):
                self._job_start = self._now()
            if state in (
                PlanRunnerState.IDLE,
                PlanRunnerState.PARKING,
                PlanRunnerState.SHUTDOWN,
                PlanRunnerState.DONE,
                PlanRunnerState.ABORTED,
            ):
                self._job_start = None
            snapshot = self._snapshot_locked()
            if log_detail is not None:
                self._log.append(
                    PlanRunnerEvent(ts=time.time(), state=state, detail=log_detail)
                )
        self._emit(snapshot)
        return snapshot

    # -- commands (thread-safe) --------------------------------------------------------

    def _command(self, cmd: str) -> None:
        """Enqueue a command when a run is active (no-op otherwise)."""
        with self._lock:
            active = self._state in _ACTIVE_STATES
        if active:
            self._commands.put(cmd)

    def stop(self) -> None:
        """Stop the plan gracefully: the current Stack is stopped, the
        remaining jobs are skipped, the run ends with the end-of-plan
        sequence (park + power off when ``park_and_poweroff``) in DONE.
        No-op when no run is active."""
        self._command(_CMD_STOP)

    def _drain_command(self) -> str | None:
        """Non-blocking: the oldest queued command, if any."""
        try:
            return self._commands.get_nowait()
        except queue_module.Empty:
            return None

    # -- start / run / wait --------------------------------------------------------------

    def start(self) -> threading.Thread:
        """Start the planned run on a daemon worker thread. Returns the
        worker :class:`threading.Thread`.

        Raises :class:`PlanRunnerStateError` when a run is already in flight
        (state not IDLE — wait for DONE/ABORTED first).
        """
        with self._lock:
            if self._state != PlanRunnerState.IDLE:
                raise PlanRunnerStateError(
                    f"cannot start while {self._state.value} — wait for DONE/ABORTED"
                )
            self._pending_error = None
            self._stack_finished = False
            self._sunrise_reached = False
            self._error = None
        while True:  # drain stale commands from an earlier run
            try:
                self._commands.get_nowait()
            except queue_module.Empty:
                break
        worker = threading.Thread(
            target=self._run, name="seestar-planning-runner", daemon=True
        )
        with self._lock:
            self._worker = worker
        worker.start()
        return worker

    def run(self, timeout: float | None = None) -> PlanRunnerSnapshot:
        """Run the plan to completion on a worker thread: :meth:`start` +
        join. Returns the final :class:`PlanRunnerSnapshot` (DONE or ABORTED);
        with a ``timeout`` and a still-running worker, returns the current
        snapshot."""
        worker = self.start()
        worker.join(timeout)
        return self.snapshot

    def wait(self, timeout: float | None = None) -> bool:
        """Join the worker (if any). Returns True when no worker is running
        (or it finished within ``timeout``)."""
        with self._lock:
            worker = self._worker
        if worker is None:
            return True
        worker.join(timeout)
        return not worker.is_alive()

    # -- device event handlers (run on the transport reader thread) ----------------------

    def _arm_device(self) -> None:
        """Subscribe to the device events the loop reacts to."""
        self._device.add_stacking_progress_handler(self._on_stacking_progress)
        self._device.add_event_handler(SCOPE_ERROR_EVENT, self._on_scope_error)
        self._device.add_event_handler(CONNECTION_LOST_EVENT, self._on_connection_lost)
        self._device.add_event_handler(STACK_FINISHED_EVENT, self._on_stack_finished)

    def _disarm_device(self) -> None:
        """Remove the device subscriptions (best-effort)."""
        try:
            self._device.remove_stacking_progress_handler(self._on_stacking_progress)
        except Exception:  # noqa: BLE001, S110
            pass
        for name, handler in (
            (SCOPE_ERROR_EVENT, self._on_scope_error),
            (CONNECTION_LOST_EVENT, self._on_connection_lost),
            (STACK_FINISHED_EVENT, self._on_stack_finished),
        ):
            try:
                self._device.remove_event_handler(name, handler)
            except Exception:  # noqa: BLE001, S110
                pass

    def _on_stacking_progress(self, progress: StackingProgress) -> None:
        """A ``Stack`` progress event: update the frame count and notify the
        listeners with a progress snapshot (state stays STACKING)."""
        with self._lock:
            if self._state != PlanRunnerState.STACKING:
                return
            self._frames_stacked = int(progress.frames)
            snapshot = self._snapshot_locked()
        self._emit(snapshot)

    def _on_scope_error(self, event: Any) -> None:
        """A ``scope_error`` event: record it as a pending async error."""
        payload = getattr(event, "payload", {}) or {}
        message = (
            f"scope_error on {payload.get('method', '?')!r}: "
            f"code {payload.get('code')} {payload.get('result')}"
        )
        with self._lock:
            self._pending_error = message
        self._log_event(self.state, message)

    def _on_connection_lost(self, event: Any) -> None:
        """A ``connection_lost`` event: record it as a pending async error."""
        payload = getattr(event, "payload", {}) or {}
        message = f"connection lost: {payload.get('reason', 'unknown')}"
        with self._lock:
            self._pending_error = message
        self._log_event(self.state, message)

    def _on_stack_finished(self, event: Any) -> None:
        """A ``stack_finished`` event: the Scope stopped the Stack on its own."""
        with self._lock:
            self._stack_finished = True

    def _consume_pending_error(self) -> str | None:
        """The pending async error (scope_error / connection_lost), if any,
        cleared."""
        with self._lock:
            error = self._pending_error
            self._pending_error = None
            return error

    def _consume_stack_finished(self) -> bool:
        """Whether a ``stack_finished`` event arrived since the last check."""
        with self._lock:
            finished = self._stack_finished
            self._stack_finished = False
            return finished

    # -- the run loop (worker thread) ------------------------------------------------------

    def _sunrise_hit(self) -> bool:
        """Whether the sunrise hard-stop deadline has passed."""
        return self._sunrise_deadline is not None and self._now() >= self._sunrise_deadline

    def _run(self) -> None:
        """Worker thread body: arm the device events, walk the runnable jobs,
        run the end-of-plan sequence, leave the terminal transition to here."""
        self._arm_device()
        try:
            outcome = self._loop()
        except Exception as exc:  # unexpected internal failure -> abort
            logger.exception("plan runner loop crashed")
            self._transition(
                PlanRunnerState.ABORTED,
                error=f"{type(exc).__name__}: {exc}",
                log_detail=f"aborted: {type(exc).__name__}: {exc}",
            )
            return
        finally:
            self._disarm_device()
        if outcome == "sunrise":
            self._log_event(PlanRunnerState.DONE, "sunrise reached — remaining jobs skipped")
        if self._park_and_poweroff:
            self._end_sequence()
        # the last error (skip / park-failure) stays visible in the DONE
        # snapshot — start() resets it for the next run
        self._transition(PlanRunnerState.DONE, log_detail="plan done")

    def _loop(self) -> str:
        """Walk the runnable jobs; returns ``"done"`` / ``"stop"`` / ``"sunrise"``."""
        for job in self._plan.jobs:
            if job.status == JOB_DROPPED:
                continue
            if self._sunrise_hit():
                with self._lock:
                    self._sunrise_reached = True
                self._log_event(self.state, "sunrise reached before job — skipping it")
                return "sunrise"
            outcome = self._process_job(job)
            if outcome in ("stop", "sunrise"):
                if outcome == "sunrise":
                    with self._lock:
                        self._sunrise_reached = True
                return outcome
        return "done"

    def _process_job(self, job: PlannedJob) -> str:
        """Run one planned job through SLEWING -> STACKING. Returns ``"next"``
        / ``"stop"`` / ``"sunrise"``."""
        entry = job.entry
        # -- resolve an unresolved name entry ------------------------------------
        if not entry.is_resolved:
            try:
                coord = _as_coord(self._resolver(entry.name))  # ty: ignore[invalid-argument-type]
                entry = QueueEntry.resolved(
                    entry.name,  # ty: ignore[invalid-argument-type]
                    coord,
                    mosaic=entry.mosaic,
                    exposure_s=entry.exposure_s,
                    gain=entry.gain,
                    duration_s=entry.duration_s,
                )
            except Exception as exc:  # noqa: BLE001
                return self._handle_error(job, entry, exc)
            self._log_event(
                self.state,
                f"resolved {entry.name!r} -> RA {coord.ra_hours:.4f}h Dec {coord.dec_deg:+.4f}°",
            )
        # -- SLEWING ---------------------------------------------------------------
        assert entry.coord is not None
        self._transition(
            PlanRunnerState.SLEWING,
            job_index=job.index,
            entry=entry,
            planned=job,
            frames=0,
            error=None,
            log_detail=(
                f"job {job.index} ({job.label}): goto RA {entry.coord.ra_hours:.4f}h "
                f"Dec {entry.coord.dec_deg:+.4f}°"
            ),
        )
        goto_name = entry.name if entry.name is not None else str(entry.coord)
        try:
            self._device.goto(entry.coord.ra_hours, entry.coord.dec_deg, name=goto_name)
        except Exception as exc:  # noqa: BLE001
            return self._handle_error(job, entry, exc)
        cmd = self._drain_command()
        if cmd == _CMD_STOP:
            return "stop"
        pending = self._consume_pending_error()
        if pending is not None:
            return self._handle_error(job, entry, pending)
        if self._sunrise_hit():
            with self._lock:
                self._sunrise_reached = True
            self._log_event(PlanRunnerState.SLEWING, "sunrise reached after slew")
            return "sunrise"
        # -- STACKING ---------------------------------------------------------------
        return self._stack_job(job, entry)

    def _stack_job(self, job: PlannedJob, entry: QueueEntry) -> str:
        """STACKING phase for one job: start the Stack with the entry's
        exposure/gain, run until the job's duration elapsed / sunrise /
        stop / stack_finished / async error. Returns ``"next"`` / ``"stop"`` /
        ``"sunrise"``."""
        self._transition(
            PlanRunnerState.STACKING,
            job_index=job.index,
            entry=entry,
            planned=job,
            frames=0,
            error=None,
            log_detail=(
                f"job {job.index} ({job.label}): start_stack exposure={entry.exposure_s:g}s "
                f"gain={entry.gain} mosaic={entry.mosaic!r} for {job.duration_s:g}s"
            ),
        )
        with self._lock:
            self._stack_finished = False
        outcome = self._start_stack_recovered(job, entry)
        if outcome is not None:
            return outcome
        while True:
            try:
                cmd = self._commands.get(timeout=self._poll_interval_s)
            except queue_module.Empty:
                cmd = None
            if cmd == _CMD_STOP:
                self._stop_stack_quietly()
                self._log_event(PlanRunnerState.STACKING, f"job {job.index} stopped by user")
                return "stop"
            pending = self._consume_pending_error()
            if pending is not None:
                self._stop_stack_quietly()
                return self._handle_error(job, entry, pending)
            if self._consume_stack_finished():
                self._log_event(
                    PlanRunnerState.STACKING, f"job {job.index}: stack finished on its own"
                )
                return "next"
            if self._sunrise_hit():
                self._stop_stack_quietly()
                with self._lock:
                    self._sunrise_reached = True
                self._log_event(
                    PlanRunnerState.STACKING,
                    f"job {job.index}: sunrise hard stop — stack stopped",
                )
                return "sunrise"
            with self._lock:
                frames = self._frames_stacked
                job_start = self._job_start
            elapsed = max(0.0, self._now() - job_start) if job_start is not None else 0.0
            if elapsed >= job.duration_s:
                self._stop_stack_quietly()
                self._log_event(
                    PlanRunnerState.STACKING,
                    f"job {job.index} done: {elapsed:.1f}s elapsed, {frames} sub-frames",
                )
                return "next"

    def _start_stack_recovered(self, job: PlannedJob, entry: QueueEntry) -> str | None:
        """Start the job's Stack, recovering once from a stale stacking state
        (a code-259 "already running" reply: stop, then retry once). Returns
        ``None`` on success, else the error outcome via :meth:`_handle_error`."""
        self._stop_stale_stack_if_stacking(job)
        try:
            self._device.start_stack(entry.exposure_s, entry.gain, entry.mosaic)
            return None
        except Exception as exc:  # noqa: BLE001
            if not (
                isinstance(exc, RpcError) and exc.reply.code == ALREADY_RUNNING_CODE
            ):
                return self._handle_error(job, entry, exc)
        self._log_event(
            PlanRunnerState.STACKING,
            f"job {job.index}: scope was still stacking — stopped it before starting",
        )
        self._stop_stack_quietly()
        try:
            self._device.start_stack(entry.exposure_s, entry.gain, entry.mosaic)
            return None
        except Exception as exc:  # noqa: BLE001
            return self._handle_error(job, entry, exc)

    def _stop_stale_stack_if_stacking(self, job: PlannedJob) -> None:
        """Before starting a Stack, read the Scope's mode — when it still
        reports stacking, stop the stale Stack first (best-effort, logged)."""
        try:
            state = self._device.state()
        except Exception as exc:  # noqa: BLE001
            logger.debug("state() before start_stack failed (ignored): %s", exc)
            return
        mode = getattr(state, "mode", "")
        stacking = getattr(state, "stacking", None)
        if mode != MODE_STACKING and str(getattr(stacking, "state", "")) != "working":
            return
        self._log_event(
            PlanRunnerState.STACKING,
            f"job {job.index}: scope was still stacking — stopped it before starting",
        )
        self._stop_stack_quietly()

    def _stop_stack_quietly(self) -> None:
        """Best-effort ``stop_stack`` (a failing stop must not mask the real
        outcome — e.g. the link is already down)."""
        try:
            self._device.stop_stack()
        except Exception as exc:  # noqa: BLE001
            logger.debug("stop_stack failed (ignored): %s", exc)

    def _handle_error(self, job: PlannedJob, entry: QueueEntry, error: Any) -> str:
        """Handle a step error: record it in the log and surface it in a
        snapshot, stop the current Stack best-effort, and advance to the
        next job (a flaky job never kills the plan). Returns ``"next"``."""
        message = _error_message(error)
        with self._lock:  # an exception from our own call supersedes a pending event
            self._pending_error = None
        self._log_event(self.state, f"error on job {job.index}: {message}")
        self._transition(
            self.state,
            job_index=job.index,
            entry=entry,
            planned=job,
            error=message,
            log_detail=f"job {job.index} skipped after error: {message}",
        )
        return "next"

    # -- end of plan: park -> wait ScopeHome -> power off ---------------------------------

    def _end_sequence(self) -> None:
        """End-of-plan sequence (worker thread): ``scope_park`` + wait for the
        terminal ``ScopeHome`` event, then ``pi_shutdown``. A park/home
        failure skips the power-off (the scope may not be safely parked) and
        is surfaced as ``error``."""
        self._transition(
            PlanRunnerState.PARKING,
            log_detail="end of plan: scope_park + wait ScopeHome",
        )
        try:
            payload, _state = self._device.park_and_wait_home(timeout=self._home_timeout)
        except Exception as exc:  # noqa: BLE001
            message = _error_message(exc)
            logger.warning("park/home at end of plan failed: %s", message)
            self._log_event(PlanRunnerState.PARKING, f"park failed: {message}")
            self._transition(
                PlanRunnerState.PARKING,
                error=message,
                log_detail="park failed — power-off skipped (scope not safely parked)",
            )
            return
        home_state = str(payload.get("state", ""))
        if home_state and home_state != SCOPE_HOME_COMPLETE_STATE:
            message = f"ScopeHome terminal state {home_state!r} — power-off skipped"
            self._log_event(PlanRunnerState.PARKING, message)
            self._transition(
                PlanRunnerState.PARKING,
                error=message,
                log_detail=message,
            )
            return
        self._log_event(
            PlanRunnerState.PARKING, f"ScopeHome {home_state or 'complete'} — arm parked"
        )
        self._transition(
            PlanRunnerState.SHUTDOWN,
            log_detail="end of plan: pi_shutdown (power off)",
        )
        try:
            self._device.pi_shutdown(timeout=self._shutdown_timeout)
            self._log_event(PlanRunnerState.SHUTDOWN, "pi_shutdown accepted — scope powering off")
        except Exception as exc:  # noqa: BLE001
            # the connection closes right after the acceptance reply — a
            # lost-link error here still means the shutdown was accepted
            message = _error_message(exc)
            logger.warning("pi_shutdown reply: %s", message)
            self._log_event(PlanRunnerState.SHUTDOWN, f"pi_shutdown: {message}")
