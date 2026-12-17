"""Observing — tonight's plan (queue) + editor, the night executor, the
Observe view wiring (ticket 03), and session capture (ticket 04).

Spec: ``.scratch/observing/spec.md``. Strict two-layer split (the sandbox has
no GTK, see docs/wiki/assumptions.md):

- **Pure layer** — :mod:`.queue` (the plan model: :class:`~.queue.QueueEntry`
  — including the planning-mode per-entry ``duration_s`` —
  :class:`~.queue.PlanQueue`, :class:`~.queue.QueueEvent`,
  :func:`~.queue.resolve_names`, :class:`~.queue.ResolutionReport`,
  :func:`~.queue.parse_entry_coords`, the stacking ranges mirrored from the
  link), :mod:`.planning` (the planning-mode schedule core:
  :func:`~.planning.plan_schedule` — estimated start/end per job + sunrise
  clamping — :class:`~.planning.SchedulePlan` / :class:`~.planning.PlannedJob`,
  :func:`~.planning.sunrise_for`), and :mod:`.queue_controller`
  (:class:`~.queue_controller.PlanQueueController`
  — the app-level shared controller the Observe view drives), and
  :mod:`.finding_chart` (ui-layout ticket 03 — the finding-chart core: the
  field image around a resolved queue target,
  :func:`~.finding_chart.build_finding_chart` /
  :func:`~.finding_chart.render_finding_chart_png`, reusing the catalog
  facade's cone search). These import
  **nothing** from ``gi`` and nothing from the link package —
  stdlib + :mod:`seestar_controller.catalog` only (the astropy visibility
  import in :mod:`.planning` and the matplotlib import in
  :mod:`.finding_chart` are lazy), fully unit-testable
  headless; a subprocess test enforces the boundary.
- **Executor layer** — :mod:`.plan_runner` (:class:`~.plan_runner.PlanRunner`
  — the app-orchestrated planning-mode run: per job goto → per-entry
  exposure/gain → stack for the duration → next, hard-stopped at sunrise,
  ending with ``scope_park`` → ``ScopeHome`` → ``pi_shutdown``) and
  :mod:`.executor` (:class:`~.executor.NightExecutor`,
  :class:`~.executor.ExecutorState`, :class:`~.executor.ExecutorSnapshot`,
  :class:`~.executor.ExecutorEvent`, the error policies): the headless night
  state machine driving the link Device facade through the queue; and
  :mod:`.observe_controller` (:class:`~.observe_controller.ObserveController`
  + :class:`~.observe_controller.ObserveViewState`, the pure binding of
  connection + queue + executor + preview stream + notification bus that the
  Observe view renders — ticket 03, plus the ticket-08 first-sub preview
  fallback (:class:`~.observe_controller.FirstSubFrame`,
  :func:`~.observe_controller.load_first_sub_frame`); and :mod:`.capture`
  (:class:`~.capture.SessionCapture` + :class:`~.capture.SessionLog`,
  :class:`~.capture.LogEvent` — sub-frames/Stacks downloaded into the current
  session as they arrive + the per-session event log — ticket 04 — plus the
  :class:`~.capture.FrameStoredEvent` / :data:`~.capture.FrameStoredListener`
  frame-stored event the app forwards to the Projects view for a live
  stored-data refresh during a night — ticket 07). These
  import **no ``gi``** but do import the link + store + ui controllers
  (stdlib + link + store + ui.connection / ui.notifications +
  :mod:`.queue`), so they are re-exported here **lazily** (PEP 562) —
  importing this package alone never pulls the link into ``sys.modules``.
- **Widget layer** — the PySide6 ports (``QueueEditor``, ``ObserveView``,
  ``SessionLogDialog``, ``StaleSessionDialog``, ``SessionReportPanel``) live
  in :mod:`seestar_controller.qt` (pyside6 tickets 01/10); the old GTK
  widget modules were removed in ticket 11, so
  ``import seestar_controller.observing`` never imports ``gi`` or
  ``PySide6``.
"""

from .planning import (
    JOB_DROPPED,
    JOB_OK,
    JOB_SHORTENED,
    JOB_STATUSES,
    SLEW_OVERHEAD_S,
    PlannedJob,
    SchedulePlan,
    format_clock,
    plan_schedule,
    sunrise_for,
)
from .queue import (
    DEFAULT_DURATION_S,
    DEFAULT_EXPOSURE_S,
    DEFAULT_GAIN,
    DEFAULT_MOSAIC,
    EVENT_ADDED,
    EVENT_CLEARED,
    EVENT_DUPLICATED,
    EVENT_MOVED,
    EVENT_REMOVED,
    EVENT_RESOLVED,
    EXPOSURE_MAX_S,
    EXPOSURE_MIN_S,
    GAIN_MAX,
    GAIN_MIN,
    MOSAIC_MAX_DEG,
    MOSAIC_MIN_DEG,
    QUEUE_EVENT_KINDS,
    Mosaic,
    NameResolver,
    PlanQueue,
    QueueEntry,
    QueueError,
    QueueEvent,
    QueueListener,
    ResolutionReport,
    default_name_resolver,
    describe_mosaic,
    format_duration,
    normalize_mosaic,
    parse_entry_coords,
    resolve_names,
)
from .queue_controller import PlanQueueController

#: Finding-chart names re-exported lazily from :mod:`.finding_chart`
#: (importing it pulls in matplotlib — the Agg render; importing this
#: package alone stays matplotlib-free, like the astropy import in
#: :mod:`.planning`).
_FINDING_CHART_EXPORTS = {
    "DEFAULT_FIELD_RADIUS_DEG": "finding_chart",
    "DEFAULT_FOV_DEG": "finding_chart",
    "MAX_FIELD_RADIUS_DEG": "finding_chart",
    "SCOPE_FOV_DEG": "finding_chart",
    "FieldStar": "finding_chart",
    "FindingChartError": "finding_chart",
    "FindingChartModel": "finding_chart",
    "StarLookup": "finding_chart",
    "build_finding_chart": "finding_chart",
    "default_star_lookup": "finding_chart",
    "entry_label": "finding_chart",
    "render_finding_chart_png": "finding_chart",
    "resolved_targets": "finding_chart",
}

#: Executor-layer names re-exported lazily from :mod:`.executor`,
#: :mod:`.observe_controller` and :mod:`.capture` (importing them pulls in the
#: link + store — only the executor path does; importing this package alone
#: stays link-free).
_EXECUTOR_EXPORTS = {
    "EXECUTOR_STATES": "executor",
    "ERROR_POLICIES": "executor",
    "ERROR_POLICY_ABORT": "executor",
    "ERROR_POLICY_SKIP": "executor",
    "ExecutorEvent": "executor",
    "ExecutorListener": "executor",
    "ExecutorSnapshot": "executor",
    "ExecutorState": "executor",
    "ExecutorStateError": "executor",
    "FrameStoredEvent": "capture",
    "FrameStoredListener": "capture",
    "NightExecutor": "executor",
    "PLAN_RUNNER_STATES": "plan_runner",
    "PlanRunner": "plan_runner",
    "PlanRunnerEvent": "plan_runner",
    "PlanRunnerListener": "plan_runner",
    "PlanRunnerSnapshot": "plan_runner",
    "PlanRunnerState": "plan_runner",
    "PlanRunnerStateError": "plan_runner",
    "CAPTURE_SOURCE": "capture",
    "KIND_CAPTURE": "capture",
    "KIND_ERROR": "capture",
    "KIND_EXECUTOR": "capture",
    "KIND_FRAME": "capture",
    "KIND_GOTO": "capture",
    "KIND_SESSION": "capture",
    "KIND_STACK": "capture",
    "LOG_KINDS": "capture",
    "LOG_SOURCE_CAPTURE": "capture",
    "LOG_SOURCE_EXECUTOR": "capture",
    "LOG_SOURCES": "capture",
    "SESSION_LOG_FILE": "capture",
    "LogEvent": "capture",
    "LogListener": "capture",
    "SessionCapture": "capture",
    "SessionLog": "capture",
    "classify_executor_event": "capture",
    "session_log_path": "capture",
    "DEFAULT_PREVIEW_MAX_FPS": "observe_controller",
    "CaptureFactory": "observe_controller",
    "ExecutorFactory": "observe_controller",
    "FIRST_SUB_PREVIEW_MAX_PX": "observe_controller",
    "FIRST_SUB_SOURCE": "observe_controller",
    "FirstSubFrame": "observe_controller",
    "InvokeOnMain": "observe_controller",
    "OBSERVE_SOURCE": "observe_controller",
    "ObserveController": "observe_controller",
    "ObserveStateError": "observe_controller",
    "ObserveViewListener": "observe_controller",
    "ObserveViewState": "observe_controller",
    "PreviewFrameListener": "observe_controller",
    "PreviewStreamFactory": "observe_controller",
    "StaleSessionError": "observe_controller",
    "default_capture_factory": "observe_controller",
    "default_executor_factory": "observe_controller",
    "default_preview_stream_factory": "observe_controller",
    "format_elapsed": "observe_controller",
    "format_session_time": "observe_controller",
    "format_target": "observe_controller",
    "load_first_sub_frame": "observe_controller",
}


def __getattr__(name: str):
    exports = {**_FINDING_CHART_EXPORTS, **_EXECUTOR_EXPORTS}
    if name in exports:
        from importlib import import_module

        module = import_module(f".{exports[name]}", __name__)
        return getattr(module, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    # session capture (lazy, imports link + store + ui.notifications):
    "CAPTURE_SOURCE",
    # pure layer (queue + queue_controller + planning + finding_chart):
    "DEFAULT_DURATION_S",
    "DEFAULT_EXPOSURE_S",
    "DEFAULT_FIELD_RADIUS_DEG",
    "DEFAULT_FOV_DEG",
    "DEFAULT_GAIN",
    "DEFAULT_MOSAIC",
    "DEFAULT_PREVIEW_MAX_FPS",
    "ERROR_POLICIES",
    "ERROR_POLICY_ABORT",
    "ERROR_POLICY_SKIP",
    "EVENT_ADDED",
    "EVENT_CLEARED",
    "EVENT_DUPLICATED",
    "EVENT_MOVED",
    "EVENT_REMOVED",
    "EVENT_RESOLVED",
    # executor layer (lazy, imports link + store):
    "EXECUTOR_STATES",
    "EXPOSURE_MAX_S",
    "EXPOSURE_MIN_S",
    "FIRST_SUB_PREVIEW_MAX_PX",
    "FIRST_SUB_SOURCE",
    "GAIN_MAX",
    "GAIN_MIN",
    "JOB_DROPPED",
    "JOB_OK",
    "JOB_SHORTENED",
    "JOB_STATUSES",
    "KIND_CAPTURE",
    "KIND_ERROR",
    "KIND_EXECUTOR",
    "KIND_FRAME",
    "KIND_GOTO",
    "KIND_SESSION",
    "KIND_STACK",
    "LOG_KINDS",
    "LOG_SOURCES",
    "LOG_SOURCE_CAPTURE",
    "LOG_SOURCE_EXECUTOR",
    "MAX_FIELD_RADIUS_DEG",
    "MOSAIC_MAX_DEG",
    "MOSAIC_MIN_DEG",
    "OBSERVE_SOURCE",
    "PLAN_RUNNER_STATES",
    "QUEUE_EVENT_KINDS",
    "SCOPE_FOV_DEG",
    "SESSION_LOG_FILE",
    "SLEW_OVERHEAD_S",
    "CaptureFactory",
    "ExecutorEvent",
    "ExecutorFactory",
    "ExecutorListener",
    "ExecutorSnapshot",
    "ExecutorState",
    "ExecutorStateError",
    "FieldStar",
    "FindingChartError",
    "FindingChartModel",
    "FirstSubFrame",
    "FrameStoredEvent",
    "FrameStoredListener",
    "InvokeOnMain",
    "LogEvent",
    "LogListener",
    "Mosaic",
    "NameResolver",
    "NightExecutor",
    "ObserveController",
    "ObserveStateError",
    "ObserveViewListener",
    "ObserveViewState",
    "PlanQueue",
    "PlanQueueController",
    "PlanRunner",
    "PlanRunnerEvent",
    "PlanRunnerListener",
    "PlanRunnerSnapshot",
    "PlanRunnerState",
    "PlanRunnerStateError",
    "PlannedJob",
    "PreviewFrameListener",
    "PreviewStreamFactory",
    "QueueEntry",
    "QueueError",
    "QueueEvent",
    "QueueListener",
    "ResolutionReport",
    "SchedulePlan",
    "SessionCapture",
    "SessionLog",
    "StaleSessionError",
    "StarLookup",
    "build_finding_chart",
    "classify_executor_event",
    "default_capture_factory",
    "default_executor_factory",
    "default_name_resolver",
    "default_preview_stream_factory",
    "default_star_lookup",
    "describe_mosaic",
    "entry_label",
    "format_clock",
    "format_duration",
    "format_elapsed",
    "format_session_time",
    "format_target",
    "load_first_sub_frame",
    "normalize_mosaic",
    "parse_entry_coords",
    "plan_schedule",
    "render_finding_chart_png",
    "resolve_names",
    "resolved_targets",
    "session_log_path",
    "sunrise_for",
]
