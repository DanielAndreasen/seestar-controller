"""The Observe (Plan) page widget — the PySide6 WIDGET layer port of
:mod:`seestar_controller.observing.observe_view` (pyside6-migration ticket
01).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.observing.observe_controller` /
:mod:`.queue_controller` / :mod:`.executor`) or eagerly by the package
``__init__`` — the pure layer stays toolkit-free and headless-testable (see
``tests/test_pyside6_boundary.py``).

:class:`ObserveView` is a thin observer over the pure
:class:`~seestar_controller.observing.observe_controller.ObserveController`
(the app owns one shared instance; the window passes it down via
:func:`seestar_controller.qt.views.build_view`):

- **left pane** — the :class:`~.queue_editor.QueueEditor` plus the night
  controls: **Start night**, **Pause/Resume** (one toggle button), **Skip**,
  **Stop**, **Park**, **Session log** — all bound to the controller's
  passthroughs, with an inline status label for errors (start without
  connection/project, park while disconnected) and for the busy state of an
  in-flight stop (while the executor stops and the final Stacked frame is
  still downloading, the night controls are disabled and the status row
  shows "Stopping… downloading final frames…" until the executor reaches
  ``done`` and the capture has stored the final frames). **Start night**
  hitting a stale open session opens a small resume / close-and-start-new
  dialog instead of surfacing the raw
  :class:`~seestar_controller.store.errors.SessionOpenError`;
- **right pane** — the **Night progress** group: current target
  (name + RA/Dec), executor state, sub-frames stacked, elapsed, queue
  position, session;
- the **planning panel** (planning-mode ticket 01, below the queue editor)
  holds the editable plan start time (default: now, follows the clock until
  edited), the sunrise limit for the default location + clamp warnings, and
  the Run/Stop plan buttons; the queue rows show each job's duration and
  estimated start–end clock times (via
  :meth:`~seestar_controller.qt.queue_editor.QueueEditor.set_plan`);
- the two panes sit in a :class:`QSplitter` (the Qt counterpart of the GTK
  ``Gtk.Paned`` — keeps both panes visible on a wide window). When built as
  the app's Observe **page** (pyside6-migration ticket 10,
  :func:`seestar_controller.qt.views.build_view` passes ``sections``), the
  ported night-timeline view
  (:class:`~seestar_controller.qt.visibility_view.VisibilityView`) and drift
  plot (:class:`~seestar_controller.qt.astrometry_view.DriftPlotView`) follow
  below the splitter in a vertical :class:`QScrollArea` (the Qt counterpart
  of the GTK page's scrolled content box);
- the **Session log** button opens the ported
  :class:`~seestar_controller.qt.session_log_dialog.SessionLogDialog` (the
  capture's event log + the embedded session-report panel, ticket 10)
  instead of the ticket-01 MVP plain-text dialog.

ui-layout ticket 02: the scope/environment widgets that used to live here
moved OFF this page ONTO the **Status** page
(:mod:`seestar_controller.qt.status_view`) — the live preview, the dew-heater
/ LP-filter toggles + power slider, the "Scope status" telemetry group and
the "Weather" readout now live in :mod:`seestar_controller.qt.scope_panels`
and are composed there; the preview lives on Status ONLY (also during a
running night), and the connection panel moved from the window toolbar to
the Status page too. This page keeps the queue editor, the planning panel,
the night controls and the progress readout (the Plan page, ticket 03).

The widget re-renders on every
:class:`~seestar_controller.observing.observe_controller.ObserveViewState`
snapshot (it registers as a controller listener); it never blocks the main
loop — all heavy work (executor, sunrise lookup) lives in worker threads.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from datetime import datetime
from datetime import time as dt_time
from typing import Any

from PySide6.QtCore import Qt, QTime, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.link.device import plain_rpc_message
from seestar_controller.observing.observe_controller import (
    ObserveController,
    ObserveStateError,
    ObserveViewState,
    format_elapsed,
    format_target,
)
from seestar_controller.observing.plan_runner import PlanRunner, PlanRunnerState
from seestar_controller.observing.planning import (
    SchedulePlan,
    format_clock,
    plan_schedule,
    sunrise_for,
)
from seestar_controller.observing.queue_controller import PlanQueueController
from seestar_controller.store.errors import SessionOpenError
from seestar_controller.store.sessions import Session, get_open_session
from seestar_controller.ui.connection import ConnectionStatus
from seestar_controller.ui.mode import OFFLINE_SCOPE_TOOLTIP
from seestar_controller.visibility.site import Site

from .queue_editor import QueueEditor
from .session_log_dialog import SessionLogDialog

logger = logging.getLogger(__name__)

#: Left-pane width at construction (pixels; the user can drag the splitter).
LEFT_PANE_POSITION = 560

#: Minimum content height of the ticket-10 sections scroll area (pixels) —
#: the same convention as the GTK page's scrolled content box
#: (:data:`seestar_controller.qt.views.PAGE_MIN_CONTENT_HEIGHT`).
SECTIONS_MIN_CONTENT_HEIGHT = 200

#: Status text shown while a stop is in flight: the executor is stopping and
#: the capture is downloading the final Stacked frame.
STOPPING_STATUS_TEXT = "Stopping… downloading final frames…"

#: Title of the "Plan" group on the Observe tab (planning-mode ticket 01).
PLAN_GROUP_TITLE = "Plan (timed schedule)"

#: Tooltip of the plan start-time edit (planning-mode ticket 01): the
#: estimated start/end clock times of every job are computed from it.
PLAN_START_TOOLTIP = (
    "Plan start time (default: now) — the estimated start→end clock times of "
    "each job are computed from it, plus a fixed slew overhead per job"
)

#: Tooltip of the plan "Now" button: reset the start time to now and re-enable
#: following the clock.
PLAN_NOW_TOOLTIP = "Reset the plan start time to now"

#: Tooltip of the "Run plan" button (planning-mode ticket 01): run the timed
#: schedule app-orchestrated (per job goto → entry exposure/gain → stack for
#: the duration → next; hard stop at sunrise; end: park → ScopeHome →
#: pi_shutdown).
PLAN_RUN_TOOLTIP = (
    "Run the timed schedule (per job: goto → exposure/gain → stack for the "
    "duration → next; hard stop at sunrise; end of plan: park + power off)"
)

#: Tooltip of the "Stop plan" button (planning-mode ticket 01).
PLAN_STOP_TOOLTIP = "Stop the planned run gracefully (still parks + powers off)"

#: Interval (milliseconds) of the plan timer: while the start time follows
#: "now" (default), the estimated times are refreshed when the minute changes.
PLAN_TIMER_INTERVAL_MS = 1000

_STATUS_STYLES = {
    "error": "color: #c01c28;",
    "dim": "color: #9a9996;",
}


def _direct_invoke(callback: Callable[[], None]) -> None:
    callback()


#: The default plan-runner factory (planning-mode ticket 01): builds a
#: :class:`~seestar_controller.observing.plan_runner.PlanRunner` for the
#: connected device + the computed schedule. Injectable via the
#: ``plan_runner_factory`` kwarg (tests pass a fake).
PlanRunnerFactory = Callable[..., Any]


def default_plan_runner_factory(
    device: Any,
    plan: SchedulePlan,
    *,
    sunrise: datetime | None,
    invoke_on_main: Callable[[Callable[[], None]], Any],
) -> Any:
    """Build the :class:`PlanRunner` driving ``device`` through ``plan``."""
    return PlanRunner(device, plan, sunrise=sunrise, invoke_on_main=invoke_on_main)


class _StaleSessionDialog(QDialog):
    """The MVP stale-session prompt: Resume / Close-and-start-new."""

    def __init__(
        self,
        session: Session,
        *,
        on_resume: Callable[[], None],
        on_close_and_start_new: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Session still open")
        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(
                f"Session {session.id} from {session.started_at} is still open.\n"
                "Resume it, or close it and start a new night?"
            )
        )
        buttons = QDialogButtonBox()
        resume_button = buttons.addButton("Resume", QDialogButtonBox.ButtonRole.AcceptRole)
        close_button = buttons.addButton(
            "Close and start new", QDialogButtonBox.ButtonRole.DestructiveRole
        )
        resume_button.clicked.connect(lambda _c=False: (self.accept(), on_resume()))
        close_button.clicked.connect(lambda _c=False: (self.accept(), on_close_and_start_new()))
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class ObserveView(QWidget):
    """The Observe (Plan) view: queue editor + planning panel + night controls
    on the left, the night-progress readout on the right, driven by a pure
    :class:`~seestar_controller.observing.observe_controller.ObserveController`.

    The **planning panel** (planning-mode ticket 01, below the queue editor)
    holds the editable plan start time (default: now, follows the clock until
    edited), the sunrise limit for the default location + clamp warnings, and
    the Run/Stop plan buttons; the queue rows show each job's duration and
    estimated start–end clock times (via
    :meth:`~seestar_controller.qt.queue_editor.QueueEditor.set_plan`).

    ui-layout ticket 02: the scope/environment widgets that used to live on
    this page moved to the **Status** page — the live preview (Status only,
    also during a running night), the dew-heater / LP-filter toggles + power
    slider, the "Scope status" telemetry group and the "Weather" readout now
    live in :mod:`seestar_controller.qt.scope_panels`, composed by
    :mod:`seestar_controller.qt.status_view`; the connection panel moved off
    the window toolbar there too. This page keeps the queue editor, the
    planning panel, the night controls and the progress readout (the Plan
    page, ticket 03).

    - ``observe_controller`` — the app's shared controller (required);
    - ``queue_controller`` — the queue editor's controller (defaults to the
      observe controller's own queue controller);
    - ``project`` — the store project the Start button passes to
      ``start_night`` (defaults to the controller's project, set via
      :meth:`~.observe_controller.ObserveController.set_project`);
    - ``sections`` — optional extra widgets shown below the two-pane splitter
      in a vertical scroll area (the app's Observe page passes the ported
      night-timeline view + drift plot there, pyside6-migration ticket 10);
    - ``invoke_on_main`` — marshals dialog-presenting callbacks onto the Qt
      main thread (the app binds it to a zero-timer call);
    - ``settings`` — an optional ``settings() -> mapping`` callable (the app
      page passes the live ``AppState.settings``); the sunrise limit is
      computed from the DEFAULT location resolved from it via
      :meth:`~seestar_controller.visibility.site.Site.from_settings` (with the
      legacy ``site_*`` fallback);
    - ``plan_runner_factory`` — injectable factory for the planning-mode run
      (planning-mode ticket 01): ``(device, plan, *, sunrise, invoke_on_main)
      -> runner`` (default: :func:`default_plan_runner_factory`, building a
      :class:`~seestar_controller.observing.plan_runner.PlanRunner`);
    - ``sunrise_provider`` — injectable ``() -> datetime | None`` sunrise
      limit for the default location/tonight (default: computed from the
      live ``settings`` via :func:`~seestar_controller.observing.planning.sunrise_for`
      on a worker thread — astropy must not block the main loop; tests inject
      a fake).
    """

    def __init__(
        self,
        observe_controller: ObserveController,
        *,
        queue_controller: PlanQueueController | None = None,
        project: Any = None,
        sections: tuple[QWidget, ...] = (),
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        settings: Callable[[], Mapping[str, Any]] | None = None,
        plan_runner_factory: PlanRunnerFactory | None = None,
        sunrise_provider: Callable[[], datetime | None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._controller = observe_controller
        self._queue_controller = (
            queue_controller
            if queue_controller is not None
            else observe_controller.queue_controller
        )
        self._project = project
        self._invoke_on_main = invoke_on_main or _direct_invoke
        #: the thread the widget was constructed on (the Qt main thread) —
        #: :meth:`_marshal` runs callbacks directly there, queued elsewhere
        self._main_thread_id = threading.get_ident()
        self._log_dialog: SessionLogDialog | None = None
        self._stale_dialog: _StaleSessionDialog | None = None
        #: offline-analysis ticket 01 (ported in pyside6-migration ticket
        #: 12): while the app is in offline mode the scope-dependent night
        #: controls are gated (disabled + offline tooltip) — see
        #: :meth:`set_scope_gated`.
        self._scope_gated = False
        #: the settings callable (resolves the default location for the
        #: sunrise limit; planning mode)
        self._settings = settings
        #: planning-mode state (ticket 01): the sunrise limit (None until
        #: known / polar night), the current estimated schedule, whether the
        #: start time still follows "now", the running plan runner (if any),
        #: the runner listener (kept as an attribute so teardown can remove
        #: exactly it), and the plan timer (refreshes the estimated times
        #: while the start time follows the clock)
        self._sunrise: datetime | None = None
        self._sunrise_known = False
        self._plan: SchedulePlan | None = None
        self._plan_auto_now = True
        self._plan_last_minute: tuple[int, int] | None = None
        self._plan_runner: Any | None = None
        self._plan_runner_factory: PlanRunnerFactory = (
            plan_runner_factory if plan_runner_factory is not None else default_plan_runner_factory
        )
        self._sunrise_provider = sunrise_provider

        def plan_listener(snapshot: Any) -> None:
            self._marshal(lambda s=snapshot: self._on_plan_snapshot(s))

        self._plan_listener = plan_listener
        self._plan_timer = QTimer(self)
        self._plan_timer.setInterval(PLAN_TIMER_INTERVAL_MS)
        self._plan_timer.timeout.connect(self._on_plan_timer_tick)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter = splitter
        # qa-smoke issue 02: the left pane's content (queue editor, plan
        # group, night controls) is taller than a normal window on short
        # screens, and a plain widget inside the splitter gets squeezed
        # instead. The pane therefore lives in a vertical scroll area (like
        # the sections below the splitter, see below), so it scrolls at
        # short window heights instead of clipping.
        self._left_pane_scroll = QScrollArea()
        self._left_pane_scroll.setObjectName("leftPaneScroll")
        self._left_pane_scroll.setWidgetResizable(True)
        self._left_pane_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        left_pane = self._build_left_pane()
        # a QScrollArea does not propagate its content's minimum WIDTH, so
        # pin the scroll area to the pane's minimum width + frame/scrollbar
        # chrome — otherwise the splitter may give the pane less than its
        # content needs and the rows clip horizontally (qa-smoke issue 02)
        self._left_pane_scroll.setMinimumWidth(
            left_pane.minimumSizeHint().width()
            + 2 * self._left_pane_scroll.frameWidth()
            + self._left_pane_scroll.verticalScrollBar().sizeHint().width()
        )
        self._left_pane_scroll.setWidget(left_pane)
        splitter.addWidget(self._left_pane_scroll)
        splitter.addWidget(self._build_right_pane())
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([LEFT_PANE_POSITION, 640])

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(splitter, stretch=1)
        # pyside6-migration ticket 10: the ported page sections (night
        # timeline + drift plot) below the splitter, in a vertical scroll
        # area so the two panes keep their space on a short window
        self._sections: tuple[QWidget, ...] = sections
        if sections:
            sections_page = QWidget()
            sections_layout = QVBoxLayout(sections_page)
            sections_layout.setContentsMargins(0, 0, 0, 0)
            sections_layout.setSpacing(12)
            for section in sections:
                sections_layout.addWidget(section)
            sections_layout.addStretch(1)
            scrolled = QScrollArea()
            scrolled.setWidgetResizable(True)
            scrolled.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scrolled.setMinimumHeight(SECTIONS_MIN_CONTENT_HEIGHT)
            scrolled.setWidget(sections_page)
            layout.addWidget(scrolled)

        self._controller.add_listener(self._on_state)
        self.destroyed.connect(lambda *_a: self._on_destroyed())
        self._on_state(self._controller.snapshot)
        # planning mode (ticket 01): re-render the estimated schedule on every
        # queue change, compute the sunrise limit once (worker thread), and
        # start the plan timer + the initial schedule
        self._queue_controller.add_listener(self._on_queue_changed_for_plan)
        # defer the sunrise fetch to the next main-loop pass so the worker
        # thread never races the construction
        QTimer.singleShot(0, self, self._fetch_sunrise)
        self._recompute_plan()
        self._plan_timer.start()

    # -- construction ------------------------------------------------------------

    def _build_left_pane(self) -> QWidget:
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(12, 12, 12, 12)
        left_layout.setSpacing(12)

        self._queue_editor = QueueEditor(self._queue_controller)
        left_layout.addWidget(self._queue_editor, stretch=1)

        # planning mode (ticket 01): the timed-schedule panel — editable plan
        # start time (default now), the sunrise limit + clamp warnings, the
        # estimated start–end times rendered into the queue rows above, and
        # Run/Stop for the app-orchestrated plan run
        plan_group = QGroupBox(PLAN_GROUP_TITLE)
        plan_layout = QVBoxLayout(plan_group)
        plan_form = QFormLayout()
        self._start_time_edit = QTimeEdit()
        self._start_time_edit.setDisplayFormat("HH:mm")
        self._start_time_edit.setToolTip(PLAN_START_TOOLTIP)
        now = datetime.now()
        self._start_time_edit.setTime(QTime(now.hour, now.minute, now.second))
        self._start_time_edit.timeChanged.connect(self._on_start_time_changed)
        self._now_button = QPushButton("Now")
        self._now_button.setToolTip(PLAN_NOW_TOOLTIP)
        self._now_button.clicked.connect(self._on_now_clicked)
        start_row = QWidget()
        start_row_layout = QHBoxLayout(start_row)
        start_row_layout.setContentsMargins(0, 0, 0, 0)
        start_row_layout.addWidget(self._start_time_edit)
        start_row_layout.addWidget(self._now_button)
        start_row_layout.addStretch(1)
        plan_form.addRow("Start", start_row)
        self._sunrise_label = QLabel("…")
        plan_form.addRow("Sunrise", self._sunrise_label)
        plan_layout.addLayout(plan_form)
        self._plan_warnings_label = QLabel("")
        self._plan_warnings_label.setWordWrap(True)
        plan_layout.addWidget(self._plan_warnings_label)
        plan_buttons = QHBoxLayout()
        self._run_plan_button = QPushButton("Run plan")
        self._run_plan_button.setToolTip(PLAN_RUN_TOOLTIP)
        self._run_plan_button.clicked.connect(self._on_run_plan_clicked)
        self._stop_plan_button = QPushButton("Stop plan")
        self._stop_plan_button.setToolTip(PLAN_STOP_TOOLTIP)
        self._stop_plan_button.setEnabled(False)
        self._stop_plan_button.clicked.connect(self._on_stop_plan_clicked)
        plan_buttons.addWidget(self._run_plan_button)
        plan_buttons.addWidget(self._stop_plan_button)
        plan_buttons.addStretch(1)
        plan_layout.addLayout(plan_buttons)
        left_layout.addWidget(plan_group)
        self._plan_group = plan_group

        controls = QHBoxLayout()
        self._start_button = QPushButton("Start night")
        self._start_button.setToolTip("Start the queue against the connected scope")
        self._start_button.clicked.connect(self._on_start_clicked)
        self._pause_button = QPushButton("Pause")
        self._pause_button.setToolTip("Pause / resume the current target")
        self._pause_button.clicked.connect(self._on_pause_clicked)
        self._skip_button = QPushButton("Skip")
        self._skip_button.setToolTip("Skip the current target")
        self._skip_button.clicked.connect(lambda _c=False: self._controller.skip())
        self._stop_button = QPushButton("Stop")
        self._stop_button.setToolTip("Stop the night gracefully")
        self._stop_button.clicked.connect(lambda _c=False: self._controller.stop())
        self._park_button = QPushButton("Park")
        self._park_button.setToolTip("Park the scope now")
        self._park_button.clicked.connect(self._on_park_clicked)
        #: the default (connected-mode) tooltips of the night-control
        #: buttons, kept so set_scope_gated can restore them when ungating
        self._night_tooltips = {
            self._start_button: "Start the queue against the connected scope",
            self._pause_button: "Pause / resume the current target",
            self._skip_button: "Skip the current target",
            self._stop_button: "Stop the night gracefully",
            self._park_button: "Park the scope now",
        }
        self._log_button = QPushButton("Session log")
        self._log_button.setToolTip("Open the event log of the current session")
        self._log_button.clicked.connect(self._on_log_clicked)
        for button in (
            self._start_button,
            self._pause_button,
            self._skip_button,
            self._stop_button,
            self._park_button,
            self._log_button,
        ):
            controls.addWidget(button)
        controls.addStretch(1)
        left_layout.addLayout(controls)

        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        left_layout.addWidget(self._status_label)
        return left

    def _build_right_pane(self) -> QWidget:
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(12, 12, 12, 12)
        right_layout.setSpacing(8)

        # ui-layout ticket 02: the live preview moved to the Status page
        # (Status only, also during a running night) — the right pane keeps
        # the night-progress readout
        group = QGroupBox("Night progress")
        form = QFormLayout(group)
        self._target_value = QLabel("—")
        self._state_value = QLabel("—")
        self._frames_value = QLabel("—")
        self._elapsed_value = QLabel("—")
        self._queue_value = QLabel("—")
        self._session_value = QLabel("—")
        form.addRow("Target", self._target_value)
        form.addRow("State", self._state_value)
        form.addRow("Sub-frames stacked", self._frames_value)
        form.addRow("Elapsed on target", self._elapsed_value)
        form.addRow("Queue position", self._queue_value)
        form.addRow("Session", self._session_value)
        right_layout.addWidget(group)
        right_layout.addStretch(1)
        return right

    # -- public helpers (also used by the widget tests) ------------------------------

    @property
    def controller(self) -> ObserveController:
        """The pure-layer observe controller backing this view."""
        return self._controller

    @property
    def queue_controller(self) -> PlanQueueController:
        """The plan-queue controller behind the editor."""
        return self._queue_controller

    @property
    def queue_editor(self) -> QueueEditor:
        """The queue editor widget (left pane)."""
        return self._queue_editor

    @property
    def plan_group(self) -> QGroupBox:
        """The planning-mode "Plan (timed schedule)" group (left pane)."""
        return self._plan_group

    @property
    def start_time_edit(self) -> QTimeEdit:
        """The editable plan start time (planning mode; default now)."""
        return self._start_time_edit

    @property
    def now_button(self) -> QPushButton:
        return self._now_button

    @property
    def sunrise_label(self) -> QLabel:
        """The sunrise-limit label of the plan group."""
        return self._sunrise_label

    @property
    def plan_warnings_label(self) -> QLabel:
        """The sunrise-clamp warnings label of the plan group."""
        return self._plan_warnings_label

    @property
    def run_plan_button(self) -> QPushButton:
        return self._run_plan_button

    @property
    def stop_plan_button(self) -> QPushButton:
        return self._stop_plan_button

    @property
    def plan_timer(self) -> QTimer:
        """The plan timer (refreshes the estimated times while the start
        time follows "now")."""
        return self._plan_timer

    @property
    def plan(self) -> SchedulePlan | None:
        """The current estimated schedule (None before the first recompute)."""
        return self._plan

    @property
    def plan_runner(self) -> Any | None:
        """The running/last planning-mode runner (None before Run plan)."""
        return self._plan_runner

    @property
    def sunrise(self) -> datetime | None:
        """The sunrise limit in force (None until known / polar night)."""
        return self._sunrise

    @property
    def splitter(self) -> QSplitter:
        """The two-pane split."""
        return self._splitter

    @property
    def left_pane_scroll(self) -> QScrollArea:
        """The scroll area wrapping the left pane (qa-smoke issue 02: the
        pane's content is taller than a normal window, so it scrolls)."""
        return self._left_pane_scroll

    @property
    def start_button(self) -> QPushButton:
        return self._start_button

    @property
    def project(self) -> Any:
        """The project the Start button passes to ``start_night`` (set via
        the constructor or :meth:`set_project`)."""
        return self._project

    @property
    def pause_button(self) -> QPushButton:
        return self._pause_button

    @property
    def skip_button(self) -> QPushButton:
        return self._skip_button

    @property
    def stop_button(self) -> QPushButton:
        return self._stop_button

    @property
    def park_button(self) -> QPushButton:
        return self._park_button

    @property
    def log_button(self) -> QPushButton:
        """The 'Session log' button."""
        return self._log_button

    @property
    def log_dialog(self) -> SessionLogDialog | None:
        """The currently open session log dialog (None when closed/never opened)."""
        return self._log_dialog

    @property
    def sections(self) -> tuple[QWidget, ...]:
        """The extra page sections below the two-pane splitter (the ported
        night-timeline view + drift plot on the app's Observe page,
        pyside6-migration ticket 10; empty for the bare widget)."""
        return self._sections

    @property
    def stale_dialog(self) -> _StaleSessionDialog | None:
        """The currently open stale-session (resume/close) dialog, None when
        closed/never opened."""
        return self._stale_dialog

    @property
    def status_label(self) -> QLabel:
        return self._status_label

    def set_project(self, project: Any) -> None:
        """Set the project the Start button passes to ``start_night``."""
        self._project = project
        self._on_state(self._controller.snapshot)

    def row_subtitles(self) -> dict[str, str]:
        """The current progress-row values (test helper)."""
        return {
            "target": self._target_value.text(),
            "state": self._state_value.text(),
            "frames": self._frames_value.text(),
            "elapsed": self._elapsed_value.text(),
            "queue": self._queue_value.text(),
            "session": self._session_value.text(),
        }

    def set_scope_gated(self, gated: bool) -> None:
        """Gate/ungate the night controls (offline-analysis ticket 01,
        ported in pyside6-migration ticket 12): in offline mode every
        scope-dependent control is disabled and carries the offline tooltip;
        ungating re-renders from the current snapshot. (ui-layout ticket 02:
        the live preview and the scope toggles moved to the Status page and
        are gated there.)"""
        self._scope_gated = bool(gated)
        self._on_state(self._controller.snapshot)

    # -- planning mode (planning-mode ticket 01) ---------------------------------------

    def _plan_start_datetime(self) -> datetime:
        """The plan start time: today's date + the start-time edit's time, as
        an aware local datetime (the estimates are clock times of tonight)."""
        now = datetime.now().astimezone()
        t = self._start_time_edit.time()
        clock = dt_time(t.hour(), t.minute(), t.second())
        return datetime.combine(now.date(), clock, tzinfo=now.tzinfo)

    def _recompute_plan(self) -> SchedulePlan:
        """Recompute the estimated schedule from the queue + the editable
        start time + the sunrise limit, push it into the queue editor (the
        rows then show duration + estimated start–end), and refresh the
        sunrise/clamp-warning labels and the Run/Stop buttons."""
        start = self._plan_start_datetime()
        self._plan_last_minute = (start.hour, start.minute)
        sunrise = self._sunrise if self._sunrise_known else None
        plan = plan_schedule(self._queue_controller.entries, start, sunrise=sunrise)
        self._plan = plan
        self._queue_editor.set_plan(plan)
        if not self._sunrise_known:
            self._sunrise_label.setText("…")
        elif self._sunrise is None:
            self._sunrise_label.setText("— (no sunrise tonight / site not set)")
        else:
            suffix = " — plan clamped" if plan.clamped else ""
            self._sunrise_label.setText(f"{format_clock(self._sunrise)}{suffix}")
        if plan.warnings:
            self._plan_warnings_label.setText("\n".join(plan.warnings))
            self._plan_warnings_label.setStyleSheet(_STATUS_STYLES["error"])
        else:
            self._plan_warnings_label.setText("")
            self._plan_warnings_label.setStyleSheet("")
        self._update_plan_buttons()
        return plan

    def _update_plan_buttons(self) -> None:
        """Run/Stop plan button sensitivity: Run needs a connected scope (and
        not offline-gated), a non-empty runnable schedule and no run in
        flight; Stop needs a run in flight."""
        connected = self._controller.connection.status == ConnectionStatus.CONNECTED
        runner_active = (
            self._plan_runner is not None
            and self._plan_runner.state
            in (PlanRunnerState.SLEWING, PlanRunnerState.STACKING)
        )
        runnable = self._plan is not None and bool(self._plan.runnable_jobs)
        gated = self._scope_gated
        self._run_plan_button.setToolTip(
            OFFLINE_SCOPE_TOOLTIP if gated else PLAN_RUN_TOOLTIP
        )
        self._stop_plan_button.setToolTip(
            OFFLINE_SCOPE_TOOLTIP if gated else PLAN_STOP_TOOLTIP
        )
        self._run_plan_button.setEnabled(
            connected and not gated and not runner_active and runnable
        )
        self._stop_plan_button.setEnabled(runner_active and not gated)

    def _on_queue_changed_for_plan(self, event: Any) -> None:
        """Queue listener (planning mode): the queue changed -> recompute the
        estimated schedule (the editor re-renders its rows itself too)."""
        self._recompute_plan()

    def _on_start_time_changed(self, _time: QTime) -> None:
        """The user edited the start time: stop following the clock and
        recompute the estimated times from the new start."""
        self._plan_auto_now = False
        self._recompute_plan()

    def _on_now_clicked(self) -> None:
        """The Now button: reset the start time to now and follow the clock
        again (the plan timer keeps it at "now")."""
        now = datetime.now()
        # setTime fires timeChanged -> _on_start_time_changed (which stops
        # following the clock), so re-enable auto-now AFTER the set
        self._start_time_edit.setTime(QTime(now.hour, now.minute, now.second))
        self._plan_auto_now = True
        self._recompute_plan()

    def _on_plan_timer_tick(self) -> None:
        """Plan timer: while the start time follows "now", refresh it (and
        the estimated times) when the displayed minute changed."""
        if not self._plan_auto_now:
            return
        now = datetime.now()
        minute = (now.hour, now.minute)
        if minute != self._plan_last_minute:
            self._start_time_edit.setTime(QTime(now.hour, now.minute, now.second))
            self._recompute_plan()

    def _fetch_sunrise(self) -> None:
        """Compute the sunrise limit for the default location / tonight on a
        worker thread (astropy must not block the main loop) and land it via
        :meth:`_marshal`. The provider is injectable (tests); without a
        settings callable or a site the limit stays unknown (no clamp)."""
        provider = self._sunrise_provider
        settings = self._settings

        def work() -> None:
            sunrise: datetime | None = None
            try:
                if provider is not None:
                    sunrise = provider()
                elif settings is not None:
                    site = Site.from_settings(settings())
                    sunrise = sunrise_for(site)
            except Exception as exc:  # noqa: BLE001 - no limit then, logged
                logger.debug("sunrise lookup failed (no limit applied): %s", exc)
                sunrise = None
            self._marshal(lambda: self._on_sunrise(sunrise))

        threading.Thread(target=work, name="seestar-qt-sunrise", daemon=True).start()

    def _on_sunrise(self, sunrise: datetime | None) -> None:
        """The sunrise lookup landed (main thread): store the limit and
        recompute the schedule (the plan is clamped against it)."""
        self._sunrise = sunrise
        self._sunrise_known = True
        self._recompute_plan()

    def _on_run_plan_clicked(self) -> None:
        """Run plan: build the runner through the injected factory for the
        connected device + the freshly computed schedule, subscribe to its
        snapshots and start its worker thread (never crash the view)."""
        device = self._device()
        if device is None:
            self._set_status("connect the scope first", error=True)
            return
        if (
            self._plan_runner is not None
            and self._plan_runner.state
            in (PlanRunnerState.SLEWING, PlanRunnerState.STACKING)
        ):
            return  # a plan run is already in flight
        plan = self._recompute_plan()
        if not plan.runnable_jobs:
            self._set_status("nothing to run — add jobs to the queue first", error=True)
            return
        sunrise = self._sunrise if self._sunrise_known else None
        try:
            runner = self._plan_runner_factory(
                device, plan, sunrise=sunrise, invoke_on_main=self._invoke_on_main
            )
        except Exception as exc:  # noqa: BLE001 - shown inline, never crash the view
            self._set_status(f"{type(exc).__name__}: {exc}", error=True)
            return
        self._plan_runner = runner
        runner.add_listener(self._plan_listener)
        try:
            runner.start()
        except Exception as exc:  # noqa: BLE001 - shown inline, never crash the view
            self._set_status(f"{type(exc).__name__}: {exc}", error=True)
            return
        self._set_status("plan running", error=False)
        self._update_plan_buttons()

    def _on_stop_plan_clicked(self) -> None:
        """Stop plan: command the running plan runner to stop gracefully (the
        end-of-plan sequence — park + power off — still runs)."""
        runner = self._plan_runner
        if runner is None:
            return
        try:
            runner.stop()
        except Exception as exc:  # noqa: BLE001 - shown inline, never crash the view
            self._set_status(f"{type(exc).__name__}: {exc}", error=True)
            return
        self._set_status("stopping plan…", error=False)

    def _on_plan_snapshot(self, snapshot: Any) -> None:
        """A plan-runner snapshot landed (main thread, via ``_marshal``):
        show the run progress in the status label; on a terminal state
        re-enable the Run button."""
        state = snapshot.state
        if state in (PlanRunnerState.DONE, PlanRunnerState.ABORTED):
            text = f"plan {state.value}"
            if snapshot.error:
                text = f"{text}: {snapshot.error}"
            self._set_status(text, error=bool(snapshot.error))
        else:
            job = getattr(snapshot, "planned", None)
            label = job.label if job is not None else "?"
            index = getattr(snapshot, "job_index", None)
            elapsed = getattr(snapshot, "elapsed_s", 0.0)
            duration = getattr(snapshot, "duration_s", 0.0)
            text = (
                f"plan {state.value} — job {index} ({label}) "
                f"{elapsed:.0f}s / {duration:.0f}s"
            )
            if getattr(snapshot, "sunrise_reached", False):
                text += " — sunrise stop"
            self._set_status(text, error=bool(getattr(snapshot, "error", None)))
        self._update_plan_buttons()

    # -- rendering ---------------------------------------------------------------------

    def _on_state(self, state: ObserveViewState) -> None:
        """Controller listener: a new ObserveViewState -> re-render the
        progress rows, the night-control buttons and the plan buttons."""
        self._target_value.setText(format_target(state.entry))
        self._state_value.setText(state.executor_state.value)
        self._frames_value.setText(str(state.frames_stacked))
        self._elapsed_value.setText(format_elapsed(state.elapsed_s))
        if state.queue_index is not None and state.queue_entries:
            self._queue_value.setText(f"{state.queue_index + 1} / {len(state.queue_entries)}")
        else:
            self._queue_value.setText(f"0 / {len(state.queue_entries)}")
        self._session_value.setText(state.session or "—")

        # buttons — while a stop is in flight (state.stopping) the night
        # controls are gated, so the user cannot stack commands onto the
        # stopping run; they re-enable when the terminal snapshot arrives.
        # qa-smoke issue 04: the controller re-emits the state on every
        # connection change, and the snapshot carries the new ``connected``
        # flag — so the scope-gated controls follow Connect/Disconnect right
        # away (no unrelated event needed).
        connected = state.connected
        has_project = self._project is not None or self._controller.project is not None
        busy = state.stopping
        # offline mode gates every scope action (offline-analysis ticket 01)
        gated = self._scope_gated
        for button in (
            self._start_button,
            self._pause_button,
            self._skip_button,
            self._stop_button,
            self._park_button,
        ):
            button.setToolTip(OFFLINE_SCOPE_TOOLTIP if gated else self._night_tooltips[button])
        self._start_button.setEnabled(
            connected and has_project and not state.night_active and not busy and not gated
        )
        self._pause_button.setEnabled(state.night_active and not busy and not gated)
        self._pause_button.setText(
            "Resume" if state.executor_state.value == "paused" else "Pause"
        )
        self._skip_button.setEnabled(state.night_active and not busy and not gated)
        self._stop_button.setEnabled(state.night_active and not busy and not gated)
        self._park_button.setEnabled(connected and not busy and not gated)

        # planning mode (ticket 01): the Run/Stop plan buttons follow the
        # connection/gating state too
        self._update_plan_buttons()

        # status row — the in-flight stop takes precedence: it is the feedback
        # that keeps the window from looking hung while the executor stops and
        # the final frames download.
        if state.stopping:
            self._set_status(STOPPING_STATUS_TEXT, error=False)
        elif state.error:
            self._set_status(state.error, error=True)
        elif not state.night_active and state.executor_state.value in ("done", "aborted"):
            self._set_status(f"night {state.executor_state.value}", error=False)
        else:
            self._set_status("", error=False)

    def _set_status(self, text: str, *, error: bool) -> None:
        self._status_label.setText(text)
        self._status_label.setStyleSheet(
            _STATUS_STYLES["error" if error else "dim"]
        )
        self._status_label.setProperty("error", error)

    # -- marshalling + teardown -----------------------------------------------------

    def _device(self) -> Any | None:
        """The connected device facade (None while the scope is disconnected)."""
        if self._controller.connection.status != ConnectionStatus.CONNECTED:
            return None
        return getattr(self._controller.connection, "device", None)

    def _marshal(self, fn: Callable[[], None]) -> None:
        """Run ``fn`` on the main thread — directly when already there,
        marshalled through the injected ``invoke_on_main`` (a zero-timer
        WITH the ``QApplication`` as context object) when called from a
        worker thread. The callback is wrapped in a ``try/except
        RuntimeError`` guard at EVERY call site, so a queued callback that
        outlives the widget (destroyed meanwhile) cannot crash the main
        loop."""

        def run() -> None:
            try:
                fn()
            except RuntimeError:
                logger.debug("observe view callback on a destroyed widget")

        if threading.get_ident() == self._main_thread_id:
            run()
        else:
            self._invoke_on_main(run)

    def _on_destroyed(self, *_args: Any) -> None:
        """Teardown: stop the plan timer, remove the controller and queue
        listeners and stop the plan runner best-effort — a destroyed widget
        must not receive further notifications or fire timers. (ui-layout
        ticket 02: the telemetry / weather timers and the device telemetry
        listener moved to the Status page's panels with the widgets.)"""
        self._plan_timer.stop()
        self._controller.remove_listener(self._on_state)
        self._queue_controller.remove_listener(self._on_queue_changed_for_plan)
        runner = self._plan_runner
        if runner is not None:
            try:
                runner.remove_listener(self._plan_listener)
            except Exception:  # noqa: BLE001, S110
                pass
            try:
                runner.stop()
            except Exception:  # noqa: BLE001, S110
                pass

    # -- button handlers -----------------------------------------------------------------

    def _on_start_clicked(self) -> None:
        """Start night: ``controller.start_night(project)``; a stale open
        session (:class:`~seestar_controller.store.errors.SessionOpenError`)
        opens the resume/close dialog instead of an inline error; any other
        failure shows inline (never crash the view)."""
        project = self._project if self._project is not None else self._controller.project
        try:
            self._controller.start_night(project)
        except SessionOpenError as exc:
            # stale open session (the app was killed mid-night): offer
            # resume / close-and-start-new, marshalled onto the main thread
            # (the default arg binds exc now: Python unbinds the except name
            # at the end of the block, and the timer fires later); the queued
            # callback is wrapped in a try/except RuntimeError guard, so a
            # view destroyed meanwhile cannot crash the main loop
            def present(exc: SessionOpenError = exc) -> None:
                try:
                    self._present_stale_session_dialog(project, exc)
                except RuntimeError:
                    logger.debug("observe view stale-session dialog on a destroyed widget")

            self._invoke_on_main(present)
            return
        except Exception as exc:  # noqa: BLE001 - shown inline, never crash the view
            self._set_status(f"{type(exc).__name__}: {exc}", error=True)
            return
        self._set_status("night running", error=False)

    def _present_stale_session_dialog(self, project: Any, exc: SessionOpenError) -> None:
        """Present the stale-session dialog. Runs via ``invoke_on_main`` on
        the main thread. Falls back to the inline error when no session
        record is available."""
        session = getattr(exc, "session", None)
        if session is None and project is not None:
            try:
                session = get_open_session(project)
            except Exception:
                logger.debug("could not look up the open session", exc_info=True)
                session = None
        if session is None:
            self._set_status(f"{type(exc).__name__}: {exc}", error=True)
            return
        self._stale_dialog = _StaleSessionDialog(
            session,
            on_resume=lambda: self._on_stale_session_resume(project, session),
            on_close_and_start_new=lambda: self._on_stale_session_close_and_start_new(
                project, session
            ),
            parent=self.window(),
        )
        self._stale_dialog.finished.connect(lambda _r: self._forget_stale_dialog())
        self._stale_dialog.show()

    def _forget_stale_dialog(self) -> None:
        """Forget the stale-session dialog reference (idempotent)."""
        self._stale_dialog = None

    def _on_stale_session_resume(self, project: Any, session: Session) -> None:
        """Dialog **Resume**: reattach the executor to the open session via
        the controller's ``resume_stale_session``."""
        self._forget_stale_dialog()
        try:
            self._controller.resume_stale_session(project, session.id)
        except Exception as exc:  # noqa: BLE001 - shown inline, never crash the view
            self._set_status(f"{type(exc).__name__}: {exc}", error=True)
            return
        self._set_status(f"resumed session {session.id}", error=False)

    def _on_stale_session_close_and_start_new(self, project: Any, session: Session) -> None:
        """Dialog **Close and start new**: close the stale session and start
        a fresh night via the controller's ``close_and_start_new``."""
        self._forget_stale_dialog()
        try:
            self._controller.close_and_start_new(project, session.id)
        except Exception as exc:  # noqa: BLE001 - shown inline, never crash the view
            self._set_status(f"{type(exc).__name__}: {exc}", error=True)
            return
        self._set_status("night running", error=False)

    def _on_pause_clicked(self) -> None:
        """Pause/Resume toggle: resume when PAUSED, else pause."""
        if self._controller.snapshot.executor_state.value == "paused":
            self._controller.resume()
        else:
            self._controller.pause()

    def _on_park_clicked(self) -> None:
        """Park: ``controller.park()``; inline error when not connected, and
        in plain language when the Scope rejects the park with a known RPC
        state conflict (codes 259/203: a stack is still running, stop it on
        the scope first)."""
        try:
            self._controller.park()
        except ObserveStateError as exc:
            self._set_status(str(exc), error=True)
            return
        except Exception as exc:  # noqa: BLE001 - shown inline, never crash the view
            plain = plain_rpc_message(exc)
            self._set_status(
                plain if plain is not None else f"{type(exc).__name__}: {exc}", error=True
            )
            return
        self._set_status("scope parked", error=False)

    def _on_log_clicked(self) -> None:
        """Session log: open the per-session log dialog (the ported
        :class:`~seestar_controller.qt.session_log_dialog.SessionLogDialog` —
        the capture's event log + the embedded session-report panel,
        pyside6-migration ticket 10) for the current/last night's capture
        (inline status when no session was captured yet)."""
        capture = getattr(self._controller, "capture", None)
        if capture is None:
            self._set_status("no session yet — start a night first", error=False)
            return
        self._log_dialog = SessionLogDialog(
            capture, invoke_on_main=self._invoke_on_main, parent=self.window()
        )
        self._log_dialog.finished.connect(lambda _r: setattr(self, "_log_dialog", None))
        self._log_dialog.show()


def invoke_on_main(callback: Callable[[], None]) -> None:
    """Marshal a pure-layer callback onto the Qt main thread.

    Mirrors :func:`seestar_controller.qt.app.invoke_on_main` — duplicated
    here (instead of imported) because ``qt.app`` imports ``qt.views``
    which imports this module, so importing it back would be circular.

    The zero-timer carries the ``QApplication`` as context object: this is
    called from worker threads, and a context-less timer created in a
    thread without an event loop never fires. Falls back to a direct call
    when no QApplication exists (pure unit tests with fakes).
    """
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is not None:
        QTimer.singleShot(0, app, callback)
    else:
        callback()
