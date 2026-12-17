"""The mover overlay/blink view — the PySide6 port of
:mod:`seestar_controller.moving_objects.overlay_view` (pyside6-migration
ticket 08).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.moving_objects.overlay`) or eagerly by the package
``__init__`` — the pure layer stays toolkit-free and headless-testable (see
``tests/test_pyside6_boundary.py``).

Qt counterparts of the GTK widgets:

- :class:`MoverOverlayView` — the port of
  :class:`~seestar_controller.moving_objects.overlay_view.MoverOverlayView`:
  - a **header row** — heading, a **session selector** (:class:`QComboBox`
    fed from the controller's sessions, the same pattern as the
    frame-quality view's session chooser), a **Refresh** button, a **Detect
    movers** button (runs the detect -> link -> flag -> persist pipeline on a
    worker thread) and an **MPC lookup** button (the cached MPC query, also
    on a worker thread);
  - a **movers list** (:class:`QListWidget`) — one row per flagged mover:
    track id, speed, direction, and the MPC designation when matched;
  - the **annotated frame** on a
    :class:`~seestar_controller.qt.viewer.ImageCanvas` (zoom/pan; PIL ->
    :func:`~seestar_controller.qt.viewer.qpixmap_from_pil` — the Qt
    counterpart of the GTK ``texture_from_pil`` PNG-bytes pattern) over a
    placeholder page of a :class:`QStackedWidget`: the current sub
    tone-mapped with every track drawn as a polyline, the current frame's
    detections ringed, and each mover labelled (all rendered by the UNCHANGED
    pure :mod:`seestar_controller.moving_objects.overlay` layer);
  - **frame controls** — Prev / Next (wrap around) and a **Blink** toggle
    (a repeating :class:`QTimer` stepping through the frames — the Qt
    counterpart of the GTK ``GLib.timeout_add``) plus a frame label;
  - a **status label** (mover/MPC counts, or a clean error message).

The view is a thin observer over the UNCHANGED pure
:class:`~seestar_controller.moving_objects.overlay.MoverController` (the app
owns one shared instance, following the shared viewer controller's project;
the window passes it down via :func:`seestar_controller.qt.views.build_view`
to the Science ▸ Astrometry page, which hosts this widget as its whole
content since ui-layout ticket 07 — it moved out of the Photometry page's
former "Movers" tab). It
re-renders on every frozen
:class:`~seestar_controller.moving_objects.overlay.MoverSnapshot`; listener
notifications that arrive from a worker thread are marshalled onto the Qt
main thread through the injected ``invoke_on_main`` — a zero-timer WITH the
``QApplication`` as context object
(:func:`seestar_controller.qt.viewer.invoke_on_main`) — and every marshalled
callback is wrapped in a ``try/except RuntimeError`` guard inside
:meth:`MoverOverlayView._marshal`, so a queued callback that outlives the
widget (destroyed meanwhile) cannot crash the main loop (the
ticket-05/06/07 review lesson).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.moving_objects.errors import MovingObjectsError
from seestar_controller.moving_objects.overlay import (
    MoverController,
    MoverSnapshot,
)
from seestar_controller.store.errors import SessionNotFoundError

from .viewer import ImageCanvas, invoke_on_main, qpixmap_from_pil

logger = logging.getLogger(__name__)

#: The module-level marshalling helper under a non-shadowed name (the widget
#: constructor takes an ``invoke_on_main`` parameter of the same name).
_qt_invoke_on_main = invoke_on_main

#: The blink step interval, in milliseconds.
BLINK_INTERVAL_MS = 500

_STATUS_STYLES = {
    "error": "color: #c01c28;",
    "dim": "color: #9a9996;",
}


def _mover_row_label(mover: Any) -> str:
    """The movers-list row text of one mover."""
    label = (
        f"T{mover.track_id} — {mover.speed_px_per_frame:.1f} px/f, "
        f"{mover.direction_deg:.0f}\u00b0, {mover.n_frames} frames"
    )
    if mover.mpc_match is not None:
        name = f" ({mover.mpc_match.name})" if mover.mpc_match.name else ""
        label += f"  = {mover.mpc_match.designation}{name}"
    return label


class MoverOverlayView(QWidget):
    """The mover overlay/blink view: session selector + Refresh + Detect
    movers + MPC lookup on top, the movers list next to the annotated frame
    (an :class:`~seestar_controller.qt.viewer.ImageCanvas` over a
    placeholder), frame controls (Prev / Blink / Next) and a status label —
    observing a
    :class:`~seestar_controller.moving_objects.overlay.MoverController`.

    - ``mover_controller`` — the pure-layer mover controller (the app's
      shared one, following the shared viewer controller's project); a fresh
      one is created when omitted, so the widget also works standalone;
    - ``invoke_on_main`` — marshals worker-thread completions onto the Qt
      main thread (default: :func:`seestar_controller.qt.viewer.invoke_on_main`
      — a zero-timer WITH the ``QApplication`` as context object).
    """

    def __init__(
        self,
        mover_controller: MoverController | None = None,
        *,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._controller = (
            mover_controller
            if mover_controller is not None
            else MoverController(invoke_on_main=invoke_on_main)
        )
        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main
        self._main_thread_id = threading.get_ident()
        self._session_ids: list[str] = []
        self._busy = False
        self._updating = False  # guard against programmatic signal loops
        # the blink timer: parented to this widget, so it lives (and fires)
        # on the Qt main thread and dies with the widget
        self._blink_timer = QTimer(self)
        self._blink_timer.setInterval(BLINK_INTERVAL_MS)
        self._blink_timer.timeout.connect(self._blink_tick)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 6, 12, 6)
        layout.setSpacing(6)

        # header row: heading + session selector + Refresh + Detect + MPC
        header = QHBoxLayout()
        heading = QLabel("Movers")
        heading.setStyleSheet("font-weight: bold; font-size: 15px;")
        header.addWidget(heading)
        self._session_dropdown = QComboBox()
        self._session_dropdown.setToolTip(
            "The session whose subs are scanned for movers"
        )
        self._session_dropdown.setMinimumWidth(160)
        header.addWidget(self._session_dropdown, stretch=1)
        self._session_dropdown.currentIndexChanged.connect(self._on_session_selected)
        self._refresh_button = QPushButton("Refresh")
        self._refresh_button.setToolTip(
            "Re-read the project's sessions from the store"
        )
        self._refresh_button.clicked.connect(self._on_refresh_clicked)
        header.addWidget(self._refresh_button)
        self._detect_button = QPushButton("Detect movers")
        self._detect_button.setToolTip(
            "Detect sources in the session's subs, link tracks, flag linear "
            "movers, and save them to the session's movers.json"
        )
        self._detect_button.clicked.connect(self._on_detect_clicked)
        header.addWidget(self._detect_button)
        self._lookup_button = QPushButton("MPC lookup")
        self._lookup_button.setToolTip(
            "Look each flagged mover up in the MPC Checker (cached) and "
            "record the match in movers.json"
        )
        self._lookup_button.clicked.connect(self._on_lookup_clicked)
        header.addWidget(self._lookup_button)
        layout.addLayout(header)

        # body: movers list | annotated frame
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._movers_list = QListWidget()
        self._movers_list.setFrameShape(QFrame.Shape.StyledPanel)
        self._movers_list.setMinimumWidth(220)
        splitter.addWidget(self._movers_list)
        self._canvas = ImageCanvas()
        self._placeholder = QLabel("No frame to show — select a session with subs")
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder.setStyleSheet("color: #9a9996; font-size: 16px;")
        self._stack = QStackedWidget()
        self._stack.addWidget(self._placeholder)  # index 0
        self._stack.addWidget(self._canvas)  # index 1
        self._stack.setCurrentIndex(0)
        self._stack.setFrameShape(QStackedWidget.Shape.StyledPanel)
        splitter.addWidget(self._stack)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([260, 640])
        layout.addWidget(splitter, stretch=1)

        # frame controls: Prev | Blink | Next + frame label
        controls = QHBoxLayout()
        self._prev_button = QPushButton("\u25c0 Prev")
        self._prev_button.setToolTip("Previous frame")
        self._prev_button.clicked.connect(lambda _c=False: self._step_prev())
        controls.addWidget(self._prev_button)
        self._blink_button = QToolButton()
        self._blink_button.setText("Blink")
        self._blink_button.setCheckable(True)
        self._blink_button.setToolTip("Step through the frames automatically")
        self._blink_button.toggled.connect(self._on_blink_toggled)
        controls.addWidget(self._blink_button)
        self._next_button = QPushButton("Next \u25b6")
        self._next_button.setToolTip("Next frame")
        self._next_button.clicked.connect(lambda _c=False: self._step_next())
        controls.addWidget(self._next_button)
        self._frame_label = QLabel("")
        self._frame_label.setStyleSheet("color: #9a9996;")
        controls.addWidget(self._frame_label, stretch=1)
        layout.addLayout(controls)

        # status label (counts / clean error)
        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self._status_label)

        self._controller.add_listener(self._on_snapshot)
        # NB: connected through a lambda — a directly connected bound method
        # of the dying object is severed before `destroyed` is emitted
        self.destroyed.connect(lambda *_a: self._on_destroyed())
        self._render(self._controller.snapshot)

    # -- public helpers (also used by the widget tests) ------------------------------

    @property
    def controller(self) -> MoverController:
        """The pure-layer mover controller backing this view."""
        return self._controller

    @property
    def mover_controller(self) -> MoverController:
        """Alias of :attr:`controller`."""
        return self._controller

    @property
    def session_dropdown(self) -> QComboBox:
        """The session selector."""
        return self._session_dropdown

    @property
    def movers_list(self) -> QListWidget:
        """The movers list (one row per flagged mover)."""
        return self._movers_list

    @property
    def canvas(self) -> ImageCanvas:
        """The annotated-frame canvas."""
        return self._canvas

    @property
    def overlay_stack(self) -> QStackedWidget:
        """The canvas/placeholder stack."""
        return self._stack

    @property
    def placeholder(self) -> QLabel:
        """The placeholder page label."""
        return self._placeholder

    @property
    def detect_button(self) -> QPushButton:
        """The Detect movers button."""
        return self._detect_button

    @property
    def lookup_button(self) -> QPushButton:
        """The MPC lookup button."""
        return self._lookup_button

    @property
    def refresh_button(self) -> QPushButton:
        """The Refresh button (re-reads the store)."""
        return self._refresh_button

    @property
    def prev_button(self) -> QPushButton:
        return self._prev_button

    @property
    def next_button(self) -> QPushButton:
        return self._next_button

    @property
    def blink_button(self) -> QToolButton:
        """The Blink toggle."""
        return self._blink_button

    @property
    def blink_timer(self) -> QTimer:
        """The blink step timer."""
        return self._blink_timer

    @property
    def frame_label(self) -> QLabel:
        """The frame label (``frame i/n (id ..., utc)``)."""
        return self._frame_label

    @property
    def status_label(self) -> QLabel:
        """The status label (counts / clean error)."""
        return self._status_label

    @property
    def busy(self) -> bool:
        """True while a worker-thread operation is running."""
        return self._busy

    def selected_session_id(self) -> str | None:
        """The session id currently chosen in the dropdown (None when empty)."""
        index = self._session_dropdown.currentIndex()
        if 0 <= index < len(self._session_ids):
            return self._session_ids[index]
        return None

    def refresh_sessions(self) -> list[str]:
        """Re-list the project's sessions into the dropdown (keeps the current
        selection when still present). Returns the session ids."""
        sessions = list(self._controller.sessions)
        previous = self.selected_session_id()
        index = sessions.index(previous) if previous in sessions else 0
        self._set_dropdown(sessions, index if sessions else None)
        return self._session_ids

    def _set_dropdown(self, sessions: list[str], index: int | None) -> bool:
        """Replace the dropdown items/selection programmatically (signals
        blocked — the render path must not re-enter through
        ``currentIndexChanged``) and make the controller follow the
        selection. Returns True when that changed the controller's session —
        the controller then notifies with the FRESH snapshot (rendered
        nested, or queued on the main loop), so the caller must not paint
        over it with a stale snapshot."""
        self._updating = True
        try:
            self._session_dropdown.blockSignals(True)
            self._session_ids = list(sessions)
            self._session_dropdown.clear()
            self._session_dropdown.addItems(list(self._session_ids))
            if index is not None and self._session_ids:
                self._session_dropdown.setCurrentIndex(index)
        finally:
            self._session_dropdown.blockSignals(False)
            self._updating = False
        session_id = self.selected_session_id()
        if session_id is not None and session_id != self._controller.session_id:
            try:
                self._controller.select_session(session_id)
            except (MovingObjectsError, SessionNotFoundError) as exc:
                self._set_status(str(exc), error=True)
                return False
            return True
        return False

    # -- events ------------------------------------------------------------------------

    def _on_refresh_clicked(self) -> None:
        """Refresh button: re-read the store (the controller notifies -> render)."""
        try:
            self._controller.refresh_sessions()
        except MovingObjectsError as exc:
            self._set_status(str(exc), error=True)

    def _on_session_selected(self, _index: int) -> None:
        """Dropdown selection changed -> select that session on the controller
        (which notifies -> render)."""
        if self._updating:
            return
        session_id = self.selected_session_id()
        if session_id is not None and session_id != self._controller.session_id:
            try:
                self._controller.select_session(session_id)
            except (MovingObjectsError, SessionNotFoundError) as exc:
                self._set_status(str(exc), error=True)

    def _on_detect_clicked(self) -> None:
        """Detect movers button: run the pipeline on a worker thread (the
        controller notifies -> render; the store calls stay on the db
        thread)."""
        self._run_async(lambda: self._controller.analyze_session())

    def _on_lookup_clicked(self) -> None:
        """MPC lookup button: run the (cached) lookup on a worker thread."""
        self._run_async(lambda: self._controller.lookup_mpc())

    def _step_prev(self) -> None:
        """Prev button: display the previous frame (wraps)."""
        try:
            self._controller.prev_frame()
        except MovingObjectsError as exc:
            self._set_status(str(exc), error=True)

    def _step_next(self) -> None:
        """Next button: display the next frame (wraps)."""
        try:
            self._controller.next_frame()
        except MovingObjectsError as exc:
            self._set_status(str(exc), error=True)

    def _on_blink_toggled(self, checked: bool) -> None:
        """Blink toggle: start/stop the periodic frame stepping."""
        if checked:
            self._blink_timer.start()
        else:
            self._stop_blink()

    def _blink_tick(self) -> None:
        """One blink step: advance to the next frame (wraps)."""
        try:
            self._controller.next_frame()
        except MovingObjectsError as exc:
            self._set_status(str(exc), error=True)

    def _stop_blink(self) -> None:
        self._blink_timer.stop()

    def _on_destroyed(self, *_args: Any) -> None:
        """Teardown: stop the blink timer and stop observing the controller
        (the GTK original removed its listener on destroy)."""
        self._stop_blink()
        self._controller.remove_listener(self._on_snapshot)

    def _run_async(self, fn: Any) -> None:
        """Run ``fn`` on a daemon worker thread; the busy state is cleared on
        the main thread when it finishes (marshalled through the injected
        ``invoke_on_main`` — a zero-timer WITH the ``QApplication`` as
        context object — wrapped in the destroyed-widget guard of
        :meth:`_marshal`). The busy flag is committed here, when the work
        actually starts."""
        if self._busy:
            return
        self._busy = True
        self._set_buttons_sensitive(False)

        def work() -> None:
            try:
                fn()
            except Exception:  # never propagate to the thread
                logger.exception("mover overlay worker failed")
            finally:
                self._marshal(self._on_work_done)

        threading.Thread(target=work, name="seestar-qt-movers", daemon=True).start()

    def _on_work_done(self) -> None:
        self._busy = False
        self._set_buttons_sensitive(True)

    def _set_buttons_sensitive(self, sensitive: bool) -> None:
        for button in (self._detect_button, self._lookup_button, self._refresh_button):
            button.setEnabled(sensitive)

    # -- controller listener ---------------------------------------------------------------

    def _marshal(self, render: Callable[[], None]) -> None:
        """Run ``render`` on the main thread — directly when already there,
        marshalled through the injected ``invoke_on_main`` (a zero-timer
        WITH the ``QApplication`` as context object) when the listener was
        called from a worker thread. The callback is wrapped in a
        ``try/except RuntimeError`` guard at EVERY call site, so a queued
        callback that outlives the widget (destroyed meanwhile) cannot crash
        the main loop (the ticket-05/06/07 review lesson)."""
        def run() -> None:
            try:
                render()
            except RuntimeError:
                logger.debug("mover overlay callback on a destroyed widget")

        if threading.get_ident() == self._main_thread_id:
            run()
        else:
            self._invoke_on_main(run)

    def _on_snapshot(self, snapshot: MoverSnapshot) -> None:
        """Controller listener: render on the Qt main thread (notifications
        may come from a worker thread, so marshal through the injected
        ``invoke_on_main``; on the main thread render directly)."""
        self._marshal(lambda: self._render(snapshot))

    def _render(self, snapshot: MoverSnapshot) -> None:
        """Render a frozen snapshot: the dropdown (only when the session list
        changed), the movers list, the annotated frame, the frame label and
        the status.

        When the render has to (auto-)select a dropdown entry, the controller
        is driven to that session and the fresh notification re-renders the
        view — the render then returns early, so this (now stale) snapshot
        cannot clobber the fresh state (e.g. blank the frame label)."""
        if tuple(snapshot.sessions) != tuple(self._session_ids):
            previous = self.selected_session_id()
            sessions = list(snapshot.sessions)
            if sessions:
                if previous in sessions:
                    index = sessions.index(previous)
                elif snapshot.session_id in sessions:
                    index = sessions.index(snapshot.session_id)
                else:
                    index = 0
            else:
                index = None
            if self._set_dropdown(sessions, index):
                return
        elif (
            snapshot.session_id is None
            and self._session_ids
            # auto-select the first session so the view shows something
            and self._set_dropdown(list(self._session_ids), 0)
        ):
            return

        # movers list
        self._movers_list.clear()
        for mover in snapshot.movers:
            self._movers_list.addItem(_mover_row_label(mover))

        # annotated frame
        if snapshot.image is not None:
            try:
                self._canvas.set_pixmap(qpixmap_from_pil(snapshot.image))
                self._stack.setCurrentWidget(self._canvas)
            except Exception:  # noqa: BLE001 - a bad image must never break the view
                self._canvas.clear()
                self._stack.setCurrentWidget(self._placeholder)
        else:
            self._canvas.clear()
            self._stack.setCurrentWidget(self._placeholder)

        # frame label + status
        n = len(snapshot.frames)
        if snapshot.frame_index is not None and n:
            frame = snapshot.frames[snapshot.frame_index]
            self._frame_label.setText(
                f"frame {snapshot.frame_index + 1}/{n} (id {frame.id}, {frame.utc})"
            )
        else:
            self._frame_label.setText("")
        if snapshot.error is not None:
            self._set_status(snapshot.error, error=True)
        else:
            self._set_status(snapshot.status or "", error=False)

    def _set_status(self, text: str, *, error: bool) -> None:
        self._status_label.setText(text)
        self._status_label.setStyleSheet(_STATUS_STYLES["error" if error else "dim"])
        self._status_label.setProperty("error", error)


__all__ = [
    "BLINK_INTERVAL_MS",
    "MoverOverlayView",
]
