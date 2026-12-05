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
  instead of the ticket-01 MVP plain-text dialog.

The widget re-renders on every
:class:`~seestar_controller.observing.observe_controller.ObserveViewState`
snapshot (it registers as a controller listener); it never blocks the main
loop — all heavy work (executor, preview sockets) lives in the controllers'
threads.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import numpy as np
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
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
    QStackedWidget,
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
from seestar_controller.observing.queue_controller import PlanQueueController
from seestar_controller.store.errors import SessionOpenError
from seestar_controller.store.sessions import Session, get_open_session
from seestar_controller.ui.connection import ConnectionStatus
from seestar_controller.ui.mode import OFFLINE_PREVIEW_LABEL, OFFLINE_SCOPE_TOOLTIP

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

_STATUS_STYLES = {
    "error": "color: #c01c28;",
    "dim": "color: #9a9996;",
}


def _direct_invoke(callback: Callable[[], None]) -> None:
    callback()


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


class ObserveView(QWidget):
    """The Observe view: queue editor + night controls on the left, live
    preview + queue progress on the right, driven by a pure
    :class:`~seestar_controller.observing.observe_controller.ObserveController`.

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
      main thread (the app binds it to a zero-timer call).
    """

    def __init__(
        self,
        observe_controller: ObserveController,
        *,
        queue_controller: PlanQueueController | None = None,
        project: Any = None,
        sections: tuple[QWidget, ...] = (),
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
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
        self._last_frame_key: tuple[Any, ...] | None = None
        self._log_dialog: SessionLogDialog | None = None
        self._stale_dialog: _StaleSessionDialog | None = None
        #: offline-analysis ticket 01 (ported in pyside6-migration ticket
        #: 12): while the app is in offline mode the scope-dependent night
        #: controls are gated (disabled + offline tooltip) — see
        #: :meth:`set_scope_gated`.
        self._scope_gated = False

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter = splitter
        splitter.addWidget(self._build_left_pane())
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
        self._on_state(self._controller.snapshot)

    # -- construction ------------------------------------------------------------

    def _build_left_pane(self) -> QWidget:
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(12, 12, 12, 12)
        left_layout.setSpacing(12)

        self._queue_editor = QueueEditor(self._queue_controller)
        left_layout.addWidget(self._queue_editor, stretch=1)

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
    def splitter(self) -> QSplitter:
        """The two-pane split."""
        return self._splitter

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
        connected = self._controller.connection.status == ConnectionStatus.CONNECTED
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
            # at the end of the block, and the timer fires later)
            self._invoke_on_main(lambda exc=exc: self._present_stale_session_dialog(project, exc))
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
