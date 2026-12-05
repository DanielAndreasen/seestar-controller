"""The Observe view widget — the PySide6 port of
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
- **right pane** — the live preview (a :class:`QLabel` fed from the latest
  decoded frame: the ndarray is wrapped in a :class:`QImage` — grayscale
  ``(h, w)`` arrays are expanded to RGB — over a "no preview yet"
  placeholder page). When the live stream has no frame yet but the
  session's first stored sub is already available
  (:class:`~seestar_controller.observing.observe_controller.FirstSubFrame`,
  decoded once and downscaled by the controller), that stored sub is shown
  as the fallback/first-exposure preview; the live preview takes over as
  soon as it streams. Below it, a **Night progress** group: current target
  (name + RA/Dec), executor state, sub-frames stacked, elapsed, queue
  position, session;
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
  instead of the ticket-01 MVP plain-text dialog;
- **dew-heater switch + status** (dew-heater-control ticket 01) — a
  :class:`QCheckBox` under the night controls issuing
  ``pi_output_set2 {"heater": {"state": …}}`` via
  :meth:`~seestar_controller.link.device.Device.set_dew_heater` on a worker
  thread (the RPC blocks on the scope's reply), with the read-back status
  (``pi_output_get2 "heater"``) shown next to it. The switch is scope-gated
  like the night controls (disabled while disconnected / offline), the
  heater state is read back once per connection, and RPC errors revert the
  switch and go to the toast (``show_toast``);
- **LP filter (dual-band) toggle + in-use status** (lp-filter-toggle ticket
  01) — a second :class:`QCheckBox` right below the dew-heater switch
  issuing ``set_setting {"stack_lenhance": …}`` (wheel slot 2 "LP" / slot 1
  "IRCUT") via
  :meth:`~seestar_controller.link.device.Device.set_lp_filter` on a worker
  thread, with the in-use status (``View.lp_filter`` + ``get_wheel_position``)
  shown next to it. The toggle is idle-only (spec rule R22f): disabled while
  disconnected / offline / busy, and the facade's :class:`NotIdleError` /
  wheel RPC errors (203/318/204/107) revert the switch and go to the toast.
- **Scope status area + dew-heater power slider** (scope-telemetry ticket
  01) — a "Scope status" group under the LP filter row showing what the
  firmware reports: SoC temp, camera sensor temp, battery %, battery temp,
  charging state and tilt angle. The values come from a
  :meth:`~seestar_controller.link.device.Device.telemetry` poll (run on a
  worker thread, re-armed by a timer while connected) merged with the pushed
  ``PiStatus`` / ``Temperature`` / ``BalanceSensor`` delta events (via
  :meth:`~seestar_controller.link.device.Device.on_telemetry`, marshalled
  back through :meth:`_marshal`). Right below the dew-heater on/off switch
  sits a **power slider** (0-100 % duty) issuing
  :meth:`~seestar_controller.link.device.Device.set_dew_heater_power`
  (``pi_output_set2 {"heater": {"state": …, "value": …}}``) on a worker
  thread; the read-back duty is shown next to it and lands on the slider.
  Both are scope-gated like the night controls (disabled while
  disconnected / offline), and the telemetry listener is removed from the
  device on destroy.
- **Weather readout + logging** (weather-logging ticket 01) — a "Weather"
  group under the Scope status: the live values of the last logged
  observation (temperature, feels-like, humidity, wind + gusts, pressure,
  cloud cover, precipitation, WMO conditions) plus a status line. While a
  session is open in the current project, a 5-minute timer polls the
  Open-Meteo current-weather API at the DEFAULT location's coordinates
  (resolved from the live settings via
  :meth:`~seestar_controller.visibility.site.Site.from_settings`, legacy
  ``site_*`` fallback) and logs each sample into the project's
  ``weather_log`` table (``session_id``, ``utc``, ``source``,
  ``fields_json``) — the network fetch runs on a worker thread and lands
  back via :meth:`_marshal`, where the db write happens on the main thread
  (the sqlite connection is thread-affine). **Log now** forces a poll; **Manual
  entry…** opens the offline fallback dialog that logs hand-entered values
  with ``source='manual'``. The poll timer stops when the session closes and
  on destroy.

The widget re-renders on every
:class:`~seestar_controller.observing.observe_controller.ObserveViewState`
snapshot (it registers as a controller listener); it never blocks the main
loop — all heavy work (executor, preview sockets) lives in the controllers'
threads.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from datetime import datetime
from datetime import time as dt_time
from typing import Any

import numpy as np
from PySide6.QtCore import Qt, QTime, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QSplitter,
    QStackedWidget,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.link.device import (
    HeaterState,
    LpFilterState,
    ScopeTelemetry,
    plain_rpc_message,
    plain_wheel_rpc_message,
)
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
from seestar_controller.store.weather import SOURCE_MANUAL, WeatherRecord
from seestar_controller.ui.connection import ConnectionStatus
from seestar_controller.ui.mode import OFFLINE_PREVIEW_LABEL, OFFLINE_SCOPE_TOOLTIP
from seestar_controller.visibility.site import Site
from seestar_controller.weather import (
    WEATHER_POLL_INTERVAL_S,
    CurrentWeather,
    Fetcher,
    WeatherLogger,
    weather_code_description,
)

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

#: Tooltip of the dew-heater switch in connected mode (dew-heater-control
#: ticket 01): the switch issues ``pi_output_set2 {"heater": {"state": …}}``
#: through the device facade.
HEATER_TOOLTIP = "Switch the scope's anti-dew heater output on/off (pi_output_set2)"

#: Heater status text while the state is unknown / being read back.
HEATER_UNKNOWN_TEXT = "—"

#: Heater status text while a switch RPC is in flight.
HEATER_PENDING_TEXT = "…"

#: Tooltip of the LP filter switch in connected + idle mode (lp-filter-toggle
#: ticket 01): the switch issues ``set_setting {"stack_lenhance": …}``
#: (wheel slot 2 "LP" / slot 1 "IRCUT") through the device facade.
LP_FILTER_TOOLTIP = (
    "Toggle the scope's built-in LP (dual-band light-pollution) filter — "
    "OIII 30 nm / Hα 20 nm, filter-wheel slot 2 ('LP'); off = UV/IR-cut "
    "broadband (slot 1 'IRCUT'). Only while the scope is idle"
)

#: Tooltip of the LP filter switch while the scope is busy (spec rule R22f:
#: the wheel may only be moved while idle).
LP_BUSY_TOOLTIP = "The LP filter can only be switched while the scope is idle"

#: LP filter status text while the state is unknown / being read back.
LP_UNKNOWN_TEXT = "—"

#: LP filter status text while a switch RPC is in flight.
LP_PENDING_TEXT = "…"

#: Telemetry poll interval (milliseconds) while connected — the firmware
#: pushes ``PiStatus`` / ``Temperature`` / ``BalanceSensor`` delta events, the
#: timer re-polls the rest (scope-telemetry ticket 01).
TELEMETRY_POLL_INTERVAL_MS = 5000

#: Tooltip of the dew-heater power slider in connected mode
#: (scope-telemetry ticket 01): the slider issues ``pi_output_set2
#: {"heater": {"state": …, "value": <0-100>}}`` through the device facade.
HEATER_POWER_TOOLTIP = (
    "Set the dew-heater power level (duty %, 0-100) — pi_output_set2 "
    "{'heater': {'state': …, 'value': <0-100>}}; 0 % switches the heater off"
)

#: Title of the "Scope status" group on the Observe tab (scope-telemetry
#: ticket 01).
SCOPE_STATUS_TITLE = "Scope status"

#: Value text while a telemetry field is unknown / scope disconnected.
UNKNOWN_TEXT = "—"

#: Value text while a telemetry poll is in flight.
PENDING_TEXT = "…"

#: Weather poll interval (milliseconds) while a session is open
#: (weather-logging ticket 01): 5 min = 288 calls/day against Open-Meteo's
#: free 10,000 calls/day tier (https://open-meteo.com/en/terms).
WEATHER_POLL_INTERVAL_MS = 5 * 60 * 1000

#: Title of the "Weather" group on the Observe tab (weather-logging ticket 01).
WEATHER_GROUP_TITLE = "Weather"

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

#: Tooltip of the weather "Log now" button (weather-logging ticket 01): poll
#: Open-Meteo at the default location NOW and log the sample into the session.
WEATHER_LOG_NOW_TOOLTIP = (
    "Poll the current weather at the default location now and log it into the session"
)

#: Tooltip of the weather "Manual entry…" button (weather-logging ticket 01):
#: the offline fallback — log hand-entered values into the session.
WEATHER_MANUAL_TOOLTIP = "Log hand-entered weather values into the session (offline fallback)"

#: The manual weather-entry dialog's fields: ``(label, API field name)`` —
#: the same names the Open-Meteo poll stores in ``weather_log``
#: (weather-logging ticket 01).
_MANUAL_WEATHER_FIELDS: tuple[tuple[str, str], ...] = (
    ("Temperature (°C)", "temperature_2m"),
    ("Feels like (°C)", "apparent_temperature"),
    ("Humidity (%)", "relative_humidity_2m"),
    ("Wind (km/h)", "wind_speed_10m"),
    ("Wind direction (°)", "wind_direction_10m"),
    ("Wind gusts (km/h)", "wind_gusts_10m"),
    ("Pressure (hPa)", "pressure_msl"),
    ("Cloud cover (%)", "cloud_cover"),
    ("Precipitation (mm)", "precipitation"),
    ("Weather code", "weather_code"),
)


def _fmt_temp(value: float | None) -> str:
    """Format a temperature in °C for the status area ("—" when unknown)."""
    return f"{value:.1f} °C" if value is not None else UNKNOWN_TEXT


def _fmt_percent(value: float | None) -> str:
    """Format a battery charge / duty in % ("—" when unknown)."""
    return f"{value:g} %" if value is not None else UNKNOWN_TEXT


def _fmt_angle(value: float | None) -> str:
    """Format the tilt angle in degrees ("—" when unknown)."""
    return f"{value:g}°" if value is not None else UNKNOWN_TEXT


def _charging_text(telemetry: ScopeTelemetry | None) -> str:
    """The charging-state text from the telemetry ("—" when unknown)."""
    if telemetry is None:
        return UNKNOWN_TEXT
    if telemetry.charger_status is not None:
        text = telemetry.charger_status
    elif telemetry.charge_online is not None:
        text = "Charging" if telemetry.charge_online else "Discharging"
    else:
        return UNKNOWN_TEXT
    if telemetry.is_typec_connected:
        text += " (USB-C)"
    return text

#: The toast callable signature: ``show_toast(title: str) -> None`` (same as
#: :data:`seestar_controller.qt.enhance_view.ShowToast` — duplicated here to
#: keep this module's imports local).
ShowToast = Callable[[str], None]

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


def qimage_from_array(arr: np.ndarray) -> QImage:
    """Build a :class:`QImage` from a decoded preview ndarray.

    Grayscale ``(h, w)`` arrays are expanded to RGB; the array is wrapped
    directly (copied) as ``Format_RGB888`` — kept simple on purpose, the
    preview is a status image, not a processing target.
    """
    if arr.ndim == 2:
        arr = np.repeat(arr[:, :, None], 3, axis=2)
    arr = np.ascontiguousarray(arr, dtype=np.uint8)
    height, width = arr.shape[0], arr.shape[1]
    if arr.shape[2] == 4:
        image = QImage(arr.data, width, height, arr.strides[0], QImage.Format.Format_RGBA8888)
    else:
        image = QImage(arr.data, width, height, arr.strides[0], QImage.Format.Format_RGB888)
    return image.copy()  # detach from the numpy buffer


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


class _ManualWeatherDialog(QDialog):
    """The manual weather-entry dialog (weather-logging ticket 01 — the
    offline fallback when the Open-Meteo poll cannot run): one line edit per
    offered field (see :data:`_MANUAL_WEATHER_FIELDS`); empty fields are
    omitted. :meth:`values` parses the entries to numbers and raises
    :class:`ValueError` on a bad one (shown inline, the dialog stays open).
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Manual weather entry")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self._edits: dict[str, QLineEdit] = {}
        for label, name in _MANUAL_WEATHER_FIELDS:
            edit = QLineEdit()
            edit.setPlaceholderText(UNKNOWN_TEXT)
            form.addRow(label, edit)
            self._edits[name] = edit
        layout.addLayout(form)
        self._error = QLabel("")
        self._error.setStyleSheet(_STATUS_STYLES["error"])
        layout.addWidget(self._error)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _on_accept(self) -> None:
        try:
            self.values()
        except ValueError as exc:
            self._error.setText(str(exc))
            return
        self.accept()

    def values(self) -> dict[str, float]:
        """The entered fields as ``{api_name: number}`` (empty lines omitted);
        raises :class:`ValueError` naming the offending label on a non-numeric
        entry."""
        result: dict[str, float] = {}
        for label, name in _MANUAL_WEATHER_FIELDS:
            text = self._edits[name].text().strip()
            if not text:
                continue
            try:
                value = float(text)
            except ValueError:
                raise ValueError(f"{label}: {text!r} is not a number") from None
            result[name] = int(value) if name == "weather_code" else value
        return result


class ObserveView(QWidget):
    """The Observe view: queue editor + planning panel + night controls on
    the left, live preview + queue progress on the right, driven by a pure
    :class:`~seestar_controller.observing.observe_controller.ObserveController`.

    The **planning panel** (planning-mode ticket 01, below the queue editor)
    holds the editable plan start time (default: now, follows the clock until
    edited), the sunrise limit for the default location + clamp warnings, and
    the Run/Stop plan buttons; the queue rows show each job's duration and
    estimated start–end clock times (via
    :meth:`~seestar_controller.qt.queue_editor.QueueEditor.set_plan`).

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
    - ``show_toast`` — an optional ``show_toast(title)`` callable (the window
      passes its toast presenter); dew-heater / LP-filter RPC errors are
      reported through it (fallback: the respective status label);
    - ``settings`` — an optional ``settings() -> mapping`` callable (the app
      page passes the live ``AppState.settings`); weather-logging ticket 01
      resolves the DEFAULT location's coordinates from it
      (:meth:`~seestar_controller.visibility.site.Site.from_settings`, with
      the legacy ``site_*`` fallback) for the Open-Meteo poll;
    - ``weather_fetcher`` — the injectable Open-Meteo fetcher
      (:data:`seestar_controller.weather.Fetcher`; None = the real urllib
      fetch — tests inject a fake, no network);
    - ``weather_poll_interval_ms`` — the weather poll TIMER interval while a
      session is open (default :data:`WEATHER_POLL_INTERVAL_MS` = 5 min);
    - ``weather_interval_s`` — the cadence the logger enforces between two
      samples of one session (default
      :data:`seestar_controller.weather.WEATHER_POLL_INTERVAL_S` = 300 s);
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
        show_toast: ShowToast | None = None,
        settings: Callable[[], Mapping[str, Any]] | None = None,
        weather_fetcher: Fetcher | None = None,
        weather_poll_interval_ms: int = WEATHER_POLL_INTERVAL_MS,
        weather_interval_s: float = WEATHER_POLL_INTERVAL_S,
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
        self._show_toast = show_toast
        self._last_frame_key: tuple[Any, ...] | None = None
        self._log_dialog: SessionLogDialog | None = None
        self._stale_dialog: _StaleSessionDialog | None = None
        #: offline-analysis ticket 01 (ported in pyside6-migration ticket
        #: 12): while the app is in offline mode the scope-dependent night
        #: controls are gated (disabled + offline tooltip) — see
        #: :meth:`set_scope_gated`.
        self._scope_gated = False
        #: dew-heater control state (dew-heater-control ticket 01): the last
        #: read-back :class:`~seestar_controller.link.device.HeaterState`
        #: (None until read), whether a heater RPC is in flight on a worker
        #: thread, whether the current connection's heater state was already
        #: fetched, and a re-entrancy guard for programmatic switch updates
        self._heater_state: HeaterState | None = None
        self._heater_pending = False
        self._heater_fetched = False
        self._heater_updating = False
        #: LP filter control state (lp-filter-toggle ticket 01): the last
        #: read-back :class:`~seestar_controller.link.device.LpFilterState`
        #: (None until read), whether an LP RPC is in flight on a worker
        #: thread, whether the current connection's LP state was already
        #: fetched, and a re-entrancy guard for programmatic switch updates
        self._lp_state: LpFilterState | None = None
        self._lp_pending = False
        self._lp_fetched = False
        self._lp_updating = False
        #: scope-telemetry ticket 01: the last merged
        #: :class:`~seestar_controller.link.device.ScopeTelemetry` (None
        #: until polled / until a push event arrives), whether a telemetry
        #: poll is in flight on a worker thread, whether the current
        #: connection's telemetry was already fetched, and the device the
        #: push-event listener is registered on (None while disconnected)
        self._telemetry: ScopeTelemetry | None = None
        self._telemetry_pending = False
        self._telemetry_fetched = False
        self._telemetry_device: Any | None = None
        #: dew-heater power slider state (scope-telemetry ticket 01): the
        #: last known duty % (None until read back), whether a power RPC is
        #: in flight, a re-entrancy guard for programmatic slider updates,
        #: and whether the user is currently dragging the slider
        self._heater_power: float | None = None
        self._heater_power_pending = False
        self._heater_power_updating = False
        self._heater_power_dragging = False
        #: telemetry poll timer — runs while connected (and not offline
        #: gated); each tick re-polls on a worker thread. Started via
        #: :meth:`_set_telemetry_timer` (qa-smoke issue 05: never restarted
        #: while active, and only ever touched from the GUI thread)
        self._telemetry_timer = QTimer(self)
        self._telemetry_timer.setInterval(TELEMETRY_POLL_INTERVAL_MS)
        self._telemetry_timer.timeout.connect(self._on_telemetry_poll_tick)
        #: weather-logging ticket 01: the settings callable (resolves the
        #: default location's coordinates for the Open-Meteo poll), the
        #: injectable weather fetcher (None = the real urllib fetch; tests
        #: inject a fake — no network), the last logged weather record + the
        #: parsed API weather, whether a poll is in flight on a worker
        #: thread, the session the poll timer runs for, and the poll timer
        #: itself (5 min while a session is open)
        self._settings = settings
        self._weather_fetcher = weather_fetcher
        self._weather_interval_s = float(weather_interval_s)
        self._weather_record: WeatherRecord | None = None
        self._weather: CurrentWeather | None = None
        self._weather_pending = False
        self._weather_session: str | None = None
        self._weather_timer = QTimer(self)
        self._weather_timer.setInterval(weather_poll_interval_ms)
        self._weather_timer.timeout.connect(self._on_weather_poll_tick)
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
        # group, night controls, scope status, weather) is taller than a
        # normal window, and a plain widget inside the splitter gets
        # squeezed instead — at 1280x800 the weather group's row labels
        # rendered 0-height. The pane therefore lives in a vertical scroll
        # area (like the sections below the splitter, see below), so it
        # scrolls at short window heights instead of clipping.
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

        # dew-heater switch + status (dew-heater-control ticket 01): the
        # switch sends pi_output_set2 through the device facade (on a worker
        # thread — the RPC blocks on the reply); scope-gated with the night
        # controls in _on_state
        heater_row = QHBoxLayout()
        self._heater_switch = QCheckBox("Dew heater")
        self._heater_switch.setToolTip(HEATER_TOOLTIP)
        self._heater_switch.toggled.connect(self._on_heater_toggled)
        heater_row.addWidget(self._heater_switch)
        self._heater_status = QLabel(HEATER_UNKNOWN_TEXT)
        self._heater_status.setStyleSheet("color: #9a9996;")
        heater_row.addWidget(self._heater_status)
        heater_row.addStretch(1)
        left_layout.addLayout(heater_row)

        # LP filter (dual-band) toggle + in-use status (lp-filter-toggle
        # ticket 01): right below the dew-heater switch; the toggle sends
        # set_setting {"stack_lenhance": …} through the device facade (on a
        # worker thread — the RPC blocks on the reply) and is idle-only
        # (R22f) — gated when busy in _on_state
        lp_row = QHBoxLayout()
        self._lp_switch = QCheckBox("LP filter (dual-band)")
        self._lp_switch.setToolTip(LP_FILTER_TOOLTIP)
        self._lp_switch.toggled.connect(self._on_lp_toggled)
        lp_row.addWidget(self._lp_switch)
        self._lp_status = QLabel(LP_UNKNOWN_TEXT)
        self._lp_status.setStyleSheet("color: #9a9996;")
        lp_row.addWidget(self._lp_status)
        lp_row.addStretch(1)
        left_layout.addLayout(lp_row)

        # dew-heater power slider (scope-telemetry ticket 01): right below
        # the on/off switch — the slider sends pi_output_set2
        # {"heater": {"state": …, "value": <0-100>}} through the device
        # facade (on a worker thread — the RPC blocks on the reply); a drag
        # only commits on release, so the RPC is not spammed mid-drag
        power_row = QHBoxLayout()
        power_row.addWidget(QLabel("Power"))
        self._heater_power_slider = QSlider(Qt.Orientation.Horizontal)
        self._heater_power_slider.setRange(0, 100)
        self._heater_power_slider.setToolTip(HEATER_POWER_TOOLTIP)
        self._heater_power_slider.valueChanged.connect(self._on_heater_power_changed)
        self._heater_power_slider.sliderPressed.connect(self._on_heater_power_pressed)
        self._heater_power_slider.sliderReleased.connect(self._on_heater_power_released)
        power_row.addWidget(self._heater_power_slider, stretch=1)
        self._heater_power_value = QLabel(UNKNOWN_TEXT)
        self._heater_power_value.setStyleSheet("color: #9a9996;")
        power_row.addWidget(self._heater_power_value)
        left_layout.addLayout(power_row)

        # "Scope status" area (scope-telemetry ticket 01): what the firmware
        # reports — SoC temp, camera sensor temp, battery %, battery temp,
        # charging state, tilt angle — polled on a timer (worker thread) and
        # updated live from the PiStatus / Temperature / BalanceSensor push
        # events merged by the facade
        status_group = QGroupBox(SCOPE_STATUS_TITLE)
        status_form = QFormLayout(status_group)
        self._soc_temp_value = QLabel(UNKNOWN_TEXT)
        self._sensor_temp_value = QLabel(UNKNOWN_TEXT)
        self._battery_value = QLabel(UNKNOWN_TEXT)
        self._battery_temp_value = QLabel(UNKNOWN_TEXT)
        self._charging_value = QLabel(UNKNOWN_TEXT)
        self._tilt_value = QLabel(UNKNOWN_TEXT)
        status_form.addRow("SoC temp", self._soc_temp_value)
        status_form.addRow("Sensor temp", self._sensor_temp_value)
        status_form.addRow("Battery", self._battery_value)
        status_form.addRow("Battery temp", self._battery_temp_value)
        status_form.addRow("Charging", self._charging_value)
        status_form.addRow("Tilt", self._tilt_value)
        left_layout.addWidget(status_group)
        self._scope_status_group = status_group

        # "Weather" area (weather-logging ticket 01): the live readout of the
        # last logged observation (Open-Meteo polled every 5 min while a
        # session is open) + "Log now" + the manual-entry offline fallback
        weather_group = QGroupBox(WEATHER_GROUP_TITLE)
        weather_form = QFormLayout(weather_group)
        self._weather_temp_value = QLabel(UNKNOWN_TEXT)
        self._weather_feels_value = QLabel(UNKNOWN_TEXT)
        self._weather_humidity_value = QLabel(UNKNOWN_TEXT)
        self._weather_wind_value = QLabel(UNKNOWN_TEXT)
        self._weather_gusts_value = QLabel(UNKNOWN_TEXT)
        self._weather_pressure_value = QLabel(UNKNOWN_TEXT)
        self._weather_cloud_value = QLabel(UNKNOWN_TEXT)
        self._weather_precip_value = QLabel(UNKNOWN_TEXT)
        self._weather_conditions_value = QLabel(UNKNOWN_TEXT)
        weather_form.addRow("Temperature", self._weather_temp_value)
        weather_form.addRow("Feels like", self._weather_feels_value)
        weather_form.addRow("Humidity", self._weather_humidity_value)
        weather_form.addRow("Wind", self._weather_wind_value)
        weather_form.addRow("Gusts", self._weather_gusts_value)
        weather_form.addRow("Pressure", self._weather_pressure_value)
        weather_form.addRow("Cloud cover", self._weather_cloud_value)
        weather_form.addRow("Precipitation", self._weather_precip_value)
        weather_form.addRow("Conditions", self._weather_conditions_value)
        left_layout.addWidget(weather_group)
        self._weather_group = weather_group

        weather_buttons = QHBoxLayout()
        self._weather_log_button = QPushButton("Log now")
        self._weather_log_button.setToolTip(WEATHER_LOG_NOW_TOOLTIP)
        self._weather_log_button.clicked.connect(self._on_log_now_clicked)
        self._weather_log_button.setEnabled(False)
        self._weather_manual_button = QPushButton("Manual entry…")
        self._weather_manual_button.setToolTip(WEATHER_MANUAL_TOOLTIP)
        self._weather_manual_button.clicked.connect(self._on_manual_weather_clicked)
        self._weather_manual_button.setEnabled(False)
        weather_buttons.addWidget(self._weather_log_button)
        weather_buttons.addWidget(self._weather_manual_button)
        self._weather_status = QLabel("")
        self._weather_status.setWordWrap(True)
        self._weather_status.setStyleSheet(_STATUS_STYLES["dim"])
        weather_buttons.addWidget(self._weather_status, stretch=1)
        left_layout.addLayout(weather_buttons)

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

        # preview area: image page + "no preview yet" placeholder page
        self._preview_stack = QStackedWidget()
        self._preview_image = QLabel()
        self._preview_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview_image.setMinimumSize(240, 180)
        self._preview_placeholder = QLabel("no preview yet")
        self._preview_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview_placeholder.setStyleSheet("color: #9a9996; font-size: 16px;")
        self._preview_stack.addWidget(self._preview_placeholder)  # index 0
        self._preview_stack.addWidget(self._preview_image)  # index 1
        self._preview_stack.setCurrentIndex(0)
        self._preview_stack.setFrameShape(QStackedWidget.Shape.StyledPanel)
        right_layout.addWidget(self._preview_stack, stretch=1)
        self._preview_label = QLabel("")
        self._preview_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self._preview_label.setStyleSheet("color: #9a9996;")
        right_layout.addWidget(self._preview_label)

        # progress group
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
    def preview_stack(self) -> QStackedWidget:
        """The preview stack (placeholder page / image page)."""
        return self._preview_stack

    @property
    def preview_image(self) -> QLabel:
        """The preview image label (right pane)."""
        return self._preview_image

    @property
    def preview_placeholder(self) -> QLabel:
        """The "no preview yet" placeholder (right pane)."""
        return self._preview_placeholder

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

    @property
    def heater_switch(self) -> QCheckBox:
        """The dew-heater on/off switch (dew-heater-control ticket 01)."""
        return self._heater_switch

    @property
    def heater_status_label(self) -> QLabel:
        """The dew-heater status label next to the switch ("on"/"off"/"—")."""
        return self._heater_status

    @property
    def heater_state(self) -> HeaterState | None:
        """The last read-back dew-heater state (None until read back)."""
        return self._heater_state

    @property
    def lp_filter_switch(self) -> QCheckBox:
        """The LP filter (dual-band) on/off toggle (lp-filter-toggle ticket 01)."""
        return self._lp_switch

    @property
    def lp_filter_status_label(self) -> QLabel:
        """The LP filter in-use status label next to the toggle."""
        return self._lp_status

    @property
    def lp_filter_state(self) -> LpFilterState | None:
        """The last read-back LP filter state (None until read back)."""
        return self._lp_state

    @property
    def heater_power_slider(self) -> QSlider:
        """The dew-heater power slider (0-100 % duty, scope-telemetry
        ticket 01)."""
        return self._heater_power_slider

    @property
    def heater_power_value_label(self) -> QLabel:
        """The dew-heater power value label next to the slider ("—"/"60 %")."""
        return self._heater_power_value

    @property
    def scope_status_group(self) -> QGroupBox:
        """The "Scope status" group box (scope-telemetry ticket 01)."""
        return self._scope_status_group

    @property
    def telemetry(self) -> ScopeTelemetry | None:
        """The last merged telemetry snapshot (None until polled / until a
        push event arrives)."""
        return self._telemetry

    def scope_status_rows(self) -> dict[str, str]:
        """The current Scope-status row values (test helper)."""
        return {
            "soc_temp": self._soc_temp_value.text(),
            "sensor_temp": self._sensor_temp_value.text(),
            "battery": self._battery_value.text(),
            "battery_temp": self._battery_temp_value.text(),
            "charging": self._charging_value.text(),
            "tilt": self._tilt_value.text(),
        }

    def weather_group(self) -> QGroupBox:
        """The "Weather" group box (weather-logging ticket 01)."""
        return self._weather_group

    def weather_rows(self) -> dict[str, str]:
        """The Weather row labels -> their current text (test helper)."""
        return {
            "temperature": self._weather_temp_value.text(),
            "feels_like": self._weather_feels_value.text(),
            "humidity": self._weather_humidity_value.text(),
            "wind": self._weather_wind_value.text(),
            "gusts": self._weather_gusts_value.text(),
            "pressure": self._weather_pressure_value.text(),
            "cloud_cover": self._weather_cloud_value.text(),
            "precipitation": self._weather_precip_value.text(),
            "conditions": self._weather_conditions_value.text(),
        }

    def weather_status_label(self) -> QLabel:
        """The weather status line (last-logged time / poll failure)."""
        return self._weather_status

    def log_weather_button(self) -> QPushButton:
        """The weather "Log now" button (force a poll + log)."""
        return self._weather_log_button

    def manual_weather_button(self) -> QPushButton:
        """The weather "Manual entry…" button (offline fallback)."""
        return self._weather_manual_button

    def weather_timer(self) -> QTimer:
        """The weather poll timer (runs while a session is open)."""
        return self._weather_timer

    def weather(self) -> CurrentWeather | None:
        """The last polled Open-Meteo weather (None until the first poll or
        after a manual entry)."""
        return self._weather

    def weather_record(self) -> WeatherRecord | None:
        """The last logged ``weather_log`` record (poll or manual entry)."""
        return self._weather_record

    @property
    def preview_label(self) -> QLabel:
        return self._preview_label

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
        """Gate/ungate the night controls + live preview (offline-analysis
        ticket 01, ported in pyside6-migration ticket 12): in offline mode
        every scope-dependent control is disabled and carries the offline
        tooltip, and the preview placeholder reads "live preview
        unavailable in offline mode"; ungating re-renders from the current
        snapshot."""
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
        """Controller listener: a new ObserveViewState -> re-render labels,
        buttons and the preview image."""
        self._target_value.setText(format_target(state.entry))
        self._state_value.setText(state.executor_state.value)
        self._frames_value.setText(str(state.frames_stacked))
        self._elapsed_value.setText(format_elapsed(state.elapsed_s))
        if state.queue_index is not None and state.queue_entries:
            self._queue_value.setText(f"{state.queue_index + 1} / {len(state.queue_entries)}")
        else:
            self._queue_value.setText(f"0 / {len(state.queue_entries)}")
        self._session_value.setText(state.session or "—")

        # preview from the latest live frame; when the stream has no frame
        # yet, the first stored sub of the session is the fallback — the
        # live preview takes over once it streams
        frame = (
            state.preview_frame
            if state.preview_frame is not None
            else state.first_sub_frame
        )
        key = (
            (getattr(frame, "source", None), getattr(frame, "id", None))
            if frame is not None
            else None
        )
        if frame is not None and key != self._last_frame_key:
            self._last_frame_key = key
            try:
                pixmap = QPixmap.fromImage(qimage_from_array(frame.image))
                self._preview_image.setPixmap(pixmap)
                self._preview_stack.setCurrentWidget(self._preview_image)
                width, height = frame.width, frame.height
                self._preview_label.setText(
                    f"{frame.source} frame #{frame.id} — {width}×{height}"
                )
            except Exception:  # noqa: BLE001
                # a bad frame must never break the view
                self._preview_label.setText("preview frame could not be rendered")
        elif frame is None:
            self._preview_placeholder.setText(
                OFFLINE_PREVIEW_LABEL if self._scope_gated else "no preview yet"
            )
            self._preview_stack.setCurrentWidget(self._preview_placeholder)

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

        # dew heater (dew-heater-control ticket 01): scope-gated like the
        # night controls; once per connection the heater state is read back
        # (async — the RPC must not block the main loop)
        self._heater_switch.setToolTip(OFFLINE_SCOPE_TOOLTIP if gated else HEATER_TOOLTIP)
        self._heater_switch.setEnabled(connected and not gated)
        if not connected:
            self._heater_fetched = False
            if self._heater_state is not None:
                self._heater_state = None
                self._render_heater()
        elif not self._heater_fetched and not self._heater_pending:
            self._heater_fetched = True
            self._fetch_heater_state()

        # LP filter (lp-filter-toggle ticket 01): like the dew heater, but
        # also gated while the scope is busy — the wheel may only be moved
        # while idle (spec rule R22f); once per connection the LP state is
        # read back (async — the RPC must not block the main loop)
        lp_busy = state.stopping or state.night_active
        self._lp_switch.setToolTip(
            OFFLINE_SCOPE_TOOLTIP
            if gated
            else (LP_BUSY_TOOLTIP if lp_busy else LP_FILTER_TOOLTIP)
        )
        self._lp_switch.setEnabled(connected and not gated and not lp_busy)
        if not connected:
            self._lp_fetched = False
            if self._lp_state is not None:
                self._lp_state = None
                self._render_lp()
        elif not self._lp_fetched and not self._lp_pending:
            self._lp_fetched = True
            self._fetch_lp_state()

        # scope status + dew-heater power (scope-telemetry ticket 01):
        # scope-gated like the night controls; while connected the telemetry
        # push-event listener is registered on the device and the poll timer
        # runs — the poll itself goes to a worker thread (the RPCs must not
        # block the main loop); once per connection the telemetry is fetched
        self._heater_power_slider.setToolTip(
            OFFLINE_SCOPE_TOOLTIP if gated else HEATER_POWER_TOOLTIP
        )
        self._heater_power_slider.setEnabled(connected and not gated)
        if not connected:
            self._telemetry_fetched = False
            self._set_telemetry_timer(False)
            self._unregister_telemetry_listener()
            if self._telemetry is not None:
                self._telemetry = None
                self._render_telemetry()
            if self._heater_power is not None:
                self._heater_power = None
                self._render_heater_power()
        elif not gated:
            self._set_telemetry_timer(True)
            self._register_telemetry_listener()
            if not self._telemetry_fetched and not self._telemetry_pending:
                self._telemetry_fetched = True
                self._fetch_telemetry()
        else:
            self._set_telemetry_timer(False)

        # weather (weather-logging ticket 01): while a session is open in
        # the current project the poll timer runs (5 min) and the first
        # sample is fetched immediately; the fetch itself goes to a worker
        # thread (the network must not block the main loop) and lands back
        # via _marshal. Weather is scope-independent, so it is NOT gated on
        # the connection — only on an open session + a project.
        if state.session is not None and self._weather_project() is not None:
            if self._weather_session != state.session:
                self._weather_session = state.session
                if not self._weather_pending:
                    self._fetch_weather(force=False)
            self._weather_timer.start()
            self._weather_log_button.setEnabled(True)
            self._weather_manual_button.setEnabled(True)
        else:
            self._weather_session = None
            self._weather_timer.stop()
            self._weather_log_button.setEnabled(False)
            self._weather_manual_button.setEnabled(False)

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

    # -- dew heater (dew-heater-control ticket 01) ---------------------------------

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
        """Teardown: stop observing the controller (the GTK original removed
        its listener on destroy) and stop the telemetry + weather + plan
        timers and remove the telemetry listener from the device and the
        queue listener and the plan-runner listener (stop the runner
        best-effort) — a destroyed widget must not receive further
        controller/device notifications or fire timers."""
        self._set_telemetry_timer(False)
        self._weather_timer.stop()
        self._plan_timer.stop()
        self._unregister_telemetry_listener()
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

    def _render_heater(self) -> None:
        """The heater status label from the last known heater state."""
        if self._heater_state is None:
            self._heater_status.setText(HEATER_UNKNOWN_TEXT)
        else:
            self._heater_status.setText("on" if self._heater_state.state else "off")

    def _set_heater_switch(self, on: bool) -> None:
        """Set the dew-heater switch programmatically (read-back / revert)
        without re-triggering the toggle handler."""
        self._heater_updating = True
        try:
            self._heater_switch.setChecked(bool(on))
        finally:
            self._heater_updating = False

    def _fetch_heater_state(self) -> None:
        """Read the heater state (``pi_output_get2 "heater"``) on a worker
        thread — the RPC blocks on the scope's reply — and marshal the
        outcome back through :meth:`_marshal`."""
        device = self._device()
        if device is None:
            return
        self._heater_pending = True

        def work() -> None:
            try:
                heater = device.heater_state()
                error: BaseException | None = None
            except Exception as exc:  # noqa: BLE001 - handled on the main thread
                heater = None
                error = exc
            self._marshal(lambda: self._on_heater_read(heater, error))

        threading.Thread(target=work, name="seestar-qt-heater-read", daemon=True).start()

    def _on_heater_read(self, heater: HeaterState | None, error: BaseException | None) -> None:
        """The async heater read-back landed (main thread): show it; a
        failure just leaves the status unknown."""
        self._heater_pending = False
        if heater is None:
            if error is not None:
                logger.debug("heater state read failed", exc_info=error)
            return
        self._heater_state = heater
        self._set_heater_switch(heater.state)
        self._render_heater()
        # scope-telemetry ticket 01: the read-back also carries the duty %
        # for the power slider
        if heater.value is not None:
            self._heater_power = heater.value
            self._set_heater_power_slider(heater.value)
            self._render_heater_power()

    def _on_heater_toggled(self, on: bool) -> None:
        """The dew-heater switch flipped (user action): run
        ``device.set_dew_heater(on)`` on a worker thread and marshal the
        outcome back; on error the switch reverts and the error goes to the
        toast."""
        if self._heater_updating:
            return  # programmatic set (read-back / revert) — not a user action
        device = self._device()
        if device is None:
            # not connected (the gating should have disabled the switch)
            self._set_heater_switch(not on)
            return
        self._heater_pending = True
        self._heater_status.setText(HEATER_PENDING_TEXT)

        def work() -> None:
            try:
                heater = device.set_dew_heater(on)
                error: BaseException | None = None
            except Exception as exc:  # noqa: BLE001 - toasted on the main thread
                heater = None
                error = exc
            self._marshal(lambda: self._on_heater_set(on, heater, error))

        threading.Thread(target=work, name="seestar-qt-dew-heater", daemon=True).start()

    def _on_heater_set(
        self, requested: bool, heater: HeaterState | None, error: BaseException | None
    ) -> None:
        """The set_dew_heater RPC landed (main thread): apply the read-back
        state, or revert the switch and toast the error."""
        self._heater_pending = False
        if heater is None or error is not None:
            self._set_heater_switch(
                self._heater_state.state
                if self._heater_state is not None
                else not requested
            )
            self._render_heater()
            self._toast_heater_error(error)
            return
        self._heater_state = heater
        self._set_heater_switch(heater.state)
        self._render_heater()
        # scope-telemetry ticket 01: keep the power slider in sync with the
        # read-back duty (a state-only set keeps the previous duty)
        if heater.value is not None:
            self._heater_power = heater.value
            self._set_heater_power_slider(heater.value)
            self._render_heater_power()

    def _toast_heater_error(
        self, error: BaseException | None, *, action: str = "dew heater switch"
    ) -> None:
        """A dew-heater RPC error goes to the toast (``show_toast``); without
        a toast presenter it lands on the heater status label."""
        plain = plain_rpc_message(error) if error is not None else None
        text = (
            plain
            if plain is not None
            else f"{action} failed: {error}"
        )
        if self._show_toast is not None:
            self._show_toast(text)
        else:
            self._heater_status.setText(text)

    # -- LP filter (lp-filter-toggle ticket 01) -------------------------------------

    def _render_lp(self) -> None:
        """The LP filter in-use status label from the last known state."""
        if self._lp_state is None or self._lp_state.on is None:
            self._lp_status.setText(LP_UNKNOWN_TEXT)
            return
        pos = self._lp_state.wheel_position
        slot = f" (slot {pos})" if pos is not None else ""
        self._lp_status.setText("in use" + slot if self._lp_state.on else "not in use" + slot)

    def _set_lp_switch(self, on: bool) -> None:
        """Set the LP filter switch programmatically (read-back / revert)
        without re-triggering the toggle handler."""
        self._lp_updating = True
        try:
            self._lp_switch.setChecked(bool(on))
        finally:
            self._lp_updating = False

    def _fetch_lp_state(self) -> None:
        """Read the LP filter state (``View.lp_filter`` + ``get_wheel_position``
        via :meth:`Device.lp_filter_state`) on a worker thread — the RPCs
        block on the scope's reply — and marshal the outcome back through
        :meth:`_marshal`."""
        device = self._device()
        if device is None:
            return
        self._lp_pending = True

        def work() -> None:
            try:
                lp = device.lp_filter_state()
                error: BaseException | None = None
            except Exception as exc:  # noqa: BLE001 - handled on the main thread
                lp = None
                error = exc
            self._marshal(lambda: self._on_lp_read(lp, error))

        threading.Thread(target=work, name="seestar-qt-lp-read", daemon=True).start()

    def _on_lp_read(self, lp: LpFilterState | None, error: BaseException | None) -> None:
        """The async LP state read-back landed (main thread): show it; a
        failure just leaves the status unknown."""
        self._lp_pending = False
        if lp is None:
            if error is not None:
                logger.debug("lp filter state read failed", exc_info=error)
            return
        self._lp_state = lp
        if lp.on is not None:
            self._set_lp_switch(lp.on)
        self._render_lp()

    def _on_lp_toggled(self, on: bool) -> None:
        """The LP filter switch flipped (user action): run
        ``device.set_lp_filter(on)`` on a worker thread and marshal the
        outcome back; on error the switch reverts and the error goes to the
        toast. The facade itself gates on idle (R22f) — a busy scope raises
        :class:`~seestar_controller.link.device.NotIdleError` there."""
        if self._lp_updating:
            return  # programmatic set (read-back / revert) — not a user action
        device = self._device()
        if device is None:
            # not connected (the gating should have disabled the switch)
            self._set_lp_switch(not on)
            return
        self._lp_pending = True
        self._lp_status.setText(LP_PENDING_TEXT)

        def work() -> None:
            try:
                lp = device.set_lp_filter(on)
                error: BaseException | None = None
            except Exception as exc:  # noqa: BLE001 - toasted on the main thread
                lp = None
                error = exc
            self._marshal(lambda: self._on_lp_set(on, lp, error))

        threading.Thread(target=work, name="seestar-qt-lp-filter", daemon=True).start()

    def _on_lp_set(
        self, requested: bool, lp: LpFilterState | None, error: BaseException | None
    ) -> None:
        """The set_lp_filter RPC landed (main thread): apply the read-back
        state, or revert the switch and toast the error."""
        self._lp_pending = False
        if lp is None or error is not None:
            last_known = self._lp_state.on if self._lp_state is not None else None
            self._set_lp_switch(last_known if last_known is not None else not requested)
            self._render_lp()
            self._toast_lp_error(error)
            return
        self._lp_state = lp
        if lp.on is not None:
            self._set_lp_switch(lp.on)
        self._render_lp()

    def _toast_lp_error(self, error: BaseException | None) -> None:
        """An LP filter RPC error goes to the toast (``show_toast``) —
        wheel-specific codes 203/318/204/107 get their plain-language
        message, the NotIdleError (R22f) its own; without a toast
        presenter it lands on the LP status label."""
        if error is None:
            text = "LP filter switch failed"
        else:
            plain = plain_wheel_rpc_message(error) or plain_rpc_message(error)
            text = (
                plain
                if plain is not None
                else f"LP filter switch failed: {error}"
            )
        if self._show_toast is not None:
            self._show_toast(text)
        else:
            self._lp_status.setText(text)

    # -- scope status telemetry (scope-telemetry ticket 01) ---------------------------

    def _set_telemetry_timer(self, running: bool) -> None:
        """Start/stop the telemetry poll timer (qa-smoke issue 05).

        Two rules, both load-bearing:

        - ``QTimer.start()`` on an ACTIVE timer RESTARTS the countdown, and
          preview frames re-emit the view state at up to
          ``DEFAULT_PREVIEW_MAX_FPS`` (10 Hz) — an unconditional ``start()``
          on every ``_on_state`` therefore starved the 5 s re-poll for as
          long as the preview streamed. So: start only when the timer is not
          already active; the stop on disconnect / offline / destroy is
          idempotent.
        - A QTimer must only ever be started/stopped from the GUI thread
          (otherwise Qt warns "Timers cannot be started from another
          thread"), and ``_on_state`` can run off the GUI thread (the
          controller emits view-state snapshots from whatever thread the
          event came in on when no marshalling ``invoke_on_main`` is
          injected) — so an off-thread call marshals the timer op onto the
          main thread through :meth:`_marshal` (direct when already there).
        """

        def apply() -> None:
            if running:
                if not self._telemetry_timer.isActive():
                    self._telemetry_timer.start()
            else:
                self._telemetry_timer.stop()

        self._marshal(apply)

    def _register_telemetry_listener(self) -> None:
        """Register the push-event telemetry listener on the connected
        device (idempotent per device): the facade merges the ``PiStatus`` /
        ``Temperature`` / ``BalanceSensor`` deltas and calls the handler on
        the transport reader thread, so it marshals the render back."""
        device = self._device()
        if device is None or self._telemetry_device is device:
            return
        self._unregister_telemetry_listener()
        self._telemetry_device = device
        device.add_telemetry_handler(self._on_device_telemetry)

    def _unregister_telemetry_listener(self) -> None:
        """Remove the telemetry listener from the device it was registered on
        (teardown / disconnect — never raises)."""
        if self._telemetry_device is not None:
            try:
                self._telemetry_device.remove_telemetry_handler(self._on_device_telemetry)
            except Exception:
                logger.debug("telemetry listener removal failed", exc_info=True)
            self._telemetry_device = None

    def _on_device_telemetry(self, telemetry: ScopeTelemetry) -> None:
        """A pushed telemetry event merged by the facade (transport reader
        thread): marshal the render onto the main thread through
        :meth:`_marshal` (the try/except RuntimeError guard there covers a
        widget destroyed meanwhile)."""
        self._marshal(lambda: self._on_telemetry(telemetry))

    def _on_telemetry_poll_tick(self) -> None:
        """The poll timer fired while connected: re-poll the telemetry on a
        worker thread (the RPCs must not block the main loop)."""
        if self._telemetry_pending:
            return
        if self._device() is None:
            return
        self._fetch_telemetry()

    def _fetch_telemetry(self) -> None:
        """Poll the telemetry (``device.telemetry()`` — ``get_device_state``
        + ``get_control_value``) on a worker thread and marshal the outcome
        back through :meth:`_marshal`."""
        device = self._device()
        if device is None:
            return
        self._telemetry_pending = True

        def work() -> None:
            try:
                telemetry = device.telemetry()
                error: BaseException | None = None
            except Exception as exc:  # noqa: BLE001 - handled on the main thread
                telemetry = None
                error = exc
            self._marshal(lambda: self._on_telemetry_read(telemetry, error))

        threading.Thread(target=work, name="seestar-qt-telemetry-read", daemon=True).start()

    def _on_telemetry_read(
        self, telemetry: ScopeTelemetry | None, error: BaseException | None
    ) -> None:
        """The async telemetry poll landed (main thread): show it; a failure
        just leaves the last known values."""
        self._telemetry_pending = False
        if telemetry is None:
            if error is not None:
                logger.debug("telemetry poll failed", exc_info=error)
            return
        self._on_telemetry(telemetry)

    def _on_telemetry(self, telemetry: ScopeTelemetry) -> None:
        """A merged telemetry snapshot landed (main thread): cache + render."""
        self._telemetry = telemetry
        self._render_telemetry()

    def _render_telemetry(self) -> None:
        """The Scope-status rows from the last merged telemetry."""
        tel = self._telemetry
        self._soc_temp_value.setText(_fmt_temp(tel.soc_temp if tel else None))
        self._sensor_temp_value.setText(_fmt_temp(tel.sensor_temp if tel else None))
        self._battery_value.setText(_fmt_percent(tel.battery_capacity if tel else None))
        self._battery_temp_value.setText(_fmt_temp(tel.battery_temp if tel else None))
        self._charging_value.setText(_charging_text(tel))
        self._tilt_value.setText(_fmt_angle(tel.balance_angle if tel else None))

    # -- dew-heater power slider (scope-telemetry ticket 01) ---------------------------

    def _render_heater_power(self) -> None:
        """The power value label from the last known duty %."""
        self._heater_power_value.setText(_fmt_percent(self._heater_power))

    def _set_heater_power_slider(self, value: float) -> None:
        """Set the power slider programmatically (read-back / revert) without
        re-triggering the change handler."""
        self._heater_power_updating = True
        try:
            self._heater_power_slider.setValue(round(value))
        finally:
            self._heater_power_updating = False

    def _revert_heater_power(self) -> None:
        """Revert the slider to the last known duty % (RPC failure)."""
        if self._heater_power is not None:
            self._set_heater_power_slider(self._heater_power)
        self._render_heater_power()

    def _on_heater_power_pressed(self) -> None:
        self._heater_power_dragging = True

    def _on_heater_power_changed(self, value: int) -> None:
        """The slider moved: always show the value; commit the RPC only for
        non-drag moves (keyboard / programmatic), a drag commits on release
        so the scope is not spammed mid-drag."""
        self._heater_power_value.setText(f"{value} %")
        if self._heater_power_updating or self._heater_power_dragging:
            return
        self._apply_heater_power(value)

    def _on_heater_power_released(self) -> None:
        self._heater_power_dragging = False
        if self._heater_power_updating:
            return
        self._apply_heater_power(self._heater_power_slider.value())

    def _apply_heater_power(self, value: int) -> None:
        """Commit a slider value: run ``device.set_dew_heater_power(value)``
        on a worker thread and marshal the outcome back; on error the slider
        reverts and the error goes to the toast."""
        device = self._device()
        if device is None:
            # not connected (the gating should have disabled the slider)
            self._revert_heater_power()
            return
        self._heater_power_pending = True
        self._heater_power_value.setText(PENDING_TEXT)

        def work() -> None:
            try:
                heater = device.set_dew_heater_power(value)
                error: BaseException | None = None
            except Exception as exc:  # noqa: BLE001 - toasted on the main thread
                heater = None
                error = exc
            self._marshal(lambda: self._on_heater_power_set(value, heater, error))

        threading.Thread(target=work, name="seestar-qt-heater-power", daemon=True).start()

    def _on_heater_power_set(
        self, requested: int, heater: HeaterState | None, error: BaseException | None
    ) -> None:
        """The set_dew_heater_power RPC landed (main thread): apply the
        read-back state + duty (the on/off switch follows ``state``, the
        slider ``value``), or revert the slider and toast the error."""
        self._heater_power_pending = False
        if heater is None or error is not None:
            self._revert_heater_power()
            self._toast_heater_error(error, action="dew heater power")
            return
        self._heater_state = heater
        self._set_heater_switch(heater.state)
        self._render_heater()
        if heater.value is not None:
            self._heater_power = heater.value
            self._set_heater_power_slider(heater.value)
        self._render_heater_power()

    # -- weather (weather-logging ticket 01) ---------------------------------------------

    def _weather_project(self) -> Any | None:
        """The project whose db receives the weather rows: the constructor's
        ``project``, else the controller's."""
        if self._project is not None:
            return self._project
        return getattr(self._controller, "project", None)

    def _weather_coords(self) -> tuple[float, float, float] | None:
        """The DEFAULT location's ``(latitude, longitude, elevation_m)`` from
        the live settings — :meth:`Site.from_settings` resolves the
        ``default_location`` entry (multi-location ticket 01) and falls back
        to the legacy flat ``site_*`` keys. None when no settings callable was
        given or the location is unset/invalid (the status line says so)."""
        if self._settings is None:
            return None
        try:
            site = Site.from_settings(self._settings())
        except Exception:
            logger.debug("weather: no usable default location in settings", exc_info=True)
            return None
        return site.latitude_deg, site.longitude_deg, site.elevation_m

    def _on_weather_poll_tick(self) -> None:
        """The poll timer fired while a session is open: poll (cadence-
        guarded) on a worker thread — the RPC must not block the main loop."""
        if self._weather_pending or self._weather_session is None:
            return
        self._fetch_weather(force=False)

    def _on_log_now_clicked(self) -> None:
        """The "Log now" button: force a poll + log right now, bypassing the
        5-minute cadence."""
        if self._weather_pending or self._weather_session is None:
            return
        self._fetch_weather(force=True)

    def _fetch_weather(self, *, force: bool) -> None:
        """Poll the current weather at the default location and log it into
        the open session's ``weather_log``. The NETWORK fetch runs on a
        WORKER thread (it must not block the main loop); the db write runs on
        the MAIN thread (the sqlite connection is thread-affine — the same
        constraint the other controllers handle with their ``_call_store``),
        marshalled through :meth:`_marshal`. ``force`` bypasses the cadence
        (the "Log now" button); a cadence tick is skipped when not due."""
        project = self._weather_project()
        session_id = self._weather_session
        coords = self._weather_coords()
        if project is None or session_id is None:
            return
        if coords is None:
            self._set_weather_status("set a location in Settings to log weather", error=True)
            return
        latitude, longitude, elevation_m = coords
        weather_logger = WeatherLogger(
            project, fetcher=self._weather_fetcher, interval_s=self._weather_interval_s
        )
        if not force and not weather_logger.due(session_id):
            return  # cadence: the latest row is still fresh
        self._weather_pending = True

        def work() -> None:
            weather = None
            error: BaseException | None = None
            try:
                weather = weather_logger.fetch_now(
                    latitude, longitude, elevation_m=elevation_m
                )
            except Exception as exc:  # noqa: BLE001 - handled on the main thread
                error = exc
            self._marshal(lambda: self._on_weather_read(weather_logger, session_id, weather, error))

        threading.Thread(target=work, name="seestar-qt-weather-poll", daemon=True).start()

    def _on_weather_read(
        self,
        weather_logger: WeatherLogger,
        session_id: str,
        weather: CurrentWeather | None,
        error: BaseException | None,
    ) -> None:
        """The async weather fetch landed (main thread): log the sample into
        the db HERE (thread-affine), update the readout; an error keeps the
        last known values and shows the failure in the weather status line."""
        self._weather_pending = False
        if error is not None or weather is None:
            if error is not None:
                logger.debug("weather poll failed", exc_info=error)
                self._set_weather_status(f"weather poll failed: {error}", error=True)
            return
        try:
            record = weather_logger.log_sample(session_id, weather)
        except Exception as exc:
            logger.debug("weather log write failed", exc_info=exc)
            self._set_weather_status(f"could not log: {exc}", error=True)
            return
        self._weather_record = record
        self._weather = weather
        self._render_weather()
        suffix = " (manual)" if record.source == SOURCE_MANUAL else ""
        self._set_weather_status(f"logged {record.utc}{suffix}", error=False)

    def _on_manual_weather_clicked(self) -> None:
        """The "Manual entry…" button (the offline fallback): the dialog's
        values are logged into the open session with ``source='manual'`` — a
        fast local db write, so it runs inline on the main thread."""
        session_id = self._weather_session
        project = self._weather_project()
        if session_id is None or project is None:
            return
        dialog = _ManualWeatherDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        fields = dialog.values()
        try:
            record = WeatherLogger(
                project, fetcher=self._weather_fetcher, interval_s=self._weather_interval_s
            ).log_manual(session_id, fields)
        except Exception as exc:
            logger.debug("manual weather entry failed", exc_info=exc)
            self._set_weather_status(f"could not log: {exc}", error=True)
            return
        self._weather_record = record
        self._weather = None
        self._render_weather()
        self._set_weather_status(f"logged {record.utc} (manual)", error=False)

    def _weather_field(self, name: str) -> float | None:
        """One field of the last logged record (Open-Meteo API name), as a
        float — None when there is no record or the field is absent."""
        if self._weather_record is None:
            return None
        value = self._weather_record.fields.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value)

    def _render_weather(self) -> None:
        """The Weather rows from the last logged record (API poll or manual
        entry — both store the Open-Meteo field names)."""
        self._weather_temp_value.setText(_fmt_temp(self._weather_field("temperature_2m")))
        self._weather_feels_value.setText(
            _fmt_temp(self._weather_field("apparent_temperature"))
        )
        self._weather_humidity_value.setText(
            _fmt_percent(self._weather_field("relative_humidity_2m"))
        )
        wind = self._weather_field("wind_speed_10m")
        direction = self._weather_field("wind_direction_10m")
        if wind is not None and direction is not None:
            wind_text = f"{wind:g} km/h from {direction:g}°"
        elif wind is not None:
            wind_text = f"{wind:g} km/h"
        else:
            wind_text = UNKNOWN_TEXT
        self._weather_wind_value.setText(wind_text)
        gusts = self._weather_field("wind_gusts_10m")
        self._weather_gusts_value.setText(
            f"{gusts:g} km/h" if gusts is not None else UNKNOWN_TEXT
        )
        pressure = self._weather_field("pressure_msl")
        self._weather_pressure_value.setText(
            f"{pressure:g} hPa" if pressure is not None else UNKNOWN_TEXT
        )
        self._weather_cloud_value.setText(_fmt_percent(self._weather_field("cloud_cover")))
        precip = self._weather_field("precipitation")
        self._weather_precip_value.setText(
            f"{precip:g} mm" if precip is not None else UNKNOWN_TEXT
        )
        code = self._weather_record.fields.get("weather_code") if self._weather_record else None
        self._weather_conditions_value.setText(weather_code_description(code))

    def _set_weather_status(self, text: str, *, error: bool) -> None:
        """The weather status line (last-logged time / poll failure)."""
        self._weather_status.setText(text)
        self._weather_status.setStyleSheet(_STATUS_STYLES["error" if error else "dim"])
        self._weather_status.setProperty("error", error)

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
